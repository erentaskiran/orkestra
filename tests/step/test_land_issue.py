#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/land.py: the GitHub issue behind the task when the loop merges.
Run: python3 -I tests/step/test_land_issue.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues


TITLE, BODY = "Connection refused", "Keep the last line."


class IssueAtTheMerge(harness.Land):
    def issue(self, state):
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": state}})

    def issue_state(self):
        return json.loads(harness.read_file(self.gh_state))["issues"]["7"]["state"]

    def from_issue(self):
        """L1 approved, of a task made from issue #7, which its pull request closes."""
        self.issue("OPEN")
        self.sql("UPDATE tasks SET title='#7: t'")
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", BODY, issues.digest(TITLE, BODY))
        self.approved()

    def test_a_closed_issue_parks_and_an_open_one_merges(self):
        self.from_issue()
        self.issue("CLOSED")
        self.drive()
        for backoff in (10, 20, 40, 60):
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
            self.advance(backoff)
            self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending"] * 4 + ["land-refused"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "refused-5-times"))
        refused = self.events("merge-refused")
        self.assertEqual(len(refused), 5)
        [(payload,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        for text in (*refused, payload):
            self.assertIn("j/T1.1 not merged: issue #7 is closed; ", text)
            self.assertNotIn(TITLE, text)
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.issue("OPEN")
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.ork("loop", "resume", "L1")
        self.drive()
        self.assertEqual(self.verdicts()[5:], ["merged"])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.loop_row()[1], "done")
        self.assertEqual(self.issue_state(), "CLOSED")

    def test_a_merge_that_is_done_is_recorded(self):
        self.from_issue()
        self.gh(hang_after_merge=True)
        self.scenario("distill", [{"hang": True}])
        self.drive(4)
        self.until(lambda: self.prs().get("1", {}).get("state") == "MERGED", "the fake forge merged")
        self.active("ork-L1-u4")
        harness.fakelib.kill_tree(self.state("units.json")["ork-L1-u4"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u4", {}).get("ActiveState") != "active", "step scope ended")
        self.assertEqual((self.issue_state(), self.sql("SELECT state FROM attempts")), ("CLOSED", [("pr_open",)]))
        self.gh(hang_after_merge=False)
        self.advance(20)
        self.drive(6)
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.events("merge-refused"), [])


if __name__ == "__main__":
    unittest.main()
