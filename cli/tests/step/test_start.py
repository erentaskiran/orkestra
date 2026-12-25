#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/start.py.
Run: python3 -I tests/step/test_start.py -v"""
import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib


class StartStep(harness.Steps):
    def test_attempt_baseline_and_launch(self):
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd={harness.JUNIT}")
        self.start(1, "start")
        self.tick()
        self.wait_rc(1, 1)
        calls = {c["unit"]: c for c in self.calls("systemd_run")}
        self.assertEqual(sorted(calls), ["ork-L1-u1", "ork-L1-u1-c1"])
        sup, cmd = calls["ork-L1-u1"], calls["ork-L1-u1-c1"]
        self.assertEqual((sup["slice"], sup["properties"]), ("orksteps.slice", {
            "RuntimeMaxSec": str(60 * 60 + 60), "MemoryMax": "25%", "MemorySwapMax": "0", "OOMPolicy": "continue"}))
        env, rest = self.wrapper_env(sup)
        self.assertFalse([k for k in env if k.startswith(("CLAUDE_", "ORK_ROUND"))], env)
        tmp = os.path.join(self.state_dir, "tmp", "L1")
        for k in ("TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache"):
            self.assertTrue(env[k].startswith(tmp + os.sep), (k, env[k]))
        self.assertEqual((env["HOME"], env["ORK_STATE"], env["ORK_BWRAP"]),
                         (self.home, self.state_dir, self.bin("fake_bwrap.py")))
        self.assertIn("ulimit -c 0", rest[2])
        self.assertEqual(rest[6], self.bin("fake_timeout.py"))
        self.assertEqual(rest[-6:], ["loop", "step", "L1", "start", "--unit", "1"])
        self.assertEqual((cmd["slice"], cmd["properties"]["BindsTo"], cmd["properties"]["RuntimeMaxSec"]),
                         ("ork.slice", "ork-L1-u1.scope", str(60 * 60 + 60)))
        cenv, crest = self.wrapper_env(cmd)
        self.assertIn("ulimit -c 0", crest[2])
        self.assertEqual(crest[6], self.bin("fake_timeout.py"))
        self.assertNotIn(harness.LEAK, json.dumps([c["command"] for c in self.calls("systemd_run")]))
        self.assertNotIn(harness.LEAK, json.dumps([c["child_env"] for c in self.calls("bwrap")]))
        [b] = self.calls("bwrap")
        trial = os.path.join(self.state_dir, "trial", "L1")
        flags = [o[0] for o in b["options"]]
        self.assertIn("--unshare-net", flags)
        self.assertIn(["--ro-bind", trial, trial], b["options"])
        self.assertEqual(b["setenv"]["TMPDIR"], os.path.join(trial, ".ork-tmp"))
        self.assertTrue(b["setenv"]["PIP_CACHE_DIR"].startswith(os.path.join(self.state_dir, "pkgcache", "repo")))
        self.collect()
        aid, wt, base, collapsed, astate = self.sql("SELECT id, wt, base_sha, collapsed, state FROM attempts")[0]
        self.assertEqual((collapsed, astate), ("loop", "live"))
        self.assertEqual(self.sql("SELECT attempt, phase, state FROM loops"), [(aid, "contract", "running")])
        [(bbase, ids, failing, count)] = self.sql("SELECT base, test_ids, failing, count FROM baseline")
        self.assertEqual((bbase, json.loads(failing), count), (base, ["t.b", "t.c"], 3))
        self.assertFalse(os.path.exists(trial))
        self.assertNotIn(trial, harness.run("git", "-C", self.repo, "worktree", "list"))
        self.assertEqual(harness.run("git", "-C", wt, "status", "--porcelain"), "")
        self.assertEqual(self.units(), [(1, "step", "start", "ok")])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='tdd-off'"), [(0,)])
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.calls("claude")[0]["cwd"], wt)
        self.assertEqual(self.units()[1:3], [(2, "round", "contract", "ok"), (3, "step", "collect", "ok")])
        self.assertEqual(self.loop_row()[:2], ("red", "running"))

    def test_no_suite_means_tdd_off(self):
        self.started()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM baseline"), [(0,)])
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE kind='unit-end' AND detail LIKE '%TDD auto off%'"))
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='tdd-off'"),
                         [("L1", "loop.tdd auto is off: loop.suite_junit_cmd is unset (T1); no red round, "
                                 "no hidden tests, no canaries")])
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_attempt_new_refusal_parks(self):
        self.start(1, "start")
        self.tick()
        self.step(1, 1)
        self.assertEqual(self.loop_row()[:3], ("start", "parked", "start-refused"))
        self.assertEqual(self.sql("SELECT attempt FROM loops"), [(None,)])
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE detail LIKE '%no passed preflight%'"))

    def test_killed_step_is_lost_and_rerun(self):
        marker = os.path.join(self.d, "hang")
        open(marker, "w").close()
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd=[ -e {marker} ] && sleep 600; {harness.JUNIT}")
        self.start(1, "start")
        self.tick()
        self.active("ork-L1-u1-c1")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u1"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u1", {}).get("ActiveState") != "active",
                   "step scope ended")
        os.remove(marker)
        self.assertTrue(os.listdir(os.path.join(self.state_dir, "trial")))
        self.advance(20)
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", "lost")])
        self.tick()
        self.step(1, 2)
        self.assertEqual(self.units()[:2], [(1, "step", "start", "lost"), (2, "step", "start", "ok")])
        self.assertEqual(self.sql("SELECT retry_of FROM loop_units WHERE seq=2"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM attempts"), [(1,)])
        self.assertEqual(self.sql("SELECT count FROM baseline"), [(3,)])
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))
        self.assertEqual(os.listdir(os.path.join(self.state_dir, "trial")), [])
        self.assertNotIn(os.path.join(self.state_dir, "trial"), harness.run("git", "-C", self.repo, "worktree", "list"))

    def test_started_loop_runs_its_start_step(self):
        self.preflight()
        self.assertEqual(self.ork("loop", "start", "j", "1").strip(), "L1")
        self.assertEqual(self.loop_row()[:2], ("start", "running"))
        self.scenario("contract", [{"hang": True}])
        self.tick()
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        self.wait_rc(1, 1)
        self.tick()
        [(aid,)] = self.sql("SELECT id FROM attempts")
        self.assertEqual(self.sql("SELECT attempt, phase, state FROM loops"), [(aid, "contract", "running")])
        self.assertEqual(self.units(), [(1, "step", "start", "ok"), (2, "round", "contract", None)])
        self.assertEqual(self.sql("SELECT kind, detail FROM events WHERE ref='L1' AND kind IN ('loop-started', "
                                  "'phase') ORDER BY rowid"), [("loop-started", "T1"), ("phase", "start -> contract")])

    def test_enqueued_loop_runs_its_start_step(self):
        self.preflight()
        self.ork("loop", "enqueue", "j", "1")
        self.tick()
        self.assertEqual(self.loop_row()[:2], ("start", "running"))
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        self.wait_rc(1, 1)
        self.tick()
        self.assertEqual(self.units()[0], (1, "step", "start", "ok"))
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))

    def test_attempt_of_another_loop_is_not_adopted(self):
        aid = self.started()[0]
        self.sql("UPDATE loops SET attempt=NULL WHERE id=1")
        self.ork("loop", "cancel", "L1")
        self.start(1, "start")
        self.tick()
        self.step(2, 1)
        [(new,)] = self.sql("SELECT attempt FROM loops WHERE id=2")
        self.assertNotEqual(new, aid)
        self.assertEqual(self.sql("SELECT state FROM attempts WHERE id=?", new), [("live",)])

    def test_cancel_keeps_the_attempt_the_start_step_made(self):
        marker = os.path.join(self.d, "hang")
        open(marker, "w").close()
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd=[ -e {marker} ] && sleep 600; {harness.JUNIT}")
        self.start(1, "start")
        self.tick()
        self.active("ork-L1-u1-c1")
        self.ork("loop", "cancel", "L1")
        self.assertEqual(self.sql("SELECT a.state FROM loops l JOIN attempts a ON a.id=l.attempt"), [("kept",)])


TRIAL295 = """import os, sys, time
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.step import start
with start.trial_worktree(sys.argv[2], int(sys.argv[3]), sys.argv[4]) as path:
    if len(sys.argv) > 6:
        with open(sys.argv[5], "w") as f:
            f.write(path)
        end = time.time() + 300
        while not os.path.exists(sys.argv[6]) and time.time() < end:
            time.sleep(0.02)
"""
SHIM295 = """#!{exe}
import fcntl, glob, os, sys
args = sys.argv[1:]
if "worktree" in args:
    i = args.index("worktree")
    sub = args[i + 1] if i + 1 < len(args) else ""
    if sub in ("add", "remove", "prune"):
        state = "held"
        for name in glob.glob(os.path.join(os.environ["ORK_STATE"], "repo-*.lock")):
            f = open(name, "a")
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                state = "free"
            except BlockingIOError:
                pass
            f.close()
        with open("{log}", "a") as out:
            out.write(sub + " " + state + "\\n")
os.execv("{git}", ["git"] + args)
"""


class Issue295TrialWorktreeLock(harness.Steps):
    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.d, "shim.log")
        shimdir = os.path.join(self.d, "gitshim")
        os.makedirs(shimdir)
        with open(os.path.join(shimdir, "git"), "w") as f:
            f.write(SHIM295.format(exe=sys.executable, log=self.log, git=shutil.which("git")))
        os.chmod(os.path.join(shimdir, "git"), 0o755)
        self.shim_env = dict(self.env, PATH=shimdir + os.pathsep + self.env["PATH"])
        self.sha = harness.run("git", "-C", self.repo, "rev-parse", "HEAD")

    def trial(self, lid, *extra, env=None, timeout=120):
        return subprocess.run([sys.executable, "-I", "-c", TRIAL295, harness.SCRIPTS, self.repo, str(lid), self.sha, *extra],
                              env=env or self.shim_env, capture_output=True, text=True, timeout=timeout)

    def lines(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().split("\n")[:-1]

    def registered(self):
        return harness.run("git", "-C", self.repo, "worktree", "list", "--porcelain")

    def locks(self):
        return [n for n in os.listdir(self.state_dir) if n.startswith("repo-") and n.endswith(".lock")]

    def test_add_remove_prune_hold_the_repo_lock(self):
        stale = os.path.join(self.d, "stale-wt")
        leftover = os.path.join(self.state_dir, "trial", "L7")
        harness.run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", stale, self.sha)
        shutil.rmtree(stale)
        harness.run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", leftover, self.sha)
        p = self.trial(7)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        lines = self.lines()
        subs = [x.split()[0] for x in lines]
        self.assertEqual(subs.count("add"), 1, lines)
        self.assertGreaterEqual(subs.count("remove"), 2, lines)
        self.assertGreaterEqual(subs.count("prune"), 1, lines)
        self.assertEqual([x.split()[1] for x in lines], ["held"] * len(lines), lines)
        self.assertEqual(len(self.locks()), 1, self.locks())
        listed = self.registered()
        self.assertNotIn(stale, listed)
        self.assertNotIn(leftover, listed)
        self.assertFalse(os.path.exists(leftover))

    def test_no_previous_trial_still_locked(self):
        p = self.trial(3)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        lines = self.lines()
        subs = [x.split()[0] for x in lines]
        self.assertEqual(subs.count("add"), 1, lines)
        self.assertIn("prune", subs[:subs.index("add")], lines)
        self.assertIn("prune", subs[subs.index("add"):], lines)
        self.assertEqual([x.split()[1] for x in lines], ["held"] * len(lines), lines)
        self.assertEqual(len(self.locks()), 1, self.locks())

    def test_lock_not_held_inside_the_block(self):
        inside, go = os.path.join(self.d, "inside"), os.path.join(self.d, "go")
        first = subprocess.Popen([sys.executable, "-I", "-c", TRIAL295, harness.SCRIPTS, self.repo, "1", self.sha, inside, go],
                                 env=self.shim_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def reap():
            if first.poll() is None:
                first.kill()
            first.wait()

        self.addCleanup(reap)
        self.until(lambda: os.path.exists(inside), "lid 1 inside its block")
        with open(inside) as f:
            path1 = f.read()
        p = self.trial(2, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(path1, self.registered())
        self.assertTrue(os.path.isdir(path1))
        open(go, "w").close()
        self.assertEqual(first.wait(timeout=120), 0)
        listed = self.registered()
        self.assertNotIn(os.path.join(self.state_dir, "trial", "L1"), listed)
        self.assertNotIn(os.path.join(self.state_dir, "trial", "L2"), listed)


if __name__ == "__main__":
    unittest.main()
