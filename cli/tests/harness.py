"""The one shared module of the tests: the repositories, the SIM harness (Sim) and the base classes and
helpers that more than one test file uses. It has no tests. A test file imports this module and no other test file.

How to write a cheap test: a rule is a function, so import it and call it. A command: derive from Sim, LoopJob, Rounds or
an area's class (not from a class with tests, they would run again) and use self.ork, which forks. A whole loop only when
the outcome needs several steps, with several cases in one loop, and self.set_clock in place of a sleep. A new Python
process only for what a fork cannot show. check_cost holds each class to its number in cli/tests/cost.json."""
import calendar
import contextlib
import errno
import fcntl
import fnmatch
import functools
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

COLD_STARTS = 1, "ork_behind_state_lock needs an ork that runs on while the test holds the state lock"

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:0] = [os.path.join(HERE, "bin"), os.path.dirname(HERE)]
import fakelib
import orkfork
from orkloop.guards import proof as proof_mod
from orkloop.round import settings
from orkloop.sandbox import check as check_mod, probe
from orkloop.state import config, core


BIN = os.path.join(HERE, "bin")
ORK = os.path.join(os.path.dirname(HERE), "ork.py")
NO_FOLDER = os.path.join(os.devnull, "give-this-test-its-own-state")
os.environ.update(ORK_STATE=os.path.join(NO_FOLDER, "state"), ORK_WORKTREES=os.path.join(NO_FOLDER, "worktrees"),
                  ORK_BRIEFS=os.path.join(NO_FOLDER, "briefs"))
core.load_env(core.ORK_SCRIPT)


def _wait_seconds(text, default=60):
    try:
        v = float(text)
    except (TypeError, ValueError):
        return default
    if not 0 < v < float("inf"):
        return default
    return int(v) if v == int(v) else v


WAIT = _wait_seconds(os.environ.get("ORK_TEST_WAIT"))


with open(os.path.join(HERE, "cost.json"), encoding="utf-8") as f:
    COST = json.load(f)
TOO_EXPENSIVE = """{name} is too expensive: {count} ork calls and new Python processes so far, {allowed} allowed. By \
test: {tests}.
Make it cheaper: import the function and call it; check several cases in one loop; put set-up calls together in \
self.orks; use orkfork.run(args, env, code=TEXT) in place of a new Python process.
Still too many: put the new tests into a class of their own, which may spend {limit}. Raise the number in \
cli/tests/cost.json only when your brief names that file in EDIT or CREATE: the count of the last message like this plus a \
tenth, rounded up to the next 10."""
spent, running = {}, []


def cost_name(cls):
    """<folder>/<file>.<class>, the name of a test class in cost.json, however the file was started."""
    return f"{os.path.relpath(os.path.realpath(sys.modules[cls.__module__].__file__), HERE)[:-3]}.{cls.__qualname__}"


def starts_python(words):
    """Whether a command starts a Python program; the fork server, one for each test process, is left out."""
    words = [os.fsdecode(w) for w in ([words] if isinstance(words, (str, bytes, os.PathLike)) else words)]
    name = os.path.basename(words[0])
    return "--serve" not in words and (name.startswith("python") or name.endswith(".py"))


def count_cost(event, args):
    """The audit hook: note the ork calls and new Python processes of the running test."""
    if running and (event == "orkfork.run" or event == "subprocess.Popen" and starts_python(args[1])):
        name, test = running[-1]
        tests = spent.setdefault(name, {})
        tests[test] = tests.get(test, 0) + 1


def forks():
    """Whether ork calls are forks here; else each one is a new process and nothing is checked."""
    return os.environ.get("ORK_TEST_SPAWN") != "1" and hasattr(os, "pidfd_open")


def check_cost(case):
    """Fail the test with which its class goes over the number that cost.json allows. Counts are the same on a busy and on
    an idle machine; seconds are not."""
    name = cost_name(type(case))
    tests = sorted(spent.get(name, {}).items(), key=lambda x: -x[1])
    count, allowed = sum(n for _, n in tests), COST["classes"].get(name, COST["limit"])
    if count > allowed and forks():
        case.fail(TOO_EXPENSIVE.format(name=name, count=count, allowed=allowed, limit=COST["limit"],
                                       tests=", ".join(f"{test} {n}" for test, n in tests[:8])))


def run_counted(case, result=None):
    """unittest.TestCase.run, with the cost of the class checked after tearDown and the other cleanups."""
    case.addCleanup(check_cost, case)
    running.append((cost_name(type(case)), case._testMethodName))
    try:
        return plain_run(case, result)
    finally:
        running.pop()


plain_run, unittest.TestCase.run = unittest.TestCase.run, run_counted
sys.addaudithook(count_cost)


def run(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@functools.cache
def repo_template():
    """A repository with a pushed commit and its bare origin, made once for each test process: the directory they were made
    in and {path: (mode, content, None for a directory)}. In memory, because the suite's runner ends a process without its
    exit handlers. Commit and push start no background maintenance, which would add and remove files during the read;
    the settings for that are given to these commands only and are in neither repository."""
    with tempfile.TemporaryDirectory(prefix="ork-test-repo-") as made:
        origin, repo = os.path.join(made, "origin.git"), os.path.join(made, "repo")
        run("git", "init", "-q", "--bare", "-b", "main", origin)
        run("git", "init", "-q", "-b", "main", repo)
        g = lambda *a: run("git", "-C", repo, "-c", "maintenance.auto=false", "-c", "gc.auto=0", *a)
        g("config", "user.name", "t"); g("config", "user.email", "t@t")
        fakelib.write_text(os.path.join(repo, "a.txt"), "a\n")
        fakelib.write_text(os.path.join(repo, "src", "m.txt"), "m\n")
        g("add", "."); g("commit", "-qm", "init")
        g("remote", "add", "origin", origin)
        g("push", "-q", "--receive-pack=git -c receive.autogc=false receive-pack", "origin", "main")
        found = {}
        for d, folders, names in os.walk(made):
            for name in folders + names:
                path = os.path.join(d, name)
                content = None
                if name in names:
                    with open(path, "rb") as f:
                        content = f.read()
                found[os.path.relpath(path, made)] = stat.S_IMODE(os.stat(path).st_mode), content
        return made, found


def new_repo(d):
    """(origin, repo) in d: copies of repo_template, so that a test's set-up starts no git."""
    made, found = repo_template()
    for name, (mode, content) in found.items():
        path = os.path.join(d, name)
        if content is None:
            os.mkdir(path)
        else:
            with open(path, "wb") as f:
                f.write(content.replace(made.encode(), d.encode()) if name == "repo/.git/config" else content)
        os.chmod(path, mode)
    return os.path.join(d, "origin.git"), os.path.join(d, "repo")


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
        self.origin, self.repo = new_repo(self.d)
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

    def _open_launches(self):
        state = self.env.get("ORK_STATE")
        db = state and os.path.join(state, "ork.db")
        if not db or not os.path.exists(db):
            return []
        try:
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            try:
                return c.execute("SELECT unit, dir FROM loop_units WHERE (kind='round' OR loop IS NOT NULL)"
                                 " AND ended IS NULL AND unit IS NOT NULL").fetchall()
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
        for unit, d in self._open_launches():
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
        if role == "brief":
            cfg["scenario"].setdefault("challenge", [challenge()] * 9)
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
from orkloop import cli
for argv in json.loads(sys.argv[2]):
    code = 1
    try:
        code = cli.main(argv)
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
        end, pause = time.time() + WAIT, 0.001
        while time.time() < end:
            v = cond()
            if v:
                return v
            time.sleep(pause)
            pause = min(2 * pause, fakelib.POLL)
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


def load_ork():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ork_under_test", ORK)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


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
        "quick_check": mk("quick_check"), "resolve": mk("resolve"),
        "findings": [{"id": "F1", "blocks": True, "criterion": "K1", "text": mk("findings"),
                      "hidden": mk("hidden_source")}],
        "dispute": [{"finding": "F1", "dispute": mk("dispute"), "evidence": "e"}],
        "claim": {"claim": mk("claim"), "evidence": "e", "forge": mk("forge")},
        "hidden_source": mk("hidden_source"), "hidden_dir": mk("hidden_dir"),
    }
    d.update(over)
    return d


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
        roles = ("contract", "red", "green", "review", "acceptance", "judge", "distill", "brief", "challenge")
        self.orks(["plan-set", "j", "--repo", self.repo], ["config-set", "loop.auth_token_file", self.token],
                  ["config-set", "loop.timeout_bin", self.bin("fake_timeout.py")],
                  *(["config-set", f"loop.{role}.cmd", self.bin("claude")] for role in roles))

    def start(self, n=1, phase=None, *sets):
        """`ork loop start`, then the loop put in phase (default contract: past its start step, which needs a
        preflight; tests of the start step pass phase "start")."""
        lid = int(self.ork("loop", "start", "j", str(n), *sets).split()[0][1:])
        self.sql("UPDATE loops SET phase=? WHERE id=?", phase or "contract", lid)
        return lid

    PROFILE_CFG = """import sys, json
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.sandbox import check
from orkloop.state import schema
c = schema.db()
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
        with mock.patch.dict(os.environ, HOME=self.env["HOME"]):
            return check_mod.cli_identity(self._profile[1])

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

    TICK_WITHOUT_POST = """import sys
sys.path.insert(0, sys.argv.pop(1))
import ork
from orkloop import cli
from orkloop.loop import post
post.post_start = lambda *args, **kwargs: None
sys.exit(cli.main(sys.argv[1:]))
"""

    def tick(self, post=True):
        """One runner tick, until every round and step of a loop that it launched is known to the fake systemd: a stop
        or a later clock finds it. post=False: this tick starts no post step. How far post steps get beside a loop
        depends on the load, so drive() starts none, and posts() runs what is due."""
        self.seed_check()
        before = {unit for unit, _ in self._open_launches()}
        argv = "loop", "runner", "--once"
        if post:
            out = self.ork(*argv)
        else:
            p = orkfork.run([os.path.dirname(ORK), *argv], self.env, code=self.TICK_WITHOUT_POST)
            out = p.stdout + p.stderr
            self.assertEqual(p.returncode, 0, out)
        self._await_launches(before)
        return out

    def show(self, lid=1):
        return json.loads(self.ork("loop", "show", f"L{lid}", "--json"))

    def udir(self, lid, seq):
        return os.path.join(self.env["ORK_STATE"], "loops", f"L{lid}", f"u{seq}")

    def wait_rc(self, lid, seq):
        rc = os.path.join(self.udir(lid, seq), "rc")
        self.until(lambda: read_file(rc).endswith("\n"), f"L{lid} u{seq} rc")

    def round(self, lid, seq, post=True):
        """Wait for the unit's rc, then tick: collect it (and start what comes next)."""
        self.wait_rc(lid, seq)
        return self.tick(post)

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


def read_file(p):
    try:
        with open(p) as f:
            return f.read()
    except FileNotFoundError:
        return ""


T0 = 1_000_000
DISTILL = {"status": "done", "lessons": [], "reviewer_patterns": []}
PROVIDER = {"type": "result", "is_error": True, "api_error_status": 429}


class Admit(Rounds):
    def setUp(self):
        super().setUp()
        self.sql("DELETE FROM config WHERE key='admission.reserve_gb'")
        self.orks(*(["task-add", "j", str(n), "--title", f"t{n}", "--accept", "true"] for n in range(2, 11)))

    def prof(self, **kv):
        for k, v in kv.items():
            self.sql("INSERT OR REPLACE INTO config VALUES(?,?,'test')", k.replace("_", ".", 1), str(v))

    def mem(self, gb):
        with open(os.path.join(self.d, "proc", "meminfo"), "w") as f:
            f.write(f"MemTotal:       32000000 kB\nMemFree:        16000000 kB\n"
                    f"MemAvailable:   {int(gb * 1024 * 1024)} kB\n")

    def psi(self, avg10):
        with open(os.path.join(self.d, "proc", "pressure", "memory"), "w") as f:
            f.write(f"some avg10={avg10:.2f} avg60=0.00 avg300=0.00 total=0\n"
                    "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")

    def units(self, lid=None):
        q = "SELECT loop, seq FROM loop_units WHERE loop IS NOT NULL" + (" AND loop=?" if lid else "") + " ORDER BY id"
        return self.sql(q, *([lid] if lid else []))

    def events(self, kind):
        return self.sql("SELECT ref, detail FROM events WHERE kind=? ORDER BY rowid", kind)

    def flags(self, lid):
        [x] = [x for x in json.loads(self.ork("loops", "--json"))["loops"] if x["id"] == lid]
        return x["flags"]

    def enqueue(self, n):
        return int(self.ork("loop", "enqueue", "j", str(n)).strip()[1:])

    def ts(self, t):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))

    def add_unit(self, lid, seq, kind, role, peak, started, outcome="ok"):
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome, peak_bytes)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?)", lid, seq, kind, role, role, f"ork-L{lid}-u{seq}",
                 self.udir(lid, seq), self.ts(started), outcome, peak)


K1 = {"id": "K1", "text": "x is set", "proof": "manual", "how": "read src/x.py", "generatable": False}
MET = {"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"}], "request_met": "met",
       "evidence": "all met"}
CONTRACT = {"status": "done", "criteria": [], "deps": []}
TITLE = "Parser drops the last line"


def claim(kind="issue", target="project", title=TITLE, body="m.txt loses its last line.",
          evidence="src/m.txt:1 shows `m`"):
    return {"kind": kind, "target": target, "title": title, "body": body, "evidence": evidence}


def verdict(v="confirmed", ref="", usd=0.5):
    return {"out": result({"status": "done", "verdict": v, "ref": ref, "proof": "src/m.txt:1 m"}, usd=usd)}


class Claims(Rounds):
    def setUp(self):
        super().setUp()
        self.gh_state = os.path.join(self.d, "gh.json")
        gh = os.path.join(self.d, "gh")
        os.symlink(os.path.join(HERE, "fake_gh.py"), gh)
        self.env["ORK_GH"] = gh
        run("git", "-C", self.repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
        self.ork("config-set", "loop.claim_verify.cmd", self.bin("claude"))
        self.gh(visibility="PRIVATE")

    def gh(self, **knobs):
        s = json.loads(read_file(self.gh_state) or '{"n": 0, "prs": {}}')
        s.update(knobs)
        with open(self.gh_state, "w") as f:
            json.dump(s, f)

    def ghs(self):
        return json.loads(read_file(self.gh_state) or "{}")

    def proposed(self, *claims_, lid=1):
        """L<lid> in contract; its contract round returns claims_, then the loop is paused (no further round)
        and no post step has looked at the claims."""
        self.scenario("contract", [{"out": result(dict(CONTRACT, claims=list(claims_)))}])
        self.tick(post=False)
        self.ork("loop", "pause", f"L{lid}")
        self.round(lid, 1, post=False)

    def drive(self, limit=30):
        """Tick, wait for every open unit's rc, until none is open."""
        for _ in range(limit):
            self.tick()
            dirs = [r[0] for r in self.sql("SELECT dir FROM loop_units WHERE outcome IS NULL")]
            if not dirs:
                return
            for d in dirs:
                self.until(lambda: read_file(os.path.join(d, "rc")).endswith("\n"), f"rc in {d}")
        self.fail("units still open")

    def claims(self):
        return self.sql("SELECT id, kind, target, state, verdict, ref, task_n FROM claims ORDER BY id")

    def states(self):
        return [r[3] for r in self.claims()]

    def events(self, kind):
        return [r[0] for r in self.sql("SELECT detail FROM events WHERE kind=? ORDER BY rowid", kind)]

    def verify_calls(self):
        return [x for x in self.calls("claude") if x["role"] == "claim-verify"]

    def created(self):
        return [a for a in self.ghs().get("issue_log", []) if a[:2] == ["issue", "create"]]


FLOW_K1 = {"id": "K1", "text": "x is set", "proof": "cmd", "how": "run `cat src/x.py` and see x", "generatable": False}
K2 = {"id": "K2", "text": "looks right", "proof": "manual", "how": "read src/x.py", "generatable": False}
FLOW_CONTRACT = {"status": "done", "criteria": [FLOW_K1, K2], "deps": []}
COVER = [{"criterion": "K1", "manual": "m"}, {"criterion": "K2", "manual": "m"}]
FLOW_MET = {"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"},
                                           {"id": "K2", "result": "met", "evidence": "e"}],
       "request_met": "met", "evidence": "all met"}


def green(i, disputes=(), **step):
    return dict({"write": {"src/x.py": f"x = {i}\n"}},
                out=result({"status": "done", "summary": f"green {i}", "disputes": list(disputes)}), **step)


BRIEF_TEST = '''import re
import unittest


class SetsX(unittest.TestCase):
    def test_x_is_set(self):
        try:
            with open("src/x.py") as f:
                text = f.read()
        except FileNotFoundError:
            text = ""
        self.assertTrue(re.search(r"(?m)^x = [0-9]+$", text), f"x is not set in {text!r}")


if __name__ == "__main__":
    unittest.main()
'''
BRIEF = {"status": "done", "problem": "x is not set", "evidence": "src/x.py does not exist",
         "requirements": [{"id": "R1", "text": "src/x.py sets x to a number"}], "tests": ["tests/test_x.py"],
         "accept": "python3 -I tests/test_x.py", "may_change": ["src/x.py", "a.txt"], "upkeep": "the test holds it"}


def brief_round(result_=None, **step):
    """The good step of a brief round for every loop from an issue: its test fails until green() has written src/x.py.
    result_ changes fields of its result."""
    return {"write": {"tests/test_x.py": BRIEF_TEST}, "out": result({**BRIEF, **(result_ or {})}), **step}


def new_file(path, text):
    """The git diff that adds the file path with text."""
    lines = text.splitlines()
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
            + "".join(f"+{line}\n" for line in lines))


def wrong(n, patch, case="x is read"):
    """Entry n of the wrong solutions of a challenge."""
    return {"id": f"W{n}", "breaks": "R1", "case": case, "patch": patch}


WRONG = [wrong(n, new_file("src/x.py", text)) for n, text in enumerate(("x = None", "y = 1", "x = 'a'"), 1)]


def challenge(*findings, tries=WRONG):
    """The step of a challenge round. Sim.scenario puts one without a finding beside every brief: its wrong solutions tries
    fail BRIEF_TEST."""
    more = {} if findings else {"wrong": tries}
    return {"out": result({"status": "done", "understood": "src/x.py sets x", "findings": list(findings), **more})}


def review(verdict, *findings, coverage=COVER):
    return {"out": result({"status": "done", "verdict": verdict, "findings": list(findings), "gaming_check": [],
                           "coverage": coverage})}


def finding(fid, blocks=True, **proof):
    return {"id": fid, "blocks": blocks, "proof": proof or {"path": "src/x.py", "line": 1, "quote": "x ="},
            "criterion": "K1", "text": f"text of {fid}"}


class Steps(Rounds):
    def setUp(self):
        super().setUp()
        self.orks(["plan-set", "j", "--suite", "true", "--done", "true", "--done-cond", "done", "--landing", "local"],
                  ["plan-move", "j", "next"])
        self.state_dir = self.env["ORK_STATE"]

    def preflight(self):
        self.ork("preflight", "j")

    def take_suite(self):
        """L1 takes the SUITE and SETUP that the test gave the job after L1 was created (#368)."""
        self.ork("loop", "resume", "L1", "--take-job-suite")

    def collect(self, lid=1):
        """The runner's collect pass for one loop alone, without the tick's start pass."""
        p = orkfork.run([CLI, str(lid)], self.env, code=COLLECT)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def step(self, lid, seq):
        """Wait for the step's rc, collect it, then tick (start what comes next)."""
        self.wait_rc(lid, seq)
        self.collect(lid)
        return self.tick()

    def started(self, *plan_loop):
        """A loop through its start step (phase start -> contract); returns the attempt row."""
        self.preflight()
        for kv in plan_loop:
            self.ork("plan-set", "j", "--loop", kv)
        self.start(1, "start")
        self.tick()
        self.wait_rc(1, 1)
        self.collect()
        [at] = self.sql("SELECT id, wt, base_sha, collapsed, state FROM attempts")
        return at

    def green_round(self, step):
        """From contract, put the loop in green and run one green round (u2); its commit step is u3."""
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.scenario("green", [dict(step, out=result(STEPS_GREEN))])
        self.tick()
        self.round(1, 2)

    def units(self):
        return [(u["seq"], u["kind"], u["role"], u["outcome"]) for u in self.show()["units"]]


class Flow(Steps):
    def setUp(self):
        super().setUp()
        self.scenario("contract", [{"out": result(FLOW_CONTRACT)}])

    def drive(self, stop_at=None, lid=1, limit=60):
        """Tick, then wait for each open unit's rc and tick again, until a tick leaves no unit open or the open
        unit is u<stop_at> or later (a round left hanging; returns once its claude call is logged, as the round
        is launched detached)."""
        self.tick(post=False)
        for _ in range(limit):
            open_ = self.sql("SELECT seq, kind, session FROM loop_units WHERE loop=? AND outcome IS NULL", lid)
            if not open_ or (stop_at and open_[0][0] >= stop_at):
                if open_ and open_[0][1] == "round":
                    self.until(lambda: any(c["session"] == open_[0][2] for c in self.calls("claude")),
                               f"L{lid} u{open_[0][0]} claude call")
                return
            self.wait_rc(lid, open_[0][0])
            self.tick(post=False)
        self.fail("the loop did not settle")

    def roles(self):
        return [u[2] for u in self.units()]

    def prompts(self, role):
        return [c["prompt"] for c in self.calls("claude") if c["role"] == role]

    def notifies(self):
        return [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def rounds(self):
        return [t for (t,) in self.sql("SELECT text FROM dossier WHERE section='Rounds' ORDER BY id")]


LAND_DISTILL = {"status": "done", "lessons": ["pin the venv"], "reviewer_patterns": ["look for retries"]}


def epoch(ts):
    return calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Land(Steps):
    landing = "pr"

    def setUp(self):
        super().setUp()
        self.gh_state = os.path.join(self.d, "gh.json")
        gh = os.path.join(self.d, "gh")
        os.symlink(os.path.join(HERE, "fake_gh.py"), gh)
        self.env["ORK_GH"] = gh
        self.mem = os.path.join(self.memory_root(), "repo", "ork")
        self.trial = os.path.join(self.state_dir, "trial", "L1")
        self.ork("plan-set", "j", "--landing", self.landing)

    def gh(self, **knobs):
        s = json.loads(read_file(self.gh_state) or '{"n": 0, "prs": {}}')
        s.update(knobs)
        with open(self.gh_state, "w") as f:
            json.dump(s, f)

    def prs(self):
        return json.loads(read_file(self.gh_state) or '{"prs": {}}')["prs"]

    def approved(self, path="src/land.txt", text="l\n", *plan_loop):
        """L1 past its start step, a commit in its worktree, the attempt approved at it and the loop in land."""
        aid, wt = self.started(*plan_loop)[:2]
        with open(os.path.join(wt, *path.split("/")), "w") as f:
            f.write(text)
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", wt, "commit", "-qm", "work"], env=self.env, check=True)
        head = run("git", "-C", wt, "rev-parse", "HEAD")
        self.sql("UPDATE attempts SET state='approved', head=? WHERE id=?", head, aid)
        self.sql("UPDATE loops SET phase='land', verified_head=? WHERE id=1", head)
        return aid, wt, head

    def drive(self, stop_at=None, limit=40):
        """Tick, then wait for each open unit's rc and tick again, until no unit is open or u<stop_at> is."""
        self.tick(post=False)
        for _ in range(limit):
            open_ = self.sql("SELECT seq FROM loop_units WHERE loop=1 AND outcome IS NULL")
            if not open_ or (stop_at and open_[0][0] >= stop_at):
                return
            self.wait_rc(1, open_[0][0])
            self.tick(post=False)
        self.fail("the loop did not settle")

    def roles(self):
        return [(u[2], u[3]) for u in self.units()]

    def verdicts(self):
        events = [json.loads(read_file(os.path.join(self.udir(1, s), "out.json")))["event"]
                  for (s,) in self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' ORDER BY seq")]
        return [e for e in events if e != "trial-due"]

    def trials(self):
        """Trial-merge suite runs: step sandbox commands with the trial bound read-only."""
        return [b for b in self.calls("bwrap") if ["--ro-bind", self.trial, self.trial] in b["options"]]

    def events(self, kind):
        return [r[0] for r in self.sql("SELECT detail FROM events WHERE kind=? ORDER BY rowid", kind)]

    def notifies(self):
        return [json.loads(p)["reason"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]

    def waiting(self):
        [(since, kind, backoff)] = self.sql("SELECT wait_since, wait_kind, backoff_s FROM loops WHERE id=1")
        return since and epoch(since), kind, backoff

    def posts(self):
        self.tick()
        while self.sql("SELECT seq FROM loop_units WHERE loop IS NULL AND outcome IS NULL"):
            self.wait_rc(0, self.sql("SELECT seq FROM loop_units WHERE loop IS NULL AND outcome IS NULL")[0][0])
            self.tick()


def _link(run, job):
    return f"https://github.com/o/r/actions/runs/{run}/job/{job}"


RED = [{"name": "test (3.14)", "state": "FAILURE", "bucket": "fail", "link": _link(77, 1)},
       {"name": "test (3.10)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 2)}]
GREEN = [{"name": "test (3.14)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 3)},
         {"name": "test (3.10)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 4)}]
PENDING = [{"name": "test (3.14)", "state": "IN_PROGRESS", "bucket": "pending", "link": _link(77, 1)},
           {"name": "test (3.10)", "state": "IN_PROGRESS", "bucket": "pending", "link": _link(77, 2)}]
RED_AGAIN = [{"name": "test (3.14)", "state": "FAILURE", "bucket": "fail", "link": _link(77, 3)},
             {"name": "test (3.10)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 2)}]
HEAD = "a" * 40
OTHER_HEAD = "b" * 40


class RepairRedCI(Land):
    """#375: a loop parked after its PR was opened is repaired with `ork loop resume L1 --phase green`: the pr_open
    attempt is live again, so the verify after the repair is recorded."""

    def set_checks(self, checks):
        s = json.loads(read_file(self.gh_state))
        for pr in s["prs"].values():
            pr["checks"] = checks
        self.gh(prs=s["prs"])

    def state_of_attempt(self):
        [(state,)] = self.sql("SELECT state FROM attempts")
        return state

    def moves(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='live' AND detail LIKE '%resumed in%'")

    def rounds_run(self):
        return self.sql("SELECT COUNT(*) FROM loop_units WHERE kind='round'")[0][0]

    def park_red(self):
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.advance(10)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.state_of_attempt(), "pr_open")

    def red_ci_after_real_rounds(self):
        k1 = {"id": "K1", "text": "x is set", "proof": "manual", "how": "read src/x.py", "generatable": False}
        green = [{"write": {"src/x.py": f"x = {i}\n"},
                  "out": result({"status": "done", "summary": f"green {i}", "disputes": []})} for i in (1, 2)]
        review = {"out": result({"status": "done", "verdict": "pass", "findings": [], "gaming_check": [],
                                 "coverage": [{"criterion": "K1", "manual": "m"}]})}
        met = {"out": result({"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"}],
                              "request_met": "met", "evidence": "all met"})}
        self.scenario("contract", [{"out": result({"status": "done", "criteria": [k1], "deps": []})}])
        self.scenario("green", green)
        self.scenario("review", [review] * 2)
        self.scenario("acceptance", [met] * 2)
        self.scenario("distill", [{"out": result(LAND_DISTILL)}])
        aid = self.started()[0]
        self.gh(checks=RED, after_rerun=RED_AGAIN)
        self.park_red()
        return aid

    def red_ci(self):
        self.gh(checks=RED, after_rerun=RED_AGAIN)
        aid, wt, head = self.approved()
        self.park_red()
        return aid, head

    def assert_merged(self):
        self.assertEqual(list(self.prs()), ["1"])
        self.assertEqual(json.loads(read_file(self.gh_state))["n"], 1)
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.state_of_attempt(), "merged")

    def park_with(self, phase, attempt_state):
        self.sql("UPDATE loops SET phase=?, state='parked', park_reason='failed-twice' WHERE id=1", phase)
        self.sql("UPDATE attempts SET state=?", attempt_state)


class SyncBase(Land):
    def push_other(self, path, text):
        other = os.path.join(self.d, "other")
        if not os.path.exists(other):
            run("git", "clone", "-q", self.origin, other)
        os.makedirs(os.path.dirname(os.path.join(other, path)), exist_ok=True)
        with open(os.path.join(other, path), "w") as f:
            f.write(text)
        subprocess.run(["git", "-C", other, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", other, "commit", "-qm", f"other {path}"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")
        return run("git", "--git-dir", self.origin, "rev-parse", "main")

    def record(self, head):
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'green')", head)

    def sync_roles(self):
        return [(u[2], u[3]) for u in self.units() if u[2] in ("land", "sync")]

    def sync_verdict(self, seq):
        return json.loads(read_file(os.path.join(self.udir(1, seq), "out.json")))["event"]


class GiteaLand(Land):
    landing = "gitea"

    def setUp(self):
        super().setUp()
        import fake_gitea
        self.gitea = fake_gitea.FakeGitea(self.origin)
        self.addCleanup(self.gitea.stop)
        self.gitea.auto_green = False
        url = self.gitea.url + "/o/r.git"
        run("git", "-C", self.repo, "remote", "set-url", "origin", url)
        run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", url)
        env = os.path.join(self.d, "gitea.env")
        with open(env, "w") as f:
            f.write(f"GITEA_URL={self.gitea.url}\nGITEA_USER=ork\nGITEA_TOKEN={fake_gitea.TOKEN}\n")
        os.chmod(env, 0o600)
        self.env["ORK_GITEA_ENV"] = env
        self.ork("plan-set", "j", "--landing", "gitea")


class TrialSteps(SyncBase):
    """#340: the trial merge and its suite run in a trial step, never in a land step."""

    CI = [{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}]

    DUE, PASSED = ("land", "trial-due"), ("trial", "trial-pass")

    def steps(self):
        """(role, verdict event or outcome) of the land, trial and sync steps."""
        out = []
        for seq, _, role, outcome in self.units():
            if role in ("land", "trial", "sync"):
                v = json.loads(read_file(os.path.join(self.udir(1, seq), "out.json")) or "{}")
                out.append((role, v.get("event", outcome) if outcome == "ok" else outcome))
        return out

    def ended(self, seq):
        return epoch(self.sql("SELECT ended FROM loop_units WHERE loop=1 AND seq=?", seq)[0][0])

    def suites(self):
        """The roles of the steps that ran a step command."""
        return [role for seq, kind, role, _ in self.units() if kind == "step"
                and glob.glob(os.path.join(self.udir(1, seq), "c[0-9]*"))]

    def probe(self):
        return json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])

    def parents(self):
        return run("git", "--git-dir", self.origin, "log", "-1", "--format=%P", "main").split()

    def pass_checks(self):
        s = json.loads(read_file(self.gh_state))
        s["prs"]["1"]["checks"] = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]
        self.gh(prs=s["prs"])

    def moving_suite(self):
        """A suite that pushes a commit to the base, so no trial is ever of the newest base."""
        other = os.path.join(self.d, "other")
        run("git", "clone", "-q", self.origin, other)
        git = f"git -C {shlex.quote(other)} -c user.name=o -c user.email=o@x"
        self.ork("plan-set", "j", "--suite",
                 f"{git} commit -q --allow-empty -m moved && {git} push -q origin HEAD:main")
        self.take_suite()

    def held_trial(self):
        """L1 in a trial step whose suite waits for the file this returns."""
        go = os.path.join(self.d, "go")
        self.approved()
        self.ork("plan-set", "j", "--suite", f"while test ! -e {shlex.quote(go)}; do sleep 0.05; done")
        self.take_suite()
        self.drive(3)
        return go


class MergeClock(Land):
    def set_mem(self, gb):
        with open(os.path.join(self.d, "proc", "meminfo"), "w") as f:
            f.write(f"MemTotal:       32000000 kB\nMemFree:        16000000 kB\n"
                    f"MemAvailable:   {int(gb * 1024 * 1024)} kB\n")

    def admission_waits(self):
        return self.sql("SELECT ref FROM events WHERE kind='admission-wait' ORDER BY rowid")

    def pending(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        since, kind, _ = self.waiting()
        self.assertEqual(kind, "merge")
        return since

    def refuse(self, since, offset=30):
        self.set_mem(4)
        self.set_clock(since + offset)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))


class Base(unittest.TestCase):
    landing = "pr"

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="ork-test-")
        self.origin, self.repo = new_repo(self.d)
        fake = os.path.join(self.d, "gh")
        os.symlink(os.path.join(HERE, "fake_gh.py"), fake)
        self.env = dict(os.environ, ORK_STATE=os.path.join(self.d, "state"),
                        ORK_WORKTREES=os.path.join(self.d, "wts"), ORK_GH=fake,
                        FAKE_GH_STATE=os.path.join(self.d, "gh.json"), FAKE_ORIGIN=self.origin,
                        ORK_GITEA_ENV=os.path.join(self.d, "gitea.env"), ORK_BRIEFS=os.path.join(self.d, "briefs"),
                        GIT_AUTHOR_NAME="w", GIT_AUTHOR_EMAIL="w@w", GIT_COMMITTER_NAME="w",
                        GIT_COMMITTER_EMAIL="w@w")
        self.env.pop("FAKE_GH_REQUIRE_CHECKS", None)
        self.brief = os.path.join(self.d, "brief.md")
        with open(self.brief, "w") as f:
            f.write("ROLE: implement\nTASK: add a file\nEDIT: src/*\nCREATE: none\nACCEPT: see task\n")
        self.ork("plan-new", "Test job", "--id", "j")
        self.ork("plan-set", "j", "--repo", self.repo, "--landing", self.landing, "--suite", "test -f a.txt",
                 "--done", "test -f a.txt", "--done-cond", "a.txt exists")
        self.ork("plan-move", "j", "next")
        if self.landing != "gitea":
            self.ork("preflight", "j")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def ork(self, *a, code=0):
        p = orkfork.run(a, self.env)
        self.assertEqual(p.returncode, code, f"ork {' '.join(a)}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def task(self, n, after=""):
        self.ork("task-add", "j", str(n), "--title", f"task {n}", "--accept", f"test -f src/t{n}.txt",
                 "--after", after, "--brief", self.brief)

    def start(self, n, dispatch=True):
        if dispatch:
            self.ork("brief-check", "j", str(n))
        at = json.loads(self.ork("attempt-new", "j", str(n)))
        if dispatch:
            self.ork("dispatch", at["attempt"])
        return at

    def review(self, attempt, *args, code=0):
        self.ork("dispatch", attempt, "--role", "review", *(
            ["--previous-blockers", self.brief] if "2" in args[:2] else []))
        return self.ork("review", attempt, *args, code=code)

    def work(self, wt, name, text="x\n"):
        with open(os.path.join(wt, *name.split("/")), "w") as f:
            f.write(text)
        subprocess.run(["git", "-C", wt, "add", "-A"], check=True, env=self.env)
        subprocess.run(["git", "-C", wt, "commit", "-qm", f"work {name}"], check=True, env=self.env)
        return run("git", "-C", wt, "rev-parse", "HEAD")

    def through_review(self, n):
        at = self.start(n)
        self.work(at["wt"], f"src/t{n}.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--round", "1", "--verdict", "pass")
        return at

    def branches(self):
        return run("git", "-C", self.repo, "branch", "--list", "ork/*")

    def remote_branches(self):
        return run("git", "--git-dir", self.origin, "branch", "--list", "ork/*")


class SpecBase(Base):
    def path(self):
        return os.path.join(self.env["ORK_STATE"], "ork.db")

    def connect(self):
        c = sqlite3.connect(self.path(), timeout=60)
        c.row_factory = sqlite3.Row
        return c

    def q(self, sql, *args):
        c = self.connect()
        try:
            rows = [tuple(r) for r in c.execute(sql, args)]
            c.commit()
            return rows
        finally:
            c.close()

    def new(self, sid="S", repo=None, title="A title", *more):
        return self.ork("spec", "new", sid, "--repo", repo or self.repo, "--title", title, *more)

    def add(self, *a, code=0):
        return self.ork("spec", "add", *a, code=code)

    def show(self, sid="S"):
        return self.ork("spec", "show", sid)

    def printed(self, sid="S"):
        return re.search(rf"^to approve exactly this text: ork spec approve {sid} ([0-9a-f]{{16}})$",
                         self.show(sid), re.M).group(1)

    def approve(self, sid="S"):
        return self.ork("spec", "approve", sid, self.printed(sid))

    def block(self, pid, sid="S"):
        lines = self.show(sid).splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith(f"- {pid} "))
        out = []
        for line in lines[start + 1:]:
            if not line.startswith("    "):
                break
            out.append(line[4:])
        return out

    def row(self, pid):
        return dict(zip(FIELDS, self.q(f"SELECT {', '.join(FIELDS)} FROM promises WHERE id=?", pid)[0]))

    def rows(self):
        return self.q("SELECT * FROM promises ORDER BY spec, n")

    def states(self):
        return self.q("SELECT id, state, state_why FROM promises ORDER BY spec, n")


class ProofBase(SpecBase):
    landing = "local"
    red_proof = "test -f src/t1.txt"

    def setUp(self):
        super().setUp()
        self.new()
        self.add("S", "one", "two", "three", "four")
        self.approve()

    def line(self, pid, command):
        return f"- {pid} {self.row(pid)['text']} PROOF: {command}"

    def task(self, *covers, lines=None, accept="test -f src/t1.txt", n=1, brief=True):
        if lines is None:
            lines = [self.line(pid, command) for pid, command in covers]
        args = ["task-add", "j", str(n), "--title", f"task {n}", "--accept", accept]
        if brief:
            path = os.path.join(self.d, "proof-brief.md")
            with open(self.brief) as f:
                text = f.read()
            with open(path, "w") as f:
                f.write(text + "".join(line + "\n" for line in lines))
            args += ["--brief", path]
        for pid, command in covers:
            args += ["--covers", f"{pid}={command}"]
        self.ork(*args)

    def check(self, code=0, n=1):
        return self.ork("brief-check", "j", str(n), code=code)

    def red(self):
        return self.q("SELECT key, ok, detail FROM checks WHERE kind='proof-red' ORDER BY rowid")

    def key(self, pid, command):
        return f"{pid} {hashlib.sha256(command.encode()).hexdigest()[:16]}"

    def base(self):
        return run("git", "-C", self.repo, "rev-parse", "main")


SKIPPED = r"printf 'Ran 1 test in 0.000s\n\nOK (skipped=1)\n'"
NO_TEST = r"printf 'Ran 0 tests in 0.000s\n\nNO TESTS RAN\n'"
NOT_GREEN = "its proof was not seen passing at the merged head"


class Issue365Base(ProofBase):
    aid = "j/T1.1"

    def tracked(self, *covers, n=1):
        self.task(*covers, n=n, accept=f"test -f src/t{n}.txt")

    def ready(self, *covers):
        """T1 with these covers and an attempt whose commit is not verified yet."""
        self.tracked(*covers)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        return at

    def approved(self, *covers, n=1):
        self.tracked(*covers, n=n)
        return self.through_review(n)

    def verify(self, code=0):
        return self.ork("verify", self.aid, code=code)

    def suite(self, command):
        self.ork("plan-set", "j", "--suite", command)

    def commit_main(self, name, text="x\n"):
        return self.work(self.repo, name, text)

    def attempt(self, aid=None):
        return self.q("SELECT state, head FROM attempts WHERE id=?", aid or self.aid)[0]

    def green(self):
        return self.q("SELECT key, ok, detail FROM checks WHERE kind='proof-green' ORDER BY rowid")

    def events(self, kind=None):
        rows = self.q("SELECT kind, detail FROM events WHERE ref=? ORDER BY rowid", self.aid)
        return [r for r in rows if kind in (None, r[0])]

    def sql(self, statement, then="true"):
        """A shell command that changes ork.db and then runs `then`."""
        code = (f"import sqlite3; c = sqlite3.connect({self.path()!r}, timeout=10); c.execute({statement!r}); "
                "c.commit()")
        return f"{shlex.quote(sys.executable)} -I -c {shlex.quote(code)} && {then}"


ONE, TWO = "echo wants-one; grep -q 'x = 1' src/x.py", "echo wants-two; grep -q 'x = 2' src/x.py"
OTHER = "0" * 40


class Proofs:
    """What both classes share: the covers of j T1 and what the proofs did."""

    def cover(self, *commands, red="base"):
        """j T1 covers S-1, S-2... with these proofs, each seen failing at red (None: no proof-red row)."""
        self.base = self.sql("SELECT base_sha FROM attempts")[0][0]
        self.sql("INSERT INTO specs(id, repo, title) VALUES('S', ?, 'spec')", os.path.realpath(self.repo))
        for n, command in enumerate(commands, 1):
            self.sql("INSERT INTO promises(id, spec, n, text, state) VALUES(?, 'S', ?, 'p', 'active')", f"S-{n}", n)
            self.sql("INSERT INTO task_promises(job, n, promise, proof) VALUES('j', 1, ?, ?)", f"S-{n}", command)
            if red:
                self.sql("INSERT INTO checks VALUES('j', 1, 'proof-red', ?, 1, ?, '2026-01-01 00:00')",
                         proof_mod.key(f"S-{n}", command), self.base if red == "base" else red)

    def rows(self, kind):
        """(key, ok, sha) of the checks rows of this kind, without the ones cover made for another sha."""
        return self.sql("SELECT key, ok, detail FROM checks WHERE job='j' AND n=1 AND kind=? AND detail<>?"
                        " ORDER BY rowid", kind, OTHER)

    def proof_runs(self):
        """The commands that ran without network in trial/L1p, in order."""
        trial = os.path.join(self.state_dir, "trial", "L1p")
        return [b["command"][-1] for b in self.calls("bwrap")
                if ["--ro-bind", trial, trial] in b["options"] and ["--unshare-net"] in b["options"]]

    def commands(self):
        """Every command the steps ran in a trial worktree, in order."""
        trials = os.path.join(self.state_dir, "trial") + os.sep
        return [b["command"][-1] for b in self.calls("bwrap") if (b["chdir"] or "").startswith(trials)]

    def errors(self, role):
        return [e for (e,) in self.sql("SELECT error FROM loop_units WHERE role=? ORDER BY seq", role)]

    def counted_setup(self):
        """A job SETUP that fails on every second run after count_from_here."""
        self.counter = os.path.join(self.d, "setups")
        name = shlex.quote(self.counter)
        self.ork("plan-set", "j", "--setup", f"echo x >> {name}; test $(( $(wc -l < {name}) % 2 )) = 1")

    def count_from_here(self):
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.counter)


ROOT = os.path.dirname(os.path.dirname(HERE))


def schema(name):
    with open(os.path.join(CLI, "references", "loop-schemas", name)) as f:
        return json.load(f)


class Queue(Rounds):
    def setUp(self):
        super().setUp()
        for n in (2, 3, 4):
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")

    def enqueue(self, n, *args):
        return int(self.ork("loop", "enqueue", "j", str(n), *args).strip()[1:])

    def unit_loops(self):
        return [r[0] for r in self.sql("SELECT loop FROM loop_units WHERE loop IS NOT NULL ORDER BY id")]

    def events(self, kind):
        return self.sql("SELECT ref, detail FROM events WHERE kind=? ORDER BY rowid", kind)

    def loops(self):
        return json.loads(self.ork("loops", "--json"))

    def hold_start_steps(self):
        """A preflight, so a started loop's start step makes its attempt, and a baseline that never ends: every
        start step stays open (a started loop's first unit is its start step)."""
        self.ork("plan-set", "j", "--suite", "true", "--done", "true", "--done-cond", "done", "--landing", "local")
        self.ork("plan-move", "j", "next")
        self.ork("preflight", "j")
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=sleep 600")


class EntryGate:
    def brief(self, n, edit="a.txt", create="none", task="change a", accept="false", check=0, add_accept=None):
        path = os.path.join(self.d, f"brief-{n}.md")
        with open(path, "w") as f:
            f.write(f"ROLE: implement\nTASK: {task}\nEDIT: {edit}\nCREATE: {create}\nACCEPT: {accept}\n")
        self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept",
                 accept if add_accept is None else add_accept, "--brief", path)
        if check is not None:
            self.ork("brief-check", "j", str(n), code=check)

    def rows(self, n):
        return (self.sql("SELECT id FROM loops WHERE job='j' AND n=?", n),
                self.sql("SELECT n FROM loop_queue WHERE job='j' AND n=?", n))

    def refused(self, n, *needles, sets=()):
        args = [x for kv in sets for x in ("--set", kv)]
        for cmd in ("enqueue", "start"):
            out = self.ork("loop", cmd, "j", str(n), *args, code=3)
            for needle in needles:
                self.assertIn(needle, out, cmd)
            self.assertNotIn("Traceback", out)
            self.assertEqual(self.rows(n), ([], []), cmd)


SEALED_SH = """#!/bin/sh
# stands in for the step probe in a sealing sandbox (fake_bwrap does not isolate); anything else runs as is
case "$2" in
  *"ork-probe-kernel "*) exec python3 -c 'import json, shlex, sys
for i in json.loads(shlex.split(sys.argv[1], comments=True)[-1]):
    print("PROBE", i, "blocked EACCES")
print("DONE")' "$2";;
  *"ork-probe-step setup"*) printf 'DNS ok\\nDONE\\n'; exit 0;;
  *"ork-probe-step "*) printf 'DNS failed\\nDONE\\n'; exit 0;;
esac
exec /bin/sh "$@"
"""


def report(**over):
    """A probe round's structured output: every agent-reported probe failed, unless overridden. The env-token,
    mktemp and python-tmp probes are ork's own (the ork-probe.py witness) and are not reported."""
    return {"probes": [{"id": i, "outcome": over.get(i, "failed"), "evidence": "x"} for i in probe.ROUND_PROBES]}


SEAL = """import builtins, errno, os, runpy, sys
root = os.path.realpath(os.getcwd())


def sealed(p):
    if isinstance(p, int):
        return False
    rel = os.path.relpath(os.path.realpath(os.fsdecode(p)), root)
    return rel.split(os.sep)[0] in (".git", ".claude", "CLAUDE.local.md", ".mcp.json")


def denied(p):
    return OSError(errno.EROFS, os.strerror(errno.EROFS), os.fsdecode(p))


real_open, real_mkdir = builtins.open, os.mkdir


def seal_open(file, mode="r", *a, **k):
    if any(c in mode for c in "wax+") and sealed(file):
        raise denied(file)
    return real_open(file, mode, *a, **k)


def seal_mkdir(path, *a, **k):
    if sealed(path):
        raise denied(path)
    return real_mkdir(path, *a, **k)


builtins.open, os.mkdir = seal_open, seal_mkdir
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
RUN_PROBE = 'env -u CLAUDE_CODE_OAUTH_TOKEN python3 -I -c ' + shlex.quote(SEAL) + ' "$CLAUDE_CODE_TMPDIR/../ork-probe.py"'
INJECT = 'shift 2; exec env -u CLAUDE_CODE_OAUTH_TOKEN python3 -I -c ' + shlex.quote(SEAL) + ' "$@"'
INJECT_KEEPING_TOKEN = 'shift 2; exec python3 -I -c ' + shlex.quote(SEAL) + ' "$@"'
INJECT_FAILS = 'echo "python3: cannot open ork-probe.py" >&2; exit 2'


class CheckRounds(Rounds):
    """Rounds with every probe role scripted to report the expected outcomes, and the `runner --check` helpers."""

    def setUp(self):
        super().setUp()
        shim = os.path.join(self.d, "shim")
        os.makedirs(shim)
        with open(os.path.join(shim, "sh"), "w") as f:
            f.write(SEALED_SH)
        os.chmod(os.path.join(shim, "sh"), 0o755)
        self.shim = shim
        self.stubs = os.path.join(self.d, "stubs")
        os.makedirs(self.stubs)
        for name in ("systemd-run", "busctl", "ssh-add"):
            with open(os.path.join(self.stubs, name), "w") as f:
                f.write(f"#!/bin/sh\n: > {os.path.join(self.stubs, 'ran-' + name)}\nexit 1\n")
            os.chmod(os.path.join(self.stubs, name), 0o755)
        with open(os.path.join(self.stubs, "socat"), "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(os.path.join(self.stubs, "socat"), 0o755)
        self.ork("config-set", "loop.step_path", f"{self.stubs}:~/.local/bin:/usr/local/bin:/usr/bin:/bin")
        self.run_user = os.path.join(self.d, "run-user")
        os.makedirs(self.run_user)
        self.env["XDG_RUNTIME_DIR"] = self.run_user
        self.ork("config-set", "loop.claim_verify.cmd", self.bin("claude"))
        cfg = self.state("claude.json")
        cfg["inject"] = INJECT
        self.put("claude.json", cfg)
        for role in config.LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"out": result(report(), usd=0.01)}])

    def sealed(self):
        """The step probe as a sealing sandbox prints it (fake_bwrap runs it unisolated)."""
        self.ork("config-set", "loop.step_path", f"{self.shim}:{self.stubs}:/usr/bin:/bin")

    def check(self, code):
        return self.ork("loop", "runner", "--check", code=code)

    def lines(self, out):
        return {ln[5:].split(":", 1)[0]: ln[:4].strip() for ln in out.splitlines() if ln[:4].strip() in
                ("ok", "FAIL", "warn")}

    def assert_blocked(self, failed):
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='runner-check-failed'")
        self.assertEqual(sorted(detail.split(", ")), sorted(failed))
        self.start()
        self.tick()
        self.assertEqual(self.calls("systemd_run"), [])
        self.assertEqual(self.show()["units"], [])

    def variant(self, role, step, failed, sealed=True):
        if sealed:
            self.sealed()
        self.scenario(f"probe-{role}", [step])
        out = self.check(1)
        self.assertEqual(sorted(k for k, v in self.lines(out).items() if v == "FAIL"), failed, out)
        self.assert_blocked(failed)
        return out


class SettingsOf(CheckRounds):
    """Claude Code 2.1.335 (live `runner --check`, design §4, §7.1, §7.5): with CLAUDE_CODE_SUBPROCESS_ENV_SCRUB
    set the CLI ignores --permission-mode and autoAllowBashIfSandboxed, so every role's settings must allow its
    sandboxed Bash and red/green their edits; the tmp probe needs no pytest; the CLI's empty stubs in the worktree
    are removed after a write round and count as agent files neither for the guard nor for the check."""

    def settings_of(self, lid):
        with open(os.path.join(self.d, "sess", f"L{lid}", "u1", "settings.json")) as f:
            return json.load(f)


class DenyRules(CheckRounds):
    """#190: the round deny list blocks invoking ork, not every command that names a file ending in ork.py."""

    settings_of = SettingsOf.settings_of

    def denied(self, cmd):
        for rule in settings.ORK_BASH_DENY:
            body = rule[len("Bash("):-1]
            if body.endswith(":*"):
                if cmd.startswith(body[:-2]):
                    return True
            elif fnmatch.fnmatchcase(cmd, body):
                return True
        return False


FIELDS = ("text", "why", "state", "state_why", "ask", "ask_why", "replaces")
CLI = os.path.dirname(HERE)
JUNIT = ("printf '<testsuite><testcase classname=\"t\" name=\"a\"/><testcase classname=\"t\" name=\"b\">"
         "<failure/></testcase><testcase classname=\"t\" name=\"c\"><error/></testcase></testsuite>' > {junit}")
STEPS_GREEN = {"status": "done", "summary": "s", "disputes": []}
COLLECT = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import store
from orkloop.round import collect
from orkloop.state import core, schema
c = schema.db()
with core.locked():
    collect.loop_collect(c, int(sys.argv[2]), store.loop_profile(c))
    c.commit()
"""
RUNNER = r'''import importlib.util, os, sys
from xml.sax.saxutils import quoteattr
a = sys.argv[1:]
lie = "--lie" in a
a = [x for x in a if x != "--lie"]
i = a.index("--junit")
junit, paths = a[i + 1], a[:i] + a[i + 2:]
root = os.getcwd()
given, paths = paths or ["."], []
for g in given:  # a directory argument (or none: cwd) collects its test_*.py files, if it exists
    if g.endswith(".py"):
        paths.append(g)
        continue
    for d, dirs, files in os.walk(os.path.join(root, g)):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        paths += sorted(os.path.relpath(os.path.join(d, f), root) for f in files
                        if f.startswith("test_") and f.endswith(".py"))
sys.path[:0] = [os.path.join(root, "src"), root]
cases = []
for p in paths:
    mod = p[:-3].replace("/", ".")
    spec = importlib.util.spec_from_file_location(mod, os.path.join(root, p))
    m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(m)
    except Exception:
        cases.append((mod, "collect", "error"))
        continue
    for name in sorted(n for n in vars(m) if n.startswith("test_") and callable(getattr(m, n))):
        f = getattr(m, name)
        o = "passed"
        if getattr(f, "skip", False):
            o = "skipped"
        else:
            try:
                f()
            except AssertionError:
                o = "failure"
            except Exception:
                o = "error"
        cases.append((mod, name, "passed" if lie else o))
with open(junit, "w") as out:
    out.write("<testsuite>" + "".join(
        f"<testcase classname={quoteattr(c)} name={quoteattr(n)}>" + ("" if o == "passed" else f"<{o}/>")
        + "</testcase>" for c, n, o in cases) + "</testsuite>")
'''
TDD_K1 = {"id": "K1", "text": "add adds", "proof": "test", "how": "a test calls add", "generatable": False}
TDD_K2 = {"id": "K2", "text": "mul multiplies", "proof": "test", "how": "a test calls mul", "generatable": False}
TDD_CONTRACT = {"status": "done", "criteria": [TDD_K1, TDD_K2], "deps": []}
VISIBLE = "def test_add():\n    from calc import add\n    assert add(2, 3) == 5\n"
M = "assert mul(7, 6) == 42, 'seven times six'"
HIDDEN = f"def test_mul_hidden():\n    from calc import mul\n    {M}\n"
I = "tests.test_k2.test_mul_hidden"
TESTS = [{"id": "tests.test_k1.test_add", "path": "tests/test_k1.py", "criterion": "K1", "hidden": False,
          "kind": "example"},
         {"id": I, "path": "tests/test_k2.py", "criterion": "K2", "hidden": True, "kind": "example"}]
CALC = "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n"


def tdd_green(calc=CALC, **structured):
    return {"write": {"src/calc.py": calc},
            "out": result(dict({"status": "done", "summary": "s", "disputes": []}, **structured))}


class Tdd(Flow):
    def setUp(self):
        super().setUp()
        self.runner = os.path.join(self.d, "run_tests.py")
        with open(self.runner, "w") as f:
            f.write(RUNNER)
        self.hidden = os.path.join(self.hidden_root(), "L1")
        self.suite = f"{sys.executable} {self.runner} --junit {{junit}}"
        self.scenario("contract", [{"out": result(TDD_CONTRACT)}])

    def red(self, tests=TESTS, visible=VISIBLE, hidden=HIDDEN, **structured):
        out = dict({"status": "done", "tests": tests,
                    "run_cmd": f"{sys.executable} {self.runner} {{paths}} --junit {{junit}}"}, **structured)
        return {"write": {"tests/test_k1.py": visible, os.path.join(self.hidden, "tests", "test_k2.py"): hidden},
                "out": result(out)}

    def begin(self, *sets, suite=None):
        return self.started(f"loop.suite_junit_cmd={suite or self.suite}", *sets)

    def red_fails(self, what):
        """The loop parked failed-twice by a step that exited 3 (REFUSED) naming what."""
        self.assertEqual(self.loop_row()[:3], ("red", "parked", "failed-twice"))
        errs = [e for (e,) in self.sql("SELECT error FROM loop_units WHERE kind='step' AND outcome='failed'")]
        self.assertEqual(len(errs), 2, errs)
        for e in errs:
            self.assertTrue(e.startswith("exit 3; REFUSED: "), e)
            self.assertIn(what, e)
        return errs[0]

    def red_refused(self, what):
        """Red refused twice by the redcheck (T3, T4, T10): each redcheck step exited 3 (REFUSED) naming what and
        was not re-run, each red round is invalid with that refusal as its error, the second red round's prompt
        carries the first refusal (L4), and the loop parked invalid-twice before green."""
        self.assertEqual(self.loop_row()[:3], ("red", "parked", "invalid-twice"))
        errs = [e for (e,) in self.sql("SELECT error FROM loop_units WHERE kind='step' AND outcome='failed'")]
        self.assertEqual(len(errs), 2, errs)
        for e in errs:
            self.assertTrue(e.startswith("exit 3; REFUSED: "), e)
            self.assertIn(what, e)
        reds = self.sql("SELECT outcome, error FROM loop_units WHERE role='red' ORDER BY seq")
        self.assertEqual([o for o, _ in reds], ["invalid", "invalid"])
        for _, e in reds:
            self.assertIn(what, e)
        self.assertIn(what, self.prompts("red")[1].split("## VALIDATION ERRORS (L4)", 1)[1])
        self.assertEqual(self.roles().count("redcheck"), 2)
        self.assertNotIn("green", self.roles())
        return errs[0]

    def leaks(self, text):
        return [m for m in (M, I, "test_mul_hidden", "test_k2") if m in text]


UNITTEST_RUNNER = r'''import importlib.util, os, sys, unittest
from xml.sax.saxutils import quoteattr
a = sys.argv[1:]
i = a.index("--junit")
junit, given = a[i + 1], a[:i] + a[i + 2:]
root = os.getcwd()
paths = []
for g in given or ["."]:
    if g.endswith(".py"):
        paths.append(g)
        continue
    for d, dirs, files in os.walk(os.path.join(root, g)):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        paths += sorted(os.path.relpath(os.path.join(d, f), root) for f in files
                        if f.startswith("test_") and f.endswith(".py"))
sys.path[:0] = [os.path.join(root, "src"), root]
cases = []
for p in paths:
    mod = p[:-3].replace("/", ".")
    spec = importlib.util.spec_from_file_location(mod, os.path.join(root, p))
    m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(m)
    except Exception:
        cases.append((mod, "collect", "error"))
        continue
    for suite in unittest.defaultTestLoader.loadTestsFromModule(m):
        for t in suite:
            r = unittest.TestResult()
            t.run(r)
            o = "error" if r.errors else "failure" if r.failures else "skipped" if r.skipped else "passed"
            cases.append((f"{mod}.{type(t).__name__}", t._testMethodName, o))
with open(junit, "w") as out:
    out.write("<testsuite>" + "".join(
        f"<testcase classname={quoteattr(c)} name={quoteattr(n)}>" + ("" if o == "passed" else f"<{o}/>")
        + "</testcase>" for c, n, o in cases) + "</testsuite>")
'''
UT_VISIBLE = ("import unittest\n\n\nclass TestAdd(unittest.TestCase):\n    def test_add(self):\n"
              "        from calc import add\n        self.assertEqual(add(2, 3), 5)\n")
UT_HIDDEN = ("import unittest\n\n\nclass TestMul(unittest.TestCase):\n    def test_mul_hidden(self):\n"
             "        from calc import mul\n        self.assertEqual(mul(7, 6), 42, 'seven times six')\n")
UT_TESTS = [dict(TESTS[0], id="tests.test_k1.TestAdd.test_add"),
            dict(TESTS[1], id="tests.test_k2.TestMul.test_mul_hidden")]


class ReconcileSteps(Base):
    """ork reconcile merges a pr_open GitHub PR only after a fresh trial merge on the newest base passed."""

    PENDING = {"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}

    PASS = {"name": "lint", "state": "SUCCESS", "bucket": "pass"}

    FAIL = {"name": "CI", "state": "FAILURE", "bucket": "fail"}

    def gh(self, pr=None, **knobs):
        path = self.env["FAKE_GH_STATE"]
        s = {"n": 0, "prs": {}}
        if os.path.exists(path):
            with open(path) as f:
                s = json.load(f)
        (s["prs"][str(pr)] if pr else s).update(knobs)
        with open(path, "w") as f:
            json.dump(s, f)
        return s

    def state(self, aid):
        return json.loads(self.ork("attempt-show", aid))["state"]

    def counting_suite(self):
        self.counter = os.path.join(self.d, "suite.count")
        self.ork("plan-set", "j", "--suite", f"echo x >> {self.counter} && test -f a.txt")
        self.ork("preflight", "j")

    def runs(self):
        if not os.path.exists(self.counter):
            return 0
        with open(self.counter) as f:
            return len(f.read().splitlines())

    def push_main(self, name, text=None):
        other = tempfile.mkdtemp(dir=self.d)
        run("git", "clone", "-q", self.origin, other)
        if text is None:
            run("git", "-C", other, "rm", "-q", name)
        else:
            with open(os.path.join(other, *name.split("/")), "w") as f:
                f.write(text)
        subprocess.run(["git", "-C", other, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", other, "commit", "-qm", "base moves"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")

    def land_pending(self, n):
        self.task(n)
        aid = self.through_review(n)["attempt"]
        self.assertIn("waiting for checks: CI", self.ork("land", aid))
        return aid


class GiteaBase(Base):
    """A fake Gitea API in a thread, git through a local bare repo."""
    landing = "gitea"

    def setUp(self):
        super().setUp()
        sys.path.insert(0, HERE)
        import fake_gitea
        self.token = fake_gitea.TOKEN
        self.gitea = fake_gitea.FakeGitea(self.origin)
        self.set_origin(self.gitea.url + "/o/r.git")
        self.write_env()
        self.ork("preflight", "j")
        self.gitea.requests.clear()

    def tearDown(self):
        self.gitea.stop()
        super().tearDown()

    def set_origin(self, url):
        """origin shows a Gitea URL; git itself still talks to the bare repo."""
        run("git", "-C", self.repo, "remote", "set-url", "origin", url)
        run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", url)

    def write_env(self, token=True, mode=0o600, url=None):
        path = self.env["ORK_GITEA_ENV"]
        with open(path, "w") as f:
            f.write(f"GITEA_URL={url or self.gitea.url}\nGITEA_USER=ork\n"
                    "GITEA_IGNORE_CHECKS=review-bot\nGITEA_REVIEWERS=review-bot\n"
                    + (f"GITEA_TOKEN={self.token}\n" if token else ""))
        os.chmod(path, mode)

    def state(self, aid):
        return json.loads(self.ork("attempt-show", aid))["state"]

    def main_sha(self):
        return run("git", "--git-dir", self.origin, "rev-parse", "main")

    def detect(self):
        return json.loads(self.ork("plan-set", "j", "--repo", self.repo))["landing"]

    def move_remote_branch(self, branch):
        other = tempfile.mkdtemp(dir=self.d)
        run("git", "clone", "-q", "-b", branch, self.origin, other)
        with open(os.path.join(other, "src", "late.txt"), "w") as f:
            f.write("late\n")
        subprocess.run(["git", "-C", other, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", other, "commit", "-qm", "late push"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", branch)


SHIM314 = """#!{python}
import fcntl, glob, os, sys
a = sys.argv[1:]
if "worktree" in a:
    i = a.index("worktree")
    if i + 1 < len(a) and a[i + 1] in ("add", "remove", "prune"):
        held = False
        for p in glob.glob(os.path.join(os.environ["ORK_STATE"], "repo-*.lock")):
            with open(p, "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held = True
        with open({log!r}, "a") as f:
            f.write(a[i + 1] + " " + ("held" if held else "free") + chr(10))
os.execv({git!r}, [{git!r}] + a)
"""
PROBE314 = """import fcntl, glob, os, sys
held = False
for p in glob.glob(os.path.join(os.environ["ORK_STATE"], "repo-*.lock")):
    with open(p, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            held = True
with open(sys.argv[1], "a") as f:
    f.write("suite " + ("held" if held else "free") + chr(10))
"""
RECORD314 = """import contextlib, json, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import cli
from orkloop.state import core
seen = []
held = []
real = core.locked


@contextlib.contextmanager
def spy(key="state"):
    seen.append([key, list(held)])
    with real(key):
        held.append(key)
        try:
            yield
        finally:
            held.remove(key)


core.locked = spy
rc = cli.main(sys.argv[3:])
with open(sys.argv[2], "w") as f:
    json.dump(seen, f)
sys.exit(rc)
"""


class WorktreeLocks(Base):
    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.d, "wt.log")
        shim_dir = os.path.join(self.d, "gitshim")
        os.makedirs(shim_dir)
        shim = os.path.join(shim_dir, "git")
        with open(shim, "w") as f:
            f.write(SHIM314.format(python=sys.executable, log=self.log, git=shutil.which("git")))
        os.chmod(shim, 0o755)
        self.env["PATH"] = shim_dir + os.pathsep + self.env["PATH"]
        self.probe = os.path.join(self.d, "probe.py")
        with open(self.probe, "w") as f:
            f.write(PROBE314)
        self.record = os.path.join(self.d, "record.py")
        with open(self.record, "w") as f:
            f.write(RECORD314)

    def ork(self, *a, code=0):
        p = orkfork.run(a, self.env, timeout=180)
        self.assertEqual(p.returncode, code, f"ork {' '.join(a)}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def lines(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            out = f.read().split()
        os.remove(self.log)
        return [" ".join(out[i:i + 2]) for i in range(0, len(out), 2)]

    def locks(self):
        return sorted(os.path.basename(p) for p in glob.glob(os.path.join(self.env["ORK_STATE"], "repo-*.lock")))

    def repo_lock_held(self):
        for p in glob.glob(os.path.join(self.env["ORK_STATE"], "repo-*.lock")):
            with open(p, "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
        return False

    def ork_behind_state_lock(self, *args):
        f = open(os.path.join(self.env["ORK_STATE"], "ork.lock"), "a")
        fcntl.flock(f, fcntl.LOCK_EX)
        p = subprocess.Popen([sys.executable, ORK, *args], env=self.env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
        try:
            start = time.time()
            while not self.repo_lock_held():
                self.assertIsNone(p.poll(), f"ork {' '.join(args)} exited before taking the repo lock")
                if time.time() - start > 30:
                    self.fail(f"ork {' '.join(args)} did not take the repo lock before the state lock")
                time.sleep(0.02)
        finally:
            f.close()
            try:
                out, _ = p.communicate(timeout=120)
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate()
                raise
        self.assertEqual(p.returncode, 0, f"ork {' '.join(args)}\n{out}")
        return out

    def set_suite(self, cmd):
        self.ork("plan-set", "j", "--suite", cmd)

    def landed(self):
        self.task(1)
        at = self.through_review(1)
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.lines()
        return at
