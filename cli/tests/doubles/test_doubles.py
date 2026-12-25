#!/usr/bin/env python3
"""Tests for doubles/doubles.
Run: python3 -I cli/tests/doubles/test_doubles.py -v"""
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fake_systemd_run
import fake_timeout
import fakelib
from orkloop.sandbox import probe
from orkloop.state import core


class Issue113PartialLogLine(harness.Sim):
    def setUp(self):
        super().setUp()
        old = os.environ.get("HOME")
        os.environ["HOME"] = self.home
        self.addCleanup(lambda: os.environ.__setitem__("HOME", old) if old is not None
                        else os.environ.pop("HOME", None))
        self.log_path = os.path.join(self.fake, "log", "x.jsonl")

    def append(self, text):
        with open(self.log_path, "a") as f:
            f.write(text)

    def both(self, name="x"):
        a, b = self.calls(name), fakelib.read_log(name)
        self.assertEqual(a, b)
        return a

    def test_unterminated_tail_is_skipped_until_completed(self):
        first, second = {"argv": ["a"], "n": 1}, {"argv": ["b", "c"], "n": 2}
        self.append(json.dumps(first) + "\n" + '{"argv": [')
        self.assertEqual(self.both(), [first])
        line = json.dumps(second)
        self.append(line[len('{"argv": ['):] + "\n")
        self.assertEqual(self.both(), [first, second])

    def test_complete_non_json_line_raises(self):
        self.append("not json\n")
        with self.assertRaises(ValueError):
            self.calls("x")
        with self.assertRaises(ValueError):
            fakelib.read_log("x")

    def test_blank_lines_and_missing_file(self):
        self.append('{"n": 1}\n\n{"n": 2}\n')
        self.assertEqual(self.both(), [{"n": 1}, {"n": 2}])
        self.assertEqual(self.both("missing"), [])

    def test_record_over_64k_reads_back_whole(self):
        entry = fakelib.log("big", prompt="x" * (70 * 1024))
        self.assertEqual(self.both("big"), [entry])


class FakeSystemdRun(harness.Sim):
    def srun(self, unit, *cmd, props=("RuntimeMaxSec=100",)):
        a = [self.bin("fake_systemd_run.py"), "--user", "--scope", "--slice=ork.slice", f"--unit={unit}"]
        for p in props:
            a += ["-p", p]
        return a + ["--", *cmd]

    def test_success_removes_scope_and_logs(self):
        p = self.spawn(*self.srun("u1", "sh", "-c", 'while [ ! -f go ]; do sleep 0.05; done'))
        u = self.until(lambda: self.state("units.json").get("u1"), "u1 active")
        self.assertEqual(u["ActiveState"], "active")
        self.assertEqual(u["props"], {"RuntimeMaxSec": "100", "Slice": "ork.slice"})
        self.assertTrue(self.alive(u["pgid"]))
        open(os.path.join(self.d, "go"), "w").close()
        self.assertEqual(p.wait(harness.WAIT), 0)
        self.assertNotIn("u1", self.state("units.json"))
        [c] = self.calls("systemd_run")
        self.assertEqual((c["unit"], c["slice"], c["properties"], c["command"][0]),
                         ("u1", "ork.slice", {"RuntimeMaxSec": "100"}, "sh"))

    def test_nonzero_exit_marks_failed(self):
        p = self.sh(*self.srun("u2", "sh", "-c", "exit 3"))
        self.assertEqual(p.returncode, 3)
        u = self.state("units.json")["u2"]
        self.assertEqual((u["ActiveState"], u["Result"]), ("failed", "exit-code"))

    def test_setenv_without_dashdash(self):
        p = self.sh(self.bin("fake_systemd_run.py"), "--user", "--scope", "--unit", "u3",
                    "--setenv", "FOO=bar", "-p", "MemoryMax=1G", "sh", "-c", 'echo "$FOO" > out')
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(os.path.join(self.d, "out")) as f:
            self.assertEqual(f.read(), "bar\n")
        c = self.calls("systemd_run")[0]
        self.assertEqual((c["setenv"], c["properties"]), ({"FOO": "bar"}, {"MemoryMax": "1G"}))

    def test_runtime_max_sec_on_fake_clock(self):
        self.set_clock(1000)
        p = self.spawn(*self.srun("u4", "sh", "-c", "sleep 1000 & wait", props=("RuntimeMaxSec=60",)))
        pgid = self.until(lambda: self.state("units.json").get("u4", {}).get("pgid"), "u4 active")
        self.advance(30)
        time.sleep(0.3)
        self.assertIsNone(p.poll())
        self.advance(31)
        self.assertEqual(p.wait(harness.WAIT), 1)
        u = self.state("units.json")["u4"]
        self.assertEqual((u["ActiveState"], u["Result"]), ("failed", "timeout"))
        self.until(lambda: not self.alive(pgid), "scope processes gone")

    def test_runtime_max_sec_in_real_time_without_clock(self):
        p = self.sh(*self.srun("u6", "sleep", "1000", props=("RuntimeMaxSec=0.3s",)))
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(self.state("units.json")["u6"]["Result"], "timeout")

    def test_stop_reaches_a_child_in_another_session(self):
        wrapper = '"$1" 1000 sh -c "echo \\$\\$ > pid; exec sleep 1000"; echo $? > rc'
        p = self.spawn(*self.srun("u7", "sh", "-c", wrapper, "sh", self.bin("fake_timeout.py")))
        pid = int(self.until(lambda: self.text("pid"), "pid file"))
        self.assertNotEqual(os.getpgid(pid), self.state("units.json")["u7"]["pgid"])
        self.assertEqual(self.sh(self.bin("fake_systemctl.py"), "--user", "stop", "u7").returncode, 0)
        self.assertEqual(p.wait(harness.WAIT), 128 + signal.SIGKILL)
        self.until(lambda: self.gone(pid), "sleep in the timeout's session killed")
        self.assertIsNone(self.text("rc"))

    def test_wrapper_shape_gets_rc_124_from_fake_timeout(self):
        self.set_clock(0)
        wrapper = '"$1" --kill-after=30s 10 sleep 1000; echo $? > rc'
        p = self.spawn(*self.srun("u5", "sh", "-c", wrapper, "sh", self.bin("fake_timeout.py")))
        self.until(lambda: self.calls("timeout"), "timeout started")
        self.advance(11)
        self.assertEqual(p.wait(harness.WAIT), 0)
        with open(os.path.join(self.d, "rc")) as f:
            self.assertEqual(f.read(), "124\n")
        self.assertNotIn("u5", self.state("units.json"))


class FakeSystemctl(harness.Sim):
    def ctl(self, *a):
        return self.sh(self.bin("fake_systemctl.py"), "--user", *a)

    def test_show(self):
        p = self.ctl("show", "-p", "ActiveState", "-p", "Result", "gone.scope")
        self.assertEqual(p.stdout, "ActiveState=inactive\nResult=success\n")
        self.assertEqual(self.ctl("show", "gone.scope").stdout.splitlines()[:2],
                         ["ActiveState=inactive", "LoadState=not-found"])
        self.put("units.json", {"u1": {"ActiveState": "failed", "Result": "timeout", "pgid": 0,
                                       "props": {"RuntimeMaxSec": "60"}}})
        self.put("slices.json", {"ork.slice": {"MemoryMax": "infinity", "MemoryHigh": "8589934592"}})
        self.assertEqual(self.ctl("show", "-p", "ActiveState,Result", "u1").stdout,
                         "ActiveState=failed\nResult=timeout\n")
        self.assertEqual(self.ctl("show", "--value", "-p", "Result", "u1").stdout, "timeout\n")
        self.assertEqual(self.ctl("show", "ork.slice", "-p", "MemoryMax", "-p", "MemoryHigh").stdout,
                         "MemoryMax=infinity\nMemoryHigh=8589934592\n")
        self.assertEqual(len(self.calls("systemctl")), 5)

    def test_set_property(self):
        self.assertEqual(self.ctl("set-property", "ork.slice", "MemoryMax=4G", "MemoryHigh=3G").returncode, 0)
        self.assertEqual(self.state("slices.json"), {"ork.slice": {"MemoryMax": "4G", "MemoryHigh": "3G"}})
        self.put("units.json", {"u1": {"ActiveState": "active", "Result": "success", "pgid": 0, "props": {}}})
        self.assertEqual(self.ctl("set-property", "u1", "CPUWeight=10").returncode, 0)
        self.assertEqual(self.state("units.json")["u1"]["props"], {"CPUWeight": "10"})
        self.assertEqual(self.ctl("set-property", "nope.scope", "A=1").returncode, 1)
        self.assertEqual([c["command"] for c in self.calls("systemctl")], [["set-property"]] * 3)

    def test_stop_kills_a_sleeping_child(self):
        run_ = self.spawn(self.bin("fake_systemd_run.py"), "--user", "--scope", "--unit=u2",
                          "-p", "RuntimeMaxSec=1000", "--", "sh", "-c", "sleep 1000 & sleep 1000; wait")
        pgid = self.until(lambda: self.state("units.json").get("u2", {}).get("pgid"), "u2 active")
        self.assertTrue(self.alive(pgid))
        self.assertEqual(self.ctl("stop", "u2").returncode, 0)
        self.assertEqual(run_.wait(harness.WAIT), 128 + signal.SIGKILL)
        self.assertFalse(self.alive(pgid))
        u = self.state("units.json")["u2"]
        self.assertEqual((u["ActiveState"], u["Result"]), ("inactive", "signal"))
        self.assertEqual(self.ctl("stop", "missing.scope").returncode, 5)

    def test_reset_failed(self):
        units = {n: {"ActiveState": s, "Result": "timeout", "pgid": 0, "props": {}}
                 for n, s in (("a", "failed"), ("b", "failed"), ("c", "inactive"))}
        self.put("units.json", units)
        self.ctl("reset-failed", "a")
        self.assertEqual(sorted(self.state("units.json")), ["b", "c"])
        self.ctl("reset-failed")
        self.assertEqual(sorted(self.state("units.json")), ["c"])
        self.assertEqual([c["args"] for c in self.calls("systemctl")], [["a"], []])


class FakeLoginctl(harness.Sim):
    def test_linger(self):
        lc = lambda *a: self.sh(self.bin("fake_loginctl.py"), "show-user", *a).stdout
        self.assertEqual(lc("-p", "Linger"), "Linger=yes\n")
        self.put("linger", "no\n")
        self.assertEqual(lc("eren", "-p", "Linger", "--value"), "no\n")
        self.assertEqual(len(self.calls("loginctl")), 2)


class FakeTimeout(harness.Sim):
    def to(self, *a):
        return [self.bin("fake_timeout.py"), *a]

    def test_passes_the_child_code(self):
        self.assertEqual(self.sh(*self.to("5", "sh", "-c", "exit 7")).returncode, 7)
        self.assertEqual(self.calls("timeout")[0]["duration"], 5.0)

    def test_expiry_on_fake_clock_exits_124_and_kills_the_group(self):
        self.set_clock(0)
        p = self.spawn(*self.to("--kill-after=30s", "1m", "sh", "-c", "sleep 1000 & echo $! > pid; wait"))
        pid = int(self.until(lambda: self.text("pid"), "pid file"))
        self.advance(59)
        time.sleep(0.3)
        self.assertIsNone(p.poll())
        self.advance(2)
        self.assertEqual(p.wait(harness.WAIT), 124)
        self.until(lambda: self.gone(pid), "sleep killed")
        self.assertEqual(self.calls("timeout")[0]["kill_after"], 30.0)

    def test_kill_after_sends_kill(self):
        self.set_clock(0)
        p = self.spawn(*self.to("-k", "5", "-s", "TERM", "10", "sh", "-c",
                                "trap '' TERM; touch up; while :; do sleep 0.05; done"))
        self.until(lambda: os.path.exists(os.path.join(self.d, "up")), "child up")
        self.advance(11)
        time.sleep(0.3)
        self.assertIsNone(p.poll())
        self.advance(5)
        self.assertEqual(p.wait(harness.WAIT), 137)

    def test_real_time_without_clock(self):
        t = time.time()
        self.assertEqual(self.sh(*self.to("0.3s", "sleep", "5")).returncode, 124)
        self.assertLess(time.time() - t, 4)


class FakeBwrap(harness.Sim):
    def bw(self, *a):
        return self.sh(self.bin("fake_bwrap.py"), *a)

    def test_missing_ro_bind_fails_but_try_runs(self):
        marker = os.path.join(self.d, "ran")
        p = self.bw("--ro-bind", "/nonexistent-src", "/x", "--", "touch", marker)
        self.assertEqual(p.returncode, 1)
        self.assertIn("/nonexistent-src", p.stderr)
        self.assertFalse(os.path.exists(marker))
        p = self.bw("--bind", "/nonexistent-src", "/x", "touch", marker)
        self.assertEqual(p.returncode, 1)
        p = self.bw("--ro-bind-try", "/nonexistent-src", "/x", "--bind-try", "/nope", "/y",
                    "--", "touch", marker)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(os.path.exists(marker))

    def test_clearenv_leaves_only_setenv(self):
        p = self.bw("--clearenv", "--setenv", "A", "1", "--setenv", "PATH", "/usr/bin:/bin", "--", "env")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(dict(l.split("=", 1) for l in p.stdout.splitlines()),
                         {"A": "1", "PATH": "/usr/bin:/bin"})
        self.assertEqual(self.calls("bwrap")[0]["setenv"], {"A": "1", "PATH": "/usr/bin:/bin"})

    def test_round_sandbox_argv_shape(self):
        wt, cache = self.repo, os.path.join(self.d, "cache")
        os.makedirs(cache)
        p = self.bw("--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
                    "--unshare-uts", "--unshare-cgroup-try", "--cap-drop", "ALL", "--clearenv",
                    "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", self.home,
                    "--unsetenv", "HOME", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                    "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", self.home,
                    "--ro-bind-try", "/run/systemd/resolve", "/run/systemd/resolve",
                    "--ro-bind", os.path.join(self.origin), os.path.join(self.origin),
                    "--bind", wt, wt, "--bind", cache, cache, "--chdir", wt,
                    "--", "sh", "-c", 'pwd; echo "${HOME-unset}"')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines(), [wt, "unset"])
        c = self.calls("bwrap")[0]
        self.assertEqual(c["command"], ["sh", "-c", 'pwd; echo "${HOME-unset}"'])
        self.assertEqual(c["chdir"], wt)
        self.assertIn(["--cap-drop", "ALL"], c["options"])
        self.assertIn(["--ro-bind-try", "/run/systemd/resolve", "/run/systemd/resolve"], c["options"])
        self.assertEqual(c["child_env"], {"PATH": "/usr/bin:/bin"})


class Issue175Helpers(unittest.TestCase):
    """Fake clock and kill recorder for the #175 tests."""

    def fake_clock(self):
        clock = {"t": 1000.0, "sleeps": 0}

        def sleep(x):
            clock["sleeps"] += 1
            clock["t"] += x

        for name, fn in (("time", lambda: clock["t"]), ("sleep", sleep)):
            p = mock.patch.object(time, name, fn)
            p.start()
            self.addCleanup(p.stop)
        return clock

    def record_kills(self, tree, fail=()):
        calls = []

        def kill(pid, sig):
            calls.append((pid, sig))
            if (pid, sig) in fail:
                raise ProcessLookupError(pid)

        for target, name, fn in ((fakelib.os, "kill", kill), (fakelib, "tree", lambda pgid: tree(pgid, calls)),
                                 (fakelib.time, "sleep", lambda x: None)):
            p = mock.patch.object(target, name, fn)
            p.start()
            self.addCleanup(p.stop)
        return calls

    @staticmethod
    def killed(calls, pid=None):
        return any(s == signal.SIGKILL and pid in (None, p) for p, s in calls)

    def assert_stopped_before_killed(self, calls, pids):
        stops = [i for i, (_, s) in enumerate(calls) if s == signal.SIGSTOP]
        kills = [i for i, (_, s) in enumerate(calls) if s == signal.SIGKILL]
        self.assertEqual({calls[i][0] for i in stops}, set(pids))
        self.assertEqual({calls[i][0] for i in kills}, set(pids))
        self.assertLess(max(stops), min(kills))


class Issue175FlakeHarness(Issue175Helpers):
    """#175: until() waits long enough for a loaded CI box; kill_tree stops a tree atomically."""

    def test_until_waits_longer_than_ten_seconds(self):
        clock = self.fake_clock()
        start = clock["t"]
        self.assertEqual(harness.Sim.until(self, lambda: "v" if clock["t"] >= start + 15 else None, "x"), "v")
        self.assertGreaterEqual(harness.WAIT, 60)

    def test_kill_tree_stops_every_process_before_killing_any(self):
        calls = self.record_kills(lambda pgid, c: set() if self.killed(c) else {101, 102, 103})
        fakelib.kill_tree(4242)
        self.assert_stopped_before_killed(calls, {101, 102, 103})

    def test_kill_tree_real_parent_cannot_run_after_child(self):
        d = tempfile.mkdtemp(prefix="ork-loop-test-")
        self.addCleanup(shutil.rmtree, d, True)
        marker = os.path.join(d, "marker")
        p = subprocess.Popen(["sh", "-c", f"sleep 1000; echo x > {marker}"], start_new_session=True)
        self.addCleanup(p.wait)
        end = time.time() + harness.WAIT
        while len(fakelib.tree(p.pid)) < 2 and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(len(fakelib.tree(p.pid)), 2)
        fakelib.kill_tree(p.pid)
        self.assertEqual(p.wait(harness.WAIT), -signal.SIGKILL)
        self.assertFalse(os.path.exists(marker))


class Issue175HarnessDetails(Issue175Helpers):
    """until(), WAIT parsing and kill_tree edge cases."""

    def test_until_returns_at_once_when_true(self):
        clock = self.fake_clock()
        self.assertEqual(harness.Sim.until(self, lambda: "v", "x"), "v")
        self.assertEqual(clock["sleeps"], 0)

    def test_until_times_out_after_wait(self):
        clock = self.fake_clock()
        start = clock["t"]
        with self.assertRaises(AssertionError) as cm:
            harness.Sim.until(self, lambda: False, "thing")
        self.assertIn("timed out waiting for thing", str(cm.exception))
        self.assertGreaterEqual(clock["t"] - start, harness.WAIT)
        self.assertLess(clock["t"] - start, harness.WAIT + 1)

    def wait_in_fresh_python(self, value):
        env = {k: v for k, v in os.environ.items() if k != "ORK_TEST_WAIT"}
        if value is not None:
            env["ORK_TEST_WAIT"] = value
        code = "import sys; sys.path.insert(0, %r); import harness; print(repr(harness.WAIT))" % harness.HERE
        p = subprocess.run([sys.executable, "-I", "-c", code], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return eval(p.stdout)

    def test_wait_from_env(self):
        for text, want in (("120", 120), ("0.5", 0.5), ("7.25", 7.25)):
            with self.subTest(text):
                self.assertEqual(self.wait_in_fresh_python(text), want)

    def test_wait_falls_back_on_bad_env(self):
        for text in (None, "", "abc", "0", "-5", "nan", "inf"):
            with self.subTest(text):
                self.assertEqual(self.wait_in_fresh_python(text), 60)

    def test_wait_ignores_ci_variables(self):
        with mock.patch.dict(os.environ, {"CI": "true", "GITHUB_ACTIONS": "true"}):
            self.assertEqual(self.wait_in_fresh_python(None), 60)

    def test_kill_tree_stop_phase_repeats_for_new_pids(self):
        n = []

        def tree(pgid, calls):
            n.append(1)
            if self.killed(calls):
                return set()
            return {101} if len(n) == 1 else {101, 102}

        calls = self.record_kills(tree)
        fakelib.kill_tree(4242)
        self.assert_stopped_before_killed(calls, {101, 102})

    def test_kill_tree_refuses_bad_groups(self):
        calls = self.record_kills(lambda pgid, c: {101})
        for pgid in (None, 0, 1, -5, os.getpgid(0)):
            fakelib.kill_tree(pgid)
            self.assertEqual(calls, [])

    def test_kill_tree_never_signals_itself(self):
        me = os.getpid()
        calls = self.record_kills(lambda pgid, c: set() if self.killed(c, 101) else {me, 101})
        fakelib.kill_tree(4242)
        self.assertNotIn(me, [p for p, _ in calls])
        self.assert_stopped_before_killed(calls, {101})

    def test_kill_tree_ignores_a_process_that_exited(self):
        calls = self.record_kills(lambda pgid, c: set() if self.killed(c, 103) else {101, 102, 103},
                                  fail={(102, signal.SIGKILL)})
        fakelib.kill_tree(4242)
        self.assertIn((101, signal.SIGKILL), calls)
        self.assertIn((103, signal.SIGKILL), calls)
        self.assertIn((101, signal.SIGSTOP), calls)
        self.assertIn((103, signal.SIGSTOP), calls)

    def test_kill_tree_catches_a_process_forked_during_the_kill(self):
        def tree(pgid, calls):
            if not self.killed(calls, 101):
                return {101}
            return set() if self.killed(calls, 102) else {102}

        calls = self.record_kills(tree)
        fakelib.kill_tree(4242)
        self.assertIn((102, signal.SIGSTOP), calls)
        self.assertIn((102, signal.SIGKILL), calls)

    def test_kill_tree_gives_up_after_three_passes(self):
        calls = self.record_kills(lambda pgid, c: {101})
        fakelib.kill_tree(4242)
        self.assertEqual(calls.count((101, signal.SIGKILL)), 3)

    def test_kill_tree_other_signal_reaches_all_and_leaves_none_stopped(self):
        calls = self.record_kills(lambda pgid, c: set() if (101, signal.SIGTERM) in c else {101, 102})
        fakelib.kill_tree(4242, signal.SIGTERM)
        for pid in (101, 102):
            self.assertIn((pid, signal.SIGTERM), calls)
            if (pid, signal.SIGSTOP) in calls:
                self.assertIn((pid, signal.SIGCONT), calls[calls.index((pid, signal.SIGTERM)):])


class Issue344NoWaiting(Issue175Helpers):
    """#344: a double sees the end of its child at once, until() looks again soon, and a set-up copies its
    repository."""

    def test_a_double_waits_without_sleeping(self):
        d = tempfile.mkdtemp(prefix="ork-loop-test-")
        self.addCleanup(shutil.rmtree, d, True)
        too_slow = AssertionError("a double slept while its child ran: use fakelib.wait_child")
        with mock.patch.dict(os.environ, HOME=d), mock.patch.object(time, "sleep", side_effect=too_slow):
            for main, words in ((fake_timeout.main, ["60"]), (fake_systemd_run.main, ["--unit=u", "--"])):
                with self.subTest(main.__module__):
                    self.assertEqual(main([*words, "sh", "-c", "sleep 0.1; exit 3"]), 3)

    def test_until_looks_again_soon_and_then_less_often(self):
        clock = self.fake_clock()
        looks = []
        with self.assertRaises(AssertionError):
            harness.Sim.until(self, lambda: looks.append(clock["t"]), "thing")
        pauses = [b - a for a, b in zip(looks, looks[1:])]
        self.assertLess(pauses[0], fakelib.POLL / 10)
        self.assertAlmostEqual(max(pauses), fakelib.POLL)

    def test_a_set_up_starts_no_git(self):
        harness.repo_template()
        for cls in (harness.Sim, harness.Base):
            with self.subTest(cls.__name__):
                case = cls()
                self.addCleanup(case.doCleanups)
                with mock.patch.object(subprocess, "Popen", wraps=subprocess.Popen) as started:
                    case.setUp()
                self.addCleanup(case.tearDown)
                gits = [c.args[0] for c in started.call_args_list if c.args[0][0] == "git"]
                self.assertEqual(gits, [], "copy harness.new_repo, or change repo_template")

    def test_the_template_is_made_without_background_git(self):
        d = tempfile.mkdtemp(prefix="ork-loop-test-")
        self.addCleanup(shutil.rmtree, d, True)
        trace = os.path.join(d, "trace")
        with mock.patch.dict(os.environ, GIT_TRACE=trace):
            _, found = harness.repo_template.__wrapped__()
        with open(trace) as f:
            log = f.read()
        self.assertIn("receive-pack", log)
        self.assertNotRegex(log, r"\bgit (maintenance|gc)\b")
        for name in ("repo/.git/config", "origin.git/config"):
            self.assertNotRegex(found[name][1].decode(), r"maintenance|autogc|\[gc\]")

    def test_each_copy_is_a_repository_of_its_own(self):
        repos = []
        for _ in range(2):
            d = tempfile.mkdtemp(prefix="ork-loop-test-")
            self.addCleanup(shutil.rmtree, d, True)
            repos.append(harness.new_repo(d))
        (origin, repo), (other_origin, other) = repos
        git = lambda *a: harness.run("git", "-C", repo, *a)
        self.assertEqual((git("status", "--porcelain"), git("remote", "get-url", "origin")), ("", origin))
        before = harness.run("git", "-C", other, "rev-parse", "HEAD")
        git("commit", "-q", "--allow-empty", "-m", "more"); git("push", "-q", "origin", "main")
        self.assertEqual(harness.run("git", "-C", origin, "rev-parse", "main"), git("rev-parse", "HEAD"))
        for place in (other, other_origin):
            self.assertEqual(harness.run("git", "-C", place, "rev-parse", "main"), before)


class Issue175FlakeFamilies(Issue175Helpers):
    """#175: kill_tree stops the tree around a non-KILL signal; check.git reports git's stderr."""

    def indexes(self, calls, sig):
        return [i for i, (_, s) in enumerate(calls) if s == sig]

    def assert_stop_signal_continue(self, calls, pids):
        stops, terms, conts = (self.indexes(calls, s) for s in (signal.SIGSTOP, signal.SIGTERM, signal.SIGCONT))
        for idx in (stops, terms, conts):
            self.assertEqual({calls[i][0] for i in idx}, set(pids))
        self.assertLess(max(stops), min(terms))
        self.assertLess(max(terms), min(conts))

    def test_kill_tree_stops_then_signals_then_continues(self):
        calls = self.record_kills(lambda pgid, c: set() if (101, signal.SIGTERM) in c else {101, 102})
        fakelib.kill_tree(4242, signal.SIGTERM)
        self.assert_stop_signal_continue(calls, {101, 102})

    def test_kill_tree_stop_phase_repeats_for_new_pids(self):
        seen = []

        def tree(pgid, c):
            seen.append(1)
            if (101, signal.SIGTERM) in c:
                return set()
            return {101} if len(seen) == 1 else {101, 102}

        calls = self.record_kills(tree)
        fakelib.kill_tree(4242, signal.SIGTERM)
        self.assert_stop_signal_continue(calls, {101, 102})

    def test_kill_tree_sigterm_on_real_tree_leaves_nothing(self):
        d = tempfile.mkdtemp(prefix="ork-loop-test-")
        self.addCleanup(shutil.rmtree, d, True)
        marker = os.path.join(d, "marker")
        p = subprocess.Popen(["sh", "-c", f"sleep 1000; echo x > {marker}"], start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(fakelib.kill_tree, p.pid)
        end = time.time() + harness.WAIT
        while len(fakelib.tree(p.pid)) < 2 and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(len(fakelib.tree(p.pid)), 2)
        fakelib.kill_tree(p.pid, signal.SIGTERM)
        self.assertEqual(p.wait(harness.WAIT), -signal.SIGTERM)
        self.assertFalse(os.path.exists(marker))
        end = time.time() + harness.WAIT
        while fakelib.tree(p.pid) and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(fakelib.tree(p.pid), set())

    def test_kill_tree_sigkill_sends_no_sigcont(self):
        calls = self.record_kills(lambda pgid, c: set() if (101, signal.SIGKILL) in c else {101, 102})
        fakelib.kill_tree(4242)
        self.assertEqual(self.indexes(calls, signal.SIGCONT), [])
        self.assert_stopped_before_killed(calls, {101, 102})

    def test_check_git_failure_carries_exit_code_and_stderr(self):
        failed = core.Failed
        d = tempfile.mkdtemp(prefix="ork-loop-test-")
        self.addCleanup(shutil.rmtree, d, True)
        with self.assertRaises(failed) as cm:
            probe.git("-C", os.path.join(d, "missing"), "status")
        self.assertIn("exit 128", str(cm.exception))
        self.assertIn("cannot change to", str(cm.exception))
        self.assertIsNone(probe.git("init", "-q", os.path.join(d, "repo")))


class Issue175TimeoutDiagnostics(harness.Rounds):
    """#175 step 1: an until() timeout writes one bounded diagnostic block to stderr, and copies the fake and
    loop state to ORK_TEST_KEEP, before it fails as before."""

    def hanging_timeout(self, keep=None):
        env = {"ORK_TEST_KEEP": keep} if keep else {}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        if not keep:
            os.environ.pop("ORK_TEST_KEEP", None)
        self.start(1, None, "--set", "loop.tdd=off")
        self.scenario("contract", [{"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        err = io.StringIO()
        with mock.patch.object(sys.modules[harness.Sim.__module__], "WAIT", 0.3), contextlib.redirect_stderr(err):
            with self.assertRaises(AssertionError) as cm:
                self.wait_rc(1, 1)
        return str(cm.exception), err.getvalue()

    def test_timeout_writes_one_bounded_block(self):
        msg, text = self.hanging_timeout()
        self.assertIn("timed out waiting for L1 u1 rc", msg)
        lines = text.splitlines()
        start, end = "=== ork test diagnostics: L1 u1 rc ===", "=== end ork test diagnostics ==="
        self.assertEqual(lines.count(start), 1)
        self.assertEqual(lines.count(end), 1)
        self.assertLess(lines.index(start), lines.index(end))
        self.assertIn("--- fake log systemd_run ---", lines)
        self.assertIn("--- fake units ---", lines)
        [unit_dir] = [ln for ln in lines if ln.startswith("--- unit dir ")]
        self.assertIn("L1/u1", unit_dir)
        i = lines.index("--- processes ---")
        self.assertTrue("PGID" in lines[i + 1] and "SID" in lines[i + 1], lines[i + 1])
        self.assertIn("--- events ---", lines)
        self.assertLessEqual(len(lines), 300)
        self.assertNotIn("tok-123", text)

    def test_keep_copies_fake_and_loop_state(self):
        keep = tempfile.mkdtemp(prefix="ork-keep-test-")
        self.addCleanup(shutil.rmtree, keep, ignore_errors=True)
        msg, _ = self.hanging_timeout(keep)
        self.assertIn("timed out waiting for L1 u1 rc", msg)
        [sub] = os.listdir(keep)
        self.assertRegex(sub, r"^[A-Za-z0-9_.-]+$")
        self.assertTrue(os.path.isfile(os.path.join(keep, sub, "fake", "log", "systemd_run.jsonl")))
        self.assertTrue(os.path.isdir(os.path.join(keep, sub, "loops", "L1", "u1")))

    def test_no_copy_without_keep(self):
        with mock.patch.object(shutil, "copytree") as copy:
            self.hanging_timeout()
        copy.assert_not_called()

    def test_diagnose_failure_does_not_replace_the_failure(self):
        with mock.patch.object(harness.Sim, "diagnose", side_effect=RuntimeError("boom")):
            msg, text = self.hanging_timeout()
        self.assertIn("timed out waiting for L1 u1 rc", msg)
        self.assertIn("RuntimeError", text)

    def test_success_path_writes_nothing(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(harness.Sim, "diagnose") as d:
            self.assertEqual(self.until(lambda: 7, "x"), 7)
        d.assert_not_called()
        self.assertEqual(err.getvalue(), "")


class Issue175StartRace(harness.Rounds):
    """#175 step 2: advance() and set_clock() wait until the fake claude of every active round unit has read
    its start time, so a scenario sleep measured from that start is always reached by a later advance."""

    CONTRACT = {"status": "done", "criteria": [], "deps": []}

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(sys.modules[harness.Sim.__module__], "WAIT", 8)
        patch.start()
        self.addCleanup(patch.stop)

    def session_of(self, unit):
        last = [c for c in self.calls("systemd_run") if c.get("unit") == unit][-1]
        cmd = last["command"]
        return cmd[cmd.index("--session-id") + 1]

    def test_advance_waits_for_a_slow_fake_to_read_its_start(self):
        self.start(1, None, "--set", "loop.tdd=off")
        self.put("claude-predelay.json", 1.0)
        self.scenario("contract", [{"sleep": 30, "out": harness.result(self.CONTRACT)}])
        self.tick()
        self.advance(30)
        [call] = [c for c in self.calls("claude") if c.get("role") == "contract"]
        self.assertEqual(call["session"], self.session_of("ork-L1-u1"))
        self.round(1, 1)
        self.assertEqual(self.show()["units"][0]["outcome"], "ok")

    def test_a_dead_unit_does_not_block_advance(self):
        self.start(1, None, "--set", "loop.tdd=off")
        self.put("claude-predelay.json", 5.0)
        self.scenario("contract", [{"sleep": 30, "out": harness.result(self.CONTRACT)}])
        self.tick()
        self.active("ork-L1-u1")
        pgid = self.state("units.json")["ork-L1-u1"]["pgid"]
        os.killpg(pgid, signal.SIGKILL)

        def gone():
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return True
            return False

        self.until(gone, "the unit process group to be gone")
        t0 = time.time()
        self.advance(30)
        self.assertLess(time.time() - t0, 4)
        self.assertEqual(self.calls("claude"), [])


POST_STEPS = "SELECT outcome FROM loop_units WHERE loop IS NULL"


class TicksWithoutRaces(harness.Flow, harness.Land):
    """What a tick launches runs beside the test. drive() starts no post step, and a tick ends when its step is known to
    the fake systemd (#381), so that neither depends on the load."""

    def test_only_posts_runs_the_due_post_steps(self):
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.ork("loop", "say", "L1", "a note")
        for drive in (harness.Flow.drive, harness.Land.drive):
            with self.subTest(drive=drive.__qualname__):
                drive(self, 1)
                self.assertEqual(self.sql(POST_STEPS), [], "drive() started a post step: its ticks need post=False")
                self.assertEqual(self.sql("SELECT state, attempts FROM outbox"), [("pending", 0)])
        self.assertEqual(self.sql("SELECT seq, outcome FROM loop_units"), [(1, None)])
        self.posts()
        self.assertEqual(self.sql(POST_STEPS), [("ok",)])
        self.assertEqual(self.sql("SELECT state, attempts FROM outbox"), [("done", 1)])

    def test_a_tick_waits_until_its_step_is_launched(self):
        self.start(1, "start")
        with mock.patch.object(self, "_registered", side_effect=self._registered) as registered:
            self.tick()
        self.assertEqual({call.args[0] for call in registered.call_args_list}, {"ork-L1-u1"},
                         "tick() did not wait for the launch of the start step")


class ClaimsWithoutRaces(harness.Claims):
    def test_proposed_starts_no_post_step(self):
        self.start(1)
        self.proposed(harness.claim())
        self.assertEqual(self.sql(POST_STEPS), [], "proposed() started a post step: its ticks need post=False")
        self.assertEqual(self.states(), ["proposed"])


CALLER = """import os, sys
sys.path.insert(0, sys.argv[1])
import harness
from orkloop.state import core
print(core.STATE, core.WT_ROOT, core.BRIEFS, sep="\\n")
print(*(os.environ[n] for n in ("ORK_STATE", "ORK_WORKTREES", "ORK_BRIEFS")), sep="\\n", flush=True)
with core.locked():
    pass
"""


class NoRealState(unittest.TestCase):
    """#656: a test that patches nothing meets a place that nobody can write, not the folders of the running loops."""

    def test_the_paths_and_the_variables_cannot_be_made(self):
        for variable, path in (("ORK_STATE", core.STATE), ("ORK_WORKTREES", core.WT_ROOT), ("ORK_BRIEFS", core.BRIEFS)):
            with self.subTest(variable=variable):
                self.assertTrue(path.startswith(os.devnull + os.sep), path)
                self.assertEqual(os.environ.get(variable), path)
                with self.assertRaises(OSError):
                    os.makedirs(path)
                self.assertFalse(os.path.exists(path))

    def test_a_write_without_a_patch_fails_and_shows_the_path(self):
        with self.assertRaises(OSError) as failed, core.locked():
            pass
        self.assertIn(os.path.join(os.devnull, "give-this-test-its-own-state"), str(failed.exception))

    def test_the_environment_of_the_caller_does_not_win(self):
        with tempfile.TemporaryDirectory() as d:
            folders = {n: os.path.join(d, n) for n in ("ORK_STATE", "ORK_WORKTREES", "ORK_BRIEFS")}
            for folder in folders.values():
                os.mkdir(folder)
            p = harness.orkfork.run([harness.HERE], dict(os.environ, **folders), code=CALLER)
            self.assertEqual(p.stdout.splitlines(), [core.STATE, core.WT_ROOT, core.BRIEFS] * 2, p.stderr)
            self.assertEqual(p.returncode, 1, p.stderr)
            self.assertIn("NotADirectoryError", p.stderr)
            self.assertIn(harness.NO_FOLDER, p.stderr)
            self.assertEqual([os.listdir(folder) for folder in folders.values()], [[], [], []])


if __name__ == "__main__":
    unittest.main()
