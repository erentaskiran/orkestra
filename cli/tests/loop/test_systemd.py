#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/systemd.py.
Run: python3 -I tests/loop/test_systemd.py -v"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import places, systemd
from orkloop.round import collect
from orkloop.state import config, core
from orkloop.step import after, steps


class Issue116WaitingJob(harness.Rounds):
    """#116: a unit lost because systemd never ran its start job says so, and a -twice park carries the reason."""

    JOB = {"unit": "ork-L1-u1.scope", "type": "start", "state": "waiting"}

    def stop(self, unit):
        self.assertEqual(self.sh(self.bin("fake_systemctl.py"), "--user", "stop", unit).returncode, 0)

    def launched(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}, {"hang": True}])
        self.tick()
        self.active("ork-L1-u1")

    def lose(self, unit):
        self.stop(unit)
        self.advance(16)
        self.tick()

    def error(self, seq=1):
        [(outcome, error)] = self.sql("SELECT outcome, error FROM loop_units WHERE seq=?", seq)
        return outcome, error

    def list_jobs_calls(self):
        return [c for c in self.calls("systemctl") if c["command"] == ["list-jobs"]]

    def units_of_loop(self):
        return self.sql("SELECT seq, outcome, error FROM loop_units WHERE loop=1 ORDER BY seq")

    def stays_open_until_job_is_gone(self, jobs):
        self.launched()
        self.put("jobs.json", jobs)
        self.lose("ork-L1-u1")
        self.assertEqual(self.units_of_loop(), [(1, None, None)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='start-jobs-waiting'"), [(0,)])
        self.put("jobs.json", {})
        self.tick()
        self.assertEqual(self.error(), ("lost", "no rc and the scope is gone"))

    def test_waiting_start_job_is_named_in_the_error(self):
        self.stays_open_until_job_is_gone({"7": self.JOB})

    def test_bare_unit_name_job_is_recognised(self):
        self.stays_open_until_job_is_gone({"9": {"unit": "ork-L1-u1", "type": "start", "state": "waiting"}})

    def test_no_waiting_job_keeps_the_plain_error(self):
        cases = {
            "no jobs.json": None,
            "empty": {},
            "another unit": {"3": {"unit": "ork-L9-u9.scope", "type": "start", "state": "waiting"}},
            "running": {"4": dict(self.JOB, state="running")},
            "stop job": {"5": dict(self.JOB, type="stop")},
        }
        for name, jobs in cases.items():
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                self.launched()
                if jobs is not None:
                    self.put("jobs.json", jobs)
                self.lose("ork-L1-u1")
                self.assertEqual(self.error(), ("lost", "no rc and the scope is gone"))

    def test_list_jobs_only_when_classified_lost(self):
        self.launched()
        self.advance(5)
        self.tick()
        self.advance(30)
        self.tick()
        self.assertEqual(self.list_jobs_calls(), [])
        self.lose("ork-L1-u1")
        self.assertTrue(self.list_jobs_calls())

    def test_park_detail_carries_the_waiting_job(self):
        self.launched()
        self.lose("ork-L1-u1")
        self.active("ork-L1-u2")
        self.put("jobs.json", {"8": dict(self.JOB, unit="ork-L1-u2.scope")})
        self.lose("ork-L1-u2")
        self.assertEqual(self.units_of_loop()[1:], [(2, None, None)])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.put("jobs.json", {})
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='parked' ORDER BY rowid DESC LIMIT 1")
        self.assertEqual(detail, "lost-twice: u2 green: no rc and the scope is gone")

    def test_launch_writes_systemd_run_err(self):
        self.launched()
        self.assertTrue(os.path.exists(os.path.join(self.udir(1, 1), "systemd-run.err")))

    def test_systemd_run_err_tail_is_appended(self):
        self.launched()
        err = os.path.join(self.udir(1, 1), "systemd-run.err")
        with open(err, "w") as f:
            f.write("l1\nl2\nl3\nl4\n")
        self.lose("ork-L1-u1")
        outcome, error = self.error()
        self.assertEqual(outcome, "lost")
        self.assertTrue(error.startswith("no rc and the scope is gone"))
        for part in ("l2", "l3", "l4"):
            self.assertIn(part, error)
        self.assertNotIn("l1", error)

    def test_empty_systemd_run_err_appends_nothing(self):
        self.launched()
        with open(os.path.join(self.udir(1, 1), "systemd-run.err"), "w"):
            pass
        self.lose("ork-L1-u1")
        self.assertEqual(self.error(), ("lost", "no rc and the scope is gone"))

    def test_step_lost_twice_carries_the_unit_error(self):
        self.launched()
        self.stop("ork-L1-u1")
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        c.row_factory = sqlite3.Row
        c.execute("UPDATE loop_units SET kind='step', role='commit', outcome='lost', error='first' WHERE seq=1")
        c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome, error, retry_of)"
                  " SELECT loop, 2, 'step', 'commit', phase, 'ork-L1-u2', dir, started, 'lost',"
                  " 'no rc and the scope is gone', id FROM loop_units WHERE seq=1")
        c.commit()
        u = c.execute("SELECT * FROM loop_units WHERE seq=2").fetchone()
        after.step_after(c, 1, u, "lost", None)
        c.commit()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='parked' ORDER BY rowid DESC LIMIT 1")
        self.assertTrue(detail.startswith("lost-twice: u2 commit: no rc and the scope is gone"), detail)
        c.close()


class Issue483StopWhileStarting(unittest.TestCase):
    """#483: loop_stop with systemctl and the clock replaced: rcs are the answers of `stop`, 5 is an unknown unit."""

    def stop(self, *rcs, ended=False):
        """(result, how often systemctl was asked, seconds slept)"""
        with tempfile.TemporaryDirectory() as D, mock.patch.object(systemd.time, "sleep") as sleep, \
                mock.patch.object(systemd, "loop_systemctl", side_effect=[(rc, "") for rc in rcs]) as asked:
            if ended:
                with open(os.path.join(D, "rc"), "w") as f:
                    f.write("0\n")
            known = systemd.loop_stop("ork-L1-u1", D)
        self.assertEqual({call.args for call in asked.call_args_list}, {("stop", "ork-L1-u1.scope")})
        return known, asked.call_count, round(sum(call.args[0] for call in sleep.call_args_list), 1)

    def test_a_start_that_is_under_way_is_stopped_once_systemd_knows_it(self):
        self.assertEqual(self.stop(0), (True, 1, 0))
        self.assertEqual(self.stop(5, 1, 0), (True, 3, 0.2))

    def test_a_unit_that_ended_or_never_starts_is_not_called_stopped(self):
        self.assertEqual(self.stop(5, ended=True), (False, 1, 0))
        self.assertEqual(self.stop(*[5] * systemd.STOP_TRIES), (False, 20, 1.9))


class Issue397StartJobWaits(harness.Rounds):
    """#397: a unit whose systemd start job still waits is not lost, and the user is told once."""

    TEXT = ("start-jobs-waiting: systemd has not started ork-L1-u1 (job {}); the loop waits. If it stays so, try "
            "systemctl --user daemon-reexec")

    def stuck(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}] * 3)
        self.env["ORK_SYSTEMD_RUN"] = "true"
        self.tick()
        self.env["ORK_SYSTEMD_RUN"] = self.bin("fake_systemd_run.py")
        self.put("jobs.json", {"7": Issue116WaitingJob.JOB})

    def later(self):
        self.advance(16)
        return self.tick()

    def units_of_loop(self):
        return self.sql("SELECT seq, outcome, error FROM loop_units WHERE loop=1 ORDER BY seq")

    def events(self):
        return self.sql("SELECT job, ref, detail FROM events WHERE kind='start-jobs-waiting'")

    def notices(self):
        rows = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        return [r for r in (json.loads(p)["reason"] for p, in rows) if r.startswith("start-jobs-waiting")]

    def flag(self):
        return os.path.exists(os.path.join(self.env["ORK_STATE"], "loops", "start-jobs-waiting"))

    def open_u1(self):
        [row] = self.sql("SELECT unit, dir, started FROM loop_units WHERE loop=1 AND seq=1")
        return dict(zip(("unit", "dir", "started"), row))

    def modules(self):
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()

    def test_unit_waits_and_user_is_told_once(self):
        self.stuck()
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.start(2, "green", "--set", "loop.tdd=off")
        line = "runner: " + self.TEXT.format(7)
        for _ in range(4):
            self.assertIn(line, self.later().splitlines())
        self.assertEqual(self.units_of_loop(), [(1, None, None)])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.assertEqual(self.sql("SELECT seq FROM loop_units WHERE loop=2"), [(1,)])
        self.assertEqual(self.events(), [(None, "runner", self.TEXT.format(7))])
        self.assertEqual(self.notices(), [self.TEXT.format(7)])
        self.assertTrue(self.flag())
        self.put("jobs.json", {})
        self.assertNotIn("start-jobs-waiting", self.tick())
        self.assertEqual([(s, o) for s, o, _ in self.units_of_loop()], [(1, "lost"), (2, None)])
        self.assertFalse(self.flag())
        self.assertEqual(len(self.events()), 1)

    def test_failing_list_jobs_keeps_the_unit_open(self):
        script = os.path.join(self.d, "systemctl-without-list-jobs")
        with open(script, "w") as f:
            f.write('#!/bin/sh\nfor a; do [ "$a" = list-jobs ] && exit 1; done\n'
                    f'exec "{self.bin("fake_systemctl.py")}" "$@"\n')
        os.chmod(script, 0o755)
        self.env["ORK_SYSTEMCTL"] = script
        self.stuck()
        self.later()
        self.assertEqual(self.units_of_loop(), [(1, None, None)])
        self.assertEqual(self.events(), [(None, "runner", self.TEXT.format("?"))])

    def test_second_look_before_lost(self):
        self.modules()
        d = os.path.join(self.d, "unit")
        os.makedirs(d)
        u = {"unit": "ork-L1-u1", "dir": d, "started": "1970-01-01T00:00:00Z"}

        def gone(second, write_rc=False):
            answers = [(False, False), (second, False)]

            def scope(unit):
                if len(answers) == 1:
                    self.assertTrue(self.calls("systemctl"), "list-jobs before the second look at the scope")
                    if write_rc:
                        with open(os.path.join(d, "rc"), "w") as f:
                            f.write("0\n")
                return answers.pop(0)
            with mock.patch.object(systemd, "loop_scope", scope):
                return collect.loop_unit_gone(u, {})

        self.assertIsNone(gone(True))
        self.assertIsNone(gone(None))
        self.assertEqual(gone(False), ("lost", "no rc and the scope is gone"))
        self.assertIsNone(gone(False, write_rc=True))

    def test_waiting_step_keeps_its_place(self):
        self.stuck()
        self.advance(16)
        self.modules()
        prof = dict(self.sql("SELECT key, value FROM config"))
        u = self.open_u1()
        self.assertTrue(places.step_alive(u, prof))
        self.put("jobs.json", {})
        self.assertFalse(places.step_alive(u, prof))


class Issue455UnitMemory(harness.Steps):
    """#455: every scope of a loop has a MemoryMax and no swap; a kill for memory is named as one, with its key."""

    OWN = "536870912\nlow 0\nhigh 0\nmax 37\noom 1\noom_kill 1\noom_group_kill 0\n"
    SLICE = "8235421696\nlow 0\nhigh 0\nmax 0\noom 0\noom_kill 2\noom_group_kill 0\n"
    CALM = "8235421696\nlow 0\nhigh 0\nmax 9\noom 0\noom_kill 0\noom_group_kill 0\n"

    def unit(self, memory):
        D = os.path.join(self.d, "unit")
        os.makedirs(D, exist_ok=True)
        with open(os.path.join(D, "memory"), "w") as f:
            f.write(memory)
        return D

    def test_arguments_and_values(self):
        limit, policy = ["-p", "MemoryMax=25%", "-p", "MemorySwapMax=0"], ["-p", "OOMPolicy=continue"]
        sized = ["-p", "MemoryMax=8G", "-p", "MemorySwapMax=0"]
        for cfg, answer, want in (({}, (0, "systemd 253 (253)\n+PAM\n"), limit + policy),
                                  ({}, (0, "systemd 252 (252.39-1~deb12u1)\n"), limit), ({}, (1, ""), limit),
                                  ({systemd.MEMORY_KEY: "8G"}, (0, "systemd 259\n"), sized + policy),
                                  ({systemd.MEMORY_KEY: "none"}, (0, "systemd 259\n"), [])):
            with self.subTest(cfg=cfg, answer=answer), mock.patch.object(systemd, "loop_systemctl", return_value=answer):
                self.assertEqual(systemd.memory_args(cfg), want)
        with mock.patch.object(systemd, "loop_systemctl", side_effect=OSError("gone")):
            self.assertEqual(systemd.memory_args({}), limit)
        for value in ("none", "1%", "100%", "8G", "900M"):
            config.check_value(systemd.MEMORY_KEY, value)
        for value in ("", "0%", "101%", "8", "8GB", "infinity", "1.5G"):
            with self.subTest(value=value), self.assertRaises(config.Usage):
                config.check_value(systemd.MEMORY_KEY, value)

    def test_outcome(self):
        D = self.unit(self.OWN)
        for outcome, err, want in (("failed", "exit 1", ("failed", "exit 1\n")),
                                   ("timeout", "timeout(1) exit 137", ("failed", "exit 137\n")),
                                   ("timeout", "timeout(1) exit 124", ("timeout", "timeout(1) exit 124\n"))):
            got = systemd.memory_outcome(D, outcome, err)
            self.assertEqual((got[0], got[1].partition("out of memory: ")[0]), want)
            self.assertIn("at its limit of 0.5 GB; raise loop.unit_memory_max", got[1])
        self.assertEqual(systemd.memory_outcome(D, "ok", ""), ("ok", ""))
        self.assertEqual([steps.unit_outcome(D, rc, True)[0] for rc in ("137", "124", "1")],
                         ["failed", "timeout", "failed"])
        text = systemd.memory_outcome(self.unit(self.SLICE), "failed", "exit 1")[1]
        self.assertIn("killed 2 process(es)", text)
        self.assertIn("admission.slice_max", text)
        self.assertNotIn("loop.unit_memory_max", text)
        for memory in (self.CALM, ""):
            self.assertEqual(systemd.memory_outcome(self.unit(memory), "timeout", "timeout(1) exit 137"),
                             ("timeout", "timeout(1) exit 137"))

    def test_scope_ended_by_an_older_systemd(self):
        D, asked = self.unit(""), []

        def systemctl(*args):
            asked.append(args)
            return 0, "ActiveState=failed\nResult=oom-kill\n" if args[0] == "show" else ""
        with mock.patch.object(systemd, "loop_systemctl", systemctl):
            u = {"unit": "ork-L1-u1", "dir": D, "started": "2026-01-01T00:00:00Z"}
            outcome, err = collect.loop_unit_gone(u, {})
        self.assertEqual(outcome, "failed")
        self.assertIn("out of memory: systemd ended the whole unit (Result=oom-kill)", err)
        self.assertIn("admission.slice_max", err)
        self.assertIn("raise loop.unit_memory_max", err)
        self.assertIn(("reset-failed", "ork-L1-u1.scope"), asked)

    def test_only_a_mutation_run_goes_on_after_a_kill(self):
        cfg = {k: row[0] for k, row in config.LOOP_KEYS.items()}
        ctx = {"cfg": cfg, "unit": {"dir": self.d, "unit": "ork-L1-u1"}, "loop": {"id": 1}, "common": "/c", "pkg": "/p"}
        for kind, rc, memory, fails in (("suite", "137", self.OWN, True), ("suite", "1", self.SLICE, True),
                                        ("suite", "", "oom-kill\n", True), ("suite", "0", self.OWN, False),
                                        ("suite", "1", self.CALM, False), ("mutation", "1", self.OWN, False)):
            def run_scope(*args, rc=rc, memory=memory, **kwargs):
                for name, text in (("rc", rc), ("memory", memory)):
                    with open(os.path.join(self.d, "c1", name), "w") as f:
                        f.write(text)
            with self.subTest(kind=kind, rc=rc), mock.patch.object(steps, "step_bwrap_argv", return_value=["true"]), \
                    mock.patch.object(systemd, "loop_systemctl", return_value=(1, "")), \
                    mock.patch.object(steps.dirs, "sandbox_masks", return_value=[]), \
                    mock.patch.object(steps.subprocess, "run", side_effect=run_scope):
                if fails:
                    with self.assertRaisesRegex(core.Failed, f"suite command c1 exit {rc or '-'}: out of memory"):
                        steps.step_command(ctx, 1, kind, self.d, "x")
                else:
                    self.assertEqual(steps.step_command(ctx, 1, kind, self.d, "x"), int(rc))

    def test_step_out_of_memory_parks_and_goes_on_with_more(self):
        cgroup = self.env["ORK_CGROUP_ROOT"] + harness.read_file("/proc/self/cgroup").split(":", 2)[2].strip()
        os.makedirs(cgroup, exist_ok=True)
        limit, _, events = self.OWN.partition("\n")
        calm, full = self.CALM.partition("\n")[2], os.path.join(self.d, "full")

        def put(path, text):
            with open(path, "w") as f:
                f.write(text)
        put(os.path.join(cgroup, "memory.max"), limit + "\n")
        put(os.path.join(cgroup, "memory.events"), calm)
        put(full, events)
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd=if [ -e {full} ]; then cp {full} "
                 f"{cgroup}/memory.events; exit 1; fi; {harness.JUNIT}")
        self.start(1, "start")
        [(frozen,)] = self.sql("SELECT config FROM loops")
        frozen = json.loads(frozen)
        frozen.pop("loop.unit_memory_max", None)
        self.sql("UPDATE loops SET config=?", json.dumps(frozen))
        self.tick()
        self.step(1, 1)
        self.step(1, 2)
        self.assertEqual(self.units(), [(1, "step", "start", "failed"), (2, "step", "start", "failed")])
        self.assertEqual(self.loop_row()[:3], ("start", "parked", "failed-twice"))
        [(parked,)] = self.sql("SELECT detail FROM events WHERE kind='parked'")
        self.assertIn("at its limit of 0.5 GB; raise loop.unit_memory_max", parked)
        self.assertIn("suite command c1 exit 1: out of memory", self.error()[1])
        self.assertRegex(self.ork("loop", "show", "L1"), r"(?m)^      c1: out of memory: .* raise loop.unit_memory_max")
        os.remove(full)
        put(os.path.join(cgroup, "memory.events"), calm)
        self.ork("loop", "resume", "L1", "--set", "loop.unit_memory_max=lots", code=2)
        self.ork("loop", "resume", "L1", "--set", "loop.unit_memory_max=12G")
        self.scenario("contract", [{"rc": 137}])
        self.tick()
        self.wait_rc(1, 3)
        self.collect()
        put(os.path.join(cgroup, "memory.events"), events)
        self.tick()
        self.wait_rc(1, 4)
        self.collect()
        outcome, error = self.error(4)
        self.assertEqual(outcome, "failed")
        self.assertIn("exit 137\nout of memory: the kernel killed 1 process(es)", error)
        calls = {c["unit"]: c["properties"] for c in self.calls("systemd_run")}
        for unit, size in (("u1", "25%"), ("u1-c1", "25%"), ("u3", "12G"), ("u3-c1", "12G"), ("u4", "12G")):
            got = [calls[f"ork-L1-{unit}"].get(k) for k in ("MemoryMax", "MemorySwapMax", "OOMPolicy")]
            self.assertEqual(got, [size, "0", "continue"], unit)

    def error(self, seq=1):
        return self.sql("SELECT outcome, error FROM loop_units WHERE loop=1 AND seq=?", seq)[0]


if __name__ == "__main__":
    unittest.main()
