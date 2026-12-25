#!/usr/bin/env python3
"""Tests for cli/orkloop/plan/close.py.
Run: python3 -I cli/tests/plan/test_close.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue371Cleaned(harness.Base):
    """Issue #371: a discarded attempt that was cleaned does not count as merged."""

    landing = "local"

    def state(self, attempt):
        return json.loads(self.ork("attempt-show", attempt))["state"]

    def discard_and_clean(self):
        self.task(1); self.task(2, after="1")
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.ork("attempt-set", at["attempt"], "--state", "discarded")
        self.ork("clean", "--job", "j")
        self.assertEqual(self.state(at["attempt"]), "cleaned")

    def test_discarded_task_stays_open(self):
        self.discard_and_clean()
        ready = self.ork("ready", "j")
        self.assertIn("T1", ready)
        self.assertNotIn("T2", ready)
        self.assertIn("0/2 merged", self.ork("plans"))
        out = self.ork("close", "j", code=3)
        self.assertIn("T1", out)
        self.assertNotIn("Closed: j", out)
        self.assertEqual(json.loads(self.ork("attempt-new", "j", "1"))["attempt"], "j/T1.2")

    def test_discarded_task_can_be_cancelled(self):
        self.discard_and_clean()
        self.assertNotIn("T1 is merged", self.ork("task-set", "j", "1", "cancelled"))

    def test_merged_task_stays_merged_after_clean(self):
        self.task(1); self.task(2, after="1")
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        self.ork("clean", "--job", "j")
        self.assertEqual(self.state(at["attempt"]), "cleaned")
        ready = self.ork("ready", "j")
        self.assertIn("T2", ready)
        self.assertNotIn("T1", ready)
        self.ork("task-set", "j", "1", "cancelled", code=3)

    def test_superseded_attempt_is_kept_without_a_merge(self):
        self.task(1)
        first = self.start(1)
        self.work(first["wt"], "src/t1.txt", "first\n")
        second = self.start(1)
        self.work(second["wt"], "src/t1.txt", "second\n")
        self.ork("verify", second["attempt"])
        self.ork("attempt-set", second["attempt"], "--state", "discarded")
        self.ork("clean", "--job", "j")
        self.assertEqual(self.state(second["attempt"]), "cleaned")
        self.assertIn("superseded, but its task is not merged yet", self.ork("clean", "--job", "j"))
        self.assertEqual(self.state(first["attempt"]), "superseded")
        self.assertTrue(os.path.isdir(first["wt"]))


class Issue371ClosedPRs(harness.Base):
    """Issue #371: ork close names only merged PRs."""

    def test_close_names_only_merged_prs(self):
        self.task(1)
        first = self.through_review(1)
        self.ork("land", first["attempt"], "--no-merge")
        second = self.through_review(1)
        self.ork("land", second["attempt"])
        out = self.ork("close", "j")
        self.assertEqual([x for x in out.splitlines() if x.startswith("PRs merged:")], ["PRs merged: #2"])


class Followups(harness.Base):
    def test_close_needs_triaged_followups(self):
        self.task(1)
        self.ork("land", self.through_review(1)["attempt"])
        self.ork("note", "j", "followup", "extract the helper", "--source", "src/m.txt:1")
        self.ork("note", "j", "followup", "rename x")
        out = self.ork("close", "j", code=3)
        self.assertIn("2 open follow-ups", out)
        self.assertIn("extract the helper", out)
        self.assertIn("2 follow-ups moved to draft j-next", self.ork("followups", "j", "--promote", "j-next"))
        self.assertIn("extract the helper", self.ork("plan-show", "j-next"))
        self.assertIn("Closed: j", self.ork("close", "j"))
        self.assertIn("T1 task 1 | sonnet | after: none | merged", self.ork("plan-show", "j"))


if __name__ == "__main__":
    unittest.main()
