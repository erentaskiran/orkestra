#!/usr/bin/env python3
"""Tests for cli/orkloop/state/schema.py.
Run: python3 -I cli/tests/state/test_schema.py -v"""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.state import core, schema


COLUMNS = {
    "loops": "id job n attempt phase state seq blocked_rounds total_rounds usd tokens depth config red_head "
             "verified_head open_blockers judged_at_max created updated park_reason wait_since wait_kind "
             "backoff_s merge_probe heavy_since short held_all failing findings",
    "loop_units": "id loop seq kind role phase model session unit dir token started ended outcome usd tokens "
                  "peak_bytes compacted retry_of error runner_build ending",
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


class Overtaken(sqlite3.Connection):
    """Before each ALTER of this connection another process, played by a second one, runs `first`, or the same ALTER."""
    first = None

    def execute(self, sql, *args):
        if sql.startswith("ALTER TABLE"):
            path = super().execute("PRAGMA database_list").fetchone()[2]
            other = sqlite3.Connection(path)
            other.execute(self.first or sql)
            other.commit()
            other.close()
        return super().execute(sql, *args)


class Issue435ParallelUpgrade(unittest.TestCase):
    """Two processes that open a database of an older ork at the same moment both add the new columns."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        state = mock.patch.object(core, "STATE", d.name)
        state.start()
        self.addCleanup(state.stop)
        c = schema.db()
        c.execute("ALTER TABLE loops DROP COLUMN heavy_since")
        c.commit()
        c.close()

    def overtaken(self, first=None):
        real = sqlite3.connect
        with mock.patch.object(Overtaken, "first", first), \
                mock.patch.object(schema.sqlite3, "connect", lambda *a, **kw: real(*a, factory=Overtaken, **kw)):
            c = schema.db()
        self.addCleanup(c.close)
        return c

    def test_a_column_that_another_process_added_first_is_no_error(self):
        self.assertIn("heavy_since", [r[1] for r in self.overtaken().execute("PRAGMA table_info(loops)")])

    def test_another_error_of_the_upgrade_is_raised(self):
        with self.assertRaisesRegex(sqlite3.OperationalError, "no such table"):
            self.overtaken("ALTER TABLE loops RENAME TO gone")


if __name__ == "__main__":
    unittest.main()
