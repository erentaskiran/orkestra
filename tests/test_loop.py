#!/usr/bin/env python3
"""Tests for the ork loop: the SIM harness (`Sim`) and the recording test doubles in tests/bin.
Run: python3 -I tests/test_loop.py -v"""
import json, os, shutil, signal, subprocess, sys, tempfile, time, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "bin")
ORK = os.path.join(os.path.dirname(HERE), "scripts", "ork.py")
sys.path.insert(0, BIN)
import fakelib  # noqa: E402

WAIT = 10


def run(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Sim(unittest.TestCase):
    """A temp dir with HOME, a repo with a bare origin, and every ORK_* override pointing at the
    doubles. Fake state lives in self.fake (= HOME/.fake)."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="ork-loop-test-")
        self.home = os.path.join(self.d, "home")
        self.fake = os.path.join(self.home, ".fake")
        os.makedirs(os.path.join(self.fake, "log"))
        self.origin = os.path.join(self.d, "origin.git")
        self.repo = os.path.join(self.d, "repo")
        run("git", "init", "-q", "--bare", "-b", "main", self.origin)
        run("git", "init", "-q", "-b", "main", self.repo)
        g = lambda *a: run("git", "-C", self.repo, *a)
        g("config", "user.name", "t"); g("config", "user.email", "t@t")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("a\n")
        os.makedirs(os.path.join(self.repo, "src"))
        with open(os.path.join(self.repo, "src", "m.txt"), "w") as f:
            f.write("m\n")
        g("add", "."); g("commit", "-qm", "init")
        g("remote", "add", "origin", self.origin); g("push", "-q", "origin", "main")
        cgroup, proc = os.path.join(self.d, "cgroup"), os.path.join(self.d, "proc")
        os.makedirs(cgroup)
        os.makedirs(os.path.join(proc, "pressure"))
        with open(os.path.join(proc, "meminfo"), "w") as f:
            f.write("MemTotal:       32000000 kB\nMemFree:        16000000 kB\n"
                    "MemAvailable:   24000000 kB\n")
        with open(os.path.join(proc, "pressure", "memory"), "w") as f:
            f.write("some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
                    "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        self.env = dict(os.environ, HOME=self.home, ORK_STATE=os.path.join(self.d, "state"),
                        ORK_WORKTREES=os.path.join(self.d, "wts"),
                        ORK_BRIEFS=os.path.join(self.d, "briefs"),
                        PATH=BIN + os.pathsep + os.environ.get("PATH", os.defpath),
                        ORK_SYSTEMD_RUN=self.bin("fake_systemd_run.py"),
                        ORK_SYSTEMCTL=self.bin("fake_systemctl.py"),
                        ORK_LOGINCTL=self.bin("fake_loginctl.py"),
                        ORK_BWRAP=self.bin("fake_bwrap.py"),
                        ORK_CGROUP_ROOT=cgroup, ORK_PROC_ROOT=proc,
                        GIT_AUTHOR_NAME="w", GIT_AUTHOR_EMAIL="w@w", GIT_COMMITTER_NAME="w",
                        GIT_COMMITTER_EMAIL="w@w")

    def tearDown(self):
        for u in self.state("units.json").values():
            if u.get("ActiveState") == "active":
                fakelib.kill_tree(u.get("pgid"))
        shutil.rmtree(self.d, ignore_errors=True)

    def bin(self, name):
        return os.path.join(BIN, name)

    def state(self, name):
        try:
            with open(os.path.join(self.fake, name)) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def put(self, name, data):
        fakelib.write_text(os.path.join(self.fake, name),
                           data if isinstance(data, str) else json.dumps(data))

    def set_clock(self, t):
        self.put("clock", repr(float(t)))

    def advance(self, s):
        try:
            with open(os.path.join(self.fake, "clock")) as f:
                t = float(f.read())
        except FileNotFoundError:
            t = time.time()
        self.set_clock(t + s)

    def scenario(self, role, steps, strict=True):
        cfg = self.state("claude.json")
        cfg.setdefault("scenario", {})[role] = steps
        cfg["strict"] = strict
        self.put("claude.json", cfg)

    def calls(self, name):
        try:
            with open(os.path.join(self.fake, "log", f"{name}.jsonl")) as f:
                return [json.loads(line) for line in f if line.strip()]
        except FileNotFoundError:
            return []

    def ork(self, *a, code=0):
        p = subprocess.run([sys.executable, ORK, *a], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, f"ork {' '.join(a)}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    # helpers for the self-tests below
    def sh(self, *a, cwd=None, stdin=""):
        return subprocess.run(a, env=self.env, cwd=cwd or self.d, input=stdin,
                              capture_output=True, text=True, timeout=WAIT * 3)

    def spawn(self, *a, stdin=None):
        p = subprocess.Popen(a, env=self.env, cwd=self.d, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             start_new_session=True)
        self.addCleanup(self._reap, p)
        if stdin is not None:
            p.stdin.write(stdin)
        p.stdin.close()
        return p

    def _reap(self, p):
        if p.poll() is None:
            fakelib.kill_tree(p.pid)
        p.wait()
        p.stdout.close(); p.stderr.close()

    def until(self, cond, what):
        end = time.time() + WAIT
        while time.time() < end:
            v = cond()
            if v:
                return v
            time.sleep(0.02)
        self.fail(f"timed out waiting for {what}")

    def alive(self, pgid):
        return bool(fakelib.tree(pgid))

    def gone(self, pid):
        try:
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] == "Z"
        except FileNotFoundError:
            return True

    def text(self, name):
        try:
            with open(os.path.join(self.d, name)) as f:
                return f.read().strip() or None
        except FileNotFoundError:
            return None


def claude_argv(settings, session="s-1", schema='{"type":"object"}'):
    return ["-p", "--model", "m", "--effort", "high", "--session-id", session, "--output-format",
            "json", "--json-schema", schema, "--settings", settings, "--setting-sources", "user",
            "--strict-mcp-config", "--disallowedTools", "WebFetch,WebSearch", "--permission-mode",
            "acceptEdits", "--max-budget-usd", "1"]


PROMPT = "RULES: orkestra-loop-v1\nROLE: {role}\nLOOP: L1\nUNIT: u1\n"


class FakeClaude(Sim):
    def setUp(self):
        super().setUp()
        self.settings = os.path.join(self.d, "settings.json")
        with open(self.settings, "w") as f:
            f.write("{}")

    def claude(self, role="green", argv=None, cwd=None):
        return self.sh(self.bin("claude"), *(argv or claude_argv(self.settings)), cwd=cwd,
                       stdin=PROMPT.format(role=role))

    def test_default_out_and_log(self):
        p = self.claude()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), {
            "type": "result", "subtype": "success", "is_error": False, "structured_output": {},
            "total_cost_usd": 0.0, "usage": {"input_tokens": 0, "output_tokens": 0},
            "session_id": "s-1"})
        [c] = self.calls("claude")
        self.assertEqual((c["role"], c["session"], c["violations"], c["call"]), ("green", "s-1", [], 0))
        self.assertEqual(c["prompt"], PROMPT.format(role="green"))
        self.assertEqual(c["argv"], claude_argv(self.settings))
        self.assertEqual(c["env"]["HOME"], self.home)
        self.assertEqual(c["cwd"], self.d)

    def test_strict_violations_are_recorded_not_fatal(self):
        bad = ["-p", "--resume", "x", "--continue", "--json-schema", "[1]", "--settings",
               os.path.join(self.d, "nope.json"), "--setting-sources", "user,project",
               "--output-format", "text"]
        p = self.claude(argv=bad)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls("claude")[0]["violations"], [
            "--resume present", "--continue present", "--json-schema missing or not a JSON object",
            "--setting-sources not user", "--settings path missing", "--permission-mode missing",
            "--output-format not json", "--session-id missing"])
        self.claude(argv=claude_argv(self.settings, schema="not json"))
        self.assertEqual(self.calls("claude")[1]["violations"],
                         ["--json-schema missing or not a JSON object"])
        self.scenario("green", [], strict=False)
        self.claude(argv=bad)
        self.assertEqual(self.calls("claude")[2]["violations"], [])

    def test_steps_per_role_and_call_index(self):
        outside = os.path.join(self.d, "escaped.txt")
        self.scenario("green", [
            {"write": {"src/new.txt": "n\n", outside: "e\n"}, "sh": "echo hi > sh.txt; echo noise",
             "out": {"type": "result", "subtype": "error_max_budget_usd", "is_error": True}, "rc": 3},
            {"out": "not json at all"}])
        self.scenario("review", [{"rc": 5}])
        p = self.claude(cwd=self.repo)
        self.assertEqual(p.returncode, 3)
        self.assertEqual(json.loads(p.stdout)["subtype"], "error_max_budget_usd")
        with open(os.path.join(self.repo, "src", "new.txt")) as f:
            self.assertEqual(f.read(), "n\n")
        with open(outside) as f:
            self.assertEqual(f.read(), "e\n")
        with open(os.path.join(self.repo, "sh.txt")) as f:
            self.assertEqual(f.read(), "hi\n")
        self.assertEqual(self.claude(role="review").returncode, 5)
        p = self.claude(cwd=self.repo)
        self.assertEqual((p.returncode, p.stdout), (0, "not json at all"))
        self.assertEqual(json.loads(self.claude().stdout)["subtype"], "success")  # steps exhausted
        self.assertEqual([(c["role"], c["call"]) for c in self.calls("claude")],
                         [("green", 0), ("review", 0), ("green", 1), ("green", 2)])

    def test_sleep_follows_fake_clock_and_hang_blocks(self):
        self.set_clock(1000)
        self.scenario("green", [{"sleep": 30, "rc": 4}])
        self.scenario("review", [{"hang": True}])
        p = self.spawn(self.bin("claude"), *claude_argv(self.settings), stdin=PROMPT.format(role="green"))
        h = self.spawn(self.bin("claude"), *claude_argv(self.settings), stdin=PROMPT.format(role="review"))
        self.until(lambda: len(self.calls("claude")) == 2, "two claude calls")
        time.sleep(0.3)
        self.assertIsNone(p.poll())
        self.advance(30)
        self.assertEqual(p.wait(WAIT), 4)
        self.assertIsNone(h.poll())

    def test_shim_on_path_under_env_i(self):
        self.scenario("judge", [{"out": {"ok": 1}}])
        p = subprocess.run(["env", "-i", f"HOME={self.home}", f"PATH={BIN}:/usr/bin:/bin", "claude",
                            *claude_argv(self.settings)], input=PROMPT.format(role="judge"),
                           capture_output=True, text=True, cwd=self.d, timeout=WAIT * 3)
        self.assertEqual((p.returncode, json.loads(p.stdout)), (0, {"ok": 1}), p.stderr)
        self.assertEqual(self.calls("claude")[0]["env"], {"HOME": self.home, "PATH": f"{BIN}:/usr/bin:/bin"})


class FakeSystemdRun(Sim):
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
        self.assertEqual(p.wait(WAIT), 0)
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
        self.assertEqual(p.wait(WAIT), 1)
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
        self.assertEqual(p.wait(WAIT), 128 + signal.SIGKILL)
        self.until(lambda: self.gone(pid), "sleep in the timeout's session killed")
        self.assertIsNone(self.text("rc"))

    def test_wrapper_shape_gets_rc_124_from_fake_timeout(self):
        self.set_clock(0)
        wrapper = '"$1" --kill-after=30s 10 sleep 1000; echo $? > rc'
        p = self.spawn(*self.srun("u5", "sh", "-c", wrapper, "sh", self.bin("fake_timeout.py")))
        self.until(lambda: self.calls("timeout"), "timeout started")
        self.advance(11)
        self.assertEqual(p.wait(WAIT), 0)
        with open(os.path.join(self.d, "rc")) as f:
            self.assertEqual(f.read(), "124\n")
        self.assertNotIn("u5", self.state("units.json"))


class FakeSystemctl(Sim):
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
        self.assertEqual(run_.wait(WAIT), 128 + signal.SIGKILL)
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


class FakeLoginctl(Sim):
    def test_linger(self):
        lc = lambda *a: self.sh(self.bin("fake_loginctl.py"), "show-user", *a).stdout
        self.assertEqual(lc("-p", "Linger"), "Linger=yes\n")
        self.put("linger", "no\n")
        self.assertEqual(lc("eren", "-p", "Linger", "--value"), "no\n")
        self.assertEqual(len(self.calls("loginctl")), 2)


class FakeTimeout(Sim):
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
        self.assertEqual(p.wait(WAIT), 124)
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
        self.assertEqual(p.wait(WAIT), 137)

    def test_real_time_without_clock(self):
        t = time.time()
        self.assertEqual(self.sh(*self.to("0.3s", "sleep", "5")).returncode, 124)
        self.assertLess(time.time() - t, 4)


class FakeBwrap(Sim):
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


if __name__ == "__main__":
    unittest.main()
