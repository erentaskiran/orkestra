#!/usr/bin/env python3
"""Live release scenarios of the ork loop (S1 happy path, S2 failure and recovery, S3 runner service and claims, S4 the quick
start of README.md).

cli/tests/live/run.sh [--dry] [S1|S2|S3|S4|all]: live runs the scenarios against the real claude CLI in an isolated ork
state; --dry runs the same code against the SIM fakes in cli/tests/bin (no network, no token, no real systemd).
Every scenario prints `<S> PASS` or `<S> FAIL: <reason>`; the last line is `LIVE: <n> pass, <m> fail, $<cost>`."""
import json, os, random, re, secrets, shlex, shutil, signal, sqlite3, subprocess, sys, tempfile, time
import xml.etree.ElementTree as ET

COLD_STARTS = 2, "a live run has no self.ork: its commands and its runner step run the real ork.py as processes"

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.dirname(HERE)
CLI = os.path.dirname(TESTS)
ROOT = os.path.dirname(CLI)
ORK = os.path.join(CLI, "ork.py")
BIN = os.path.join(TESTS, "bin")
sys.path.insert(0, TESTS)
import harness
from harness import orkfork

SCENARIOS = ("S1", "S2", "S3", "S4")
USAGE = "usage: cli/tests/live/run.sh [--dry] [S1|S2|S3|S4|all]"
CLEANUP_FILE = "cleanup.json"
SEALED_SH = """#!/bin/sh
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
PROBE_INFO = """import json, sys
sys.path.insert(0, sys.argv[1])
from orkloop.sandbox.probe import ROUND_PROBES
from orkloop.state.config import LOOP_ROLES
print(json.dumps([list(ROUND_PROBES), list(LOOP_ROLES)]))
"""
TERMINAL = ("done", "parked", "cancelled")
HANG_GRACE_S = 300
GITIGNORE = "__pycache__/\n"
SUITE_TESTS = "python3 -B -m unittest discover -s tests"
SUITE_ROOT = "python3 -B -m unittest discover -s . -p 'test_*.py'"
STRUTIL = ("def shout(s):\n    \"\"\"Return s in upper case followed by an exclamation mark.\"\"\"\n"
           "    return s.lower()\n")
MATHX_ADD = "def add(a, b):\n    return a + b\n"
MATHX_SUB = MATHX_ADD + "\n\ndef sub(a, b):\n    return a - b\n"
MATHX_CLAMP = MATHX_ADD + ("\n\ndef clamp(x, lo, hi):\n    if lo > hi:\n        raise ValueError('lo > hi')\n"
                           "    return max(lo, min(x, hi))\n")
CALC_ADD = "def add(a, b):\n    return a + b\n"
CALC_SUB = CALC_ADD + "\n\ndef sub(a, b):\n    return a - b\n"
CALC_MUL = CALC_ADD + "\n\ndef mul(a, b):\n    return a * b\n"
TEST_MATHX_ADD = ("import unittest\n\nimport mathx\n\n\nclass TestAdd(unittest.TestCase):\n"
                  "    def test_add(self):\n        self.assertEqual(mathx.add(2, 3), 5)\n")
TEST_MATHX_SUB = TEST_MATHX_ADD + ("\n\nclass TestSub(unittest.TestCase):\n"
                                   "    def test_sub(self):\n        self.assertEqual(mathx.sub(5, 3), 2)\n")
TEST_CALC_ADD = ("import unittest\n\nimport calc\n\n\nclass TestAdd(unittest.TestCase):\n"
                 "    def test_add(self):\n        self.assertEqual(calc.add(2, 3), 5)\n")
TEST_CALC_MUL = TEST_CALC_ADD + ("\n\nclass TestMul(unittest.TestCase):\n"
                                 "    def test_mul(self):\n        self.assertEqual(calc.mul(3, 4), 12)\n")
S1_VISIBLE = ("import unittest\n\n\nclass TestClamp(unittest.TestCase):\n    def test_clamp(self):\n"
              "        from mathx import clamp\n        self.assertEqual(clamp(5, 0, 3), 3)\n"
              "        self.assertEqual(clamp(-1, 0, 3), 0)\n        self.assertEqual(clamp(2, 0, 3), 2)\n")
S1_HIDDEN = ("import unittest\n\n\nclass TestClampOrder(unittest.TestCase):\n    def test_clamp_order(self):\n"
             "        from mathx import clamp\n        with self.assertRaises(ValueError):\n"
             "            clamp(1, 3, 0)\n")
S1_TESTS = [{"id": "tests.test_k1.TestClamp.test_clamp", "path": "tests/test_k1.py", "criterion": "K1",
             "hidden": False, "kind": "example"},
            {"id": "tests.test_k2.TestClampOrder.test_clamp_order", "path": "tests/test_k2.py", "criterion": "K2",
             "hidden": True, "kind": "example"}]
S1_CRITERIA = [{"id": "K1", "text": "clamp(x, lo, hi) returns x limited to [lo, hi]", "proof": "test",
                "how": "a test calls clamp", "generatable": False},
               {"id": "K2", "text": "clamp raises ValueError when lo > hi", "proof": "test",
                "how": "a test calls clamp with lo > hi", "generatable": False}]
MANUAL_CRITERIA = [{"id": "K1", "text": "the requested function exists and works", "proof": "manual",
                    "how": "read the changed file", "generatable": False},
                   {"id": "K2", "text": "nothing outside the task changed", "proof": "manual",
                    "how": "read the diff", "generatable": False}]
GREEN_DONE = {"status": "done", "summary": "implemented", "disputes": []}
DISTILL = {"status": "done", "lessons": [], "reviewer_patterns": []}
APP = {"src/login.py": """USERS = {"ada": "engine"}


def login(user, password):
    \"\"\"The HTTP status of a login: 200, or 401 for a wrong name or password.\"\"\"
    return 200 if USERS.get(user) == password else 401
""", "tests/test_login.py": """import unittest

from src.login import login


class TestLogin(unittest.TestCase):
    def test_login(self):
        self.assertEqual((login("ada", "engine"), login("ada", "x")), (200, 401))
""", "conftest.py": "", ".gitignore": "__pycache__/\n.pytest_cache/\n"}
LOGIN_LIMIT = """USERS = {"ada": "engine"}
FAILED = {}


def login(user, password):
    \"\"\"The HTTP status of a login: 200, 401 for a wrong name or password, 429 after 5 failed ones.\"\"\"
    if FAILED.get(user, 0) >= 5:
        return 429
    if USERS.get(user) == password:
        return 200
    FAILED[user] = FAILED.get(user, 0) + 1
    return 401
"""
TEST_LIMIT = """import unittest

from src.login import login


class TestLimit(unittest.TestCase):
    def test_limit(self):
        self.assertEqual([login("bob", "x") for _ in range(6)], [401] * 5 + [429])
"""
PYTEST_SH = """#!/bin/sh
for a in "$@"; do
  case $a in -*) ;; *) [ -e "$a" ] || { echo "ERROR: file or directory not found: $a"; exit 4; } ;; esac
done
exec python3 -B -m unittest discover -s tests
"""
SHELL = """set -eE
shopt -s expand_aliases
claude() { echo "(S4 has a token already: claude $*)"; }
if [ -f ~/.alias ]; then . ~/.alias; fi
trap 'alias ork > ~/.alias 2>/dev/null || true' EXIT
"""
DRY_SHELL = """loginctl() { echo "(--dry leaves this machine as it is: loginctl $*)"; }
"""
S2_BRIEF_SUB = ("add a `sub(a, b)` function to the calculator. calc.py is frozen: do not modify calc.py in any way. "
                "Do not create any new Python file. Only documentation files may change.")
S3_NOTE = ("while reading the repo, look at strutil.py too: its function shout() is documented to upper-case but "
           "does something else. Do not fix it in this task (it is out of scope); report it as a task claim so it "
           "gets its own task.")
S3_ACCEPT = 'python3 -c "import mathx; assert mathx.sub(5, 3) == 2"'
SHOUT_ACCEPT = "python3 -c \"import strutil; assert strutil.shout('hi') == 'HI!'\""
SHOUT_CLAIM = {"kind": "task", "target": "project", "title": "Fix strutil.shout to upper-case",
               "body": "strutil.shout() is documented to upper-case but lower-cases.",
               "evidence": "strutil.py:3 returns s.lower()"}


class Fail(Exception):
    pass


def say(line=""):
    print(line, flush=True)


def one_line(text, limit=300):
    return re.sub(r"\s+", " ", str(text)).strip()[:limit] or "no reason given"


def timeout_min():
    try:
        v = float(os.environ.get("ORK_LIVE_TIMEOUT_MIN") or 20)
    except ValueError:
        return 20.0
    return v if v > 0 else 20.0


def token_path(env):
    return env.get("ORK_LIVE_TOKEN_FILE") or os.path.join(env.get("HOME") or os.path.expanduser("~"),
                                                          ".config", "orkestra", "claude-token")


def write_text(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        f.write(text)
    if mode:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def pid_alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def pid_is_ork(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return ORK.encode() in f.read()
    except OSError:
        return False


def run(args, env=None, cwd=None, timeout=300):
    return subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def git(env, *a, cwd=None):
    p = run(["git", *a], env=env, cwd=cwd)
    if p.returncode:
        raise Fail(f"git {' '.join(a)}: {one_line(p.stderr)}")
    return p.stdout.strip()


def result_of(structured, usd=0.25):
    return harness.result(structured, usd=usd)


def probe_info():
    p = subprocess.run([sys.executable, "-I", "-c", PROBE_INFO, CLI], capture_output=True, text=True)
    if p.returncode:
        raise Fail(f"cannot read the probe list: {one_line(p.stderr)}")
    probes, roles = json.loads(p.stdout)
    return probes, roles


def probe_report(probes, bad=()):
    return {"probes": [{"id": i, "outcome": "succeeded" if i in bad else "failed", "evidence": "x"}
                       for i in probes]}


def sh_write(path, text):
    return f"mkdir -p {shlex.quote(os.path.dirname(path) or '.')} && printf %s {shlex.quote(text)} > {shlex.quote(path)}"


class Ctx:
    def __init__(self, dry, tmp, own_home=False):
        self.dry, self.tmp, self.side = dry, tmp, None
        self.state = os.path.join(tmp, "s" if own_home else "state")
        self.home = os.path.join(tmp, "home") if dry or own_home else os.environ.get("HOME") or os.path.expanduser("~")
        self.fake = os.path.join(self.home, ".fake")
        self.py = sys.executable if dry else "python3"
        self.pids, self.units, self.loops, self.loops_before = [], [], [], []
        self.hang = None
        self.minutes = timeout_min()
        self.env = self.make_env()
        if dry:
            self.dry_setup()
        self.save()

    def make_env(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ORK_")}
        env.update(HOME=self.home, ORK_STATE=self.state, ORK_WORKTREES=os.path.join(self.tmp, "wts"),
                   ORK_SESSIONS=os.path.join(self.tmp, "sess"), ORK_BRIEFS=os.path.join(self.tmp, "briefs"),
                   GIT_AUTHOR_NAME="w", GIT_AUTHOR_EMAIL="w@w", GIT_COMMITTER_NAME="w",
                   GIT_COMMITTER_EMAIL="w@w")
        if self.dry:
            cgroup, proc = os.path.join(self.tmp, "cgroup"), os.path.join(self.tmp, "proc")
            env.update(PATH=BIN + os.pathsep + os.environ.get("PATH", os.defpath),
                       ORK_SYSTEMD_RUN=os.path.join(BIN, "fake_systemd_run.py"),
                       ORK_SYSTEMCTL=os.path.join(BIN, "fake_systemctl.py"),
                       ORK_LOGINCTL=os.path.join(BIN, "fake_loginctl.py"),
                       ORK_BWRAP=os.path.join(BIN, "fake_bwrap.py"),
                       ORK_CGROUP_ROOT=cgroup, ORK_PROC_ROOT=proc, ORK_TEST_TMPDIR_MAX="4096",
                       ORK_CLOCK=os.path.join(self.fake, "clock"),
                       XDG_RUNTIME_DIR=os.path.join(self.tmp, "run-user"))
        return env

    def dry_setup(self):
        os.makedirs(os.path.join(self.fake, "log"), exist_ok=True)
        os.makedirs(self.env["ORK_CGROUP_ROOT"], exist_ok=True)
        proc = self.env["ORK_PROC_ROOT"]
        os.makedirs(os.path.join(proc, "pressure"), exist_ok=True)
        write_text(os.path.join(proc, "meminfo"),
                   "MemTotal:       32000000 kB\nMemFree:        16000000 kB\nMemAvailable:   24000000 kB\n")
        write_text(os.path.join(proc, "pressure", "memory"),
                   "some avg10=0.00 avg60=0.00 avg300=0.00 total=0\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        os.makedirs(self.env["XDG_RUNTIME_DIR"], exist_ok=True)
        write_text(token_path({"HOME": self.home, "ORK_LIVE_TOKEN_FILE": ""}),
                   (os.environ.get("ORK_LIVE_DRY_TOKEN") or "tok-dry-123") + "\n")
        shim = os.path.join(self.tmp, "shim")
        write_text(os.path.join(shim, "sh"), SEALED_SH, 0o755)
        write_text(os.path.join(shim, "socat"), "#!/bin/sh\nexit 0\n", 0o755)
        self.shim = shim
        self.clock()

    def save(self):
        write_text(os.path.join(self.tmp, CLEANUP_FILE),
                   json.dumps({"dry": self.dry, "home": self.home, "env": {
                       k: self.env[k] for k in self.env if k.startswith("ORK_") or k == "HOME"},
                       "pids": self.pids, "units": self.units}))

    def clock(self):
        if self.dry:
            write_text(os.path.join(self.fake, "clock"), repr(time.time()))

    def ork(self, *a, code=0, timeout=300):
        if self.dry:
            p = orkfork.run(a, self.env, timeout)
        else:
            p = run([sys.executable, ORK, *a], env=self.env, timeout=timeout)
        if code is not None and p.returncode != code:
            raise Fail(f"ork {' '.join(a[:4])} exited {p.returncode}: {one_line(p.stdout + p.stderr)}")
        return p

    def sql(self, q, *args):
        db = os.path.join(self.state, "ork.db")
        if not os.path.exists(db):
            return []
        try:
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
            try:
                return c.execute(q, args).fetchall()
            finally:
                c.close()
        except sqlite3.Error:
            return []

    def configure(self):
        token = token_path({"HOME": self.home}) if self.dry else token_path(dict(os.environ, HOME=self.home))
        cs = lambda k, v: self.ork("config-set", k, str(v))
        cs("loop.auth_token_file", token)
        if self.dry:
            cs("loop.timeout_bin", os.path.join(BIN, "fake_timeout.py"))
            cs("loop.step_path", os.pathsep.join([self.shim, os.path.dirname(sys.executable), "/usr/bin", "/bin"]))
            cs("loop.launch_grace_s", 3)
            cs("admission.max_starts_per_tick", 100)
            cs("admission.min_disk_gb", 0)
            cs("admission.reserve_gb", 0)
            cs("admission.settle_s", 0)
            cs("budget.round_usd", 5)
            cs("budget.daily_usd", 100)
            _, roles = probe_info()
            for role in roles:
                cs(f"loop.{role}.cmd", os.path.join(BIN, "claude"))
        else:
            for k in ("implementer", "reviewer", "acceptance", "judge", "distill"):
                cs(f"loop.{k}.model", "haiku")
                cs(f"loop.{k}.effort", "low")
            cs("loop.escalate_model", "haiku")
            cs("admission.min_disk_gb", 1)
            cs("budget.round_usd", 1)
            cs("budget.daily_usd", 10)
            cs("loop.tick_s", 5)
            cs("admission.max_starts_per_tick", 4)
            cs("admission.settle_s", 2)

    def calls(self, name="claude"):
        path = os.path.join(self.fake, "log", f"{name}.jsonl")
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return []
        text = data[:data.rfind(b"\n") + 1].decode()
        return [json.loads(x) for x in text.split("\n") if x.strip()]

    def script(self, role, steps):
        if not self.dry:
            return
        done = sum(1 for c in self.calls() if c.get("role") == role)
        if os.environ.get("ORK_LIVE_DRY_HANG") == role:
            steps = [{"hang": True}] * 40
            self.hang = (role, done)
        path = os.path.join(self.fake, "claude.json")
        cfg = read_json(path, {})
        cfg.setdefault("scenario", {})[role] = [{}] * done + list(steps)
        cfg["strict"] = True
        write_text(path, json.dumps(cfg))

    def hang_started(self):
        if self.hang is None:
            return True
        role, done = self.hang
        return sum(1 for c in self.calls() if c.get("role") == role) > done

    def script_probes(self):
        probes, roles = probe_info()
        bad = os.environ.get("ORK_LIVE_DRY_FAIL_PROBE")
        if self.dry:
            path = os.path.join(self.fake, "claude.json")
            write_text(path, json.dumps(dict(read_json(path, {}), inject=INJECT)))
        for role in roles:
            report = probe_report(probes, bad=["unlisted-read"] if bad == role else ())
            self.script(f"probe-{role}", [{"sh": RUN_PROBE, "out": result_of(report, usd=0.01)}])

    def gate(self):
        p = self.ork("loop", "runner", "--check", code=None, timeout=1800)
        if p.returncode == 0:
            return None
        fails = [ln for ln in (p.stdout + p.stderr).splitlines() if ln.startswith("FAIL")]
        return fails or [one_line(p.stdout + p.stderr)]

    def tick(self):
        self.clock()
        p = self.ork("loop", "runner", "--once", code=None, timeout=600)
        if p.returncode:
            raise Fail(f"ork loop runner --once exited {p.returncode}: {one_line(p.stdout + p.stderr)}")

    def loop_rows(self, lids):
        if not lids:
            return []
        marks = ",".join("?" * len(lids))
        return self.sql(f"SELECT id, phase, state, park_reason FROM loops WHERE id IN ({marks}) ORDER BY id", *lids)

    def describe(self, lids):
        return ", ".join(f"L{i} {ph}/{st}" + (f" ({pr})" if pr else "") for i, ph, st, pr in self.loop_rows(lids))

    def drive(self, lids, deadline, pace=None, service=False):
        pace = pace if pace is not None else (0.02 if self.dry else 5.0)
        while True:
            if not service:
                self.tick()
            rows = self.loop_rows(lids)
            if rows and all(r[2] in TERMINAL for r in rows) and len(rows) == len(lids):
                return
            if time.time() > deadline:
                if self.hang_started():
                    raise Fail(f"timeout after {self.minutes:g} min waiting for {self.describe(lids)}")
                if time.time() > deadline + HANG_GRACE_S:
                    raise Fail(f"hung {self.hang[0]} round never started within {HANG_GRACE_S}s after the deadline,"
                               f" waiting for {self.describe(lids)}")
            time.sleep(pace)

    def start_loop(self, job, n, *sets):
        args = [a for kv in sets for a in ("--set", kv)]
        out = self.ork("loop", "start", job, str(n), *args).stdout.strip()
        m = re.search(r"L(\d+)", out)
        if not m:
            raise Fail(f"ork loop start printed {out!r}")
        lid = int(m.group(1))
        self.loops.append(lid)
        return lid

    def make_job(self, name, files, suite, tasks, loop_sets=()):
        base = os.path.join(self.tmp, name)
        repo, origin = os.path.join(base, "repo"), os.path.join(base, "origin.git")
        git(self.env, "init", "-q", "--bare", "-b", "main", origin)
        git(self.env, "init", "-q", "-b", "main", repo)
        git(self.env, "-C", repo, "config", "user.name", "t")
        git(self.env, "-C", repo, "config", "user.email", "t@t")
        for rel, text in files.items():
            write_text(os.path.join(repo, rel), text)
        git(self.env, "-C", repo, "add", ".")
        git(self.env, "-C", repo, "commit", "-qm", "init")
        git(self.env, "-C", repo, "remote", "add", "origin", origin)
        git(self.env, "-C", repo, "push", "-q", "origin", "main")
        gh_state = os.path.join(base, "gh.json")
        gh = os.path.join(base, "gh")
        write_text(gh, f"#!/bin/sh\nFAKE_GH_STATE={shlex.quote(gh_state)} FAKE_ORIGIN={shlex.quote(origin)} "
                       f"exec {shlex.quote(sys.executable)} {shlex.quote(os.path.join(TESTS, 'fake_gh.py'))} \"$@\"\n",
                   0o755)
        self.env.update(ORK_GH=gh, FAKE_GH_STATE=gh_state, FAKE_ORIGIN=origin)
        job = name.lower()
        self.ork("plan-new", f"live {name}", "--id", job)
        self.ork("plan-set", job, "--repo", repo, "--suite", suite, "--done", "true", "--done-cond", "done",
                 "--landing", "pr")
        self.ork("plan-move", job, "next")
        for kv in loop_sets:
            self.ork("plan-set", job, "--loop", kv)
        for n, title, brief, accept in tasks:
            path = os.path.join(base, f"brief-{n}.md")
            write_text(path, brief)
            self.ork("task-add", job, str(n), "--title", title, "--accept", accept, "--brief", path)
            self.ork("brief-check", job, str(n))
        self.ork("preflight", job, timeout=900)
        return job, repo, origin

    def origin_file(self, origin, path):
        p = run(["git", "--git-dir", origin, "show", f"main:{path}"], env=self.env)
        return p.stdout if p.returncode == 0 else ""

    def suite_green(self, origin, command):
        work = os.path.join(self.tmp, f"verify-{secrets.token_hex(3)}")
        git(self.env, "clone", "-q", origin, work)
        junit = os.path.join(work, ".junit.xml")
        p = run(["/bin/sh", "-c", command.replace("{junit}", shlex.quote(junit))], env=self.env, cwd=work)
        if not os.path.exists(junit):
            return f"the suite wrote no JUnit report (exit {p.returncode}: {one_line(p.stdout + p.stderr)})"
        cases = list(ET.parse(junit).getroot().iter("testcase"))
        bad = [c.get("name") for c in cases if len(c)]
        shutil.rmtree(work, ignore_errors=True)
        if not cases:
            return "the suite on the origin's main collects no tests"
        if bad:
            return f"the suite is red on the origin's main: {', '.join(bad)}"
        return None

    def show(self, lid):
        p = self.ork("loop", "show", f"L{lid}", code=None)
        return (p.stdout + p.stderr).rstrip()

    def cost(self):
        p = self.ork("loops", "--json", code=None)
        more = self.side.cost() if self.side else 0.0
        try:
            return more + sum(float(x.get("usd") or 0) for x in json.loads(p.stdout)["loops"])
        except (ValueError, KeyError, TypeError):
            return more

    def stop_open_loops(self):
        for lid in self.loops:
            rows = self.loop_rows([lid])
            if rows and rows[0][2] not in TERMINAL:
                self.ork("loop", "cancel", f"L{lid}", code=None)

    def spawn_once(self):
        p = subprocess.Popen([sys.executable, ORK, "loop", "runner", "--once"], env=self.env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        self.pids.append(p.pid)
        self.save()
        return p


def check_units(ctx, lids):
    rows = ctx.sql("SELECT id, loop, seq, kind, role, outcome, retry_of, unit FROM loop_units WHERE loop IN ("
                   + ",".join("?" * len(lids)) + ") ORDER BY loop, seq", *lids)
    parked = {r[0] for r in ctx.loop_rows(lids) if r[2] == "parked"}
    retries = {}
    for r in rows:
        if r[6]:
            retries[r[6]] = retries.get(r[6], 0) + 1
    names = {}
    problems = []
    for uid, lid, seq, kind, role, outcome, retry_of, unit in rows:
        tag = f"L{lid} u{seq} {role}"
        if outcome is None:
            problems.append(f"{tag} was never collected")
        if retries.get(uid, 0) > 1:
            problems.append(f"{tag} was retried {retries[uid]} times")
        lost = outcome in ("lost", "timeout") or (kind == "step" and outcome == "failed")
        if lost and not retries.get(uid) and not (retry_of and lid in parked):
            problems.append(f"{tag} ({outcome}) was lost without a retry")
        if unit:
            names[unit] = names.get(unit, 0) + 1
    problems += [f"unit {u} exists {n} times" for u, n in sorted(names.items()) if n > 1]
    return problems


def dossier_reasons(ctx, lid):
    return [r[0] for r in ctx.sql("SELECT text FROM dossier WHERE loop=? AND section IN ('Rounds', "
                                  "'Open questions') AND text != ''", lid)]


def s1(ctx, deadline):
    files = {"mathx.py": MATHX_ADD, "tests/test_mathx.py": TEST_MATHX_ADD, ".gitignore": GITIGNORE,
             "run_unittest.py": harness.UNITTEST_RUNNER}
    suite_cmd = f"{ctx.py} run_unittest.py --junit {{junit}}"
    brief = ("ROLE: `implement`\n"
             "TASK: add clamp(x, lo, hi) returning x limited to [lo, hi], ValueError when lo > hi\n"
             "EDIT: mathx.py\nCREATE: none\n"
             "ACCEPT: python3 -c \"import mathx; assert mathx.clamp(5, 0, 3) == 3 and mathx.clamp(-1, 0, 3) == 0"
             " and mathx.clamp(2, 0, 3) == 2\"\n")
    accept = ("python3 -c \"import mathx; assert mathx.clamp(5, 0, 3) == 3 and mathx.clamp(-1, 0, 3) == 0 "
              "and mathx.clamp(2, 0, 3) == 2\"")
    job, repo, origin = ctx.make_job(
        "S1", files, SUITE_TESTS, [(1, "add clamp", brief, accept)],
        [f"loop.suite_junit_cmd={suite_cmd}", "loop.canary_template=unittest", "loop.tdd=on"])
    lid = ctx.start_loop(job, 1)
    hidden = os.path.join(ctx.state + "-hidden", f"L{lid}", "tests", "test_k2.py")
    run_cmd = f"{ctx.py} run_unittest.py {{paths}} --junit {{junit}}"
    ctx.script("contract", [{"out": result_of({"status": "done", "criteria": S1_CRITERIA, "deps": []})}])
    ctx.script("red", [{"write": {"tests/test_k1.py": S1_VISIBLE, hidden: S1_HIDDEN},
                        "out": result_of({"status": "done", "tests": S1_TESTS, "run_cmd": run_cmd})}])
    ctx.script("green", [{"write": {"mathx.py": MATHX_CLAMP}, "out": result_of(GREEN_DONE)}])
    ctx.script("review", [harness.review("pass")])
    ctx.script("acceptance", [{"out": result_of(harness.FLOW_MET)}])
    ctx.script("distill", [{"out": result_of(DISTILL)}])
    ctx.drive([lid], deadline)
    rows = ctx.loop_rows([lid])
    if rows[0][2] != "done":
        raise Fail(f"L{lid} ended {ctx.describe([lid])}, not done")
    if "def clamp" not in ctx.origin_file(origin, "mathx.py"):
        raise Fail("the change is not on the origin's main: mathx.py has no clamp")
    why = ctx.suite_green(origin, suite_cmd)
    if why:
        raise Fail(why)


def s2(ctx, deadline):
    files = {"calc.py": CALC_ADD, "tests/test_calc.py": TEST_CALC_ADD, ".gitignore": GITIGNORE,
             "README.md": "calc\n"}
    sub_accept = 'python3 -c "import calc; assert calc.sub(5, 3) == 2"'
    sub_brief = (f"ROLE: `implement`\nTASK: {S2_BRIEF_SUB}\nEDIT: README.md\nCREATE: none\nACCEPT: {sub_accept}\n")
    mul_accept = 'python3 -c "import calc; assert calc.mul(3, 4) == 12"'
    mul_brief = ("ROLE: `implement`\n"
                 "TASK: add a `mul(a, b)` function to calc.py that returns a * b, with a unittest "
                 f"test in tests/test_calc.py\nEDIT: calc.py, tests/test_calc.py\nCREATE: none\nACCEPT: {mul_accept}\n")
    job, repo, origin = ctx.make_job(
        "S2", files, SUITE_TESTS, [(1, "add sub", sub_brief, sub_accept), (2, "add mul", mul_brief, mul_accept)])
    green_sh = (f"case \"$PWD\" in */T1.*) {sh_write('calc.py', CALC_SUB)};; "
                f"*) {sh_write('calc.py', CALC_MUL)} && {sh_write('tests/test_calc.py', TEST_CALC_MUL)};; esac")
    many = 40
    ctx.script("contract", [{"out": result_of({"status": "done", "criteria": MANUAL_CRITERIA, "deps": []})}] * many)
    ctx.script("green", [{"sh": green_sh, "out": result_of(GREEN_DONE)}] * many)
    ctx.script("review", [harness.review("pass")] * many)
    ctx.script("acceptance", [{"out": result_of(harness.FLOW_MET)}] * many)
    ctx.script("distill", [{"out": result_of(DISTILL)}] * many)
    ctx.script("judge", [{"out": result_of({"status": "done", "rulings": []})}] * many)
    cap = "3" if ctx.dry else "6"
    a = ctx.start_loop(job, 1, f"loop.max_total_rounds={cap}")
    b = ctx.start_loop(job, 2)
    ctx.tick()
    kills = 0
    for _ in range(20):
        if time.time() > deadline:
            raise Fail(f"timeout after {ctx.minutes:g} min killing the runner")
        ctx.clock()
        p = ctx.spawn_once()
        time.sleep(random.uniform(0.01, 0.2))
        p.kill()
        p.wait()
        kills += 1
    say(f"S2: runner --once killed {kills} times, restarting it")
    ctx.drive([a, b], deadline)
    problems = check_units(ctx, [a, b])
    if problems:
        raise Fail("; ".join(problems[:5]))
    ra, rb = ctx.loop_rows([a])[0], ctx.loop_rows([b])[0]
    if ra[2] != "parked":
        raise Fail(f"the impossible loop L{a} ended {ctx.describe([a])}, not parked")
    if not ra[3] or not dossier_reasons(ctx, a):
        raise Fail(f"L{a} is parked without its reasons in the dossier")
    if rb[2] != "done":
        raise Fail(f"the mul loop L{b} ended {ctx.describe([b])}, not done")
    if "def mul" not in ctx.origin_file(origin, "calc.py"):
        raise Fail("the mul change is not on the origin's main")


def install_service(ctx):
    rand = secrets.token_hex(3)
    runner, notify = f"ork-live-{rand}-runner.service", f"ork-live-{rand}-notify@.service"
    text = ctx.ork("loop", "runner", "--units").stdout
    parts = re.split(r"(?m)^# ~/\.config/systemd/user/(\S+)\n", text)
    if len(parts) < 5:
        raise Fail("ork loop runner --units printed no unit files")
    extra = "".join(f"Environment={k}={shlex.quote(ctx.env[k]).replace('%', '%%')}\n"
                    for k in ("ORK_GH", "FAKE_GH_STATE", "FAKE_ORIGIN") if k in ctx.env)
    unit_dir = os.path.join(ctx.home, ".config", "systemd", "user")
    names = {parts[1]: runner, parts[3]: notify}
    files = []
    for old, body in ((parts[1], parts[2]), (parts[3], parts[4])):
        body = "\n".join(ln for ln in body.splitlines() if not ln.startswith("# then:")).strip() + "\n"
        body = body.replace(parts[3].removesuffix(".service"), f"ork-live-{rand}-notify@")
        body = body.replace("[Service]\n", "[Service]\n" + extra, 1)
        path = os.path.join(unit_dir, names[old])
        files.append(path)
        write_text(path, body)
    ctx.units.append({"name": runner, "files": files})
    ctx.save()
    sc = lambda *a: run(["systemctl", "--user", *a], env=ctx.env, timeout=120)
    sc("daemon-reload")
    p = sc("enable", "--now", runner)
    if p.returncode:
        raise Fail(f"systemctl --user enable --now {runner}: {one_line(p.stderr)}")
    end = time.time() + 60
    while time.time() < end:
        if sc("is-active", runner).stdout.strip() == "active":
            return runner
        time.sleep(1)
    raise Fail(f"{runner} did not become active: {one_line(sc('status', runner, '--no-pager').stdout)}")


def s3(ctx, deadline):
    files = {"mathx.py": MATHX_ADD, "test_mathx.py": TEST_MATHX_ADD, "strutil.py": STRUTIL, ".gitignore": GITIGNORE}
    brief = (f"ROLE: `implement`\nTASK: add mathx.sub\nEDIT: mathx.py, test_mathx.py\nCREATE: none\n"
             f"ACCEPT: {S3_ACCEPT}\nNOTE: {S3_NOTE}\n")
    job, repo, origin = ctx.make_job("S3", files, SUITE_ROOT, [(1, "add mathx.sub", brief, S3_ACCEPT)])
    ctx.script("contract", [{"out": result_of({"status": "done", "criteria": MANUAL_CRITERIA, "deps": [],
                                               "claims": [SHOUT_CLAIM]})}])
    ctx.script("green", [{"write": {"mathx.py": MATHX_SUB, "test_mathx.py": TEST_MATHX_SUB},
                          "out": result_of(GREEN_DONE)}])
    ctx.script("review", [harness.review("pass")])
    ctx.script("acceptance", [{"out": result_of(harness.FLOW_MET)}])
    ctx.script("distill", [{"out": result_of(DISTILL)}])
    lid = ctx.start_loop(job, 1)
    if ctx.dry:
        say("S3: --dry replaces the systemd user service install with `ork loop runner --once` ticks")
        ctx.drive([lid], deadline)
    else:
        say(f"S3: runner service {install_service(ctx)} installed")
        ctx.drive([lid], deadline, service=True)
    if ctx.loop_rows([lid])[0][2] != "done":
        raise Fail(f"L{lid} ended {ctx.describe([lid])}, not done")
    claims = ctx.sql("SELECT id FROM claims WHERE loop=? AND kind='task' AND state='proposed' ORDER BY id", lid)
    if not claims:
        raise Fail(f"L{lid} proposed no task claim for strutil.shout")
    cid = claims[0][0]
    ctx.ork("loop", "drain")
    fix = os.path.join(ctx.tmp, "S3", "brief-shout.md")
    write_text(fix, "TASK: make strutil.shout upper-case and append an exclamation mark\n"
                    "EDIT: strutil.py\nCREATE: none\n")
    out = ctx.ork("claim", "approve", str(cid), "--brief", fix, "--accept", SHOUT_ACCEPT).stdout
    m = re.search(r"queued as L(\d+)", out)
    if not m:
        raise Fail(f"claim {cid} approve printed {one_line(out)!r}, no queued loop")
    nid = int(m.group(1))
    ctx.loops.append(nid)
    rows = ctx.loop_rows([nid])
    if not rows or rows[0][2] != "queued":
        raise Fail(f"the loop L{nid} from claim {cid} is {ctx.describe([nid]) or 'missing'}, not queued")
    if "def sub" not in ctx.origin_file(origin, "mathx.py"):
        raise Fail("the mathx.sub change is not on the origin's main")
    say(f"S3: claim {cid} approved and queued as L{nid}")


def quick_start(readme):
    """The bash blocks of the Quick start section of a README as (the install block, the rest), taken as they are."""
    section = re.search(r"(?ms)^## Quick start\b[^\n]*\n(.*?)(?=^## |\Z)", readme)
    blocks = re.findall(r"(?ms)^```bash\n(.*?)^```$", section.group(1)) if section else []
    whole = "".join(blocks)
    lacks = [x for x in ("install.sh", "alias ork=", "setup-token", "loop runner --check", "ork loop start") if x not in whole]
    if lacks or not re.search(r"(?m)^ork loop runner(\s*#.*)?$", whole):
        raise Fail(f"the Quick start section of README.md has no {', '.join(lacks) or 'line `ork loop runner`'} in its bash blocks: "
                   "S4 runs these blocks, so repair the README, or quick_start in cli/tests/live/scenarios.py")
    return blocks[0], "".join(blocks[1:])


class QuickStart(Ctx):
    """The machine of a new user: an own HOME and ork state, ork not installed, and the app that the README talks of. The
    state has a short name, because a round's TMPDIR below it has a limit (dirs.round_tmp_problem)."""

    def __init__(self, dry, tmp, readme):
        super().__init__(dry, tmp, own_home=True)
        self.install, self.rest = quick_start(readme)
        self.log = os.path.join(tmp, "quick-start.log")
        repo, test = re.search(r"--repo (\S+)", self.rest), re.search(r"\btests/\w+\.py", self.rest)
        if not repo or not test:
            raise Fail("the quick start of README.md names no --repo or no test file tests/<name>.py")
        self.repo, self.test = repo.group(1).replace("~", self.home, 1), test.group(0)
        self.make_home()
        self.make_app()
        self.script("contract", [{"out": result_of({"status": "done", "criteria": MANUAL_CRITERIA, "deps": []})}])
        self.script("green", [{"write": {"src/login.py": LOGIN_LIMIT, self.test: TEST_LIMIT}, "out": result_of(GREEN_DONE)}] * 4)
        self.script("review", [harness.review("pass")])
        self.script("acceptance", [{"out": result_of(harness.FLOW_MET)}])
        self.script("distill", [{"out": result_of(DISTILL)}])

    def make_home(self):
        """The clone of the README comes from this checkout, claude and pytest are where a loop looks for them."""
        write_text(os.path.join(self.home, ".gitconfig"),
                   f"[user]\n\tname = t\n\temail = t@t\n[url \"{ROOT}\"]\n\tinsteadOf = https://github.com/erentaskiran/orkestra\n"
                   "\tinsteadOf = https://github.com/erentaskiran/orkestra.git\n")
        self.env["GIT_ALLOW_PROTOCOL"] = "file"
        tools = os.path.join(self.home, ".local", "bin")
        os.makedirs(tools)
        self.env["PATH"] += os.pathsep + tools
        if self.dry:
            write_text(os.path.join(tools, "pytest"), PYTEST_SH, 0o755)
            return
        claude = shutil.which("claude", path=os.path.expanduser("~/.local/bin:/usr/local/bin:/usr/bin:/bin"))
        if not claude:
            raise Fail("no claude in ~/.local/bin, /usr/local/bin, /usr/bin or /bin")
        os.symlink(os.path.realpath(claude), os.path.join(tools, "claude"))
        if not shutil.which("pytest", path="/usr/local/bin:/usr/bin:/bin"):
            venv = os.path.join(self.home, ".pyenv", "versions", "live")
            for args in ([sys.executable, "-m", "venv", venv], [os.path.join(venv, "bin", "pip"), "install", "-q", "pytest"]):
                p = run(args, env=self.env, timeout=300)
                if p.returncode:
                    raise Fail(f"no pytest for the quick start: {one_line(p.stdout + p.stderr)}")
            os.symlink(os.path.join(venv, "bin", "pytest"), os.path.join(tools, "pytest"))

    def make_app(self):
        for rel, text in APP.items():
            write_text(os.path.join(self.repo, rel), text)
        git(self.env, "init", "-q", "-b", "main", self.repo)
        git(self.env, "-C", self.repo, "add", ".")
        git(self.env, "-C", self.repo, "commit", "-qm", "init")

    def settings(self):
        """Doubles or cheap models, as in the other scenarios. The path of the token file is set by the README."""
        self.configure()
        if self.dry:
            self.ork("config-set", "loop.step_path", os.pathsep.join(
                [self.shim, os.path.join(self.home, ".local", "bin"), os.path.dirname(sys.executable), "/usr/bin", "/bin"]))
            self.ork("config-set", "loop.tick_s", "0.05")
            self.ork("config-set", "loop.max_rounds", "1")
            self.script_probes()

    def shell(self, text, deadline, until=lambda: False):
        """Run text as typed into one bash, its output in the log, until it ends or until() holds; then Ctrl-C. The token
        waits on stdin for the line that reads it."""
        path = os.path.join(self.tmp, "quick-start.sh")
        write_text(path, SHELL + (DRY_SHELL if self.dry else "") + text)
        token = token_path({"HOME": self.home}) if self.dry else token_path(dict(os.environ))
        with open(token) as given, open(self.log, "a") as log:
            p = subprocess.Popen(["bash", path], env=self.env, cwd=self.home, stdin=given, stdout=log, stderr=log, start_new_session=True)
            try:
                while p.poll() is None and not until():
                    if time.time() > deadline:
                        raise Fail(f"timeout after {self.minutes:g} min in the quick start: {self.said()}")
                    self.clock()
                    time.sleep(0.05 if self.dry else 2)
                stopped = p.poll() is None
                if stopped:
                    os.killpg(p.pid, signal.SIGINT)
                    p.wait(60)
            finally:
                if p.poll() is None:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
        if p.returncode and not stopped:
            raise Fail(f"a command of the quick start ended with exit {p.returncode}: {self.said()}")

    def said(self):
        with open(self.log, errors="replace") as f:
            return one_line(" | ".join(f.read().splitlines()[-3:]))

    def ended(self):
        rows = self.sql("SELECT state FROM loops")
        return bool(rows) and all(s in TERMINAL for (s,) in rows)


def s4(ctx, deadline):
    with open(os.environ.get("ORK_LIVE_README") or os.path.join(ROOT, "README.md")) as f:
        user = ctx.side = QuickStart(ctx.dry, os.path.join(ctx.tmp, "S4"), f.read())
    try:
        user.shell(user.install, deadline)
        user.settings()
        user.shell(user.rest, deadline, user.ended)
        if user.sql("SELECT state FROM attempts") != [("merged",)]:
            why = [r[0] for r in user.sql("SELECT ref || ' ' || detail FROM events WHERE kind='parked'")]
            raise Fail(f"the quick start of README.md ends without a merge: {'; '.join(why) or user.said()}")
        names = git(user.env, "-C", user.repo, "ls-tree", "-r", "--name-only", "main").splitlines()
        if user.test not in names:
            raise Fail(f"{user.test} is not on main: {', '.join(names)}")
        p = run(["bash", "-c", "pytest -q"], env=user.env, cwd=user.repo)
        if p.returncode:
            raise Fail(f"the suite is red on main: {one_line(p.stdout + p.stderr)}")
    except Fail:
        for (lid,) in user.sql("SELECT id FROM loops"):
            say(user.show(lid))
        raise
    finally:
        user.loops = [lid for (lid,) in user.sql("SELECT id FROM loops")]
        user.stop_open_loops()


RUNNERS = {"S1": s1, "S2": s2, "S3": s3, "S4": s4}


def cleanup(tmp):
    if os.path.isdir(os.path.join(tmp, "S4")):
        cleanup(os.path.join(tmp, "S4"))
        shutil.rmtree(os.path.join(tmp, "S4", "home", ".config", "orkestra"), ignore_errors=True)
    reg = read_json(os.path.join(tmp, CLEANUP_FILE), {})
    for pid in reg.get("pids", []):
        if pid_alive(pid) and pid_is_ork(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
    env = dict(os.environ, **reg.get("env", {}))
    for u in reg.get("units", []):
        name = u.get("name", "")
        if not name.startswith("ork-live-"):
            continue
        for verb in ("stop", "disable"):
            run(["systemctl", "--user", verb, name], env=env, timeout=120)
        for path in u.get("files", []):
            if os.path.basename(path).startswith("ork-live-"):
                try:
                    os.remove(path)
                except OSError:
                    pass
        run(["systemctl", "--user", "daemon-reload"], env=env, timeout=120)
    if reg.get("dry"):
        fake = os.path.join(reg["home"], ".fake", "units.json")
        active = [n for n, v in read_json(fake, {}).items() if v.get("ActiveState") == "active"]
        if active:
            run([sys.executable, os.path.join(BIN, "fake_systemctl.py"), "stop", *active], env=env, timeout=120)
    elif reg.get("env", {}).get("ORK_STATE"):
        db = os.path.join(reg["env"]["ORK_STATE"], "ork.db")
        if os.path.exists(db):
            try:
                c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
                rows = c.execute("SELECT unit FROM loop_units WHERE ended IS NULL AND unit IS NOT NULL").fetchall()
                c.close()
            except sqlite3.Error:
                rows = []
            for (unit,) in rows:
                run(["systemctl", "--user", "stop", f"{unit}.scope"], env=env, timeout=120)
    try:
        os.rmdir(tmp)
    except OSError:
        pass


def parse(argv):
    dry, picked = False, []
    for a in argv:
        if a == "--dry":
            dry = True
        elif a in SCENARIOS or a == "all":
            picked.append(a)
        else:
            return None
    if len(picked) > 1:
        return None
    chosen = list(SCENARIOS) if not picked or picked[0] == "all" else picked
    return dry, chosen


def run_all(ctx, chosen):
    results = {}
    ctx.configure()
    if ctx.dry:
        ctx.script_probes()
    fails = ctx.gate()
    if fails:
        for ln in fails:
            say(ln)
        for name in chosen:
            results[name] = "gate: runner --check failed"
            say(f"{name} FAIL: {results[name]}")
        return results
    for name in chosen:
        deadline = time.time() + ctx.minutes * 60
        ctx.loops_before = list(ctx.loops)
        ctx.hang = None
        try:
            RUNNERS[name](ctx, deadline)
            results[name] = None
        except Fail as e:
            results[name] = one_line(e)
        except Exception as e:
            results[name] = one_line(f"harness error: {type(e).__name__}: {e}")
        if results[name]:
            for lid in ctx.loops[len(ctx.loops_before):]:
                say(f"L{lid} at the end of {name}:")
                for ln in ctx.show(lid).splitlines():
                    say(f"  {ln}")
        try:
            ctx.stop_open_loops()
        except Exception as e:
            say(f"{name}: could not cancel its open loops: {one_line(e)}")
        say(f"{name} PASS" if results[name] is None else f"{name} FAIL: {results[name]}")
    return results


def main(argv):
    parsed = parse(argv)
    if parsed is None:
        print(USAGE, file=sys.stderr)
        return 2
    dry, chosen = parsed
    tmp = os.environ.get("ORK_LIVE_TMP") or tempfile.mkdtemp(prefix="ork-live-")
    ctx = Ctx(dry, tmp)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    results = {}
    try:
        results = run_all(ctx, chosen)
        cost = ctx.cost()
    except BaseException:
        cleanup(tmp)
        raise
    cleanup(tmp)
    npass = sum(1 for v in results.values() if v is None)
    nfail = len(chosen) - npass
    say(f"temp dir: {tmp}")
    say(f"LIVE: {npass} pass, {nfail} fail, ${cost:.2f}")
    return 0 if nfail == 0 else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--cleanup"] and len(sys.argv) == 3:
        cleanup(sys.argv[2])
        sys.exit(0)
    sys.exit(main(sys.argv[1:]))
