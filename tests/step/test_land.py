#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/land.py.
Run: python3 -I tests/step/test_land.py -v"""
import fcntl
import glob
import json
import os
import shlex
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import setup
from orkloop.forge import pull
from orkloop.state import core


class Gitea(harness.GiteaLand):
    def test_no_ci_waits_then_merges(self):
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("pr_open", 1)])
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(len(self.trials()), 1)
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(20)
        self.drive(9)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertTrue(self.gitea.prs[1]["merged"])
        self.assertEqual(len(self.trials()), 2)

    def test_a_trial_for_each_gate_state(self):
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.advance(10)
        self.drive()
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(20)
        self.drive(9)
        due, passed, pending = ("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending")
        self.assertEqual(harness.TrialSteps.steps(self),
                         [due, passed, pending, pending, due, passed, ("land", "merged")])
        self.assertEqual(harness.TrialSteps.suites(self), ["trial", "trial"])
        self.assertEqual(json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])["gates"], "green")

    def test_failed_ci_parks(self):
        aid, wt, head = self.approved()
        self.drive()
        self.gitea.statuses[head] = [{"context": "CI", "status": "failure"}]
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertFalse(self.gitea.prs[1]["merged"])


class Issue172LandLock(harness.Land):
    PENDING = [{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}]
    PASS = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]

    def last_detail(self):
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' ORDER BY seq DESC LIMIT 1")
        return json.loads(harness.read_file(os.path.join(self.udir(1, seq), "out.json")))["detail"]

    def test_trial_suite_runs_outside_the_repo_lock(self):
        marker = os.path.join(self.d, "suite.started")
        fifo = os.path.join(self.d, "suite.fifo")
        os.mkfifo(fifo)
        self.approved()
        self.ork("plan-set", "j", "--suite", f": > {shlex.quote(marker)}; read x < {shlex.quote(fifo)}")
        self.take_suite()
        self.scenario("distill", [{"hang": True}])
        self.drive(3)
        self.until(lambda: os.path.exists(marker), "the trial suite started")
        locks = glob.glob(os.path.join(self.state_dir, "repo-*.lock"))
        self.assertTrue(locks)
        for path in locks:
            with open(path, "w") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def release():
            try:
                fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                return False
            os.write(fd, b"go\n")
            os.close(fd)
            return True
        self.until(release, "the suite reading the fifo")
        self.wait_rc(1, 3)
        self.tick()
        self.wait_rc(1, 4)
        self.tick()
        self.assertIn(self.verdicts()[0], ("merge-pending", "merged"))

    def test_base_moved_before_the_merge_waits_and_retrials(self):
        self.gh(checks=self.PENDING)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertTrue(self.sql("SELECT merge_probe FROM loops")[0][0])
        self.assertEqual(len(self.trials()), 1)
        before = harness.run("git", "--git-dir", self.origin, "rev-parse", "main")
        s = json.loads(harness.read_file(self.gh_state))
        s["prs"]["1"]["checks"] = self.PASS
        self.gh(prs=s["prs"], push_base_on_checks=True)
        self.advance(10)
        self.drive()
        self.assertNotEqual(harness.run("git", "--git-dir", self.origin, "rev-parse", "main"), before)
        self.assertFalse(json.loads(harness.read_file(self.gh_state)).get("push_base_on_checks"))
        self.assertEqual(self.verdicts()[-1], "merge-pending")
        self.assertIn("base moved", self.last_detail())
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(len(self.trials()), 1)
        self.advance(20)
        self.drive(9)
        self.assertEqual(len(self.trials()), 2)
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.verdicts()[-1], "merged")

    def test_loop_never_queues_auto_merge(self):
        self.gh(require_checks=True)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending"])
        self.assertFalse(self.prs()["1"].get("auto"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])


class Issue76LandingHelpers(harness.Land):
    def source(self, name):
        with open(os.path.join(harness.SCRIPTS, "orkloop", name), encoding="utf-8") as f:
            return f.read()

    def details(self):
        outs = [json.loads(harness.read_file(os.path.join(self.udir(1, s), "out.json")))
                for (s,) in self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' ORDER BY seq")]
        return [o["detail"] for o in outs if o["event"] != "trial-due"]

    def test_setup_cmd_reads_none_tokens(self):
        tokens = ["none", "-", "n/a", ""]
        samples = [None, "", "   ", "\t", "make setup", "  make setup  ", "uv sync\n"]
        for t in tokens:
            for form in (t, t.upper(), t.title()):
                for pad in ("", " ", "  \t"):
                    samples.append(pad + form + pad)
        for s in samples:
            want = None if s is None or s.strip().lower() in ("", "none", "-", "n/a") else s.strip()
            self.assertEqual(setup.setup_cmd({"setup": s}), want, repr(s))

    def test_checks_failed_is_a_failed(self):
        self.assertTrue(issubclass(core.ChecksFailed, core.Failed))
        self.assertIsNot(core.ChecksFailed, core.Failed)

    def test_pr_merge_raises_checks_failed(self):
        with unittest.mock.patch.object(pull, "pr_checks", return_value=([], ["CI"])), \
                unittest.mock.patch.object(core, "event"):
            with self.assertRaises(core.ChecksFailed) as cm:
                pull.pr_merge(unittest.mock.MagicMock(), {"id": "j", "repo": "/x"},
                             {"pr": 1, "id": "a", "head": "h"}, "--merge")
        self.assertIn("PR #1 checks failed: CI", str(cm.exception))

    def test_no_orkloop_module_imports_ork(self):
        import re
        pattern = re.compile(r"^\s*(import ork\b|from ork import)")
        for path in glob.glob(os.path.join(harness.SCRIPTS, "orkloop", "**", "*.py"), recursive=True):
            with open(path, encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    self.assertIsNone(pattern.match(line), f"{path}:{n}")

    def test_failed_checks_park(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.drive()
        s = json.loads(harness.read_file(self.gh_state))
        s["prs"]["1"]["checks"] = [{"name": "CI", "state": "FAILURE", "bucket": "fail"}]
        self.gh(prs=s["prs"])
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "land-ci-failed"])
        self.assertEqual(self.details()[-1], "PR #1 checks failed: CI")
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_failed_checks_at_first_land_park(self):
        self.gh(checks=[{"name": "CI", "state": "CANCELLED", "bucket": "cancel"}])
        self.approved()
        self.drive()
        self.assertEqual(self.verdicts(), ["land-ci-failed"])
        self.assertEqual(self.details(), ["PR #1 checks failed: CI"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")


if __name__ == "__main__":
    unittest.main()
