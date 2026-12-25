#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/backup.py.
Run: python3 -I tests/loop/test_backup.py -v"""
import calendar
import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import backup, tick
from orkloop.state import core


NOON = calendar.timegm((2026, 3, 10, 12, 0, 0))
DAY, NEXT, BEFORE = "2026-03-10", "2026-03-11", "2026-03-09"
COPY = f"ork-{DAY}.db"
OTHERS = ["ork-20261222-mine.db", "ork-2025-12-01-mine.db", "ork-night-20261222.db", "ork.db.before-x", "ork-2025-12-01.db.txt"]


def copies(month, n):
    return [f"ork-{month}-{d:02d}.db" for d in range(1, n + 1)]


class Issue389DailyCopy(harness.Rounds):
    def setUp(self):
        super().setUp()
        self.env["TZ"] = "UTC"
        self.set_clock(NOON)
        self.folder = os.path.join(self.env["ORK_STATE"], "backup")
        self.db_path = os.path.join(self.env["ORK_STATE"], "ork.db")

    def listing(self):
        return sorted(os.listdir(self.folder))

    def put_copies(self, *names):
        os.makedirs(self.folder, exist_ok=True)
        for name in names:
            with open(os.path.join(self.folder, name), "w") as f:
                f.write(name)

    def read(self, name):
        with open(os.path.join(self.folder, name), "rb") as f:
            return f.read()

    def query(self, path, q):
        c = sqlite3.connect(path)
        try:
            return c.execute(q).fetchall()
        finally:
            c.close()

    def in_copy(self, q, name=COPY):
        return self.query(os.path.join(self.folder, name), q)

    def failures(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='backup-failed' ORDER BY rowid")

    def notices(self):
        return [json.loads(p)["reason"] for (p,) in
                self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY rowid")]

    def connect(self):
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        return c

    def direct(self):
        self.addCleanup(time.tzset)
        env = mock.patch.dict(os.environ, ORK_CLOCK=self.env["ORK_CLOCK"], TZ="UTC")
        env.start()
        self.addCleanup(env.stop)
        time.tzset()
        state = mock.patch.object(core, "STATE", self.env["ORK_STATE"])
        state.start()
        self.addCleanup(state.stop)

    def copy_now(self, c):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(backup.daily_copy(c))
        c.commit()
        return err.getvalue()

    def assert_reported_once(self, c, needle):
        before = self.listing()
        err = self.copy_now(c)
        self.assertEqual(self.listing(), before)
        [(ref, detail)] = self.failures()
        self.assertEqual(ref, "runner")
        self.assertTrue(detail.startswith(f"{DAY}: "), detail)
        reason = detail[len(DAY) + 2:]
        self.assertIn(needle, reason)
        self.assertNotIn("\n", reason)
        self.assertLessEqual(len(reason), 300)
        self.assertIn(f"backup: {reason}\n", err)
        self.assertEqual(self.notices(), [f"backup-failed: {reason}"])
        self.copy_now(c)
        self.assertEqual(self.listing(), before)
        self.assertEqual(len(self.failures()), 1)
        self.assertEqual(len(self.notices()), 1)

    def test_a_tick_makes_a_verified_copy_with_the_rows_still_in_the_wal(self):
        c = self.connect()
        c.execute("CREATE TABLE marks(x TEXT)")
        c.commit()
        c.execute("PRAGMA wal_checkpoint(FULL)").fetchall()
        c.execute("PRAGMA wal_autocheckpoint=0")
        c.execute("INSERT INTO marks VALUES('in-wal')")
        c.commit()
        plain = os.path.join(self.d, "plain.db")
        shutil.copyfile(self.db_path, plain)
        self.assertEqual(self.query(plain, "SELECT x FROM marks"), [])
        out = self.tick()
        self.assertNotIn("backup", out)
        self.assertEqual(self.listing(), [COPY])
        self.assertEqual(self.in_copy("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.in_copy("PRAGMA journal_mode"), [("delete",)])
        self.assertEqual(self.in_copy("SELECT id FROM jobs"), [("j",)])
        self.assertEqual(self.in_copy("SELECT x FROM marks"), [("in-wal",)])
        self.assertEqual(self.listing(), [COPY])

    def test_one_copy_per_day(self):
        self.tick()
        first = self.read(COPY)
        self.sql("CREATE TABLE marks(x TEXT)")
        self.sql("INSERT INTO marks VALUES('later')")
        self.tick()
        self.assertEqual(self.listing(), [COPY])
        self.assertEqual(self.read(COPY), first)
        self.advance(86400)
        self.tick()
        self.assertEqual(self.listing(), [COPY, f"ork-{NEXT}.db"])
        self.assertEqual(self.in_copy("SELECT x FROM marks", f"ork-{NEXT}.db"), [("later",)])
        self.assertEqual(self.read(COPY), first)

    def test_the_day_is_the_local_date(self):
        self.env["TZ"] = "IST-5:30"
        self.set_clock(NOON + 8 * 3600)
        self.tick()
        self.assertEqual(self.listing(), [f"ork-{NEXT}.db"])

    def test_the_newest_14_copies_and_every_other_file_stay(self):
        old = copies("2026-01", 16)
        self.put_copies(*old, *OTHERS)
        self.tick()
        self.assertEqual(backup.KEEP, 14)
        self.assertEqual(self.listing(), sorted(old[-13:] + [COPY] + OTHERS))

    def test_the_new_copy_stays_when_the_clock_went_back(self):
        later = copies("2026-04", 14)
        self.put_copies(*later)
        self.tick()
        self.assertEqual(self.listing(), sorted(later[-13:] + [COPY]))
        path = os.path.join(self.folder, COPY)
        before = self.read(COPY), os.stat(path).st_mtime_ns
        self.tick()
        self.assertEqual(self.listing(), sorted(later[-13:] + [COPY]))
        self.assertEqual((self.read(COPY), os.stat(path).st_mtime_ns), before)

    def assert_damage_stops(self, c):
        before = self.listing()
        with self.assertRaises(core.Damaged):
            backup.daily_copy(c)
        self.assertEqual(self.listing(), before)
        self.assertEqual((self.failures(), self.notices()), ([], []))

    def test_a_damaged_page_gives_no_copy_and_removes_nothing(self):
        self.put_copies(*copies("2026-01", 16))
        c = sqlite3.connect(self.db_path)
        c.execute("CREATE TABLE filler(x TEXT)")
        c.executemany("INSERT INTO filler VALUES(?)", [("f" * 500,)] * 2000)
        c.commit()
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        [(root,)] = c.execute("SELECT rootpage FROM sqlite_master WHERE name='filler'").fetchall()
        [(size,)] = c.execute("PRAGMA page_size").fetchall()
        c.close()
        with open(self.db_path, "r+b") as f:
            f.seek((root - 1) * size)
            f.write(b"\xff" * size)
        self.direct()
        self.assert_damage_stops(self.connect())

    def test_an_index_that_does_not_match_its_table_gives_no_copy(self):
        c = sqlite3.connect(self.db_path)
        c.execute("CREATE TABLE pairs(a, b)")
        c.executemany("INSERT INTO pairs VALUES(?,?)", [(i, -i) for i in range(1, 51)])
        c.execute("CREATE INDEX fi ON pairs(a)")
        c.execute("PRAGMA writable_schema=ON")
        c.execute("UPDATE sqlite_master SET sql='CREATE INDEX fi ON pairs(b)' WHERE name='fi'")
        c.commit()
        c.close()
        c = self.connect()
        self.assertEqual([tuple(r) for r in c.execute("PRAGMA quick_check")], [("ok",)])
        os.makedirs(self.folder)
        self.direct()
        self.assert_damage_stops(c)
        self.assertEqual(self.listing(), [])

    def test_a_bad_copy_of_a_healthy_database_is_reported_once_a_day(self):
        def bad(c, path):
            with open(path, "w") as f:
                f.write("half a copy")
            raise sqlite3.DatabaseError("bad copy")
        os.makedirs(self.folder)
        self.direct()
        with mock.patch.object(backup, "copy_checked", side_effect=bad):
            self.assert_reported_once(self.connect(), "bad copy")
        self.assertEqual(self.listing(), [])

    def test_a_failure_is_reported_once_a_day_and_tried_again(self):
        with open(self.folder, "w") as f:
            f.write("not a folder")
        for _ in range(2):
            self.assertIn("backup: ", self.tick())
        self.assertEqual((len(self.failures()), len(self.notices())), (1, 1))
        self.advance(86400)
        self.assertIn("backup: ", self.tick())
        self.assertEqual([d.split(": ")[0] for _, d in self.failures()], [DAY, NEXT])
        self.assertEqual(len(self.notices()), 2)
        os.remove(self.folder)
        self.tick()
        self.assertEqual(self.listing(), [f"ork-{NEXT}.db"])
        self.assertEqual(self.in_copy("PRAGMA integrity_check", f"ork-{NEXT}.db"), [("ok",)])

    def test_a_failed_copy_does_not_stop_the_tick(self):
        lid = self.start(1)
        with open(self.folder, "w") as f:
            f.write("not a folder")
        self.assertIn("backup: ", self.tick())
        self.assertNotEqual(self.sql("SELECT id FROM loop_units WHERE loop=?", lid), [])

    def test_the_copy_is_made_with_the_runner_gate_closed(self):
        out = self.ork("loop", "runner", "--once")
        self.assertIn("no unit starts this tick", out)
        self.assertEqual(self.listing(), [COPY])

    def test_temporary_files_of_an_earlier_day_are_removed(self):
        self.put_copies(f".ork-{BEFORE}.db.tmp", f".ork-{BEFORE}.db.tmp-journal")
        self.tick()
        self.assertEqual(self.listing(), [COPY])

    def test_an_old_copy_that_cannot_be_removed_does_not_stop_the_others(self):
        stuck = "ork-2025-01-01.db"
        old = copies("2026-01", 16)
        self.put_copies(*old)
        os.makedirs(os.path.join(self.folder, stuck))
        out = self.tick()
        self.assertIn("backup: ", out)
        self.assertEqual(self.listing(), sorted(old[-13:] + [COPY, stuck]))
        self.assertEqual(len(self.failures()), 1)


class Issue395TickGoesOn(harness.Rounds):
    def test_an_error_of_the_copy_does_not_end_the_tick(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.env["ORK_STATE"]), \
                mock.patch.object(backup, "daily_copy", side_effect=RuntimeError("no copy")), \
                contextlib.redirect_stderr(err):
            tick.loop_tick()
        self.assertIn("backup: RuntimeError: no copy\n", err.getvalue())
        self.assertIn("no unit starts this tick\n", err.getvalue())


if __name__ == "__main__":
    unittest.main()
