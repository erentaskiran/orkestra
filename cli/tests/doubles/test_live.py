#!/usr/bin/env python3
"""Tests for doubles/live.
Run: python3 -I cli/tests/doubles/test_live.py -v"""
import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "live"))
import harness

COLD_STARTS = 1, "it reads the state of a finished live run with that run's HOME and an environment of its own"


ROOT = harness.ROOT
RUN_SH = os.path.join(harness.HERE, "live", "run.sh")
SUMMARY = re.compile(r"^LIVE: (\d+) pass, (\d+) fail, \$([0-9]+(?:\.[0-9]+)?)$")
LINE = re.compile(r"^(S[1234]) (PASS|FAIL: \S.*)$")
SENTINEL = "tok-sentinel-7f3a9c"


class Harness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="ork-live-test-")
        cls.runs = []

    @classmethod
    def tearDownClass(cls):
        import scenarios
        for r in cls.runs:
            if r["tmp"] and os.path.isdir(r["tmp"]):
                scenarios.cleanup(r["tmp"])
        shutil.rmtree(cls.root, ignore_errors=True)

    @classmethod
    def sh(cls, *args, **extra):
        home = tempfile.mkdtemp(dir=cls.root, prefix="home-")
        tmpdir = tempfile.mkdtemp(dir=cls.root, prefix="tmp-")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ORK_", "FAKE_"))}
        env.update(HOME=home, TMPDIR=tmpdir, **extra)
        p = subprocess.run(["bash", RUN_SH, *args], env=env, capture_output=True, text=True, timeout=600)
        m = re.search(r"(?m)^temp dir: (.+)$", p.stdout)
        run = {"p": p, "home": home, "tmp": m.group(1) if m else None,
               "lines": [x for x in p.stdout.splitlines() if x.strip()]}
        cls.runs.append(run)
        return run

    def summary(self, run):
        m = SUMMARY.match(run["lines"][-1])
        self.assertIsNotNone(m, run["lines"][-3:])
        return int(m.group(1)), int(m.group(2)), float(m.group(3))

    def scenario_lines(self, run):
        return {m.group(1): m.group(2) for m in (LINE.match(x) for x in run["lines"]) if m}

    def units_active(self, run):
        path = os.path.join(run["tmp"], "home", ".fake", "units.json")
        with open(path) as f:
            return [n for n, u in json.load(f).items() if u.get("ActiveState") == "active"]

    def mentions(self, run):
        """The processes with the run's temp dir in their command line, or with their directory or an open file in it: a
        fork of the fork server has the server's command line."""
        return [pid for pid in filter(str.isdigit, os.listdir("/proc"))
                if self.names(pid, run["tmp"]) or self.is_inside(pid, run["tmp"])]

    @staticmethod
    def names(pid, tmp):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                return tmp.encode() in f.read()
        except OSError:
            return False

    @staticmethod
    def is_inside(pid, tmp):
        links = [f"/proc/{pid}/cwd"]
        with contextlib.suppress(OSError):
            links += [f"/proc/{pid}/fd/{fd}" for fd in os.listdir(f"/proc/{pid}/fd")]
        for link in links:
            with contextlib.suppress(OSError):
                path = os.readlink(link).removesuffix(" (deleted)")
                if f"{path}/".startswith((f"{tmp}/", f"{os.path.realpath(tmp)}/")):
                    return True
        return False

    def registry(self, run):
        with open(os.path.join(run["tmp"], "cleanup.json")) as f:
            return json.load(f)

    def db(self, run, query):
        c = sqlite3.connect(os.path.join(run["tmp"], "state", "ork.db"))
        try:
            return c.execute(query).fetchall()
        finally:
            c.close()


class Issue344Mentions(Harness):
    """#344: the leak check sees a process that has the temp dir only as its directory or in an open file."""

    def sleeper(self, **how):
        p = subprocess.Popen(["sleep", "60"], **how)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=self.root, prefix="run-")
        self.run_ = {"tmp": self.tmp}
        beside = f"{self.tmp}-beside"
        os.mkdir(beside)
        self.sleeper(cwd=beside)
        with open(os.path.join(self.tmp, "log"), "w") as f:
            self.sleepers = [self.sleeper(cwd=self.tmp), self.sleeper(cwd="/", stdout=f)]

    def pids(self):
        return sorted(str(p.pid) for p in self.sleepers)

    def test_a_directory_and_an_open_file_are_seen_until_the_end(self):
        self.assertEqual(sorted(self.mentions(self.run_)), self.pids())
        shutil.rmtree(self.tmp)
        self.assertEqual(sorted(self.mentions(self.run_)), self.pids())
        for p in self.sleepers:
            p.kill()
            p.wait()
        self.assertEqual(self.mentions(self.run_), [])

    def test_what_is_gone_or_unreadable_is_skipped(self):
        first, second = (str(p.pid) for p in self.sleepers)
        for error in (FileNotFoundError, PermissionError):
            for name in ("readlink", "listdir"):
                for gone, left in ((first, second), (second, first)):
                    with self.subTest(error=error.__name__, name=name, gone=gone):
                        real = getattr(os, name)

                        def fail(path, *a, **k):
                            if str(path).startswith(f"/proc/{gone}/"):
                                raise error(path)
                            return real(path, *a, **k)
                        with mock.patch.object(os, name, fail):
                            self.assertIn(left, self.mentions(self.run_))


class Issue98LiveHarnessDry(Harness):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.s1 = cls.sh("--dry", "S1", ORK_LIVE_DRY_TOKEN=SENTINEL)
        cls.hang = cls.sh("--dry", "S1", ORK_LIVE_DRY_HANG="contract", ORK_LIVE_TIMEOUT_MIN="0.02")
        cls.gate = cls.sh("--dry", "all", ORK_LIVE_DRY_FAIL_PROBE="green")
        cls.everything = cls.sh("--dry", "all")

    def test_shell_syntax_and_layout(self):
        self.assertEqual(subprocess.run(["bash", "-n", RUN_SH]).returncode, 0)
        self.assertTrue(os.access(RUN_SH, os.X_OK))
        found = [n for _, _, names in os.walk(os.path.join(harness.HERE, "live")) for n in names if n.startswith("test_")]
        self.assertEqual(found, [])

    def test_s1_passes_dry(self):
        run = self.s1
        self.assertEqual(run["p"].returncode, 0, run["p"].stdout + run["p"].stderr)
        self.assertIn("S1 PASS", run["lines"])
        self.assertRegex(run["lines"][-1], r"^LIVE: 1 pass, 0 fail, \$[0-9]+(\.[0-9]+)?$")
        self.assertEqual(self.scenario_lines(run), {"S1": "PASS"})
        self.assertEqual(self.summary(run)[:2], (1, 0))

    def test_all_passes_dry(self):
        run = self.everything
        self.assertEqual(run["p"].returncode, 0, run["p"].stdout + run["p"].stderr)
        self.assertEqual(self.scenario_lines(run), {"S1": "PASS", "S2": "PASS", "S3": "PASS", "S4": "PASS"})
        self.assertEqual(self.summary(run)[:2], (4, 0))
        self.assertIn("S3: --dry replaces the systemd user service install with `ork loop runner --once` ticks",
                      run["lines"])
        self.assertIn("S2: runner --once killed 20 times, restarting it", run["lines"])
        self.assertTrue(any(re.match(r"S3: claim \d+ approved and queued as L\d+", x) for x in run["lines"]))
        self.assertEqual(self.units_active(run), [])
        self.assertEqual(self.mentions(run), [])

    def test_selector_is_checked(self):
        for args in (["--dry", "S9"], ["S9"], ["--dry", "S1", "S2"], ["--dry", "S1", "extra"], ["--wet"]):
            with self.subTest(args=args):
                run = self.sh(*args)
                self.assertNotEqual(run["p"].returncode, 0)
                self.assertIn("usage:", run["p"].stdout + run["p"].stderr)
                self.assertEqual(self.scenario_lines(run), {})
                self.assertNotIn("PASS", run["p"].stdout)
                self.assertNotIn("LIVE:", run["p"].stdout)

    def test_single_selector_counts_one(self):
        run = self.s1
        n, m, _ = self.summary(run)
        self.assertEqual(n + m, 1)
        self.assertEqual(len(self.scenario_lines(run)), 1)

    def test_timeout_fails_with_reason_and_show(self):
        run = self.hang
        self.assertNotEqual(run["p"].returncode, 0)
        reason = self.scenario_lines(run).get("S1", "")
        self.assertTrue(reason.startswith("FAIL: timeout after 0.02 min"), run["lines"])
        self.assertTrue(any(re.match(r"^L1 s1 T1 +contract/", x.strip()) for x in run["lines"]), run["lines"])
        self.assertTrue(any(re.search(r"\bu\d+ round contract\b", x) for x in run["lines"]))
        self.assertRegex(run["lines"][-1], r"^LIVE: 0 pass, 1 fail, \$[0-9]+(\.[0-9]+)?$")
        self.assertEqual(self.summary(run)[:2], (0, 1))
        self.assertEqual(self.units_active(run), [])
        self.assertEqual(self.mentions(run), [])

    def test_gate_failure_fails_every_scenario(self):
        run = self.gate
        self.assertNotEqual(run["p"].returncode, 0)
        lines = self.scenario_lines(run)
        self.assertEqual(sorted(lines), ["S1", "S2", "S3", "S4"])
        for name, text in lines.items():
            self.assertTrue(text.startswith("FAIL: gate"), (name, text))
        self.assertTrue(any(x.startswith("FAIL round green") for x in run["lines"]), run["lines"])
        self.assertRegex(run["lines"][-1], r"^LIVE: 0 pass, 4 fail, \$[0-9]+(\.[0-9]+)?$")
        self.assertEqual(self.db(run, "SELECT COUNT(*) FROM loops"), [(0,)])
        self.assertEqual(self.calls(run, "systemd_run"), [])

    def calls(self, run, name):
        path = os.path.join(run["tmp"], "home", ".fake", "log", f"{name}.jsonl")
        try:
            with open(path) as f:
                return [json.loads(x) for x in f if x.strip()]
        except FileNotFoundError:
            return []

    def test_isolation(self):
        run = self.s1
        tmp = run["tmp"]
        self.assertTrue(tmp and os.path.isdir(tmp))
        self.assertTrue(os.path.isfile(os.path.join(tmp, "state", "ork.db")))
        for sub in (".local/state/orkestra", ".local/share/orkestra", ".config/systemd"):
            self.assertFalse(os.path.exists(os.path.join(run["home"], sub)), sub)
        self.assertEqual(run["lines"][-2], f"temp dir: {tmp}")
        reg = self.registry(run)
        for key in ("ORK_STATE", "ORK_WORKTREES", "ORK_SESSIONS", "ORK_BRIEFS"):
            self.assertTrue(reg["env"][key].startswith(tmp + os.sep), (key, reg["env"][key]))
        with open(os.path.join(harness.HERE, "live", "scenarios.py")) as f:
            self.assertNotIn("ork-loop-runner.service", f.read())

    def test_dry_wiring_is_offline(self):
        run = self.s1
        tmp = run["tmp"]
        roles = {c["role"] for c in self.calls(run, "claude")}
        self.assertTrue({"contract", "red", "green", "review", "acceptance", "distill"} <= roles, roles)
        self.assertTrue(self.calls(run, "systemd_run"))
        with open(os.path.join(tmp, "S1", "gh.json")) as f:
            prs = json.load(f)["prs"]
        self.assertEqual([p["state"] for p in prs.values()], ["MERGED"])
        reg = self.registry(run)["env"]
        for key, name in (("ORK_SYSTEMD_RUN", "fake_systemd_run.py"), ("ORK_SYSTEMCTL", "fake_systemctl.py"),
                          ("ORK_LOGINCTL", "fake_loginctl.py"), ("ORK_BWRAP", "fake_bwrap.py")):
            self.assertEqual(reg[key], os.path.join(harness.HERE, "bin", name))
        for key in ("ORK_CGROUP_ROOT", "ORK_PROC_ROOT", "ORK_CLOCK"):
            self.assertTrue(reg[key].startswith(tmp + os.sep), key)
        cfg = dict(self.db(run, "SELECT key, value FROM config"))
        self.assertEqual(cfg["loop.green.cmd"], os.path.join(harness.HERE, "bin", "claude"))
        self.assertEqual(cfg["loop.auth_token_file"], os.path.join(tmp, "home", ".config", "orkestra", "claude-token"))
        with open(os.path.join(tmp, "S1", "gh")) as f:
            self.assertIn("fake_gh.py", f.read())

    def test_token_is_never_printed(self):
        for run in (self.s1, self.hang, self.gate, self.everything):
            self.assertNotIn(SENTINEL, run["p"].stdout)
            self.assertNotIn(SENTINEL, run["p"].stderr)
        with open(os.path.join(self.s1["tmp"], "home", ".config", "orkestra", "claude-token")) as f:
            self.assertEqual(f.read().strip(), SENTINEL)
        import scenarios
        self.assertEqual(scenarios.token_path({"HOME": "/h"}), "/h/.config/orkestra/claude-token")
        self.assertEqual(scenarios.token_path({"HOME": "/h", "ORK_LIVE_TOKEN_FILE": "/x/t"}), "/x/t")

    def test_cost_is_the_sum_of_loops_usd(self):
        for run in (self.s1, self.everything):
            total = 0
            for tmp, state in ((run["tmp"], "state"), (os.path.join(run["tmp"], "S4"), "s")):
                if not os.path.isdir(tmp):
                    continue
                env = dict(os.environ, HOME=run["home"], ORK_STATE=os.path.join(tmp, state),
                           ORK_WORKTREES=os.path.join(tmp, "wts"), ORK_SESSIONS=os.path.join(tmp, "sess"),
                           ORK_BRIEFS=os.path.join(tmp, "briefs"))
                p = subprocess.run([sys.executable, harness.ORK, "loops", "--json"], env=env, capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, p.stderr)
                total += sum(x["usd"] for x in json.loads(p.stdout)["loops"])
            self.assertGreater(total, 0)
            self.assertEqual(self.summary(run)[2], round(total, 2))

    def test_timeout_default_and_override(self):
        import scenarios
        old = os.environ.pop("ORK_LIVE_TIMEOUT_MIN", None)
        try:
            self.assertEqual(scenarios.timeout_min(), 20.0)
            os.environ["ORK_LIVE_TIMEOUT_MIN"] = "0.5"
            self.assertEqual(scenarios.timeout_min(), 0.5)
            os.environ["ORK_LIVE_TIMEOUT_MIN"] = "junk"
            self.assertEqual(scenarios.timeout_min(), 20.0)
        finally:
            os.environ.pop("ORK_LIVE_TIMEOUT_MIN", None)
            if old is not None:
                os.environ["ORK_LIVE_TIMEOUT_MIN"] = old

    def test_live_configuration_is_cheap_and_isolated(self):
        import scenarios
        home = tempfile.mkdtemp(dir=self.root, prefix="live-home-")
        tmp = tempfile.mkdtemp(dir=self.root, prefix="live-tmp-")
        saved = {k: os.environ.get(k) for k in ("HOME", "ORK_LIVE_TOKEN_FILE")}
        os.environ["HOME"] = home
        os.environ.pop("ORK_LIVE_TOKEN_FILE", None)
        try:
            ctx = scenarios.Ctx(False, tmp)
            ctx.configure()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(ctx.home, home)
        for key in ("ORK_STATE", "ORK_WORKTREES", "ORK_SESSIONS", "ORK_BRIEFS"):
            self.assertTrue(ctx.env[key].startswith(tmp + os.sep), key)
        cfg = dict(ctx.sql("SELECT key, value FROM config"))
        self.assertEqual(cfg["loop.auth_token_file"], os.path.join(home, ".config", "orkestra", "claude-token"))
        for k in ("implementer", "reviewer", "acceptance", "judge", "distill"):
            self.assertEqual((cfg[f"loop.{k}.model"], cfg[f"loop.{k}.effort"]), ("haiku", "low"))
        self.assertIn("budget.round_usd", cfg)
        self.assertIn("budget.daily_usd", cfg)
        self.assertFalse(os.path.exists(os.path.join(home, ".local")))
        scenarios.cleanup(tmp)


class QuickStartOfTheReadme(Harness):
    """S4 runs the quick start as README.md has it. `--dry all` above shows that it merges."""
    README = os.path.join(ROOT, "README.md")

    def copy(self, old, new):
        """A copy of README.md with new for each match of the pattern old."""
        text, found = re.subn(old, new, harness.read_file(self.README))
        self.assertTrue(found, f"nothing in README.md matches {old}: change this test with it")
        path = os.path.join(tempfile.mkdtemp(dir=self.root), "README.md")
        with open(path, "w") as f:
            f.write(text)
        return path

    def test_a_quick_start_that_does_not_merge_fails(self):
        run = self.sh("--dry", "S4", ORK_LIVE_README=self.copy('--accept "', '--accept "false && '),
                      ORK_LIVE_DRY_TOKEN=SENTINEL)
        self.assertEqual(run["p"].returncode, 1)
        self.assertRegex(self.scenario_lines(run)["S4"], r"^FAIL: the quick start of README\.md ends without a merge: L1 \S")
        self.assertRegex("\n".join(run["lines"]), r"L1 \S+ T\d+ +\w+/parked")
        self.assertEqual(self.units_active(dict(run, tmp=os.path.join(run["tmp"], "S4"))), [])
        self.assertEqual(self.mentions(run), [])
        self.assertIn("(--dry leaves this machine as it is: loginctl enable-linger",
                      harness.read_file(os.path.join(run["tmp"], "S4", "quick-start.log")))
        self.assertNotIn(SENTINEL, run["p"].stdout + run["p"].stderr)
        self.assertFalse(os.path.exists(os.path.join(run["tmp"], "S4", "home", ".config", "orkestra")))

    def test_a_command_that_fails_and_a_section_without_commands(self):
        import scenarios
        tmp = tempfile.mkdtemp(dir=self.root)
        user = scenarios.QuickStart(True, os.path.join(tmp, "S4"), harness.read_file(self.README))
        self.assertIn("ork loop start", user.rest)
        with self.assertRaisesRegex(scenarios.Fail, r"ended with exit 3: said why$"):
            user.shell("echo said why; (exit 3)\necho goes on\n", time.time() + 30)
        with self.assertRaisesRegex(scenarios.Fail, "'https' not allowed"):
            user.shell("git ls-remote https://127.0.0.1:1/x\n", time.time() + 30)
        with open(os.path.join(user.fake, "units.json"), "w") as f:
            json.dump({"left.scope": {"ActiveState": "active"}}, f)
        scenarios.cleanup(tmp)
        self.assertEqual(self.units_active({"tmp": user.tmp}), [])
        for old, new, what in ((r"(?m)^## Quick start", "## Start", "install.sh"), (r"(?m)^ork loop runner(?= *(#|$))", "ork loops", "line `ork loop runner`"),
                               ("ork loop start ", "ork loop begin ", "ork loop start")):
            with self.subTest(old=old), self.assertRaisesRegex(scenarios.Fail, f"has no .*{what}"):
                scenarios.quick_start(harness.read_file(self.copy(old, new)))


class Issue285HangTimeoutAfterRound(Harness):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.hang = cls.sh("--dry", "S1", ORK_LIVE_DRY_HANG="contract", ORK_LIVE_TIMEOUT_MIN="0.0001")

    def test_timeout_waits_for_the_hung_round(self):
        run = self.hang
        self.assertNotEqual(run["p"].returncode, 0)
        reason = self.scenario_lines(run).get("S1", "")
        self.assertTrue(reason.startswith("FAIL: timeout after 0.0001 min waiting for L1 contract/"), run["lines"])
        self.assertTrue(any(re.match(r"^L1 s1 T1 +contract/", x.strip()) for x in run["lines"]), run["lines"])
        self.assertTrue(any(re.search(r"\bu\d+ round contract\b", x) for x in run["lines"]), run["lines"])
        self.assertEqual(self.summary(run)[:2], (0, 1))
        self.assertEqual(self.units_active(run), [])
        self.assertEqual(self.mentions(run), [])

    def gate_drive(self, hang, logged, grace):
        import scenarios
        tmp = tempfile.mkdtemp(dir=self.root, prefix="live-gate-")
        self.addCleanup(scenarios.cleanup, tmp)
        ctx = scenarios.Ctx(True, tmp)
        old_hang = os.environ.pop("ORK_LIVE_DRY_HANG", None)
        old_grace = scenarios.HANG_GRACE_S
        try:
            if hang:
                os.environ["ORK_LIVE_DRY_HANG"] = "contract"
            ctx.script("contract", [{}])
            os.environ.pop("ORK_LIVE_DRY_HANG", None)
            if logged:
                os.makedirs(os.path.join(ctx.fake, "log"), exist_ok=True)
                with open(os.path.join(ctx.fake, "log", "claude.jsonl"), "a") as f:
                    for role in logged:
                        f.write(json.dumps({"role": role}) + "\n")
            scenarios.HANG_GRACE_S = grace
            with self.assertRaises(scenarios.Fail) as cm:
                ctx.drive([1], time.time() - 1, pace=0, service=True)
            return str(cm.exception)
        finally:
            scenarios.HANG_GRACE_S = old_grace
            os.environ.pop("ORK_LIVE_DRY_HANG", None)
            if old_hang is not None:
                os.environ["ORK_LIVE_DRY_HANG"] = old_hang

    def test_no_hang_times_out_at_the_deadline(self):
        self.assertTrue(self.gate_drive(False, [], 2).startswith("timeout after"))

    def test_hang_not_started_fails_after_grace_without_timeout_reason(self):
        text = self.gate_drive(True, ["red"], 0)
        self.assertFalse(text.startswith("timeout after"), text)
        self.assertIn("contract", text)

    def test_hang_started_times_out_at_once(self):
        self.assertTrue(self.gate_drive(True, ["contract"], 2).startswith("timeout after"))


if __name__ == "__main__":
    unittest.main()
