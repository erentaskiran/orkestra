#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/listing.py: a parked or waiting loop says why.
Run: python3 -I cli/tests/loop/test_listing_why.py -v"""
import contextlib
import io
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import tick


class SaysWhy(harness.Land):
    landing = "local"

    def test_a_park_is_told_by_the_runner_and_by_both_lists(self):
        aid = self.approved()[0]
        self.sql("UPDATE attempts SET state='kept'")
        self.tick(post=False)
        self.wait_rc(1, 2)
        self.assertNotIn("parked", self.tick(post=False))
        self.wait_rc(1, 3)
        why = f"parked: failed-twice: u3 land: exit 3; REFUSED: {aid} is kept; the land step lands an approved attempt"
        self.assertIn(f"L1 {why}; ork loop show L1 says more\n", self.tick(post=False))
        self.assertNotIn("parked", self.tick(post=False))
        self.assertIn("land/parked (failed-twice)  rounds ", self.ork("loops"))
        self.assertIn(f"\n  {why}\n", self.ork("loop", "show", "L1"))
        self.sql("UPDATE loops SET state='cancelled'")
        self.assertIn("land/cancelled  rounds ", self.ork("loops"))
        self.assertNotIn("  parked: ", self.ork("loop", "show", "L1"))
        self.sql("UPDATE events SET detail='loop-error: said by loop_guard' WHERE kind='parked'")
        said, c = io.StringIO(), sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        with contextlib.redirect_stderr(said):
            tick.tell(c, 0)
        self.assertEqual(said.getvalue(), "")

    def test_a_merge_wait_and_a_bare_reason(self):
        self.approved()
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome)"
                 " VALUES(1, 9, 'step', 'land', 'land', 'u', ?, 'x', 'x', 'ok')", self.udir(1, 9))
        self.sql("UPDATE loop_units SET started='2026-01-01T00:00:00Z', ended='2026-01-01T00:00:00Z' WHERE seq=9")
        os.makedirs(self.udir(1, 9))
        with open(os.path.join(self.udir(1, 9), "out.json"), "w") as f:
            json.dump({"event": "merge-pending", "detail": "network: HTTP 503"}, f)
        self.sql("UPDATE loops SET state='waiting:merge'")
        self.assertIn("\n  waits: network: HTTP 503\n", self.ork("loop", "show", "L1"))
        self.sql("UPDATE loops SET state='parked', park_reason='failed-ci'")
        self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('x', 'j', 'L1', 'parked', 'failed-ci')")
        out = self.ork("loop", "show", "L1")
        self.assertIn("land/parked (failed-ci)", out)
        self.assertNotIn("  parked: ", out)
        for stored in ("x" * 600, "x" * 600 + " ...", "x" * 599 + "  ..."):
            self.sql("UPDATE events SET detail=? WHERE kind='parked'", f"failed-ci: {stored}")
            self.assertIn(f"\n  parked: failed-ci: {stored}\n", self.ork("loop", "show", "L1"))


if __name__ == "__main__":
    unittest.main()
