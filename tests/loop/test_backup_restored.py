#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/backup.py: a daily copy that was put back as ork.db.
Run: python3 -I tests/loop/test_backup_restored.py -v"""
import argparse
import contextlib
import glob
import io
import json
import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import backup, control, post, queue, resume, service
from orkloop.state import core, schema


class Issue413RestoredCopy(harness.Queue):
    """#413: the runner starts nothing of a restored copy by itself, and says so once."""

    def restore(self):
        [copy] = glob.glob(os.path.join(self.env["ORK_STATE"], "backup", "ork-*.db"))
        for name in glob.glob(os.path.join(self.env["ORK_STATE"], "ork.db*")):
            os.remove(name)
        shutil.copyfile(copy, os.path.join(self.env["ORK_STATE"], "ork.db"))

    def states(self):
        return dict(self.sql("SELECT id, state FROM loops ORDER BY id"))

    def notices(self):
        texts = [json.loads(p)["reason"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]
        return [t for t in texts if "restored copy" in t]

    def test_the_loops_of_a_restored_copy_wait_for_the_user(self):
        live, parked, queued = self.start(1), self.start(2), self.enqueue(3)
        self.sql("UPDATE loops SET state='waiting:merge' WHERE id=?", live)
        self.sql("UPDATE loops SET state='parked', park_reason='question' WHERE id=?", parked)
        self.sql("INSERT INTO config VALUES('loop.parallel', '0', 'sim')")
        self.tick()
        self.assertEqual(self.sql("PRAGMA user_version"), [(0,)])
        self.sql("DELETE FROM config WHERE key='loop.parallel'")
        self.ork("loop", "cancel", f"L{live}")
        self.ork("loop", "cancel", f"L{queued}")
        self.restore()
        self.assertEqual(self.sql("PRAGMA user_version"), [(1,)])
        self.assertEqual(self.sql("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.sql("PRAGMA journal_mode"), [("delete",)])
        self.assertEqual(self.states(), {live: "waiting:merge", parked: "parked", queued: "queued"})
        self.sql("DELETE FROM config WHERE key='loop.parallel'")
        out = self.tick()
        self.assertEqual(self.states(), {live: "paused", parked: "parked", queued: "queued"})
        self.assertEqual(self.unit_loops(), [])
        self.assertEqual(self.sql("PRAGMA user_version"), [(0,)])
        [text] = self.notices()
        self.assertIn(text, out)
        for part in ("ork.db is a restored copy", f"paused: L{live}.", "ork loop cancel L<id>",
                     "ork loop resume L<id>", "ork loop drain --off"):
            self.assertIn(part, text)
        self.assertEqual(self.events("restored-copy"), [("runner", text)])
        self.assertEqual(self.events("paused"), [(f"L{live}", "was waiting:merge, restored copy")])
        self.assertNotIn("restored copy", self.tick())
        self.assertEqual((self.unit_loops(), len(self.notices()), len(self.events("restored-copy"))), ([], 1, 1))
        self.ork("loop", "cancel", f"L{live}")
        self.ork("loop", "drain", "--off")
        self.tick()
        self.assertEqual(self.unit_loops(), [queued])


class Issue413Hold(harness.Queue):
    """#413: backup.hold_restored on a database set up by hand."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(core, "STATE", self.env["ORK_STATE"])
        patch.start()
        self.addCleanup(patch.stop)

    def loop(self, state):
        [(lid,)] = self.sql("INSERT INTO loops(job, state, heavy_since) VALUES('j', ?, 'then') RETURNING id", state)
        return lid

    def hold(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(backup.hold_restored())
        return err.getvalue()

    def snapshot(self):
        return [self.sql(q) for q in ("PRAGMA user_version", "SELECT id, state, heavy_since FROM loops ORDER BY id",
                                      "SELECT ref, kind, detail FROM events WHERE kind IN ('paused', 'restored-copy')",
                                      "SELECT payload FROM outbox")]

    def test_every_live_loop_is_paused_and_no_other(self):
        live = {self.loop(s): s for s in control.LIVE_STATES}
        other = {self.loop(s): s for s in ("queued", "parked", "paused", "done", "cancelled")}
        self.sql("PRAGMA user_version=1")
        self.assertFalse(os.path.exists(os.path.join(self.env["ORK_STATE"], "loops")))
        out = self.hold()
        self.assertTrue(queue.draining())
        self.assertIn("paused: " + ", ".join(f"L{lid}" for lid in live) + ".", out)
        rows = {lid: (state, heavy) for lid, state, heavy in self.sql("SELECT id, state, heavy_since FROM loops")}
        self.assertEqual(rows, {**{lid: ("paused", None) for lid in live},
                                **{lid: (state, "then") for lid, state in other.items()}})
        self.assertEqual(self.events("paused"),
                         [(f"L{lid}", f"was {state}, restored copy") for lid, state in live.items()])

    def test_a_held_loop_lost_twice_does_not_resume_by_itself(self):
        lid = self.loop("running")
        self.sql("PRAGMA user_version=1")
        self.hold()
        os.remove(queue.drain_flag())
        self.sql("UPDATE loops SET state='parked', park_reason='lost-twice' WHERE id=?", lid)
        with contextlib.closing(schema.db()) as c:
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
            with mock.patch.object(resume, "wait_s", return_value=0):
                c.execute("INSERT INTO loop_units(loop, seq, dir, started, ended, outcome) VALUES(?, 1, ?, ?, ?, 'lost')",
                          (lid, self.env["ORK_STATE"], "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
                c.execute("INSERT INTO loop_units(loop, seq, started, ended, outcome) VALUES(NULL, 1, ?, ?, 'ok')",
                          ("2026-01-02T00:00:00Z", "2026-01-02T00:00:00Z"))
                self.assertIsNone(resume.ready(c, loop))
                c.execute("DELETE FROM events WHERE kind='paused'")
                self.assertIsNotNone(resume.ready(c, loop))

    def test_no_live_loop_is_still_a_hold(self):
        self.loop("queued")
        self.sql("PRAGMA user_version=1")
        out = self.hold()
        self.assertIn("paused: no loop.", out)
        self.assertTrue(queue.draining())
        [(payload,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        [(ref, detail)] = self.events("restored-copy")
        self.assertEqual((ref, detail), ("runner", json.loads(payload)["reason"]))
        self.assertEqual(self.sql("PRAGMA user_version"), [(0,)])

    def test_a_database_without_the_mark_is_left_alone(self):
        self.loop("running")
        self.loop("queued")
        before = self.snapshot()
        self.assertEqual(self.hold(), "")
        self.assertFalse(queue.draining())
        self.assertEqual(self.snapshot(), before)

    def test_a_hold_that_fails_is_done_again(self):
        lid = self.loop("running")
        self.sql("PRAGMA user_version=1")
        before = self.snapshot()
        with mock.patch.object(post, "outbox_add", side_effect=OSError("stop")), self.assertRaises(OSError):
            backup.hold_restored()
        self.assertTrue(queue.draining())
        self.assertEqual(self.snapshot(), before)
        self.assertIn(f"paused: L{lid}.", self.hold())
        self.assertEqual(self.sql("PRAGMA user_version"), [(0,)])
        self.assertEqual(len(self.sql("SELECT 1 FROM outbox WHERE kind='notify'")), 1)


class Issue413RunnerStart(unittest.TestCase):
    """#413: both start paths of the runner look for the mark, after the damage check and before the first tick."""

    def start(self, once, damaged=False):
        calls = mock.Mock()
        if damaged:
            calls.refuse.side_effect = core.Damaged("damaged: test")
        with mock.patch.object(service.integrity, "refuse_damaged", calls.refuse), \
                mock.patch.object(service.backup, "hold_restored", calls.hold), \
                mock.patch.object(service, "run_ticks", calls.ticks):
            with self.assertRaises(core.Damaged) if damaged else contextlib.nullcontext():
                service.cmd_loop_runner(argparse.Namespace(units=False, check=False, once=once))
        return [name for name, _, _ in calls.mock_calls]

    def test_the_look_stands_between_the_damage_check_and_the_ticks(self):
        for once in (True, False):
            with self.subTest(once=once):
                self.assertEqual(self.start(once), ["refuse", "hold", "ticks"])
                self.assertEqual(self.start(once, damaged=True), ["refuse"])


if __name__ == "__main__":
    unittest.main()
