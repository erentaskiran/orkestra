#!/usr/bin/env python3
"""Tests for scripts/orkloop/state/schema.py.
Run: python3 -I tests/state/test_schema.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


COLUMNS = {
    "loops": "id job n attempt phase state seq blocked_rounds total_rounds usd tokens depth config red_head "
             "verified_head open_blockers judged_at_max created updated park_reason wait_since wait_kind "
             "backoff_s merge_probe heavy_since",
    "loop_units": "id loop seq kind role phase model session unit dir token started ended outcome usd tokens "
                  "peak_bytes compacted retry_of error runner_build",
    "loop_commits": "loop unit sha role",
    "dossier": "id loop section author text replaces unit external ts",
    "claims": "id loop kind target title body evidence state verdict ref task_n ts",
    "memory_entries": "id project file loop text state ts",
    "hidden": "loop path sha test_ids",
    "baseline": "loop base test_ids failing count",
    "loop_queue": "job n prio ts",
    "renders": "path hash ts",
    "outbox": "id kind loop payload state attempts next_at ts",
    "spend": "day usd tokens",
}


class Schema(harness.LoopJob):
    def test_tables_and_wal(self):
        for table, cols in COLUMNS.items():
            with self.subTest(table=table):
                self.assertEqual([r[1] for r in self.sql(f"PRAGMA table_info({table})")], cols.split())
        for table in ("jobs", "tasks"):
            info = {r[1]: r[2] for r in self.sql(f"PRAGMA table_info({table})")}
            self.assertEqual(info.get("loop_config"), "TEXT", table)
        self.assertEqual(self.sql("PRAGMA journal_mode"), [("wal",)])

    def test_proposed_task_is_skipped_and_refused(self):
        self.assertIn("j T1 | t", self.ork("ready", "j"))
        self.sql("UPDATE tasks SET state='proposed' WHERE job='j' AND n=1")
        self.assertNotIn("T1", self.ork("ready", "j"))
        self.sql("INSERT INTO attempts(id, job, n, a, role, wt, branch, state, created, updated)"
                 " VALUES('j/T1.1','j',1,1,'implement','/nonexistent','b','live','x','x')")
        self.assertIn("T1 is proposed", self.ork("dispatch", "j/T1.1", code=3))


if __name__ == "__main__":
    unittest.main()
