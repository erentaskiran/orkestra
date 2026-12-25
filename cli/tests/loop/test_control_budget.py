#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/control.py, more money for one loop.
Run: python3 -I cli/tests/loop/test_control_budget.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

COMMAND = "ork loop resume L1 --set budget.loop_usd="


class Issue725LoopMoney(harness.Queue):
    """#725: `ork loop resume --set budget.loop_usd=<n>` raises the money limit of one loop, and never lowers it."""

    def others(self):
        return [self.sql(f"SELECT * FROM {rows}") for rows in ("loops WHERE id<>1", "config", "jobs", "tasks")]

    def written(self):
        return self.sql("SELECT * FROM loops"), self.sql("SELECT kind, ref, detail FROM events"), self.others()

    def limit(self):
        return self.show()["config"]["budget.loop_usd"]

    def test_a_loop_parked_at_its_limit_goes_on(self):
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.start(2)
        self.sql("UPDATE loops SET usd=20.04")
        self.sql("UPDATE loops SET state='paused' WHERE id=2")
        self.tick(post=False)
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "loop-usd"))
        [(said,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify' AND loop=1")
        for where, text in (("notification", said), ("ork loop show", self.ork("loop", "show", "L1")),
                            ("ork log", self.ork("log", "-n", "50"))):
            with self.subTest(where=where):
                self.assertIn(COMMAND, text)
        before = self.others()
        self.ork("loop", "resume", "L1", "--set", "budget.loop_usd=28")
        self.assertEqual((self.others(), self.limit()["value"]), (before, "28"))
        self.assertRegex(self.ork("log", "-n", "50"), r"budget\.loop_usd 20 -> 28")
        self.tick(post=False)
        self.assertEqual((self.loop_row()[:3], self.unit_loops()), (("contract", "running", None), [1]))

    def test_a_running_loop_gets_more_and_stays_as_it_is(self):
        self.start(1)
        before = self.loop_row()
        self.ork("loop", "resume", "L1", "--set", "budget.loop_usd=100")
        self.assertEqual((self.loop_row(), self.limit()["value"]), (before, "100"))
        self.assertRegex(self.ork("log", "-n", "50"), r"budget\.loop_usd 20 -> 100")

    def test_what_is_no_raise_is_refused_and_writes_nothing(self):
        for n, (limit, spent, value, named) in enumerate((
                ("20", 5, "9", "20"), ("20", 5, "20", "20"), ("20", 31.5, "28", "31.5"), ("20", 20.04, "20.04", "20.04"),
                ("none", 5, "28", "28")), 1):
            self.sql("DELETE FROM loops")
            self.start(1, None, "--set", f"budget.loop_usd={limit}")
            self.sql("UPDATE loops SET id=1, usd=?", spent)
            for state, reason in (("parked", "loop-usd"), ("running", None)):
                with self.subTest(row=n, limit=limit, spent=spent, value=value, state=state):
                    self.sql("UPDATE loops SET state=?, park_reason=?", state, reason)
                    before = self.written()
                    out = self.ork("loop", "resume", "L1", "--set", "loop.step_timeout_min=90", "--set",
                                   f"budget.loop_usd={value}", code=3)
                    self.assertIn(value, out)
                    self.assertIn(named, out)
                    self.assertEqual(self.written(), before)


if __name__ == "__main__":
    unittest.main()
