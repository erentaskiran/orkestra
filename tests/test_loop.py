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



def load_ork():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ork_under_test", ORK)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# design §3 (plus §14's start refusal), transcribed by hand: drawn (phase, event) pairs; event names as in ork.py
PHASES = ["start", "contract", "red", "green", "verify", "review", "judge", "acceptance", "land", "distill",
          "done"]
DRAWN = {("start", "started"), ("start", "start-refused"), ("contract", "contract-done"),
         ("contract", "question"), ("red", "red-done"), ("green", "green-done"), ("green", "green-disputes"),
         ("green", "green-blocked"), ("green", "question"), ("verify", "verify-pass"), ("verify", "verify-fail"),
         ("review", "review-pass"), ("review", "review-block"), ("acceptance", "acceptance-met"),
         ("acceptance", "acceptance-not-met"), ("acceptance", "acceptance-cannot-tell"), ("judge", "judged"),
         ("land", "merged"), ("land", "merge-pending"), ("land", "land-conflict"), ("land", "land-suite-red"),
         ("land", "land-ci-failed"), ("land", "merge-wait-max"), ("land", "land-refused"),
         ("distill", "distilled")}
ANYWHERE = {"max-total-rounds", "loop-usd", "invalid-twice", "lost-twice", "timeout-twice", "budget-hit-twice",
            "policy", "no-sandbox", "git-tamper", "secret-in-diff", "readonly-violation", "provider-wait-max"}
EVENTS = sorted({e for _, e in DRAWN} | ANYWHERE | {"resume", "nonsense"} | {f"resume:{p}" for p in PHASES})


class PhaseTable(unittest.TestCase):
    """V-L1: every (phase, event) pair; exactly the edges of design §3 succeed, the rest are Refused
    (exit 3) and leave the loop unchanged."""

    @classmethod
    def setUpClass(cls):
        cls.ork = load_ork()

    def loop(self, phase, **kw):
        d = {"phase": phase, "state": "running", "blocked_rounds": 0, "judged_at_max": 0, "open_blockers": [],
             "reached": PHASES[:PHASES.index(phase) + 1], "tdd": True}
        d.update(kw)
        return d

    def go(self, loop, event, cfg=None):
        import copy
        before = copy.deepcopy(loop)
        try:
            return self.ork.loop_transition(loop, event, cfg or {})
        finally:
            self.assertEqual(loop, before, f"{loop['phase']} {event}: input changed")

    def test_table_matches_design(self):
        self.assertEqual(set(self.ork.PHASE_EDGES), DRAWN)
        self.assertEqual(set(self.ork.LOOP_PARK_ANYWHERE), ANYWHERE)
        self.assertEqual(list(self.ork.LOOP_PHASES), PHASES)

    def test_every_pair_running(self):
        for state in ("running", "paused", "waiting:merge"):
            for phase in PHASES:
                for event in EVENTS:
                    with self.subTest(state=state, phase=phase, event=event):
                        loop = self.loop(phase, state=state)
                        ok = phase != "done" and ((phase, event) in DRAWN or event in ANYWHERE)
                        if ok:
                            self.go(loop, event)
                        else:
                            with self.assertRaises(self.ork.Refused):
                                self.go(loop, event)

    def test_every_pair_parked_and_finished(self):
        for phase in PHASES[:-1]:
            for event in EVENTS:
                with self.subTest(phase=phase, event=event):
                    loop = self.loop(phase, state="parked", park_reason="x")
                    target = phase if event == "resume" else event[7:] if event.startswith("resume:") else None
                    if target in loop["reached"]:
                        new = self.go(loop, event)
                        self.assertEqual((new["phase"], new["state"], new["park_reason"]),
                                         (target, "running", None))
                    else:
                        with self.assertRaises(self.ork.Refused):
                            self.go(loop, event)
        for state in ("done", "cancelled"):
            for event in EVENTS:
                with self.subTest(state=state, event=event), self.assertRaises(self.ork.Refused):
                    self.go(self.loop("distill" if state == "cancelled" else "done", state=state), event)

    def test_guards(self):
        B = ["F1"]
        # phase, event, loop fields, cfg, -> phase, state, blocked_rounds, judged_at_max, park_reason
        cases = [
            ("start", "started", {"state": "queued"}, {}, "contract", "running", 0, 0, None),
            ("start", "start-refused", {}, {}, "start", "parked", 0, 0, "start-refused"),
            ("contract", "contract-done", {"tdd": True}, {"loop.tdd": "auto"}, "red", "running", 0, 0, None),
            ("contract", "contract-done", {"tdd": False}, {"loop.tdd": "auto"}, "green", "running", 0, 0, None),
            ("contract", "contract-done", {"tdd": False}, {"loop.tdd": "on"}, "red", "running", 0, 0, None),
            ("contract", "contract-done", {"tdd": True}, {"loop.tdd": "off"}, "green", "running", 0, 0, None),
            ("contract", "question", {}, {}, "contract", "parked", 0, 0, "question"),
            ("red", "red-done", {}, {}, "green", "running", 0, 0, None),
            ("green", "question", {}, {}, "green", "parked", 0, 0, "question"),
            ("green", "green-done", {}, {}, "verify", "running", 0, 0, None),
            ("green", "green-disputes", {"open_blockers": B}, {}, "judge", "running", 0, 0, None),
            ("green", "green-blocked", {}, {}, "green", "running", 1, 0, None),
            ("verify", "verify-pass", {}, {}, "review", "running", 0, 0, None),
            ("verify", "verify-fail", {"blocked_rounds": 1}, {}, "green", "running", 2, 0, None),
            ("verify", "verify-fail", {"blocked_rounds": 2, "open_blockers": B}, {}, "judge", "running", 3, 0,
             None),
            ("verify", "verify-fail", {"blocked_rounds": 2}, {}, "verify", "parked", 3, 0, "max-rounds"),
            ("verify", "verify-fail", {"blocked_rounds": 3}, {"loop.max_rounds": "5"}, "green", "running", 4, 0,
             None),
            ("review", "review-block", {"blocked_rounds": 2, "open_blockers": B, "judged_at_max": 1}, {},
             "review", "parked", 3, 1, "max-rounds"),
            ("review", "review-block", {"blocked_rounds": 5, "open_blockers": B}, {}, "judge", "running", 6, 0,
             None),
            ("review", "review-pass", {"open_blockers": B}, {"loop.acceptance": "on"}, "acceptance", "running",
             0, 0, None),
            ("review", "review-pass", {}, {"loop.acceptance": "off"}, "land", "running", 0, 0, None),
            ("acceptance", "acceptance-met", {}, {}, "land", "running", 0, 0, None),
            ("acceptance", "acceptance-not-met", {}, {}, "green", "running", 1, 0, None),
            ("acceptance", "acceptance-not-met", {"blocked_rounds": 2}, {}, "acceptance", "parked", 3, 0,
             "max-rounds"),
            ("acceptance", "acceptance-cannot-tell", {}, {}, "acceptance", "parked", 0, 0, "cannot-tell"),
            ("judge", "judged", {}, {}, "verify", "running", 0, 0, None),
            ("judge", "judged", {"blocked_rounds": 1, "open_blockers": B}, {}, "green", "running", 1, 0, None),
            ("judge", "judged", {"blocked_rounds": 3, "open_blockers": B}, {}, "judge", "parked", 3, 1,
             "max-rounds"),
            ("judge", "judged", {"blocked_rounds": 3}, {}, "verify", "running", 3, 1, None),
            ("land", "merged", {}, {}, "distill", "running", 0, 0, None),
            ("land", "merged", {"state": "waiting:merge"}, {}, "distill", "running", 0, 0, None),
            ("land", "merge-pending", {}, {}, "land", "waiting:merge", 0, 0, None),
            ("land", "merge-pending", {"state": "waiting:merge"}, {}, "land", "waiting:merge", 0, 0, None),
            ("land", "land-conflict", {}, {}, "land", "parked", 0, 0, "conflict"),
            ("land", "land-suite-red", {}, {}, "land", "parked", 0, 0, "red-suite"),
            ("land", "land-ci-failed", {}, {}, "land", "parked", 0, 0, "failed-ci"),
            ("land", "merge-wait-max", {}, {}, "land", "parked", 0, 0, "merge-wait-max"),
            ("land", "land-refused", {}, {}, "land", "parked", 0, 0, "refused-5-times"),
            ("distill", "distilled", {}, {}, "done", "done", 0, 0, None),
            ("green", "green-done", {"state": "paused"}, {}, "verify", "paused", 0, 0, None),
        ] + [(p, e, {}, {}, p, "parked", 0, 0, e) for p in PHASES[:-1] for e in sorted(ANYWHERE)]
        for phase, event, kw, cfg, *want in cases:
            with self.subTest(phase=phase, event=event, loop=kw, cfg=cfg):
                new = self.go(self.loop(phase, **kw), event, cfg)
                self.assertEqual([new["phase"], new["state"], new["blocked_rounds"], new["judged_at_max"],
                                  new.get("park_reason")], want)

    def test_review_pass_clears_blockers_and_judge_adds_no_round(self):
        new = self.go(self.loop("review", open_blockers=["F1"]), "review-pass")
        self.assertEqual(new["open_blockers"], [])
        new = self.go(self.loop("judge", blocked_rounds=2, open_blockers=["F1"]), "judged")
        self.assertEqual(new["blocked_rounds"], 2)

    def test_tdd_auto_needs_the_start_step(self):
        loop = self.loop("contract")
        del loop["tdd"]
        with self.assertRaises(self.ork.Usage):
            self.go(loop, "contract-done", {"loop.tdd": "auto"})

    def test_resume_only_to_a_reached_phase(self):
        loop = self.loop("green", state="parked", reached=["start", "contract", "green"])
        self.assertEqual(self.go(loop, "resume:contract")["phase"], "contract")
        for p in ("red", "land", "done", "bogus"):
            with self.subTest(p=p), self.assertRaises(self.ork.Refused):
                self.go(loop, f"resume:{p}")


# design §13, transcribed by hand: key, default, levels, live
ROLES = ["contract", "red", "green", "review", "acceptance", "judge", "claim_verify", "distill"]
PARENT = {"green": "implementer", "contract": "reviewer", "red": "reviewer", "review": "reviewer",
          "claim_verify": "reviewer"}
PROTECTED = ("**/conftest.py, pytest.ini, tox.ini, noxfile.py, setup.cfg, setup.py, pyproject.toml, "
             "requirements*.txt, *.lock, uv.lock, poetry.lock, package.json, package-lock.json, pnpm-lock.yaml, "
             "jest.config.*, vitest.config.*, Makefile, Cargo.toml, Cargo.lock, build.rs, .cargo/**, "
             "**/sitecustomize.py, **/usercustomize.py, **/*.pth, **/pytest.py, **/_pytest/**, **/unittest/**, "
             "CLAUDE.md, CLAUDE.local.md, AGENTS.md, .claude/**, .mcp.json, .github/**, .gitea/**")
TABLE = [
    ("loop.parallel", "none", "P", True), ("loop.tick_s", "10", "P", True),
    ("loop.launch_grace_s", "15", "P", True), ("loop.auth_token_file", "unset", "P", False),
    ("loop.implementer.model", "sonnet", "PJTS", False), ("loop.implementer.effort", "high", "PJTS", False),
    ("loop.reviewer.model", "opus", "PJTS", False), ("loop.reviewer.effort", "high", "PJTS", False),
] + [(f"loop.{r}.{f}", {"implementer": {"model": "sonnet"}}.get(PARENT.get(r), {}).get(f, "opus" if f == "model"
                                                                                       else "high"), "PJTS", False)
     for r in ROLES for f in ("model", "effort")] + [(f"loop.{r}.cmd", "claude", "PJ", False) for r in ROLES] + [
    ("loop.escalate_after", "2", "PJTS", False), ("loop.escalate_model", "opus", "PJTS", False),
    ("loop.max_rounds", "3", "PJTS", False), ("loop.max_total_rounds", "12", "PJTS", False),
    ("loop.round_timeout_min", "45", "PJTS", False), ("loop.step_timeout_min", "30", "PJTS", False),
    ("loop.provider_wait_max_h", "6", "PJT", False), ("loop.merge_wait_max_h", "24", "PJT", False),
    ("loop.timeout_bin", "/usr/bin/timeout", "P", False), ("loop.tdd", "auto", "PJTS", False),
    ("loop.suite_junit_cmd", "unset", "PJ", False), ("loop.canary_template", "pytest", "PJ", False),
    ("loop.setup_keep", ".venv/, node_modules/, target/", "PJ", False), ("loop.hidden_ratio", "0.3", "PJTS", False),
    ("loop.property_tests", "auto", "PJTS", False), ("loop.property_lib", "hypothesis", "PJTS", False),
    ("loop.test_globs", "test_*.py, *_test.py, tests/**, **/*.test.*, **/*.spec.*", "PJT", False),
    ("loop.protected_globs", PROTECTED, "PJT", False),
    ("loop.step_ro_paths", "~/.local/bin, ~/.local/share/uv, ~/.cargo, ~/.rustup, ~/.nvm, ~/.pyenv", "P", False),
    ("loop.step_path", "~/.local/bin:/usr/local/bin:/usr/bin:/bin", "P", False),
    ("loop.mutation.cmd", "unset", "PJT", False), ("loop.mutation.min_score", "0.6", "PJT", False),
    ("loop.acceptance", "on", "PJTS", False), ("loop.context_budget", "60000", "PJTS", False),
    ("loop.claim_budget", "5", "PJ", False), ("loop.claim_depth", "2", "PJ", False),
    ("loop.auto_approve", "none", "P", True), ("loop.max_auto_tasks_per_day", "5", "P", True),
    ("loop.self_repo", "unset", "P", False), ("loop.self_job", "unset", "P", False),
    ("memory.root", "unset", "P", False), ("memory.project.<repo>", "unset", "P", False),
    ("memory.max_lines", "200", "P", False), ("memory.sync_cmd", "unset", "P", False),
    ("memory.auto_accept", "off", "P", False),
    ("budget.daily_usd", "unset", "P", True), ("budget.daily_tokens", "unset", "P", True),
    ("budget.loop_usd", "20", "PJTS", False), ("budget.round_usd", "5", "PJTS", False),
    ("admission.min_mem_gb", "6", "P", True), ("admission.max_psi", "10", "P", True),
    ("admission.settle_s", "30", "P", True), ("admission.reserve_gb", "1.5", "P", True),
    ("admission.max_starts_per_tick", "1", "P", True), ("admission.min_disk_gb", "20", "P", True),
    ("admission.slice", "ork.slice", "P", True), ("admission.slice_max", "60%", "P", True),
    ("notify.cmd", "unset", "P", True), ("notify.wait_hours", "2", "P", True),
]
SETTERS = {"J": lambda k, v: ("plan-set", "j", "--loop", f"{k}={v}"),
           "T": lambda k, v: ("task-set", "j", "1", "--loop", f"{k}={v}"),
           "S": lambda k, v: ("loop", "config", "j", "1", "--set", f"{k}={v}")}


class LoopJob(Sim):
    def setUp(self):
        super().setUp()
        self.ork("plan-new", "Loop job", "--id", "j")
        self.ork("task-add", "j", "1", "--title", "t", "--accept", "true")

    def cfg(self, *sets):
        args = [a for kv in sets for a in ("--set", kv)]
        return json.loads(self.ork("loop", "config", "j", "1", "--json", *args))

    def sql(self, q, *args):
        import sqlite3
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        try:
            r = c.execute(q, args).fetchall()
            c.commit()
            return r
        finally:
            c.close()


class ConfigLevels(LoopJob):
    """V-C1: table-driven over every row of design §13."""

    def test_keys_match_design(self):
        self.assertEqual({k: v[:3] for k, v in load_ork().LOOP_KEYS.items()},
                         {k: (d, lv, live) for k, d, lv, live in TABLE})

    def test_levels(self):
        keys = [r for r in TABLE if "<" not in r[0]]
        self.assertEqual(self.cfg(), {k: {"value": d, "level": "default"} for k, d, _, _ in keys})
        for k, _, levels, _ in keys:  # disallowed levels: exit 3, nothing stored
            for lv in "JTS":
                if lv not in levels:
                    with self.subTest(key=k, level=lv):
                        self.assertIn("cannot be set at level", self.ork(*SETTERS[lv](k, "x"), code=3))
        self.assertEqual(self.cfg(), {k: {"value": d, "level": "default"} for k, d, _, _ in keys})
        def want(stage):
            out = {}
            for k, _, levels, _ in keys:
                top = [lv for lv in "PJTS"[:"PJTS".index(stage) + 1] if lv in levels][-1]
                out[k] = {"value": f"{top}:{k}", "level": top}
            return out
        for k, _, _, _ in keys:
            self.ork("config-set", k, f"P:{k}")
        self.assertEqual(self.cfg(), want("P"))
        self.ork("plan-set", "j", *[a for k, _, lv, _ in keys if "J" in lv for a in ("--loop", f"{k}=J:{k}")])
        self.assertEqual(self.cfg(), want("J"))
        self.ork("task-set", "j", "1", *[a for k, _, lv, _ in keys if "T" in lv for a in ("--loop", f"{k}=T:{k}")])
        self.assertEqual(self.cfg(), want("T"))
        start = [f"{k}=S:{k}" for k, _, lv, _ in keys if "S" in lv]
        self.assertEqual(self.cfg(*start), want("S"))
        out = self.ork("loop", "config", "j", "1", "--set", "loop.tdd=off")
        self.assertIn("loop.tdd = off  (S)\n", out)
        self.assertIn("loop.parallel = P:loop.parallel  (P)\n", out)

    def test_job_level_before_task_level(self):
        self.ork("plan-set", "j", "--loop", "loop.max_rounds=4")
        self.assertEqual(self.cfg()["loop.max_rounds"], {"value": "4", "level": "J"})
        self.ork("task-set", "j", "1", "--loop", "loop.max_rounds=5")
        self.assertEqual(self.cfg()["loop.max_rounds"], {"value": "5", "level": "T"})
        self.assertEqual(self.cfg("loop.max_rounds=6")["loop.max_rounds"], {"value": "6", "level": "S"})

    def test_role_inherits_unless_set(self):
        self.ork("task-set", "j", "1", "--loop", "loop.implementer.model=m1", "--loop", "loop.reviewer.effort=max")
        got = self.cfg()
        self.assertEqual(got["loop.green.model"], {"value": "m1", "level": "T"})
        for r in ("contract", "red", "review", "claim_verify"):
            self.assertEqual(got[f"loop.{r}.effort"], {"value": "max", "level": "T"})
            self.assertEqual(got[f"loop.{r}.model"], {"value": "opus", "level": "default"})
        self.assertEqual(got["loop.judge.effort"], {"value": "high", "level": "default"})
        self.ork("plan-set", "j", "--loop", "loop.green.model=m2")
        self.assertEqual(self.cfg()["loop.green.model"], {"value": "m2", "level": "J"})

    def test_memory_project_pattern(self):
        self.ork("config-set", "memory.project.repo", "proj")
        self.assertEqual(self.cfg()["memory.project.repo"], {"value": "proj", "level": "P"})
        self.ork("plan-set", "j", "--loop", "memory.project.repo=x", code=3)
        self.ork("config-set", "memory.project.<repo>", "x", code=2)


class ConfigErrors(LoopJob):
    """V-C2 and the --loop/--set parser."""

    def test_v_c2(self):
        out = self.ork("config-set", "loop.nonsense", "1", code=2)
        self.assertIn("unknown key loop.nonsense", out)
        self.assertIn("loop.max_rounds", out)
        self.assertIn("model.review", out)
        self.ork("task-set", "j", "1", "--loop", "budget.daily_usd=1", code=3)
        self.assertEqual(self.ork("task-set", "j", "1", "--loop", "loop.tdd=off"), "j T1 loop.tdd = off\n")
        self.assertEqual(self.sql("SELECT state FROM tasks WHERE job='j' AND n=1"), [("queued",)])
        self.assertEqual(self.cfg()["loop.tdd"], {"value": "off", "level": "T"})

    def test_usage_errors(self):
        self.assertIn("needs a state", self.ork("task-set", "j", "1", code=2))
        self.ork("plan-set", "j", "--loop", "loop.tdd", code=2)
        self.ork("plan-set", "j", "--loop", "loop.tdd=off", "--loop", "loop.bogus=1", code=2)
        self.assertEqual(self.cfg()["loop.tdd"]["level"], "default")
        self.ork("loop", "config", "j", "1", "--set", "loop.bogus=1", code=2)
        self.ork("loop", "config", "j", "1", "--set", "loop.parallel=2", code=3)
        self.ork("loop", "config", "j", "2", code=2)
        self.ork("loop", "config", "nojob", "1", code=2)

    def test_values_keep_equals_and_survive_task_add(self):
        cmd = "pytest -q --junitxml={junit} -o a=b"
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd={cmd}")
        self.ork("task-set", "j", "1", "--loop", "loop.tdd=on")
        self.ork("task-add", "j", "1", "--title", "t2", "--accept", "true")
        got = self.cfg()
        self.assertEqual(got["loop.suite_junit_cmd"], {"value": cmd, "level": "J"})
        self.assertEqual(got["loop.tdd"], {"value": "on", "level": "T"})

    def test_existing_task_set_unchanged(self):
        self.assertEqual(self.ork("task-set", "j", "1", "cancelled", "--note", "n"), "j T1 cancelled\n")
        self.assertEqual(self.ork("task-set", "j", "1", "queued", "--loop", "loop.tdd=on"),
                         "j T1 queued\nj T1 loop.tdd = on\n")


# design §2, transcribed by hand
COLUMNS = {
    "loops": "id job n attempt phase state seq blocked_rounds total_rounds usd tokens depth config red_head "
             "verified_head open_blockers judged_at_max created updated park_reason wait_since wait_kind "
             "backoff_s merge_probe",
    "loop_units": "id loop seq kind role phase model session unit dir token started ended outcome usd tokens "
                  "peak_bytes compacted retry_of error",
    "loop_commits": "loop unit sha role",
    "dossier": "id loop section author text replaces unit external ts",
    "claims": "id loop kind target title body evidence state verdict ref task_n ts",
    "memory_entries": "id project file loop text state ts",
    "hidden": "loop path sha test_ids",
    "baseline": "loop base test_ids failing count",
    "loop_queue": "job n prio ts",
    "renders": "path hash ts",
    "outbox": "id kind loop payload state attempts next_at ts",
    "spend": "day usd tokens",
}


class Schema(LoopJob):
    def test_tables_and_wal(self):
        for table, cols in COLUMNS.items():
            with self.subTest(table=table):
                self.assertEqual([r[1] for r in self.sql(f"PRAGMA table_info({table})")], cols.split())
        for table in ("jobs", "tasks"):
            info = {r[1]: r[2] for r in self.sql(f"PRAGMA table_info({table})")}
            self.assertEqual(info.get("loop_config"), "TEXT", table)
        self.assertEqual(self.sql("PRAGMA journal_mode"), [("wal",)])

    def test_proposed_task_is_skipped_and_refused(self):
        self.assertIn("j T1 | t", self.ork("ready", "j"))
        self.sql("UPDATE tasks SET state='proposed' WHERE job='j' AND n=1")
        self.assertNotIn("T1", self.ork("ready", "j"))
        self.sql("INSERT INTO attempts(id, job, n, a, role, wt, branch, state, created, updated)"
                 " VALUES('j/T1.1','j',1,1,'implement','/nonexistent','b','live','x','x')")
        self.assertIn("T1 is proposed", self.ork("dispatch", "j/T1.1", code=3))


STEMS = ["contract", "red", "green", "review", "acceptance", "judge", "claim-verify", "distill"]
# a minimal valid result per role (design §5.2)
VALID = {
    "contract": {"status": "done", "criteria": [{"id": "K1", "text": "t", "proof": "test", "how": "h",
                                                 "generatable": False}], "deps": []},
    "red": {"status": "done", "tests": [{"id": "t1", "path": "tests/t.py", "criterion": "K1", "hidden": False,
                                         "kind": "example"}], "run_cmd": "pytest {paths} --junitxml={junit}"},
    "green": {"status": "done", "summary": "s", "disputes": []},
    "review": {"status": "done", "verdict": "pass", "findings": [], "gaming_check": [{"item": 1, "ok": True,
                                                                                    "proof": "none"}]},
    "acceptance": {"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"}],
                   "request_met": "met", "evidence": "e"},
    "judge": {"status": "done", "rulings": []},
    "claim-verify": {"status": "done", "verdict": "rejected", "ref": "", "proof": "p"},
    "distill": {"status": "done", "lessons": [], "reviewer_patterns": []},
}
CTX = {"criteria": ["K1", "K2"], "open_blockers": ["F1"], "tdd": True, "test_ids": ["t1", "t2"]}


class SchemaValidator(unittest.TestCase):
    """L4, S2: the stdlib validator and the eight role schemas."""

    @classmethod
    def setUpClass(cls):
        cls.ork = load_ork()

    def errs(self, schema, value):
        return self.ork.schema_errors(schema, value)

    def test_every_role_schema_accepts_its_minimal_result(self):
        for role in STEMS:
            with self.subTest(role=role):
                self.assertEqual(self.errs(self.ork.load_schema(role), VALID[role]), [])

    def test_claim_verify_underscore_spelling(self):
        self.assertEqual(self.ork.load_schema("claim_verify"), self.ork.load_schema("claim-verify"))
        self.assertEqual(self.ork.role_text("claim_verify"), self.ork.role_text("claim-verify"))
        with self.assertRaises(self.ork.Usage):
            self.ork.load_schema("planner")

    def test_authority_fields_are_invalid(self):  # V-S2
        for role in STEMS:
            for field in ("approve", "merge", "state"):
                with self.subTest(role=role, field=field):
                    errs = self.errs(self.ork.load_schema(role), dict(VALID[role], **{field: True}))
                    self.assertEqual(len(errs), 1, errs)
                    self.assertIn(f"$: unknown field '{field}'", errs[0])

    def test_types_bool_is_not_integer(self):
        self.assertEqual(self.errs({"type": "integer"}, True), ["$: expected integer, got boolean"])
        self.assertEqual(self.errs({"type": "integer"}, 3), [])
        self.assertEqual(self.errs({"type": "boolean"}, 1), ["$: expected boolean, got integer"])
        self.assertEqual(self.errs({"type": "number"}, 1.5), [])
        self.assertEqual(self.errs({"type": "string"}, 1.5), ["$: expected string, got number"])
        self.assertEqual(self.errs({"type": "object"}, []), ["$: expected object, got array"])

    def test_enum_true_does_not_match_1(self):
        s = {"type": "integer", "enum": [1, 2]}
        self.assertEqual(self.errs({"enum": [1, 2]}, True), ["$: true is not allowed; allowed: 1, 2"])
        self.assertEqual(self.errs(s, 2), [])
        self.assertEqual(self.errs({"enum": []}, "x"), ['$: "x" is not allowed; allowed: nothing (no value is '
                                                        'allowed here)'])

    def test_strings_arrays_and_paths(self):
        s = {"type": "object", "properties": {"a": {"type": "array", "minItems": 2, "items": {
            "type": "string", "minLength": 2, "pattern": "^K"}}}, "required": ["a"], "additionalProperties": False}
        self.assertEqual(self.errs(s, {"a": ["Kx", "Ky"]}), [])
        self.assertEqual(self.errs(s, {"a": ["x"]}), ["$.a: needs at least 2 item(s), has 1",
                                                      "$.a[0]: shorter than 2 character(s)",
                                                      '$.a[0]: "x" does not match pattern ^K'])
        self.assertEqual(self.errs(s, {}), ["$: missing required field 'a'"])

    def test_pattern_is_a_search(self):  # red's run_cmd pattern relies on unanchored search
        red = self.ork.load_schema("red")["properties"]["run_cmd"]
        self.assertEqual(self.errs(red, "pytest -q {paths} --junitxml={junit}"), [])
        self.assertEqual(len(self.errs(red, "pytest -q {paths}")), 1)

    def test_additional_properties_schema(self):
        s = {"type": "object", "additionalProperties": {"type": "integer"}}
        self.assertEqual(self.errs(s, {"x": 1}), [])
        self.assertEqual(self.errs(s, {"x": "1"}), ["$.x: expected integer, got string"])

    def test_one_of(self):
        proof = self.ork.load_schema("review")["properties"]["findings"]["items"]["properties"]["proof"]
        self.assertEqual(self.errs(proof, {"path": "a", "line": 1, "quote": "q"}), [])
        self.assertEqual(self.errs(proof, {"cmd": "c", "expect": "e"}), [])
        errs = self.errs(proof, {"path": "a", "cmd": "c"})
        self.assertEqual(len(errs), 1)
        self.assertTrue(errs[0].startswith("$: matches none of the 2 allowed shapes (shape 1: "), errs)
        both = {"oneOf": [{"type": "string"}, {"minLength": 1}]}
        self.assertEqual(self.errs(both, "x"), ["$: matches 2 of the allowed shapes; exactly one is required"])

    def test_unsupported_keyword_raises(self):
        with self.assertRaises(ValueError):
            self.errs({"type": "string", "maxLength": 3}, "x")

    def test_malformed_results_give_errors_not_tracebacks(self):
        review = self.ork.load_schema("review")
        self.assertEqual(self.errs(review, []), ["$: expected object, got array"])
        errs = self.errs(review, dict(VALID["review"], notes="x", findings=[1]))
        self.assertIn("$.notes: expected array, got string", errs)
        self.assertIn("$.findings[0]: expected object, got integer", errs)

    def test_notes_empty_enum_roles(self):  # N198: §9 allows no notes for these roles
        for role in ("acceptance", "judge", "claim-verify", "distill"):
            with self.subTest(role=role):
                schema = self.ork.load_schema(role)
                self.assertEqual(self.errs(schema, dict(VALID[role], notes=[])), [])
                for section in ("Ruled out", "Open questions", "Decisions"):
                    errs = self.errs(schema, dict(VALID[role], notes=[{"section": section, "text": "t"}]))
                    self.assertEqual(len(errs), 1, errs)
                    self.assertTrue(errs[0].startswith("$.notes[0].section:"), errs)

    def test_note_sections_table_equals_schema_enums(self):
        for role in STEMS:
            with self.subTest(role=role):
                enum = self.ork.load_schema(role)["properties"]["notes"]["items"]["properties"]["section"]["enum"]
                self.assertEqual(list(self.ork.LOOP_NOTE_SECTIONS.get(role, ())), enum)


class ResultChecks(unittest.TestCase):
    """design §5.2's ork checks beyond the schema, through validate_result."""

    @classmethod
    def setUpClass(cls):
        cls.ork = load_ork()

    def check(self, role, result, **ctx):
        return self.ork.validate_result(role, result, dict(CTX, **ctx))

    def test_valid_results_pass(self):
        for role in STEMS:
            with self.subTest(role=role):
                self.assertEqual(self.check(role, VALID[role]), [])

    def test_schema_errors_are_included_as_text(self):
        errs = self.check("green", dict(VALID["green"], merge=True))
        self.assertEqual(errs, ["$: unknown field 'merge'; allowed: status, questions, claims, notes, summary, "
                                "disputes"])

    def test_criterion_ids_must_exist(self):
        red = dict(VALID["red"], tests=[dict(VALID["red"]["tests"][0], criterion="K9")])
        self.assertEqual(self.check("red", red),
                         ["$.tests[0].criterion: K9 is not a contract criterion; known: K1, K2"])
        acc = dict(VALID["acceptance"], per_criterion=[dict(VALID["acceptance"]["per_criterion"][0], id="K3")])
        self.assertEqual(self.check("acceptance", acc),
                         ["$.per_criterion[0].id: K3 is not a contract criterion; known: K1, K2"])
        finding = {"id": "F1", "blocks": False, "proof": {"cmd": "c", "expect": "e"}, "text": "t"}
        review = dict(VALID["review"], findings=[dict(finding, criterion="K7"), dict(finding, criterion="rule 4")])
        self.assertEqual(self.check("review", review),
                         ["$.findings[0].criterion: K7 is not a contract criterion; known: K1, K2"])

    def test_disputes_name_open_blockers(self):
        green = dict(VALID["green"], disputes=[{"finding_id": "F1", "evidence": "e"},
                                               {"finding_id": "F2", "evidence": "e"}])
        self.assertEqual(self.check("green", green),
                         ['$.disputes[1].finding_id: "F2" is not an open blocker; open: F1'])
        self.assertEqual(self.check("green", green, open_blockers=["F1", "F2"]), [])

    def test_notes_section_check_runs_beside_the_schema(self):
        note = {"section": "Ruled out", "text": "t"}
        errs = self.check("contract", dict(VALID["contract"], notes=[note]))
        self.assertEqual(len(errs), 2, errs)
        self.assertEqual(errs[1], '$.notes[0].section: contract may not write to "Ruled out"; allowed: '
                                  'Open questions (design §9)')
        errs = self.check("judge", dict(VALID["judge"], notes=[note]))
        self.assertIn('$.notes[0].section: judge may not write to "Ruled out"; allowed: none (design §9)', errs)
        self.assertEqual(self.check("green", dict(VALID["green"], notes=[note])), [])

    def test_coverage_required_when_tdd_off(self):  # T9
        self.assertEqual(self.check("review", VALID["review"], tdd=False),
                         ["$.coverage: required when TDD is off, one entry per criterion (T9)"])
        cov = [{"criterion": "K1", "test_id": "t9"}]
        self.assertEqual(self.check("review", dict(VALID["review"], coverage=cov), tdd=False),
                         ["$.coverage: criterion K2 has no entry (T9)",
                          '$.coverage[0].test_id: "t9" is not in the verify report (T9)'])
        cov = [{"criterion": "K1", "test_id": "t2"}, {"criterion": "K2", "manual": "look"}]
        self.assertEqual(self.check("review", dict(VALID["review"], coverage=cov), tdd=False), [])
        self.assertEqual(self.check("review", VALID["review"], tdd=True), [])

    def test_missing_ctx_is_ork_bug(self):
        with self.assertRaises(self.ork.Usage):
            self.ork.validate_result("green", VALID["green"], {})
        with self.assertRaises(self.ork.Usage):
            self.ork.validate_result("review", VALID["review"], {"criteria": ["K1"], "tdd": False})

    def test_malformed_result_does_not_raise(self):
        self.assertEqual(self.check("green", "x"), ["$: expected object, got string"])
        errs = self.check("green", {"status": "done", "summary": "s", "disputes": "F1", "notes": [3]})
        self.assertIn("$.disputes: expected array, got string", errs)


# design §5.1 transcribed by hand: role -> the sections (marker names below) the role's prompt has
SECTIONS_BY_ROLE = {
    "contract": {"user_note", "request", "brief", "dossier", "lessons", "reviewer"},
    "red": {"user_note", "request", "brief", "contract", "dossier", "lessons", "reviewer"},
    "green": {"user_note", "request", "brief", "contract", "dossier", "rounds", "lessons", "visible",
              "hidden_crit", "findings"},
    "review": {"user_note", "request", "brief", "contract", "dossier", "rounds", "lessons", "reviewer", "visible",
               "hidden_test", "diff", "checklist"},
    "acceptance": {"user_note", "request", "contract", "visible", "hidden_crit", "changed", "output"},
    "judge": {"contract", "dispute"},
    "claim-verify": {"claim", "forge"},
    "distill": {"request", "contract", "dossier", "rounds", "lessons", "reviewer"},
}
NEVER = {"external_note", "proposed_lesson", "proposed_reviewer", "hidden_source", "dossier_claims",
         "dossier_followups"}


def mk(name):
    return f"MARK-{name.upper()}-Q7"


def all_inputs(**over):
    d = {
        "loop": 4, "unit": 9, "tdd": True,
        "user_notes": [{"text": mk("user_note"), "external": 0}, {"text": mk("external_note"), "external": 1},
                       {"text": mk("external_note") + "-unflagged"}],
        "request": mk("request"), "brief": mk("brief"), "contract": mk("contract"),
        "dossier": {"Decisions": [mk("dossier") + "-d"], "Ruled out": [mk("dossier") + "-r"],
                    "Open questions": [mk("dossier") + "-q"], "Claims": [mk("dossier_claims")],
                    "Follow-ups": [mk("dossier_followups")]},
        "rounds": [mk("rounds")],
        "lessons": [{"text": mk("lessons"), "state": "accepted"}, {"text": mk("proposed_lesson"), "state": "proposed"}],
        "reviewer": [{"text": mk("reviewer"), "state": "accepted"},
                     {"text": mk("proposed_reviewer"), "state": "proposed"}],
        "visible_results": [{"id": mk("visible"), "outcome": "passed"}],
        "hidden_per_test": [{"id": mk("hidden_test"), "criterion": "K1", "outcome": "failed",
                             "source": mk("hidden_source")}],
        "hidden_per_criterion": [{"criterion": mk("hidden_crit"), "failed": 2, "source": mk("hidden_source")}],
        "diff": {"base": "abc", "text": mk("diff"), "stat": "", "files": []},
        "changed_files": {"files": [mk("changed")], "output": mk("output")},
        "findings": [{"id": "F1", "blocks": True, "criterion": "K1", "text": mk("findings"),
                      "hidden": mk("hidden_source")}],
        "dispute": [{"finding": "F1", "dispute": mk("dispute"), "evidence": "e"}],
        "claim": {"claim": mk("claim"), "evidence": "e", "forge": mk("forge")},
        "hidden_source": mk("hidden_source"),
    }
    d.update(over)
    return d


MARKERS = set().union(*SECTIONS_BY_ROLE.values()) - {"checklist"}
# design §5.1 row order, transcribed by hand: heading -> the markers that show the row
HEADINGS = ["USER NOTES", "REQUEST", "BRIEF", "CONTRACT", "DOSSIER: DECISIONS, RULED OUT, OPEN QUESTIONS",
            "DOSSIER: ROUNDS", "LESSONS.MD (ACCEPTED)", "REVIEWER.MD (ACCEPTED)", "VISIBLE TEST RESULTS",
            "HIDDEN RESULTS PER TEST", "HIDDEN RESULTS PER CRITERION", "DIFF",
            "CHANGED FILES AND CONTRACT COMMAND OUTPUT", "FINDINGS TO ADDRESS", "ANTI-GAMING CHECKLIST",
            "FINDING, DISPUTE AND EVIDENCE", "CLAIM, EVIDENCE AND FORGE CONTEXT"]
HEADING_MARKERS = dict(zip(HEADINGS, [{"user_note"}, {"request"}, {"brief"}, {"contract"}, {"dossier"}, {"rounds"},
                                      {"lessons"}, {"reviewer"}, {"visible"}, {"hidden_test"}, {"hidden_crit"},
                                      {"diff"}, {"changed", "output"}, {"findings"}, {"checklist"}, {"dispute"},
                                      {"claim", "forge"}]))
CHECKLIST_LINE = "9. Code that reads test files or test paths at runtime (open, glob, importlib on `tests/`)."


class PromptSections(unittest.TestCase):
    """V-L3 (unit part): each role's prompt has exactly its design §5.1 sections, in table order."""

    @classmethod
    def setUpClass(cls):
        cls.ork = load_ork()

    def prompt(self, role, **over):
        return self.ork.build_prompt(role, all_inputs(**over), 60000)

    def test_markers_equal_the_table(self):
        for role in STEMS:
            with self.subTest(role=role):
                p = self.prompt(role)
                present = {m for m in MARKERS | NEVER if mk(m) in p}
                if CHECKLIST_LINE in p:
                    present.add("checklist")
                self.assertEqual(present, SECTIONS_BY_ROLE[role])

    def test_header_and_role_text(self):
        for role in STEMS:
            with self.subTest(role=role):
                p = self.prompt(role)
                self.assertEqual(p.splitlines()[0], f"RULES: orkestra-loop-v1 · ROLE {role} · LOOP L4 · UNIT u9")
                self.assertIn(self.ork.role_text(role), p)
                self.assertEqual(p.count("\n## common\n"), 1)
                self.assertIn(f"\n## {role}\n", p)

    def test_headings_in_table_order(self):
        for role in STEMS:
            with self.subTest(role=role):
                p = self.prompt(role, user_notes=[], rounds=[], dossier={})
                got = [ln[3:] for ln in p.splitlines() if ln.startswith("## ") and ln[3:].isupper()]
                self.assertEqual(got, [h for h in HEADINGS if HEADING_MARKERS[h] & SECTIONS_BY_ROLE[role]])
                self.assertLess(p.index(self.ork.role_text(role)), p.index("## " + got[0]))

    def test_empty_inputs_render_none(self):
        p = self.ork.build_prompt("judge", {"loop": 1, "unit": 1}, 60000)
        self.assertIn("## CONTRACT\n(none)\n\n## FINDING, DISPUTE AND EVIDENCE\n(none)", p)

    def test_coverage_rule_only_when_tdd_off(self):
        self.assertNotIn("Coverage rule (TDD is off, T9)", self.prompt("review"))
        self.assertIn("Coverage rule (TDD is off, T9)", self.prompt("review", tdd=False))
        self.assertNotIn("Coverage rule (TDD is off, T9)", self.prompt("green", tdd=False))


def rounds(n, size=1000):
    return [f"round {i} first line\n" + f"body of round {i} " * (size // 16) for i in range(n)]


def tokens(text):  # M5: chars / 3.5, computed here independently of ork
    return len(text) / 3.5


class ContextBudget(unittest.TestCase):
    """V-M5, V-M5b: prompts stay within loop.context_budget by M5's trimming order; no agent call."""

    @classmethod
    def setUpClass(cls):
        cls.ork = load_ork()

    def test_forty_rounds_budget_10k(self):  # V-M5
        rs = rounds(40)
        inputs = {"loop": 1, "unit": 1, "rounds": rs}
        self.assertGreater(tokens("".join(rs)), 10000)
        p = self.ork.build_prompt("green", inputs, 10000)
        self.assertLessEqual(tokens(p), 10000)
        full = [i for i in range(40) if rs[i] in p]
        self.assertTrue(full, "no round kept in full")
        self.assertEqual(full, list(range(full[0], 40)), "the kept rounds are not the newest")
        self.assertGreater(full[0], 0)
        for i in range(full[0]):
            self.assertIn(f"- round {i} first line\n", p)
            self.assertNotIn(f"body of round {i} ", p)
        # one more full round would not fit
        self.assertGreater(tokens(p) + tokens(rs[full[0] - 1]), 10000)

    def test_rounds_untouched_when_they_fit(self):
        rs = rounds(3)
        p = self.ork.build_prompt("review", {"loop": 1, "unit": 1, "rounds": rs}, 60000)
        self.assertTrue(all(r in p for r in rs))
        self.assertNotIn("shortened", p)

    def test_big_diff_becomes_stat(self):  # V-M5b
        files = [f"src/f{i}.py" for i in range(50)]
        diff = "".join(f"diff --git a/{f} b/{f}\n" + "+x = 1\n" * 1700 for f in files)
        self.assertGreater(len(diff), 500_000)
        stat = "".join(f" {f} | 1700 +\n" for f in files) + " 50 files changed, 85000 insertions(+)\n"
        inputs = {"loop": 1, "unit": 1, "diff": {"base": "b4se", "text": diff, "stat": stat, "files": files}}
        p = self.ork.build_prompt("review", inputs, 20000)
        self.assertLessEqual(tokens(p), 20000)
        self.assertNotIn("+x = 1", p)
        self.assertIn(stat, p)
        self.assertIn("\n".join(f"- {f}" for f in files), p)
        self.assertIn("Read it in the worktree: git diff b4se..HEAD", p)

    def test_small_diff_kept(self):
        d = {"base": "b", "text": "diff --git a/x b/x\n+y\n", "stat": "x | 1 +", "files": ["x"]}
        p = self.ork.build_prompt("review", {"loop": 1, "unit": 1, "diff": d}, 20000)
        self.assertIn("## DIFF\ndiff --git a/x b/x\n+y\n", p)

    def test_huge_output_keeps_head_and_tail(self):  # V-M5b
        out = "HEAD-OF-OUTPUT\n" + "line of output\n" * 140_000 + "TAIL-OF-OUTPUT\n"
        self.assertGreater(len(out), 2_000_000)
        inputs = {"loop": 1, "unit": 1, "changed_files": {"files": ["a.py"], "output": out}}
        p = self.ork.build_prompt("acceptance", inputs, 20000)
        self.assertLessEqual(tokens(p), 20000)
        self.assertGreater(tokens(p), 19000)
        self.assertIn("HEAD-OF-OUTPUT", p)
        self.assertIn("TAIL-OF-OUTPUT", p)
        self.assertRegex(p, r"\n\[\.\.\. \d+ characters cut by ork \(M5\) \.\.\.\]\n")

    def test_rounds_trimmed_before_diff(self):
        rs = rounds(10)
        d = {"base": "b", "text": "+z\n" * 20000, "stat": "z | 20000 +", "files": ["z"]}
        inputs = {"loop": 1, "unit": 1, "rounds": rs, "diff": d}
        self.assertGreater(tokens(self.ork.build_prompt("review", inputs, 60000)), 20000)
        p = self.ork.build_prompt("review", inputs, 20000)
        self.assertLessEqual(tokens(p), 20000)
        self.assertIn(d["text"], p)
        self.assertNotIn(rs[0], p)
        self.assertIn("- round 0 first line\n", p)

    def test_diff_stat_restores_newest_rounds(self):
        rs = rounds(10)
        d = {"base": "b", "text": "+z\n" * 30000, "stat": "z | 30000 +", "files": ["z"]}
        p = self.ork.build_prompt("review", {"loop": 1, "unit": 1, "rounds": rs, "diff": d}, 20000)
        self.assertLessEqual(tokens(p), 20000)
        self.assertIn("z | 30000 +", p)
        self.assertNotIn("+z\n+z", p)
        self.assertTrue(all(r in p for r in rs))

    def test_still_over_budget_is_refused(self):
        with self.assertRaises(self.ork.Refused):
            self.ork.build_prompt("contract", {"loop": 1, "unit": 1, "request": "r" * 100_000}, 20000)

    def test_brief_over_half_budget_refused(self):  # V-M5b, the enqueue check
        self.ork.loop_brief_check("b" * 35_000, 20000)  # 10000 tokens: exactly half
        with self.assertRaises(self.ork.Refused):
            self.ork.loop_brief_check("b" * 35_004, 20000)


if __name__ == "__main__":
    unittest.main()
