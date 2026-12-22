#!/usr/bin/env python3
"""Tests for the integrity check of ork.db at the runner's start (#390): the service and --once refuse to start on a
damaged database and write nothing to it. Run: python3 -I tests/test_loop_integrity.py -v"""
import argparse, os, shutil, sqlite3, sys, unittest
from unittest import mock
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import ork
import test_loop
from orkloop import check, core, runner


def args(**kw):
    return argparse.Namespace(**{"units": False, "check": False, "once": False, **kw})


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def write_bytes(path, data):
    with open(path, "wb") as f:
        f.write(data)


def add_filler(db):
    """A table that ork never reads, checkpointed into the database file; returns its root page's offset and size."""
    c = sqlite3.connect(db)
    try:
        c.execute("CREATE TABLE filler(x)")
        c.executemany("INSERT INTO filler VALUES(?)", [("x" * 500,)] * 2000)
        c.commit()
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = c.execute("PRAGMA page_size").fetchone()[0]
        root = c.execute("SELECT rootpage FROM sqlite_master WHERE name='filler'").fetchone()[0]
    finally:
        c.close()
    return (root - 1) * size, size


def damage_page(db):
    offset, size = add_filler(db)
    with open(db, "r+b") as f:
        f.seek(offset)
        f.write(b"\xff" * size)


def mismatch_index(db, name):
    c = sqlite3.connect(db)
    try:
        c.execute("CREATE TABLE pairs(a, b)")
        c.executemany("INSERT INTO pairs VALUES(?, ?)", [(i, -i) for i in range(50)])
        c.execute(f"CREATE INDEX {name} ON pairs(a)")
        c.execute("PRAGMA writable_schema=ON")
        c.execute("UPDATE sqlite_master SET sql=? WHERE name=?", (f"CREATE INDEX {name} ON pairs(b)", name))
        c.commit()
    finally:
        c.close()


class Issue390RefuseDamaged(test_loop.Rounds):
    def db(self):
        return os.path.join(self.env["ORK_STATE"], "ork.db")

    def enqueue(self):
        self.ork("loop", "enqueue", "j", "1")

    def refused(self, *texts):
        out = self.ork("loop", "runner", "--once", code=1)
        for text in ("runner-check-failed", self.db(), *texts):
            self.assertIn(text, out)
        self.assertNotIn("Traceback", out)
        return out

    def patched_state(self, path):
        return mock.patch.object(core, "STATE", path)

    def test_damaged_page_is_refused_and_nothing_is_written(self):
        self.enqueue()
        self.seed_check()
        damage_page(self.db())
        wal, gate = self.db() + "-wal", os.path.join(self.env["ORK_STATE"], "runner-check.json")
        c = sqlite3.connect(self.db())
        try:
            c.execute("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', NULL, 'r', 'k', 'd')")
            c.commit()
            before = read_bytes(self.db()), read_bytes(wal)
        finally:
            c.close()
        write_bytes(self.db(), before[0])
        write_bytes(wal, before[1])
        if os.path.exists(self.db() + "-shm"):
            os.remove(self.db() + "-shm")
        self.assertTrue(before[1])
        recorded = read_bytes(gate)
        self.refused("in database main")
        self.assertEqual((read_bytes(self.db()), read_bytes(wal)), before)
        self.assertEqual(read_bytes(gate), recorded)
        self.assertEqual(self.calls("systemd_run"), [])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units"), [(0,)])
        self.assertEqual(self.sql("SELECT state FROM loops"), [("queued",)])

    def test_service_refuses_before_lock_database_and_tick(self):
        damage_page(self.db())
        with self.patched_state(self.env["ORK_STATE"]), \
                mock.patch.object(core, "db", side_effect=AssertionError) as db, \
                mock.patch.object(core, "locked", side_effect=AssertionError) as locked, \
                mock.patch.object(runner, "loop_tick", side_effect=AssertionError) as tick:
            with self.assertRaises(core.Failed) as caught:
                runner.cmd_loop_runner(args())
        self.assertTrue(str(caught.exception).startswith("runner-check-failed: "), str(caught.exception))
        for patched in (db, locked, tick):
            patched.assert_not_called()

    def test_overwritten_header(self):
        add_filler(self.db())
        with open(self.db(), "r+b") as f:
            f.write(b"\xff" * 100)
        self.refused("could not run", "DatabaseError", "file is not a database")

    def test_truncated_file(self):
        add_filler(self.db())
        os.truncate(self.db(), os.path.getsize(self.db()) // 2)
        self.refused()

    def test_broken_link(self):
        empty = os.path.join(self.d, "empty")
        os.makedirs(empty)
        for suffix in ("", "-wal", "-shm"):
            if os.path.lexists(self.db() + suffix):
                os.remove(self.db() + suffix)
        os.symlink(os.path.join(empty, "ork.db"), self.db())
        self.refused("could not run")
        self.assertEqual(os.listdir(empty), [])

    def test_healthy_database_also_while_it_is_written(self):
        with self.patched_state(self.env["ORK_STATE"]):
            self.assertIsNone(check.refuse_damaged())
            c = sqlite3.connect(self.db())
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', NULL, 'r', 'k', 'd')")
                self.assertIsNone(check.refuse_damaged())
            finally:
                c.close()

    def test_no_database_file(self):
        empty = os.path.join(self.d, "empty")
        os.makedirs(empty)
        with self.patched_state(empty):
            self.assertIsNone(check.refuse_damaged())
        self.assertEqual(os.listdir(empty), [])

    def test_state_path_with_uri_characters(self):
        parent = os.path.join(self.d, "parent")
        state = os.path.join(parent, "a 100% sure?")
        os.makedirs(state)
        db = os.path.join(state, "ork.db")
        add_filler(self.db())
        shutil.copyfile(self.db(), db)
        with self.patched_state(state):
            self.assertIsNone(check.refuse_damaged())
            offset, size = self.filler_page(db)
            with open(db, "r+b") as f:
                f.seek(offset)
                f.write(b"\xff" * size)
            with self.assertRaises(core.Failed):
                check.refuse_damaged()
        self.assertEqual(os.listdir(parent), [os.path.basename(state)])

    def filler_page(self, db):
        c = sqlite3.connect(db)
        try:
            size = c.execute("PRAGMA page_size").fetchone()[0]
            root = c.execute("SELECT rootpage FROM sqlite_master WHERE name='filler'").fetchone()[0]
        finally:
            c.close()
        return (root - 1) * size, size

    def failure_text(self):
        with self.patched_state(self.env["ORK_STATE"]), self.assertRaises(core.Failed) as caught:
            check.refuse_damaged()
        message = str(caught.exception)
        start = f"runner-check-failed: the integrity check of {self.db()} failed: "
        end = "; the runner does not start"
        self.assertTrue(message.startswith(start), message)
        self.assertTrue(message.endswith(end), message)
        self.assertNotIn("\n", message)
        return message[len(start):-len(end)]

    def test_answer_is_joined_into_one_line(self):
        damage_page(self.db())
        text = self.failure_text()
        self.assertTrue(text.startswith("*** in database main ***; "), text)

    def test_long_answer_is_cut(self):
        mismatch_index(self.db(), "f" * 400)
        self.assertEqual(len(self.failure_text()), check.ERR_TAIL_CHARS)

    def test_index_that_does_not_match_its_table(self):
        mismatch_index(self.db(), "fi")
        self.refused("missing from index fi")

    def test_healthy_database_starts_the_queued_loop(self):
        self.scenario("contract", [{"hang": True}])
        self.enqueue()
        self.tick()
        self.assertEqual(self.sql("SELECT loop, seq FROM loop_units"), [(1, 1)])

    def test_units_and_check_do_not_look(self):
        with mock.patch.object(check, "refuse_damaged", side_effect=AssertionError) as looked, \
                mock.patch.object(runner, "runner_units") as units, \
                mock.patch.object(check, "cmd_runner_check") as probes:
            runner.cmd_loop_runner(args(units=True))
            runner.cmd_loop_runner(args(check=True))
        units.assert_called_once_with()
        probes.assert_called_once()
        looked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
