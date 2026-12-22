#!/usr/bin/env python3
"""Tests for scripts/orkloop/attempt/settle.py.
Run: python3 -I tests/attempt/test_settle.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue86ReconcileTrial(harness.ReconcileSteps):
    def test_conflict_fails_the_attempt_and_leaves_the_pr_open(self):
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.push_main("src/t1.txt", "from main\n")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("conflict with the newest base", out)
        self.assertNotIn("MERGED j/T1.1", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "failed")

    def test_passing_trial_merges_as_before(self):
        self.counting_suite()
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.push_main("src/other.txt", "other\n")
        self.gh(1, checks=[self.PASS])
        before = self.runs()
        out = self.ork("reconcile", "j")
        self.assertIn("MERGED j/T1.1 as PR #1", out)
        self.assertNotIn("TRIAL MERGE FAILED", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "MERGED")
        self.assertEqual(self.runs() - before, 1)
        self.assertIn("remove j/T1.1", out)

    def test_red_suite_on_the_newest_base_fails_the_attempt(self):
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.push_main("a.txt", None)
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("suite fails on the newest base", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "failed")

    def test_setup_failure_is_blamed_on_the_environment(self):
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.ork("plan-set", "j", "--setup", "test ! -f src/late.txt")
        self.push_main("src/late.txt", "late\n")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("not the attempt's fault", out)
        self.assertIn("SETUP failed", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "pr_open")

    def test_no_trial_while_checks_are_pending_or_failed(self):
        self.counting_suite()
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        before = self.runs()
        self.assertIn("waiting for checks", self.ork("reconcile", "j"))
        self.assertEqual(self.runs(), before)
        self.gh(1, checks=[self.FAIL])
        out = self.ork("reconcile", "j")
        self.assertIn("checks failed", out)
        self.assertNotIn("TRIAL MERGE FAILED", out)
        self.assertEqual(self.runs(), before)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "pr_open")

    def test_a_failed_trial_does_not_stop_the_next_attempt(self):
        self.gh(checks=[self.PENDING])
        a1 = self.land_pending(1)
        a2 = self.land_pending(2)
        self.push_main("src/t1.txt", "from main\n")
        self.gh(1, checks=[self.PASS])
        self.gh(2, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("MERGED j/T2.1 as PR #2", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.gh()["prs"]["2"]["state"], "MERGED")
        self.assertEqual(self.state(a1), "failed")


if __name__ == "__main__":
    unittest.main()
