#!/usr/bin/env python3
"""Tests for cli/orkloop/plan/tasks.py.
Run: python3 -I cli/tests/plan/test_tasks.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue398ProposedNumber(harness.Claims):
    """#398: task-add does not replace a task that a loop proposed, and a claim whose task was replaced before this
    rule queues nothing and cancels nothing."""

    def add(self, n, title="Mine", *more, code=0):
        return self.ork("task-add", "j", str(n), "--title", title, "--accept", "true", *more, code=code)

    def task(self, n):
        return self.sql("SELECT title, state, accept FROM tasks WHERE job='j' AND n=?", n)

    def brief(self):
        path = os.path.join(self.d, "brief.md")
        with open(path, "w") as f:
            f.write("ROLE: implement\nTASK: split it\nEDIT: src/m.txt\nCREATE: none\n")
        return path

    def test_the_number_of_a_proposal(self):
        self.start()
        self.proposed(harness.claim(kind="task", title="Split the parser"))
        proposal = [("Split the parser", "proposed", "")]
        self.assertEqual(self.task(2), proposal)
        out = self.add(2, "Mine", "--brief", self.brief(), code=3)
        for part in ("j T2", "claim 1 of L1", "Split the parser", "T3", "ork claim refuse 1"):
            self.assertIn(part, out)
        self.assertEqual(self.task(2), proposal)
        self.assertEqual(self.sql("SELECT brief, brief_text FROM tasks WHERE job='j' AND n=2"), [(None, None)])
        self.assertEqual(self.states(), ["proposed"])
        self.assertEqual([r[6] for r in self.claims()], [2])
        self.add(3)
        self.add(3, "Mine again")
        self.assertEqual(self.task(3), [("Mine again", "queued", "true")])
        self.ork("claim", "refuse", "1")
        self.add(2)
        self.assertEqual(self.task(2), [("Mine", "queued", "true")])

    def test_a_claim_whose_task_was_replaced(self):
        self.start()
        self.proposed(harness.claim(kind="task", title="Split the parser"))
        self.sql("UPDATE tasks SET title='Mine', state='queued', accept='true' WHERE n=2")
        out = self.ork("claim", "approve", "1", "--brief", self.brief(), "--accept", "false", code=3)
        for part in ("j T2", "Mine", "ork claim refuse 1"):
            self.assertIn(part, out)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loops"), [(1,)])
        self.assertEqual(self.task(2), [("Mine", "queued", "true")])
        self.assertEqual(self.states(), ["proposed"])
        self.ork("claim", "refuse", "1")
        self.assertEqual(self.states(), ["refused"])
        self.assertEqual(self.task(2), [("Mine", "queued", "true")])
        self.assertEqual(self.events("task-cancelled"), [])


if __name__ == "__main__":
    unittest.main()
