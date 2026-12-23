#!/usr/bin/env python3
"""Tests for the ork loop: the SIM harness (`Sim`) and the recording test doubles in tests/bin.
Run: python3 -I tests/test_loop.py -v"""
import contextlib, copy, errno, io, json, os, re, shutil, signal, socket, sqlite3, stat, subprocess, sys, tempfile, time, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "bin")
ORK = os.path.join(os.path.dirname(HERE), "scripts", "ork.py")
sys.path.insert(0, BIN)
import fakelib
import orkfork
from unittest import mock



def _wait_seconds(text, default=60):
    try:
        v = float(text)
    except (TypeError, ValueError):
        return default
    if not 0 < v < float("inf"):
        return default
    return int(v) if v == int(v) else v


WAIT = _wait_seconds(os.environ.get("ORK_TEST_WAIT"))


def run(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


AF_UNIX_DENIED = (errno.EPERM, errno.EACCES, errno.EAFNOSUPPORT)


def unix_socket(test, kind):
    """An unbound AF_UNIX socket of `kind`; skips `test` when the sandbox denies AF_UNIX sockets (#296)."""
    try:
        return socket.socket(socket.AF_UNIX, kind)
    except OSError as e:
        if e.errno not in AF_UNIX_DENIED:
            raise
        test.skipTest(f"AF_UNIX sockets denied (sandbox): {e}")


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
                        ORK_CGROUP_ROOT=cgroup, ORK_PROC_ROOT=proc, ORK_UNIT_TAG="",
                        ORK_TEST_PARENT_CWD="1", ORK_TEST_TMPDIR_MAX="4096", GIT_AUTHOR_NAME="w", GIT_AUTHOR_EMAIL="w@w", GIT_COMMITTER_NAME="w",
                        GIT_COMMITTER_EMAIL="w@w")
        delay = float(os.environ.get("ORK_FAKE_CLAUDE_DELAY") or 0)
        if delay > 0:
            self.put("claude-delay.json", delay)

    def tearDown(self):
        for u in self.state("units.json").values():
            if u.get("ActiveState") == "active":
                fakelib.kill_tree(u.get("pgid"))
        shutil.rmtree(self.d, ignore_errors=True)

    def bin(self, name):
        return os.path.join(BIN, name)

    def hidden_root(self):
        return self.env["ORK_STATE"] + "-hidden"

    def cache_root(self):
        return self.env["ORK_STATE"] + "-cache/agent"

    def memory_root(self):
        return os.path.join(self.env["ORK_STATE"], "memory")

    def state(self, name):
        try:
            with open(os.path.join(self.fake, name)) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def put(self, name, data):
        fakelib.write_text(os.path.join(self.fake, name),
                           data if isinstance(data, str) else json.dumps(data))

    def _open_rounds(self):
        state = self.env.get("ORK_STATE")
        db = state and os.path.join(state, "ork.db")
        if not db or not os.path.exists(db):
            return []
        try:
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            try:
                return c.execute("SELECT unit, dir FROM loop_units WHERE kind='round' AND ended IS NULL"
                                 " AND unit IS NOT NULL").fetchall()
            finally:
                c.close()
        except sqlite3.Error:
            return []

    def _registered(self, unit, d):
        if not any(c.get("unit") == unit for c in self.calls("systemd_run")):
            return False
        return unit in self.state("units.json") or bool(d and os.path.exists(os.path.join(d, "rc")))

    def _await_launches(self, before):
        if self.env.get("ORK_SYSTEMD_RUN") != self.bin("fake_systemd_run.py"):
            return
        for unit, d in self._open_rounds():
            if unit not in before:
                self.until(lambda: self._registered(unit, d), f"{unit} registered by the fake systemd-run")

    @staticmethod
    def _session_of(record):
        cmd = record.get("command") or []
        i = cmd.index("--session-id") + 1 if "--session-id" in cmd else len(cmd)
        return cmd[i] if i < len(cmd) else None

    def _fake_started(self, unit, session):
        if any(c.get("session") == session for c in self.calls("claude")):
            return True
        entry = self.state("units.json").get(unit) or {}
        if entry.get("ActiveState") != "active":
            return True
        try:
            os.killpg(entry["pgid"], 0)
        except ProcessLookupError:
            return True
        except (KeyError, TypeError, PermissionError):
            return False
        return False

    def _settle_fakes(self):
        records = self.calls("systemd_run")
        for unit, entry in self.state("units.json").items():
            if entry.get("ActiveState") != "active":
                continue
            mine = [c for c in records if c.get("unit") == unit]
            session = mine and self._session_of(mine[-1])
            if session:
                self.until(lambda: self._fake_started(unit, session), f"fake claude of {unit} to read its start")

    def set_clock(self, t):
        self._settle_fakes()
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
        return fakelib.read_records(os.path.join(self.fake, "log", f"{name}.jsonl"))

    def ork(self, *a, code=0):
        p = orkfork.run(a, self.env)
        self.assertEqual(p.returncode, code, f"ork {' '.join(a)}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    BATCH = """import json, sys
sys.path.insert(0, sys.argv[1])
import ork
for argv in json.loads(sys.argv[2]):
    code = 1
    try:
        code = ork.main(argv)
    except SystemExit as e:
        code = e.code
    finally:
        if code:
            print(f"ork {' '.join(argv)} exited {code}", file=sys.stderr)
    if code:
        sys.exit(code)
"""

    def orks(self, *calls):
        """Set-up calls of ork, each a list of words, one after another in one child; all must succeed."""
        p = orkfork.run([os.path.dirname(ORK), json.dumps(calls)], self.env, code=self.BATCH)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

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
        Sim._on_timeout(self, what)
        self.fail(f"timed out waiting for {what}")

    DIAG_MAX_LINES = 296
    DIAG_LINE = 300

    def _on_timeout(self, what):
        diagnose = getattr(self, "diagnose", None)
        if diagnose is None:
            return
        try:
            text = diagnose(what)
            sys.stderr.write(text if text.endswith("\n") else text + "\n")
            sys.stderr.flush()
        except Exception as e:
            with contextlib.suppress(Exception):
                sys.stderr.write(f"ork test diagnostics failed: {type(e).__name__}: {e}\n")
        try:
            self.keep(what)
        except Exception:
            pass

    def diagnose(self, what):
        sections = []

        def section(title, fn):
            body = []
            try:
                body = [str(x)[:self.DIAG_LINE] for x in fn()]
            except Exception as e:
                body = [f"(unavailable: {type(e).__name__}: {e})"[:self.DIAG_LINE]]
            sections.append([f"--- {title} ---", body])

        logdir = os.path.join(self.fake, "log")
        try:
            names = sorted(n for n in os.listdir(logdir) if n.endswith(".jsonl"))
        except OSError:
            names = []
        for n in names:
            section(f"fake log {n[:-len('.jsonl')]}", lambda n=n: self._diag_log(os.path.join(logdir, n)))
        section("fake units", self._diag_units)
        loops = os.path.join(self.env["ORK_STATE"], "loops")
        for ud in self._diag_unit_dirs(loops):
            section(f"unit dir {ud}", lambda ud=ud: self._diag_unit_dir(ud))
        section("processes", self._diag_processes)
        section("events", self._diag_events)
        total = lambda: sum(len(b) + 1 for _, b in sections)
        while total() > self.DIAG_MAX_LINES:
            longest = max(sections, key=lambda s: len(s[1]))
            if not longest[1]:
                break
            del longest[1][0]
        lines = [f"=== ork test diagnostics: {what} ==="]
        for header, body in sections:
            lines.append(header)
            lines.extend(body)
        lines.append("=== end ork test diagnostics ===")
        return "\n".join(lines)

    def _diag_log(self, p):
        with open(p, "rb") as f:
            raw = f.read().decode("utf-8", "replace")
        rows = [ln for ln in raw.split("\n") if ln.strip()][-20:]
        out = []
        for ln in rows:
            try:
                r = json.loads(ln)
                parts = [str(r.get("ts"))]
                if "role" in r:
                    parts.append(f"role={r['role']}")
                parts.append(json.dumps(r.get("argv")))
                out.append(" ".join(parts))
            except Exception:
                out.append("(unparseable record)")
        return out

    def _diag_units(self):
        units = self.state("units.json")
        return [f"{k}: {json.dumps(v, sort_keys=True)}" for k, v in sorted(units.items())]

    def _diag_unit_dirs(self, loops):
        found = []
        try:
            for lid in sorted(os.listdir(loops)):
                ld = os.path.join(loops, lid)
                if not os.path.isdir(ld):
                    continue
                for u in sorted(os.listdir(ld)):
                    if os.path.isdir(os.path.join(ld, u)):
                        found.append(os.path.join(ld, u))
        except OSError:
            pass
        return found

    def _diag_unit_dir(self, ud):
        out = []
        for name in sorted(os.listdir(ud)):
            p = os.path.join(ud, name)
            if name == "prompt.txt" or "token" in name.lower():
                out.append(f"{name}: (not shown)")
                continue
            try:
                st = os.lstat(p)
                if not stat.S_ISREG(st.st_mode):
                    out.append(f"{name}/" if stat.S_ISDIR(st.st_mode) else f"{name}: (not a file)")
                elif st.st_size >= 4096:
                    out.append(f"{name}: {st.st_size} bytes (not shown)")
                else:
                    with open(p, "rb") as f:
                        tail = f.read().decode("utf-8", "replace").splitlines()[-30:]
                    out.append(f"{name}: {len(tail)} line(s)")
                    out.extend(f"  {ln}" for ln in tail)
            except OSError as e:
                out.append(f"{name}: ({type(e).__name__})")
        return out

    def _diag_processes(self):
        try:
            p = subprocess.run(["ps", "-eo", "pid,ppid,pgid,sid,stat,wchan:32,args"], capture_output=True,
                               text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as e:
            return [f"ps unavailable: {type(e).__name__}"]
        if p.returncode != 0:
            return [f"ps failed with exit {p.returncode}"]
        rows = p.stdout.splitlines()
        if not rows:
            return ["ps printed nothing"]
        keep = [ln for ln in rows[1:] if (self.d in ln or BIN in ln) and " --serve " not in ln]
        return [rows[0]] + keep[:40]

    def _diag_events(self):
        db = os.path.join(self.env["ORK_STATE"], "ork.db")
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
        try:
            rows = c.execute("SELECT ts, job, ref, kind, detail FROM events ORDER BY rowid DESC LIMIT 20").fetchall()
        finally:
            c.close()
        return [" | ".join(str(x) for x in r) for r in reversed(rows)]

    def keep(self, what):
        root = os.environ.get("ORK_TEST_KEEP")
        if not root:
            return
        dest = os.path.join(root, re.sub(r"[^A-Za-z0-9_.-]", "_", self.id()))

        def ignore(d, names):
            skip = []
            for n in names:
                try:
                    m = os.lstat(os.path.join(d, n)).st_mode
                except OSError:
                    skip.append(n)
                    continue
                if not (stat.S_ISREG(m) or stat.S_ISDIR(m) or stat.S_ISLNK(m)):
                    skip.append(n)
            return skip

        for src, name in ((self.fake, "fake"), (os.path.join(self.env["ORK_STATE"], "loops"), "loops")):
            with contextlib.suppress(Exception):
                shutil.copytree(src, os.path.join(dest, name), symlinks=True, ignore=ignore,
                                ignore_dangling_symlinks=True, dirs_exist_ok=True)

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
        self.assertEqual(json.loads(self.claude().stdout)["subtype"], "success")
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


class Issue113PartialLogLine(Sim):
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


PHASES = ["start", "contract", "red", "green", "verify", "review", "judge", "acceptance", "land", "sync",
          "distill", "done"]
DRAWN = {("start", "started"), ("start", "start-refused"), ("contract", "contract-done"),
         ("contract", "question"), ("red", "red-done"), ("green", "green-done"), ("green", "green-disputes"),
         ("green", "green-blocked"), ("green", "question"), ("verify", "verify-pass"), ("verify", "verify-fail"),
         ("review", "review-pass"), ("review", "review-block"), ("acceptance", "acceptance-met"),
         ("acceptance", "acceptance-not-met"), ("acceptance", "acceptance-cannot-tell"), ("judge", "judged"),
         ("land", "merged"), ("land", "merge-pending"), ("land", "trial-due"), ("land", "trial-pass"),
         ("land", "land-conflict"), ("land", "land-suite-red"), ("land", "land-ci-failed"), ("land", "merge-wait-max"), ("land", "land-refused"),
         ("land", "land-ci-missing"),
         ("sync", "synced"), ("sync", "sync-conflict"), ("distill", "distilled")}
ANYWHERE = {"max-total-rounds", "loop-usd", "invalid-twice", "lost-twice", "timeout-twice", "budget-hit-twice",
            "policy", "no-sandbox", "git-tamper", "secret-in-diff", "readonly-violation", "provider-wait-max",
            "failed-twice", "worktree-missing"}
EVENTS = sorted({e for _, e in DRAWN} | ANYWHERE | {"resume", "nonsense"} | {f"resume:{p}" for p in PHASES})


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
        self.assertEqual(Sim.until(self, lambda: "v" if clock["t"] >= start + 15 else None, "x"), "v")
        self.assertGreaterEqual(WAIT, 60)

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
        end = time.time() + WAIT
        while len(fakelib.tree(p.pid)) < 2 and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(len(fakelib.tree(p.pid)), 2)
        fakelib.kill_tree(p.pid)
        self.assertEqual(p.wait(WAIT), -signal.SIGKILL)
        self.assertFalse(os.path.exists(marker))


class Issue175HarnessDetails(Issue175Helpers):
    """until(), WAIT parsing and kill_tree edge cases."""

    def test_until_returns_at_once_when_true(self):
        clock = self.fake_clock()
        self.assertEqual(Sim.until(self, lambda: "v", "x"), "v")
        self.assertEqual(clock["sleeps"], 0)

    def test_until_times_out_after_wait(self):
        clock = self.fake_clock()
        start = clock["t"]
        with self.assertRaises(AssertionError) as cm:
            Sim.until(self, lambda: False, "thing")
        self.assertIn("timed out waiting for thing", str(cm.exception))
        self.assertGreaterEqual(clock["t"] - start, WAIT)
        self.assertLess(clock["t"] - start, WAIT + 1)

    def wait_in_fresh_python(self, value):
        env = {k: v for k, v in os.environ.items() if k != "ORK_TEST_WAIT"}
        if value is not None:
            env["ORK_TEST_WAIT"] = value
        code = "import sys; sys.path.insert(0, %r); import test_loop; print(repr(test_loop.WAIT))" % HERE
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
        end = time.time() + WAIT
        while len(fakelib.tree(p.pid)) < 2 and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(len(fakelib.tree(p.pid)), 2)
        fakelib.kill_tree(p.pid, signal.SIGTERM)
        self.assertEqual(p.wait(WAIT), -signal.SIGTERM)
        self.assertFalse(os.path.exists(marker))
        end = time.time() + WAIT
        while fakelib.tree(p.pid) and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(fakelib.tree(p.pid), set())

    def test_kill_tree_sigkill_sends_no_sigcont(self):
        calls = self.record_kills(lambda pgid, c: set() if (101, signal.SIGKILL) in c else {101, 102})
        fakelib.kill_tree(4242)
        self.assertEqual(self.indexes(calls, signal.SIGCONT), [])
        self.assert_stopped_before_killed(calls, {101, 102})

    def test_check_git_failure_carries_exit_code_and_stderr(self):
        load_ork()
        check = sys.modules["orkloop.check"]
        failed = sys.modules["orkloop.core"].Failed
        d = tempfile.mkdtemp(prefix="ork-loop-test-")
        self.addCleanup(shutil.rmtree, d, True)
        with self.assertRaises(failed) as cm:
            check.git("-C", os.path.join(d, "missing"), "status")
        self.assertIn("exit 128", str(cm.exception))
        self.assertIn("cannot change to", str(cm.exception))
        self.assertIsNone(check.git("init", "-q", os.path.join(d, "repo")))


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
            ("land", "trial-due", {}, {}, "land", "running", 0, 0, None),
            ("land", "trial-due", {"state": "paused"}, {}, "land", "paused", 0, 0, None),
            ("land", "trial-pass", {}, {}, "land", "running", 0, 0, None),
            ("land", "land-conflict", {}, {}, "sync", "running", 0, 0, None),
            ("land", "land-conflict", {"syncs": 1}, {}, "sync", "running", 0, 0, None),
            ("land", "land-conflict", {"syncs": 2}, {}, "land", "parked", 0, 0, "conflict"),
            ("land", "land-conflict", {}, {"loop.max_syncs": "0"}, "land", "parked", 0, 0, "conflict"),
            ("land", "land-conflict", {"syncs": 3}, {"loop.max_syncs": "4"}, "sync", "running", 0, 0, None),
            ("land", "land-suite-red", {}, {}, "sync", "running", 0, 0, None),
            ("land", "land-suite-red", {"syncs": 2}, {}, "land", "parked", 0, 0, "red-suite"),
            ("land", "land-suite-red", {}, {"loop.max_syncs": "0"}, "land", "parked", 0, 0, "red-suite"),
            ("sync", "synced", {}, {}, "verify", "running", 0, 0, None),
            ("sync", "sync-conflict", {}, {}, "green", "running", 0, 0, None),
            ("land", "land-ci-failed", {}, {}, "land", "parked", 0, 0, "failed-ci"),
            ("land", "land-ci-missing", {}, {}, "land", "parked", 0, 0, "ci-missing"),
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


ROLES = ["contract", "red", "green", "review", "acceptance", "judge", "claim_verify", "distill"]
PARENT = {"green": "implementer", "contract": "reviewer", "red": "reviewer", "review": "reviewer",
          "claim_verify": "reviewer"}
PROTECTED = ("**/conftest.py, pytest.ini, tox.ini, noxfile.py, setup.cfg, setup.py, pyproject.toml, "
             "requirements*.txt, *.lock, uv.lock, poetry.lock, package.json, package-lock.json, pnpm-lock.yaml, "
             "jest.config.*, vitest.config.*, Makefile, Cargo.toml, Cargo.lock, build.rs, .cargo/**, "
             "**/sitecustomize.py, **/usercustomize.py, **/*.pth, **/pytest.py, **/_pytest/**, **/unittest/**, "
             "CLAUDE.md, CLAUDE.local.md, AGENTS.md, .claude/**, .mcp.json, .github/**, .gitea/**, "
             "ruff.toml, **/ruff.toml, .ruff.toml, .flake8, .pylintrc, pylintrc, mypy.ini, .mypy.ini, "
             "pyrightconfig.json, ty.toml, .coveragerc, .pre-commit-config.yaml, lefthook.yml, .githooks/**, "
             "tsconfig*.json, .eslintrc*, eslint.config.*, biome.json, .golangci.*")
TABLE = [
    ("loop.parallel", "none", "P", True), ("loop.max_heavy", "1", "P", True), ("loop.tick_s", "10", "P", True),
    ("loop.launch_grace_s", "15", "P", True), ("loop.auth_token_file", "unset", "P", False),
    ("loop.implementer.model", "sonnet", "PJTS", False), ("loop.implementer.effort", "high", "PJTS", False),
    ("loop.reviewer.model", "opus", "PJTS", False), ("loop.reviewer.effort", "high", "PJTS", False),
] + [(f"loop.{r}.{f}", {"implementer": {"model": "sonnet"}}.get(PARENT.get(r), {}).get(f, "opus" if f == "model"
                                                                                       else "high"), "PJTS", False)
     for r in ROLES for f in ("model", "effort")] + [(f"loop.{r}.cmd", "claude", "PJ", False) for r in ROLES] + [
    ("loop.escalate_after", "2", "PJTS", False), ("loop.escalate_model", "opus", "PJTS", False),
    ("loop.max_rounds", "3", "PJTS", False), ("loop.max_syncs", "2", "PJTS", False),
    ("loop.max_total_rounds", "12", "PJTS", False),
    ("loop.round_timeout_min", "120", "PJTS", False), ("loop.step_timeout_min", "60", "PJTS", False),
    ("loop.provider_wait_max_h", "6", "PJT", False), ("loop.merge_wait_max_h", "24", "PJT", False),
    ("loop.ci.expect", "unset", "PJTS", False), ("loop.ci.missing_min", "60", "PJTS", False),
    ("loop.timeout_bin", "/usr/bin/timeout", "P", False), ("loop.tdd", "auto", "PJTS", False),
    ("loop.suite_junit_cmd", "unset", "PJ", False), ("loop.canary_template", "pytest", "PJ", False),
    ("loop.setup_keep", ".venv/, node_modules/, target/", "PJ", False), ("loop.hidden_ratio", "0.3", "PJTS", False),
    ("loop.property_tests", "auto", "PJTS", False), ("loop.property_lib", "hypothesis", "PJTS", False),
    ("loop.test_globs", "test_*.py, *_test.py, tests/**, **/*.test.*, **/*.spec.*", "PJ", False),
    ("loop.protected_globs", PROTECTED, "PJ", False),
    ("loop.step_ro_paths", "~/.local/bin, ~/.local/share/uv/python, ~/.cargo/bin, ~/.rustup/toolchains, "
                           "~/.nvm/versions, ~/.pyenv/versions", "P", False),
    ("loop.step_path", "~/.local/bin:/usr/local/bin:/usr/bin:/bin", "P", False),
    ("loop.mutation.cmd", "unset", "PJT", False), ("loop.mutation.min_score", "0.6", "PJT", False),
    ("loop.mutation.score_regex", "unset", "PJT", False),
    ("loop.acceptance", "on", "PJTS", False), ("loop.merge_method", "merge", "PJ", False),
    ("loop.trial_suite", "always", "PJ", False),
    ("loop.context_budget", "60000", "PJTS", False),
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
    ("admission.cpu_weight", "20", "P", True), ("admission.cpus", "unset", "P", True),
    ("notify.cmd", "unset", "P", True), ("notify.wait_hours", "2", "P", True),
]
CHECKED = {"admission.cpu_weight": "30", "admission.cpus": "4", "loop.max_heavy": "2", "loop.ci.missing_min": "7",
           "loop.trial_suite": "moved"}
SETTERS = {"J": lambda k, v: ("plan-set", "j", "--loop", f"{k}={v}"),
           "T": lambda k, v: ("task-set", "j", "1", "--loop", f"{k}={v}"),
           "S": lambda k, v: ("loop", "config", "j", "1", "--set", f"{k}={v}")}


class LoopJob(Sim):
    def setUp(self):
        super().setUp()
        self.orks(["plan-new", "Loop job", "--id", "j"], ["task-add", "j", "1", "--title", "t", "--accept", "true"])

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
        for k, _, levels, _ in keys:
            for lv in "JTS":
                if lv not in levels:
                    with self.subTest(key=k, level=lv):
                        self.assertIn("cannot be set at level", self.ork(*SETTERS[lv](k, "x"), code=3))
        self.assertEqual(self.cfg(), {k: {"value": d, "level": "default"} for k, d, _, _ in keys})
        def want(stage):
            out = {}
            for k, _, levels, _ in keys:
                top = [lv for lv in "PJTS"[:"PJTS".index(stage) + 1] if lv in levels][-1]
                out[k] = {"value": CHECKED.get(k, f"{top}:{k}"), "level": top}
            return out
        for k, _, _, _ in keys:
            self.ork("config-set", k, CHECKED.get(k, f"P:{k}"))
        self.assertEqual(self.cfg(), want("P"))
        def pairs(level):
            return [f"{k}={CHECKED.get(k, f'{level}:{k}')}" for k, _, lv, _ in keys if level in lv]
        self.ork("plan-set", "j", *[a for p in pairs("J") for a in ("--loop", p)])
        self.assertEqual(self.cfg(), want("J"))
        self.ork("task-set", "j", "1", *[a for p in pairs("T") for a in ("--loop", p)])
        self.assertEqual(self.cfg(), want("T"))
        start = pairs("S")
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


COLUMNS = {
    "loops": "id job n attempt phase state seq blocked_rounds total_rounds usd tokens depth config red_head "
             "verified_head open_blockers judged_at_max created updated park_reason wait_since wait_kind "
             "backoff_s merge_probe heavy_since",
    "loop_units": "id loop seq kind role phase model session unit dir token started ended outcome usd tokens "
                  "peak_bytes compacted retry_of error runner_build",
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

    def test_authority_fields_are_invalid(self):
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

    def test_pattern_is_a_search(self):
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

    def test_notes_absent_for_roles_with_no_sections(self):
        for role in ("acceptance", "judge", "claim-verify", "distill"):
            with self.subTest(role=role):
                schema = self.ork.load_schema(role)
                self.assertNotIn("notes", schema["properties"])
                self.assertEqual(self.errs(schema, VALID[role]), [])
                self.assertEqual(self.ork.validate_result(role, dict(VALID[role], notes=[]), CTX), [])
                self.assertEqual(self.ork.validate_result(role, dict(VALID[role], notes=[{"section": "Open questions",
                                                                                          "text": "t"}]), CTX), [])
                self.assertTrue(self.ork.validate_result(role, dict(VALID[role], notes="x"), CTX))

    def test_note_sections_table_equals_schema_enums(self):
        for role in STEMS:
            with self.subTest(role=role):
                props = self.ork.load_schema(role)["properties"]
                self.assertEqual("notes" in props, role in self.ork.LOOP_NOTE_SECTIONS)
                if "notes" in props:
                    enum = props["notes"]["items"]["properties"]["section"]["enum"]
                    self.assertEqual(list(self.ork.LOOP_NOTE_SECTIONS[role]), enum)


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
        self.assertEqual(self.check("contract", dict(VALID["contract"], notes=[note])), [])
        errs = self.check("contract", dict(VALID["contract"], notes=[note], criteria="x"))
        self.assertEqual(len(errs), 1, errs)
        self.assertFalse(any("may not write to" in e for e in errs), errs)
        self.assertEqual(self.check("judge", dict(VALID["judge"], notes=[note])), [])
        self.assertEqual(self.check("green", dict(VALID["green"], notes=[note])), [])

    def test_disallowed_notes_are_dropped_not_rejected(self):
        notes = [{"section": "Decisions", "text": "x"}, {"section": "Ruled out", "text": "y"}]
        green = dict(VALID["green"], notes=notes)
        before = copy.deepcopy(green)
        self.assertEqual(self.check("green", green), [])
        self.assertEqual(green, before)
        self.assertEqual(self.check("judge", dict(VALID["judge"], notes=[{"section": "Ruled out", "text": "t"}])), [])

    def test_malformed_notes_still_fail(self):
        for bad in ("x", {"section": "Ruled out", "text": "y"}, ["x"], [{"text": "y"}], [{"section": 3, "text": "y"}]):
            with self.subTest(notes=bad):
                self.assertTrue(self.check("green", dict(VALID["green"], notes=bad)))

    def test_coverage_required_when_tdd_off(self):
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


SECTIONS_BY_ROLE = {
    "contract": {"user_note", "orchestrator_note", "request", "brief", "dossier", "lessons", "reviewer"},
    "red": {"user_note", "orchestrator_note", "request", "brief", "contract", "dossier", "lessons", "reviewer",
            "hidden_dir"},
    "green": {"user_note", "orchestrator_note", "request", "brief", "contract", "dossier", "rounds", "lessons",
              "visible", "hidden_crit", "resolve", "findings"},
    "review": {"user_note", "orchestrator_note", "request", "brief", "contract", "dossier", "rounds", "lessons",
               "reviewer", "visible", "hidden_test", "diff", "checklist"},
    "acceptance": {"user_note", "orchestrator_note", "request", "contract", "visible", "hidden_crit", "changed",
                   "output"},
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
        "orchestrator_notes": [{"text": mk("orchestrator_note"), "external": 0},
                               {"text": mk("external_note"), "external": 1}],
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
        "resolve": mk("resolve"),
        "findings": [{"id": "F1", "blocks": True, "criterion": "K1", "text": mk("findings"),
                      "hidden": mk("hidden_source")}],
        "dispute": [{"finding": "F1", "dispute": mk("dispute"), "evidence": "e"}],
        "claim": {"claim": mk("claim"), "evidence": "e", "forge": mk("forge")},
        "hidden_source": mk("hidden_source"), "hidden_dir": mk("hidden_dir"),
    }
    d.update(over)
    return d


MARKERS = set().union(*SECTIONS_BY_ROLE.values()) - {"checklist"}
HEADINGS = ["USER NOTES", "ORCHESTRATOR NOTES", "REQUEST", "BRIEF", "CONTRACT",
            "DOSSIER: DECISIONS, RULED OUT, OPEN QUESTIONS", "DOSSIER: ROUNDS", "LESSONS.MD (ACCEPTED)",
            "REVIEWER.MD (ACCEPTED)", "VISIBLE TEST RESULTS", "HIDDEN RESULTS PER TEST",
            "HIDDEN RESULTS PER CRITERION", "DIFF",
            "CHANGED FILES AND CONTRACT COMMAND OUTPUT", "RESOLVE: MERGE CONFLICTS WITH THE NEWEST BASE",
            "FINDINGS TO ADDRESS", "ANTI-GAMING CHECKLIST",
            "FINDING, DISPUTE AND EVIDENCE", "CLAIM, EVIDENCE AND FORGE CONTEXT", "HIDDEN DIR"]
HEADING_MARKERS = dict(zip(HEADINGS, [{"user_note"}, {"orchestrator_note"}, {"request"}, {"brief"}, {"contract"},
                                      {"dossier"}, {"rounds"}, {"lessons"}, {"reviewer"}, {"visible"}, {"hidden_test"},
                                      {"hidden_crit"}, {"diff"}, {"changed", "output"}, {"resolve"}, {"findings"},
                                      {"checklist"}, {"dispute"}, {"claim", "forge"}, {"hidden_dir"}]))
RESOLVE_HEAD = "RESOLVE: MERGE CONFLICTS WITH THE NEWEST BASE"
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
                p = self.prompt(role, user_notes=[], orchestrator_notes=[], rounds=[], dossier={})
                if "orchestrator_note" in SECTIONS_BY_ROLE[role]:
                    self.assertIn("\n## ORCHESTRATOR NOTES\n(none)", p)
                got =[ln[3:] for ln in p.splitlines() if ln.startswith("## ") and ln[3:].isupper()]
                self.assertEqual(got, [h for h in HEADINGS if HEADING_MARKERS[h] & SECTIONS_BY_ROLE[role]])
                self.assertLess(p.index(self.ork.role_text(role)), p.index("## " + got[0]))

    def test_empty_inputs_render_none(self):
        p = self.ork.build_prompt("judge", {"loop": 1, "unit": 1}, 60000)
        self.assertIn("## CONTRACT\n(none)\n\n## FINDING, DISPUTE AND EVIDENCE\n(none)", p)

    def test_resolve_only_for_green_with_something_to_resolve(self):
        self.assertIn(RESOLVE_HEAD, self.prompt("green"))
        for empty in (None, ""):
            self.assertNotIn("RESOLVE:", self.prompt("green", resolve=empty))
        self.assertNotIn("RESOLVE:", self.ork.build_prompt("green", {"loop": 1, "unit": 1}, 60000))
        for role in STEMS:
            if role != "green":
                with self.subTest(role=role):
                    self.assertNotIn("RESOLVE:", self.prompt(role))

    def test_coverage_rule_only_when_tdd_off(self):
        self.assertNotIn("Coverage rule (TDD is off, T9)", self.prompt("review"))
        self.assertIn("Coverage rule (TDD is off, T9)", self.prompt("review", tdd=False))
        self.assertNotIn("Coverage rule (TDD is off, T9)", self.prompt("green", tdd=False))


class Issue122EditWriteRule(unittest.TestCase):
    HEAD = "**Write files with Edit and Write.**"
    PHRASES = (HEAD, "Read-only file system", "is not a reason to report `blocked`")
    FIRST = {"green": 7, "red": 11}
    EXTRA = {"green": 2, "red": 1}

    @classmethod
    def setUpClass(cls):
        cls.ork = load_ork()

    def split(self, role):
        t = self.ork.role_text(role)
        i = t.index(f"\n## {role}\n")
        return t[:i], t[i:]

    def test_rule_in_role_section_not_in_common(self):
        for role in ("green", "red"):
            before, after = self.split(role)
            for phrase in self.PHRASES:
                with self.subTest(role=role, phrase=phrase):
                    self.assertIn(phrase, after)
                    self.assertNotIn(phrase, before)

    def test_built_prompt_carries_rule(self):
        for role in ("green", "red"):
            p = self.ork.build_prompt(role, all_inputs(), 60000)
            for phrase in self.PHRASES:
                with self.subTest(role=role, phrase=phrase):
                    self.assertIn(phrase, p)

    def test_read_only_roles_do_not_get_rule(self):
        for role in ("review", "acceptance", "judge", "contract", "claim-verify", "distill"):
            with self.subTest(role=role):
                p = self.ork.build_prompt(role, all_inputs(), 60000)
                self.assertNotIn("Write files with Edit and Write", p)

    def test_items_numbered_without_gaps(self):
        for role, n in self.FIRST.items():
            _, after = self.split(role)
            items = [ln for ln in after.splitlines() if ln.split(". ", 1)[0].isdigit() and ". " in ln]
            nums = [int(ln.split(".", 1)[0]) for ln in items]
            with self.subTest(role=role):
                self.assertEqual(nums, list(range(1, len(nums) + 1)))
                self.assertTrue(items[n - 1].startswith(f"{n}. {self.HEAD}"))
                k = n + self.EXTRA.get(role, 0)
                self.assertTrue(items[k].startswith(f"{k + 1}. Status"))
                self.assertTrue(items[k + 1].startswith(f"{k + 2}. notes[]"))
                self.assertEqual(len(items), k + 2)


class Issue202UncheckableCriteria(unittest.TestCase):
    HEADS = {
        "contract": "**Only checkable criteria.**",
        "acceptance": "**Commit and PR text are ork's.**",
        "review": "**This change's own commit, PR and merge text are ork's;**",
    }
    PHRASES = {
        "contract": (
            "**Only checkable criteria.**",
            "this change's own commit message",
            "ork's to satisfy at land time",
            "checked like any other criterion",
        ),
        "acceptance": (
            "**Commit and PR text are ork's.**",
            "ork owns commit and PR text",
            "Never answer `cannot tell` for it",
            "does not make `request_met`",
            "checked like any other criterion",
        ),
        "review": (
            "**This change's own commit, PR and merge text are ork's;**",
            "never blocks",
        ),
    }
    POSITION = {"contract": (4, 10), "acceptance": (5, 8), "review": (6, 11)}

    @classmethod
    def setUpClass(cls):
        cls.ork = load_ork()

    def split(self, role):
        t = self.ork.role_text(role)
        i = t.index(f"\n## {role}\n")
        return t[:i], t[i:]

    def test_rule_in_role_section_not_in_common(self):
        for role, phrases in self.PHRASES.items():
            before, after = self.split(role)
            for phrase in phrases:
                with self.subTest(role=role, phrase=phrase):
                    self.assertIn(phrase, after)
                    self.assertNotIn(phrase, before)

    def test_built_prompt_carries_own_heading(self):
        for role, head in self.HEADS.items():
            p = self.ork.build_prompt(role, all_inputs(), 60000)
            with self.subTest(role=role):
                self.assertIn(head, p)

    def test_other_roles_do_not_get_headings(self):
        for role in ("red", "green", "judge", "claim-verify", "distill"):
            p = self.ork.build_prompt(role, all_inputs(), 60000)
            for owner, head in self.HEADS.items():
                with self.subTest(role=role, heading=owner):
                    self.assertNotIn(head, p)

    def test_items_numbered_without_gaps(self):
        for role, (n, total) in self.POSITION.items():
            _, after = self.split(role)
            items = [ln for ln in after.splitlines() if ln.split(". ", 1)[0].isdigit() and ". " in ln]
            nums = [int(ln.split(".", 1)[0]) for ln in items]
            with self.subTest(role=role):
                self.assertEqual(nums, list(range(1, len(nums) + 1)))
                self.assertEqual(len(items), total)
                self.assertTrue(items[n - 1].startswith(f"{n}. {self.HEADS[role]}"))
                self.assertTrue(items[total - 1 - (role != "acceptance")].startswith(f"{total - (role != 'acceptance')}. Status"))
                if role != "acceptance":
                    self.assertTrue(items[total - 1].startswith(f"{total}. notes[]"))


def rounds(n, size=1000):
    return [f"round {i} first line\n" + f"body of round {i} " * (size // 16) for i in range(n)]


def tokens(text):
    return len(text) / 3.5


class ContextBudget(unittest.TestCase):
    """V-M5, V-M5b: prompts stay within loop.context_budget by M5's trimming order; no agent call."""

    @classmethod
    def setUpClass(cls):
        cls.ork = load_ork()

    def test_forty_rounds_budget_10k(self):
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
        self.assertGreater(tokens(p) + tokens(rs[full[0] - 1]), 10000)

    def test_rounds_untouched_when_they_fit(self):
        rs = rounds(3)
        p = self.ork.build_prompt("review", {"loop": 1, "unit": 1, "rounds": rs}, 60000)
        self.assertTrue(all(r in p for r in rs))
        self.assertNotIn("shortened", p)

    def test_big_diff_becomes_stat(self):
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

    def test_huge_output_keeps_head_and_tail(self):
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

    def test_brief_over_half_budget_refused(self):
        self.ork.loop_brief_check("b" * 35_000, 20000)
        with self.assertRaises(self.ork.Refused):
            self.ork.loop_brief_check("b" * 35_004, 20000)


ROUND_ENV = {"HOME", "PATH", "LANG", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB",
             "CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_DISABLE_CLAUDE_MDS", "CLAUDE_CODE_TMPDIR", "ORK_ROUND",
             "ORK_ROUND_STATE", "ORK_STATE", "TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache"}
SHELL_ADDS = {"PWD", "OLDPWD", "SHLVL", "_"}
LEAK = "LEAK-MARKER-5c1e"


def result(structured, usd=0.25, **over):
    d = {"type": "result", "subtype": "success", "is_error": False, "structured_output": structured,
         "total_cost_usd": usd, "usage": {"input_tokens": 100, "output_tokens": 20}, "session_id": "x"}
    d.update(over)
    return d


class Rounds(LoopJob):
    """Rounds in SIM: `ork loop runner --once` launches them through the systemd-run, timeout and claude
    doubles, on the fake clock."""

    def setUp(self):
        super().setUp()
        self.env.update(ORK_CLOCK=os.path.join(self.fake, "clock"), ORK_SESSIONS=os.path.join(self.d, "sess"),
                        LEAK_MARKER=LEAK)
        self.set_clock(1_000_000)
        self.token = os.path.join(self.home, ".config", "orkestra", "agent-token")
        os.makedirs(os.path.dirname(self.token))
        with open(self.token, "w") as f:
            f.write("tok-123\n")
        for k, v in (("loop.max_heavy", "none"), ("admission.max_starts_per_tick", "100"), ("admission.min_disk_gb", "0"),
                     ("admission.reserve_gb", "0")):
            self.sql("INSERT INTO config VALUES(?,?,'sim')", k, v)
        roles = ("contract", "red", "green", "review", "acceptance", "judge", "distill")
        self.orks(["plan-set", "j", "--repo", self.repo], ["config-set", "loop.auth_token_file", self.token],
                  ["config-set", "loop.timeout_bin", self.bin("fake_timeout.py")],
                  *(["config-set", f"loop.{role}.cmd", self.bin("claude")] for role in roles))

    def start(self, n=1, phase=None, *sets):
        """`ork loop start`, then the loop put in phase (default contract: past its start step, which needs a
        preflight; tests of the start step pass phase "start")."""
        lid = int(self.ork("loop", "start", "j", str(n), *sets).strip()[1:])
        self.sql("UPDATE loops SET phase=? WHERE id=?", phase or "contract", lid)
        return lid

    PROFILE_CFG = """import sys, json
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import check
c = ork.db()
try:
    print(json.dumps(check.profile_cfg(c)))
finally:
    c.close()
"""
    _profile = None, None

    def cli_identity(self):
        """The agent CLI identity gate() compares against, as of now (it follows loop.<role>.cmd and step_path). ork
        is asked for the profile only when a config row changed; the CLI files are looked at each time."""
        rows, scripts = self.sql("SELECT key, value FROM config ORDER BY key"), os.path.dirname(ORK)
        if self._profile[0] != rows:
            p = orkfork.run([scripts], self.env, code=self.PROFILE_CFG)
            self.assertEqual(p.returncode, 0, p.stderr)
            self._profile = rows, json.loads(p.stdout)
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        from orkloop import check
        with mock.patch.dict(os.environ, HOME=self.env["HOME"]):
            return check.cli_identity(self._profile[1])

    def seed_check(self):
        """A passing STATE/runner-check.json for the CLI identity of this moment: the runner gate is closed
        with no check recorded (design §7.5, #91). A file a test wrote itself, or a real --check produced, stays."""
        path = os.path.join(self.env["ORK_STATE"], "runner-check.json")
        try:
            with open(path) as f:
                if f.read() != getattr(self, "_seeded_check", None):
                    return
        except FileNotFoundError:
            pass
        text = json.dumps({"ok": True, "failed": [], "cli": self.cli_identity(), "enableWeakerNestedSandbox": False})
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        self._seeded_check = text

    def tick(self):
        self.seed_check()
        before = {unit for unit, _ in self._open_rounds()}
        out = self.ork("loop", "runner", "--once")
        self._await_launches(before)
        return out

    def show(self, lid=1):
        return json.loads(self.ork("loop", "show", f"L{lid}", "--json"))

    def udir(self, lid, seq):
        return os.path.join(self.env["ORK_STATE"], "loops", f"L{lid}", f"u{seq}")

    def wait_rc(self, lid, seq):
        rc = os.path.join(self.udir(lid, seq), "rc")
        self.until(lambda: read_file(rc).endswith("\n"), f"L{lid} u{seq} rc")

    def round(self, lid, seq):
        """Wait for the unit's rc, then tick: collect it (and start what comes next)."""
        self.wait_rc(lid, seq)
        return self.tick()

    def active(self, unit):
        return self.until(lambda: self.state("units.json").get(unit, {}).get("ActiveState") == "active",
                          f"{unit} active")

    def edit_units(self, fn):
        import fcntl
        with open(os.path.join(self.fake, ".units.json.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            units = self.state("units.json")
            fn(units)
            self.put("units.json", units)

    def loop_row(self, lid=1):
        [r] = self.sql("SELECT phase, state, park_reason, total_rounds, usd, tokens FROM loops WHERE id=?", lid)
        return r

    def cli_argv(self, cmd):
        """The CLI argv of a round sandbox command `sh -c <read fd 3 into CLAUDE_CODE_OAUTH_TOKEN> sh CLI...`,
        or None when cmd is not one."""
        if cmd[:2] != ["sh", "-c"] or cmd[3:4] != ["sh"] or "CLAUDE_CODE_OAUTH_TOKEN <&3" not in cmd[2]:
            return None
        return cmd[4:]

    def wrapper_env(self, call):
        cmd = call["command"]
        self.assertEqual(cmd[:2], ["env", "-i"])
        end = cmd.index("sh")
        return dict(x.split("=", 1) for x in cmd[2:end]), cmd[end:]


class Issue175TimeoutDiagnostics(Rounds):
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
        with mock.patch.object(sys.modules[Sim.__module__], "WAIT", 0.3), contextlib.redirect_stderr(err):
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
        with mock.patch.object(Sim, "diagnose", side_effect=RuntimeError("boom")):
            msg, text = self.hanging_timeout()
        self.assertIn("timed out waiting for L1 u1 rc", msg)
        self.assertIn("RuntimeError", text)

    def test_success_path_writes_nothing(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(Sim, "diagnose") as d:
            self.assertEqual(self.until(lambda: 7, "x"), 7)
        d.assert_not_called()
        self.assertEqual(err.getvalue(), "")


class Issue175StartRace(Rounds):
    """#175 step 2: advance() and set_clock() wait until the fake claude of every active round unit has read
    its start time, so a scenario sleep measured from that start is always reached by a later advance."""

    CONTRACT = {"status": "done", "criteria": [], "deps": []}

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(sys.modules[Sim.__module__], "WAIT", 8)
        patch.start()
        self.addCleanup(patch.stop)

    def session_of(self, unit):
        last = [c for c in self.calls("systemd_run") if c.get("unit") == unit][-1]
        cmd = last["command"]
        return cmd[cmd.index("--session-id") + 1]

    def test_advance_waits_for_a_slow_fake_to_read_its_start(self):
        self.start(1, None, "--set", "loop.tdd=off")
        self.put("claude-predelay.json", 1.0)
        self.scenario("contract", [{"sleep": 30, "out": result(self.CONTRACT)}])
        self.tick()
        self.advance(30)
        [call] = [c for c in self.calls("claude") if c.get("role") == "contract"]
        self.assertEqual(call["session"], self.session_of("ork-L1-u1"))
        self.round(1, 1)
        self.assertEqual(self.show()["units"][0]["outcome"], "ok")

    def test_a_dead_unit_does_not_block_advance(self):
        self.start(1, None, "--set", "loop.tdd=off")
        self.put("claude-predelay.json", 5.0)
        self.scenario("contract", [{"sleep": 30, "out": result(self.CONTRACT)}])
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


class UnitLaunch(Rounds):
    """V-B3 (rounds), V-L2 (launch): systemd-run argv, the wrapper, the exact round environment, D and C."""

    def test_contract_round(self):
        with open("/proc/self/cgroup") as f:
            peak_dir = self.env["ORK_CGROUP_ROOT"] + f.read().split(":", 2)[2].strip()
        os.makedirs(peak_dir, exist_ok=True)
        with open(os.path.join(peak_dir, "memory.peak"), "w") as f:
            f.write("123456\n")
        self.assertEqual(self.start(), 1)
        self.scenario("contract", [{"out": result({"status": "done", "criteria": [], "deps": []})}])
        self.tick()
        self.wait_rc(1, 1)
        [s] = self.calls("systemd_run")
        self.assertEqual(s["argv"][:6], ["--user", "--scope", "--slice=ork.slice", "--unit=ork-L1-u1", "-p",
                                         f"RuntimeMaxSec={120 * 60 + 60}"])
        env, rest = self.wrapper_env(s)
        self.assertEqual(set(env), ROUND_ENV)
        D, C = self.udir(1, 1), os.path.join(self.d, "sess", "L1", "u1")
        cache = os.path.join(self.cache_root(), "L1", "u1")
        self.assertEqual((env["HOME"], env["CLAUDE_CONFIG_DIR"]), (self.home, C))
        self.assertEqual((env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"], env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"],
                          env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"]), ("1", "1", "1"))
        self.assertEqual(env["ORK_STATE"], env["ORK_ROUND_STATE"])
        for k in ("TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache", "CLAUDE_CODE_TMPDIR"):
            self.assertTrue(env[k].startswith(cache + os.sep), (k, env[k]))
        self.assertEqual(rest[:2], ["sh", "-c"])
        self.assertIn("ulimit -c 0", rest[2])
        self.assertEqual(rest[3:8], ["sh", D, self.repo, self.bin("fake_timeout.py"), str(120 * 60)])
        self.assertEqual((rest[8:10], rest[11:13]), (["sh", "-c"], ["sh", self.token]))
        self.assertIn('exec 3<"$1"', rest[10])
        self.assertEqual(rest[13], self.bin("fake_bwrap.py"))
        self.assertEqual(self.cli_argv(rest[rest.index("--") + 1:])[0], self.bin("claude"))
        [c] = self.calls("claude")
        self.assertEqual((c["role"], c["violations"], c["cwd"]), ("contract", [], self.repo))
        self.assertEqual({k: v for k, v in c["env"].items() if k not in SHELL_ADDS},
                         dict(env, CLAUDE_CODE_OAUTH_TOKEN="tok-123"))
        self.assertNotIn(LEAK, json.dumps(self.calls("claude") + self.calls("timeout")))
        self.assertNotIn(LEAK, json.dumps(s["command"]))
        a = c["argv"]
        self.assertEqual(a[a.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(a[a.index("--settings") + 1], os.path.join(C, "settings.json"))
        self.assertNotIn("--add-dir", a)
        with open(os.path.join(C, "settings.json")) as f:
            settings = json.load(f)
        self.assertEqual(settings["sandbox"]["filesystem"]["allowWrite"], [cache])
        self.assertIn(f"Write(/{self.repo}/**)", settings["permissions"]["deny"])
        self.assertEqual(sorted(os.listdir(D)), ["err.log", "out.json", "peak", "prompt.txt", "rc", "systemd-run.err"])
        self.assertTrue(c["prompt"].startswith("RULES: orkestra-loop-v1 · ROLE contract · LOOP L1 · UNIT u1\n"))
        with open(os.path.join(D, "prompt.txt")) as f:
            self.assertEqual(f.read(), c["prompt"])
        self.tick()
        u = self.show()["units"][0]
        self.assertEqual((u["seq"], u["kind"], u["role"], u["model"], u["session"], u["config_dir"], u["peak_bytes"],
                          u["outcome"]), (1, "round", "contract", "opus", c["session"], C, 123456, "ok"))

    def test_red_round_caches_under_hidden(self):
        self.start(1, "red", "--set", "loop.tdd=on")
        self.tick()
        self.wait_rc(1, 1)
        env, _ = self.wrapper_env(self.calls("systemd_run")[0])
        self.assertEqual(set(env), ROUND_ENV)
        tmp = os.path.join(self.hidden_root(), "L1", ".tmp")
        for k in ("TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache", "CLAUDE_CODE_TMPDIR"):
            self.assertTrue(env[k].startswith(tmp + os.sep), (k, env[k]))
        a = self.calls("claude")[0]["argv"]
        self.assertEqual(a[a.index("--permission-mode") + 1], "acceptEdits")
        self.assertEqual(a[a.index("--add-dir") + 1], os.path.dirname(tmp))
        self.assertEqual(stat_mode(os.path.dirname(tmp)), 0o700)

    def test_start_refuses_a_second_live_loop(self):
        self.start()
        self.ork("loop", "start", "j", "1", code=3)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loops"), [(1,)])
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))

    def test_parallel_caps_open_units(self):
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.ork("config-set", "loop.parallel", "1")
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.start(2)
        self.tick()
        self.active("ork-L1-u1")
        self.tick()
        self.assertEqual([c["unit"] for c in self.calls("systemd_run")], ["ork-L1-u1"])


def read_file(p):
    try:
        with open(p) as f:
            return f.read()
    except FileNotFoundError:
        return ""


def stat_mode(p):
    import stat
    return stat.S_IMODE(os.stat(p).st_mode)


class UnitCollect(Rounds):
    """V-Q3b, V-L2 (rounds), V-L4: collect a finished unit, advance the loop, retry an invalid result once."""

    def test_runner_killed_unit_finishes(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"sleep": 30, "out": result({"status": "done", "summary": "s", "disputes": []},
                                                            usd=0.5)}])
        self.tick()
        self.active("ork-L1-u1")
        self.until(lambda: self.calls("claude"), "green started")
        self.assertFalse(os.path.exists(os.path.join(self.udir(1, 1), "rc")))
        self.advance(30)
        self.round(1, 1)
        [u] = self.show()["units"]
        self.assertEqual((u["outcome"], u["usd"], u["tokens"]), ("ok", 0.5, 120))
        self.assertEqual(self.loop_row(), ("verify", "running", None, 1, 0.5, 120))
        self.assertEqual(len(self.calls("claude")), 1)
        self.assertTrue(os.path.exists(os.path.join(self.udir(1, 1), "out.json")))
        self.assertEqual(run("git", "-C", self.repo, "status", "--porcelain"), "")
        self.tick()
        self.assertEqual(len(self.calls("systemd_run")), 1)

    def test_every_round_a_new_session(self):
        self.start(1, None, "--set", "loop.tdd=off")
        self.scenario("contract", [{"out": result({"status": "done", "criteria": [
            {"id": "K1", "text": "t", "proof": "test", "how": "h", "generatable": False}], "deps": []})}])
        self.scenario("green", [{"out": result({"status": "blocked", "summary": "stuck", "disputes": []})},
                                {"out": result({"status": "done", "summary": "s", "disputes": []})}])
        self.tick()
        self.round(1, 1)
        self.round(1, 2)
        self.round(1, 3)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(1,)])
        calls, units = self.calls("claude"), self.show()["units"]
        self.assertEqual([c["role"] for c in calls], ["contract", "green", "green"])
        self.assertEqual([u["session"] for u in units], [c["session"] for c in calls])
        self.assertEqual(len({c["session"] for c in calls}), 3)
        self.assertEqual([u["config_dir"] for u in units], [c["env"]["CLAUDE_CONFIG_DIR"] for c in calls])
        self.assertEqual(len({u["config_dir"] for u in units}), 3)
        for c, u in zip(calls, units):
            self.assertEqual(c["violations"], [])
            self.assertTrue(os.path.isfile(os.path.join(u["config_dir"], "settings.json")))
        self.assertIn("K1 [test] t (how: h)", calls[1]["prompt"])

    def review(self, steps):
        self.start(1, "review", "--set", "loop.tdd=on")
        self.scenario("review", steps)
        self.tick()

    def test_invalid_then_valid(self):
        self.review([{"out": result({"status": "done", "findings": [], "gaming_check": []})},
                     {"out": result({"status": "done", "verdict": "pass", "findings": [], "gaming_check": []})}])
        self.round(1, 1)
        u1, u2 = self.show()["units"]
        self.assertEqual((u1["outcome"], u2["outcome"]), ("invalid", None))
        self.assertEqual(self.sql("SELECT retry_of FROM loop_units WHERE seq=2"), [(1,)])
        self.round(1, 2)
        self.until(lambda: len(self.calls("claude")) == 3, "acceptance started")
        p1, p2 = [c["prompt"] for c in self.calls("claude") if c["role"] == "review"]
        self.assertNotIn("VALIDATION ERRORS", p1)
        self.assertIn("## VALIDATION ERRORS (L4)", p2)
        self.assertIn("$: missing required field 'verdict'", p2)
        self.assertEqual(self.show()["units"][1]["outcome"], "ok")
        self.assertEqual(self.loop_row()[:2], ("acceptance", "running"))

    def test_invalid_twice_parks(self):
        bad = {"out": result({"status": "blocked"})}
        self.review([bad, bad])
        self.round(1, 1)
        self.round(1, 2)
        self.assertEqual(self.loop_row()[:3], ("review", "parked", "invalid-twice"))
        self.tick()
        self.assertEqual(len(self.show()["units"]), 2)

    def test_budget_hit_is_not_a_validation_retry(self):
        hit = {"out": {"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "total_cost_usd": 5}}
        self.review([hit, hit])
        self.round(1, 1)
        self.assertEqual(self.show()["units"][0]["outcome"], "budget-hit")
        self.round(1, 2)
        self.assertNotIn("VALIDATION ERRORS", self.calls("claude")[1]["prompt"])
        self.assertEqual(self.loop_row()[:3], ("review", "parked", "budget-hit-twice"))


class Classify(Rounds):
    """Design §4's table (unit) and V-S3: policy and no-sandbox park without a retry."""

    def test_table(self):
        ork = load_ork()
        ok = json.dumps(result({"status": "done"}))
        rows = [
            (ok, "", 0, "ok"),
            ("noise\n" + ok + "\n", "", 0, "ok"),
            (json.dumps({"subtype": "error_max_budget_usd", "is_error": True}), "", 1, "budget-hit"),
            (json.dumps({"is_error": True, "api_error_status": 429}), "", 1, "provider-limit"),
            (json.dumps({"is_error": True, "api_error_status": 529}), "", 1, "provider-limit"),
            (json.dumps({"is_error": True, "terminal_reason": "usage limit reached"}), "", 1, "provider-limit"),
            (json.dumps({"is_error": True, "safety_stops": ["cyber"]}), "", 1, "policy"),
            (json.dumps({"is_error": True, "stop_reason": "refusal"}), "", 1, "policy"),
            (json.dumps({"is_error": True, "terminal_reason": "usage policy violation"}), "", 1, "policy"),
            (json.dumps({"is_error": True, "terminal_reason": "usage limit reached"}), "", 1, "provider-limit"),
            (json.dumps({"is_error": True, "terminal_reason": "blocked by content policy"}), "", 1, "policy"),
            ("garbage " + json.dumps({"is_error": True, "safety_stops": ["x"]}) + " trailing", "", 1, "policy"),
            ("", "Error: sandbox required but unavailable: bwrap not found\n", 1, "no-sandbox"),
            (json.dumps({"is_error": True, "result": "Error: sandbox required but unavailable: bwrap not found"}), "",
             1, "no-sandbox"),
            (json.dumps({"is_error": True, "result": "boom"}), "", 1, "failed"),
            (json.dumps({"subtype": "success"}), "", 0, "failed"),
            ("not json", "", 0, "failed"),
            ("", "", 124, "timeout"),
            (ok, "", 137, "timeout"),
        ]
        for out, err, rc, want in rows:
            with self.subTest(out=out, err=err, rc=rc):
                self.assertEqual(ork.classify_round(out, err, rc)[0], want)

    def test_policy_and_no_sandbox_park(self):
        cases = [
            ("policy", {"out": {"type": "result", "is_error": True, "safety_stops": ["cyber"]}}),
            ("policy", {"out": {"type": "result", "is_error": True, "stop_reason": "refusal"}}),
            ("policy", {"out": {"type": "result", "is_error": True, "terminal_reason": "refused by content policy"}}),
            ("policy", {"out": "partial line\n" + json.dumps({"is_error": True, "safety_stops": ["x"]}) + "\nEOF"}),
            ("no-sandbox", {"sh": "echo 'bwrap: setting up uid map: Permission denied'", "out": "", "rc": 1}),
            ("no-sandbox", {"out": "error}\n" + json.dumps({
                "is_error": True, "result": "Error: sandbox required but unavailable: bwrap not found"}) + "\n}",
                            "rc": 1}),
        ]
        self.scenario("contract", [step for _, step in cases])
        for n, (reason, _) in enumerate(cases, 1):
            with self.subTest(n=n, reason=reason):
                if n > 1:
                    self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
                lid = self.start(n)
                self.tick()
                self.round(lid, 1)
                self.assertEqual(self.loop_row(lid)[:3], ("contract", "parked", reason))
                self.assertEqual([u["outcome"] for u in self.show(lid)["units"]], [reason])
                self.tick()
                self.assertEqual(len(self.show(lid)["units"]), 1)
        self.assertEqual(len(self.calls("claude")), len(cases))
        self.assertNotIn("VALIDATION ERRORS", json.dumps(self.calls("claude")))


class Issue73NoSandboxWording(Rounds):
    """#73: no-sandbox only for the CLI's fatal sandbox-unavailable wording and ork's outer bwrap failing to start
    (a stderr line starting "bwrap: "); a round that merely mentions sandbox next to failed is failed and retried."""

    FATAL = [
        "Error: sandbox required but unavailable: bwrap not found",
        "sandbox unavailable detail: no bwrap",
        "The sandbox cannot run on this machine yet: missing bwrap",
        "ERROR: Sandbox Required But Unavailable: x",
    ]
    STDERR_ONLY = ["Sandbox needs bwrap. Set sandbox.failIfUnavailable=false to allow unsandboxed execution."]

    @staticmethod
    def err_result(text):
        return json.dumps({"is_error": True, "result": text})

    def test_fatal_wording_is_no_sandbox(self):
        ork = load_ork()
        rows = [("", "Error: sandbox required but unavailable: bwrap not found\n"),
                (self.err_result("Error: sandbox required but unavailable: bwrap not found"), ""),
                ("", "bwrap: setting up uid map: Permission denied\n"),
                ("", "noise\nbwrap: setting up uid map: Permission denied\n")]
        for text in self.FATAL:
            rows += [("", text + "\n"), (self.err_result(text), "")]
        rows += [("", text + "\n") for text in self.STDERR_ONLY]
        for out, err in rows:
            with self.subTest(out=out, err=err):
                got = ork.classify_round(out, err, 1)
                self.assertEqual(len(got), 3)
                self.assertEqual(got[0], "no-sandbox")
                self.assertIsInstance(got[2], str)
                self.assertTrue(got[2])

    def test_mentions_are_failed(self):
        ork = load_ork()
        rows = [(self.err_result("tests/test_sandbox.py::test_x FAILED"), ""),
                (self.err_result("the sandbox test failed"), ""),
                ("", "[Sandbox] cannot look into /x, so sandboxed commands cannot write there\n"),
                (self.err_result("boom"), "[Sandbox] cannot look into /x, so sandboxed commands cannot write there\n"),
                ("", "[Sandbox] cannot resolve the deny rule for /y\n"),
                (self.err_result("boom"), "[Sandbox] cannot resolve the deny rule for /y\n"),
                ("", "test_sandbox ... unable to connect\n"),
                (self.err_result("boom"), "test_sandbox ... unable to connect\n"),
                ("", "the sandbox failed to start: bwrap: setting up uid map\n"),
                (self.err_result("bwrap: setting up uid map: Permission denied"), "")]
        for out, err in rows:
            with self.subTest(out=out, err=err):
                self.assertEqual(ork.classify_round(out, err, 1)[0], "failed")

    def test_sandbox_test_failure_is_retried(self):
        lid = self.start()
        self.scenario("contract", [
            {"out": {"type": "result", "is_error": True, "result": "tests/test_sandbox.py::test_x FAILED"}, "rc": 1},
            {"out": result({"status": "done", "criteria": [], "deps": []})}])
        self.tick()
        self.round(lid, 1)
        self.assertEqual(self.show(lid)["units"][0]["outcome"], "failed")
        self.assertNotEqual(self.loop_row(lid)[2], "no-sandbox")
        self.round(lid, 2)
        self.assertEqual(len([c for c in self.calls("claude") if c.get("role") == "contract"]), 2)
        self.assertNotEqual(self.loop_row(lid)[2], "no-sandbox")


class Issue300NoSandboxQuote(Rounds):
    """#300: the fatal sandbox wording counts anywhere in stderr and terminal_reason, but in the result text only at
    the start of a line, so a round that quotes it inside a sentence is failed and retried, not parked."""

    QUOTED = [
        'I traced it: the CLI prints "sandbox required but unavailable" when bwrap is missing; tests fail',
        "Fixed the regex. The CLI prints `Error: sandbox required but unavailable: bwrap not found` on stderr.",
        "Note: sandbox.failIfUnavailable=false to allow unsandboxed execution is only a hint",
        "Summary\n- the round quoted 'The sandbox cannot run on this machine yet: x' from the docs\n- tests fail",
        "two failures:\n  1. test_x: sandbox unavailable detail: is not parsed\nexit 1",
        "Errors: sandbox required but unavailable was quoted here",
        "Sandbox needs bwrap. Set sandbox.failIfUnavailable=false to allow unsandboxed execution.",
        "Seen:\n- Error: sandbox required but unavailable: bwrap not found",
        "Seen:\n> Error: sandbox required but unavailable: bwrap not found",
    ]

    @staticmethod
    def err_result(text, **over):
        return json.dumps(dict({"is_error": True, "result": text}, **over))

    def test_quoted_phrase_in_result_is_failed(self):
        ork = load_ork()
        for text in self.QUOTED:
            for err in ("", "warning: noise\n"):
                with self.subTest(text=text, err=err):
                    self.assertEqual(ork.classify_round(self.err_result(text), err, 1)[0], "failed")

    def test_phrase_at_line_start_in_result_is_no_sandbox(self):
        ork = load_ork()
        for text in ["Error: sandbox required but unavailable: bwrap not found",
                     "noise\nError: sandbox required but unavailable: bwrap not found\nmore",
                     "  sandbox required but unavailable: bwrap not found",
                     "ERROR: Sandbox Required But Unavailable: x",
                     "error:sandbox unavailable detail: no bwrap",
                     "first line\nThe sandbox cannot run on this machine yet: missing bwrap"]:
            with self.subTest(text=text):
                got = ork.classify_round(self.err_result(text), "", 1)
                self.assertEqual(got[0], "no-sandbox")
                self.assertIsInstance(got[2], str)
                self.assertTrue(got[2].strip())

    def test_stderr_and_terminal_reason_match_anywhere(self):
        ork = load_ork()
        rows = [(self.err_result(self.QUOTED[0]), "warning: x\nError: sandbox required but unavailable: no socat\n"),
                ("", "warning: x\nsandbox: the sandbox cannot run on this machine yet: missing bwrap\n"),
                ("", "Sandbox needs bwrap. Set sandbox.failIfUnavailable=false to allow unsandboxed execution.\n"),
                (self.err_result("boom", terminal_reason="startup: sandbox required but unavailable"), "")]
        for out, err in rows:
            with self.subTest(out=out, err=err):
                self.assertEqual(ork.classify_round(out, err, 1)[0], "no-sandbox")

    def test_quoting_round_is_retried(self):
        lid = self.start()
        self.scenario("contract", [
            {"out": {"type": "result", "is_error": True, "result": self.QUOTED[0]}, "rc": 1},
            {"out": result({"status": "done", "criteria": [], "deps": []})}])
        self.tick()
        self.round(lid, 1)
        self.assertEqual(self.show(lid)["units"][0]["outcome"], "failed")
        self.assertNotEqual(self.loop_row(lid)[1], "parked")
        self.round(lid, 2)
        self.assertEqual(len([c for c in self.calls("claude") if c.get("role") == "contract"]), 2)
        self.assertEqual([u["outcome"] for u in self.show(lid)["units"]][:2], ["failed", "ok"])
        self.assertNotEqual(self.loop_row(lid)[2], "no-sandbox")


class Issue116WaitingJob(Rounds):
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
        load_ork()
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        c.row_factory = sqlite3.Row
        c.execute("UPDATE loop_units SET kind='step', role='commit', outcome='lost', error='first' WHERE seq=1")
        c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome, error, retry_of)"
                  " SELECT loop, 2, 'step', 'commit', phase, 'ork-L1-u2', dir, started, 'lost',"
                  " 'no rc and the scope is gone', id FROM loop_units WHERE seq=1")
        c.commit()
        u = c.execute("SELECT * FROM loop_units WHERE seq=2").fetchone()
        sys.modules["orkloop.steps"].step_after(c, 1, u, "lost", None)
        c.commit()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='parked' ORDER BY rowid DESC LIMIT 1")
        self.assertTrue(detail.startswith("lost-twice: u2 commit: no rc and the scope is gone"), detail)
        c.close()


class Issue397StartJobWaits(Rounds):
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
        load_ork()
        return sys.modules["orkloop.units"], sys.modules["orkloop.places"]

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
        units, _ = self.modules()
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
            with mock.patch.object(units, "loop_scope", scope):
                return units.loop_unit_gone(u, {})

        self.assertIsNone(gone(True))
        self.assertIsNone(gone(None))
        self.assertEqual(gone(False), ("lost", "no rc and the scope is gone"))
        self.assertIsNone(gone(False, write_rc=True))

    def test_waiting_step_keeps_its_place(self):
        self.stuck()
        self.advance(16)
        _, places = self.modules()
        prof = dict(self.sql("SELECT key, value FROM config"))
        u = self.open_u1()
        self.assertTrue(places.step_alive(u, prof))
        self.put("jobs.json", {})
        self.assertFalse(places.step_alive(u, prof))


class RunnerRecovery(Rounds):
    """V-Q3: lost and timed-out units after the runner died; V-Q8: one loop's error never stops the others."""

    def stop(self, unit):
        self.assertEqual(self.sh(self.bin("fake_systemctl.py"), "--user", "stop", unit).returncode, 0)

    def test_lost_twice(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}, {"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        self.stop("ork-L1-u1")
        self.advance(16)
        self.tick()
        u1, u2 = self.show()["units"]
        self.assertEqual((u1["outcome"], u2["outcome"]), ("lost", None))
        self.assertNotEqual(u1["session"], u2["session"])
        self.assertEqual(self.sql("SELECT retry_of FROM loop_units WHERE seq=2"), [(1,)])
        self.active("ork-L1-u2")
        self.stop("ork-L1-u2")
        self.advance(16)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        self.assertEqual([u["outcome"] for u in self.show()["units"]], ["lost", "lost"])
        self.assertFalse(os.path.exists(os.path.join(self.udir(1, 1), "rc")))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='parked' ORDER BY rowid DESC LIMIT 1")
        self.assertTrue(detail.startswith("lost-twice: u2 green: no rc and the scope is gone"), detail)

    def test_timeout_resets_the_scope(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        self.stop("ork-L1-u1")
        self.edit_units(lambda u: u["ork-L1-u1"].update(ActiveState="failed", Result="timeout"))
        self.advance(16)
        self.tick()
        u1, u2 = self.show()["units"]
        self.assertEqual((u1["outcome"], u2["outcome"]), ("timeout", None))
        resets = [c["args"] for c in self.calls("systemctl") if c["command"] == ["reset-failed"]]
        self.assertIn(["ork-L1-u1"], resets)
        self.assertNotIn("ork-L1-u1", self.state("units.json"))

    def test_timeout_ignores_a_waiting_start_job(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        self.stop("ork-L1-u1")
        self.edit_units(lambda u: u["ork-L1-u1"].update(ActiveState="failed", Result="timeout"))
        self.put("jobs.json", {"7": {"unit": "ork-L1-u1.scope", "type": "start", "state": "waiting"}})
        self.advance(16)
        self.tick()
        [(outcome, error)] = self.sql("SELECT outcome, error FROM loop_units WHERE seq=1")
        self.assertEqual((outcome, error), ("timeout", "no rc and the scope is failed with Result=timeout"))
        resets = [c["args"] for c in self.calls("systemctl") if c["command"] == ["reset-failed"]]
        self.assertIn(["ork-L1-u1"], resets)
        self.assertNotIn(["list-jobs"], [c["command"] for c in self.calls("systemctl")])

    def test_not_yet_visible_is_not_lost(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.env["ORK_SYSTEMD_RUN"] = "true"
        self.tick()
        self.env["ORK_SYSTEMD_RUN"] = self.bin("fake_systemd_run.py")
        self.advance(5)
        self.tick()
        [u] = self.show()["units"]
        self.assertIsNone(u["outcome"])
        self.assertEqual(self.calls("systemd_run"), [])
        self.advance(11)
        self.tick()
        self.assertEqual([u["outcome"] for u in self.show()["units"]], ["lost", None])

    def test_corrupt_config_parks_only_that_loop(self):
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.start(1)
        self.start(2)
        self.sql("UPDATE loops SET config='{not json' WHERE id=1")
        out = self.tick()
        self.assertIn("L1: parked loop-error", out)
        self.assertEqual(self.loop_row(1)[:3], ("contract", "parked", "loop-error"))
        self.assertEqual(self.loop_row(2)[:2], ("contract", "running"))
        self.assertEqual(self.sql("SELECT loop, seq FROM loop_units"), [(2, 1)])
        self.until(lambda: self.calls("systemd_run"), "L2 launched")
        self.assertEqual([c["unit"] for c in self.calls("systemd_run")], ["ork-L2-u1"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE ref='L1' AND kind='loop-error'"), [(1,)])

    def in_process(self):
        from unittest import mock
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        return load_ork()

    def patch_start_next(self, ork, fn):
        """loop_tick lives in orkloop.runner, cached across load_ork() calls: patch it there, undo on cleanup."""
        from unittest import mock
        patch = mock.patch.object(ork.runner, "loop_start_next", fn)
        patch.start()
        self.addCleanup(patch.stop)

    def test_database_locked_is_retried_next_tick(self):
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.ork("task-add", "j", "3", "--title", "t3", "--accept", "true")
        for n in (1, 2, 3):
            self.start(n)
        ork = self.in_process()
        self.seed_check()
        real, failed = ork.loop_start_next, []

        def flaky(c, lid, prof):
            if lid == 3 and len(failed) < 2:
                failed.append(lid)
                raise ork.sqlite3.OperationalError("database is locked")
            return real(c, lid, prof)
        self.patch_start_next(ork, flaky)
        ork.loop_tick()
        self.until(lambda: len(self.calls("systemd_run")) == 2, "L1 and L2 launched")
        ork.loop_tick()
        self.assertEqual(self.loop_row(3)[:2], ("contract", "running"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=3"), [(0,)])
        ork.loop_tick()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=3"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='loop-error'"), [(0,)])

    def test_transient_error_parks_after_three_ticks(self):
        self.start(1)
        ork = self.in_process()
        self.seed_check()

        def locked_db(c, lid, prof):
            raise ork.sqlite3.OperationalError("database is locked")
        self.patch_start_next(ork, locked_db)
        for _ in range(3):
            ork.loop_tick()
            self.assertEqual(self.loop_row()[:2], ("contract", "running"))
        ork.loop_tick()
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "loop-error"))

    def test_park_failing_too_does_not_stop_the_runner(self):
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.start(2)
        ork = self.in_process()
        self.seed_check()
        real = ork.loop_start_next
        from unittest import mock

        def locked_db(*a):
            raise ork.sqlite3.OperationalError("database is locked")

        def start_next(c, lid, prof):
            if lid == 1:
                locked_db()
            return real(c, lid, prof)
        self.patch_start_next(ork, start_next)
        patch = mock.patch.object(ork.runner, "loop_park", locked_db)
        patch.start()
        self.addCleanup(patch.stop)
        for _ in range(4):
            ork.loop_tick()
        self.assertEqual(self.loop_row(1)[:2], ("contract", "running"))
        self.assertEqual(self.sql("SELECT loop, seq FROM loop_units"), [(2, 1)])
        patch.stop()
        ork.loop_tick()
        self.assertEqual(self.loop_row(1)[:3], ("contract", "parked", "loop-error"))


class Issue114UnitTag(Rounds):
    def setUp(self):
        super().setUp()
        self.env.pop("ORK_UNIT_TAG")

    def units_mod(self):
        load_ork()
        return sys.modules["orkloop.units"], sys.modules["orkloop.core"]

    def name(self, state, **env):
        units, core = self.units_mod()
        with mock.patch.object(core, "STATE", state), mock.patch.dict(os.environ, env):
            if "ORK_UNIT_TAG" not in env:
                os.environ.pop("ORK_UNIT_TAG", None)
            return units.unit_name("L1-u1")

    def digest(self, state):
        import hashlib
        return hashlib.sha256(os.path.realpath(state).encode()).hexdigest()[:6]

    def test_default_state_has_no_tag(self):
        self.assertEqual(self.name(os.path.expanduser("~/.local/state/orkestra")), "ork-L1-u1")

    def test_non_default_state_hashes_realpath(self):
        self.assertEqual(self.name("/x/y"), f"ork-{self.digest('/x/y')}-L1-u1")
        self.assertNotEqual(self.name("/x/y"), self.name("/x/z"))

    def test_empty_env_means_no_tag(self):
        self.assertEqual(self.name("/x/y", ORK_UNIT_TAG=""), "ork-L1-u1")

    def test_env_tag_wins(self):
        self.assertEqual(self.name("/x/y", ORK_UNIT_TAG="ab12"), "ork-ab12-L1-u1")
        self.assertEqual(self.name(os.path.expanduser("~/.local/state/orkestra"), ORK_UNIT_TAG="ab12"),
                         "ork-ab12-L1-u1")
        self.assertEqual(self.name("/x/y", ORK_UNIT_TAG="a" * 12), f"ork-{'a' * 12}-L1-u1")

    def test_bad_env_tag_is_usage(self):
        core = self.units_mod()[1]
        for bad in ("Bad!", "AB", "a" * 13, "a-b"):
            with self.assertRaises(core.Usage, msg=bad):
                self.name("/x/y", ORK_UNIT_TAG=bad)

    def test_round_launch_uses_tagged_name(self):
        tagged = f"ork-{self.digest(self.env['ORK_STATE'])}-L1-u1"
        self.assertEqual(self.start(), 1)
        self.scenario("contract", [{"out": result({"status": "done", "criteria": [], "deps": []})}])
        self.tick()
        self.wait_rc(1, 1)
        [s] = self.calls("systemd_run")
        self.assertIn(f"--unit={tagged}", s["argv"])
        self.assertEqual(self.sql("SELECT unit FROM loop_units WHERE loop=1 AND seq=1"), [(tagged,)])

    def test_runner_units_carry_tag(self):
        self.assertNotIn("ORK_UNIT_TAG", self.ork("loop", "runner", "--units"))
        self.env["ORK_UNIT_TAG"] = "ab12"
        self.assertIn("\nEnvironment=ORK_UNIT_TAG=ab12\n", self.ork("loop", "runner", "--units"))


class Issue400TaskModel(Rounds):
    """A loop runs green on the model of its task when no level sets loop.implementer.model."""

    KEYS = ("loop.implementer.model", "loop.green.model")

    def add(self, *model):
        self.ork("task-add", "j", "1", "--title", "t", "--accept", "true", *[a for m in model for a in ("--model", m)])

    def assert_models(self, value, level, cfg=None):
        cfg = cfg or self.cfg()
        for k in self.KEYS:
            self.assertEqual(cfg[k], {"value": value, "level": level}, k)

    def test_task_model_is_the_default(self):
        self.add("opus (concurrency)")
        got = self.cfg()
        self.assert_models("opus", "T", got)
        for r in ("reviewer", "contract", "red", "review", "claim_verify"):
            self.assertEqual(got[f"loop.{r}.model"], {"value": "opus", "level": "default"}, r)

    def test_no_other_key_changes(self):
        base = self.cfg()
        self.add("haiku")
        got = self.cfg()
        self.assert_models("haiku", "T", got)
        self.assertEqual({k: v for k, v in got.items() if k not in self.KEYS},
                         {k: v for k, v in base.items() if k not in self.KEYS})

    def test_green_round_runs_on_task_model(self):
        self.add("opus (concurrency)")
        self.start(1, "green")
        self.scenario("green", [{"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        [call] = self.until(lambda: self.calls("claude"), "the green round's claude call")
        argv = call["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "opus")

    def test_set_value_wins_at_every_level(self):
        self.add("opus (concurrency)")
        key = "loop.implementer.model"
        self.ork("config-set", key, "m-p")
        self.assert_models("m-p", "P")
        self.ork(*SETTERS["J"](key, "m-j"))
        self.assert_models("m-j", "J")
        self.ork(*SETTERS["T"](key, "m-t"))
        self.assert_models("m-t", "T")
        self.assert_models("m-s", "S", self.cfg(f"{key}=m-s"))

    def test_set_value_equal_to_the_default_wins(self):
        self.ork("config-set", "loop.implementer.model", "sonnet")
        self.add("opus")
        self.assert_models("sonnet", "P")

    def test_green_model_of_the_profile_wins_for_green(self):
        self.add("opus (concurrency)")
        self.ork("config-set", "loop.green.model", "m-green")
        got = self.cfg()
        self.assertEqual(got["loop.green.model"], {"value": "m-green", "level": "P"})
        self.assertEqual(got["loop.implementer.model"], {"value": "opus", "level": "T"})

    def test_default_model_stays_at_level_default(self):
        self.assert_models("sonnet", "default")
        self.add("sonnet (cheap)")
        self.assert_models("sonnet", "default")

    def test_empty_model_or_no_task(self):
        for model in (None, "", "   "):
            with self.subTest(model=model):
                self.sql("UPDATE tasks SET model=? WHERE job='j' AND n=1", model)
                self.assert_models("sonnet", "default")
        load_ork()
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        got = sys.modules["orkloop.config"].loop_config(c, "j", 99)
        for k in self.KEYS:
            self.assertEqual(got[k], ("sonnet", "default"), k)


if __name__ == "__main__":
    unittest.main()
