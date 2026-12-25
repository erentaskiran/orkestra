#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/backup.py: a daily copy that was put back as ork.db.
Run: python3 -I cli/tests/loop/test_backup_restored.py -v"""
import argparse
import contextlib
import glob
import inspect
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.claims import claimflow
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

    def pending(self, *kinds):
        for kind in kinds:
            self.sql("INSERT INTO outbox(kind, loop, payload, state, attempts, next_at, ts)"
                     " VALUES(?, NULL, '{}', 'pending', 0, '', 'x')", kind)

    def test_the_drain_file_names_the_last_row_of_the_copy(self):
        for rows in (0, 3):
            with self.subTest(rows=rows):
                self.sql("DELETE FROM outbox")
                self.pending(*["render"] * rows)
                last = self.sql("SELECT COALESCE(MAX(id), 0) FROM outbox")[0][0]
                self.sql("PRAGMA user_version=1")
                with mock.patch.object(post, "outbox_add", side_effect=OSError("stop")), self.assertRaises(OSError):
                    backup.hold_restored()
                for _ in range(2):
                    self.assertTrue(harness.read_file(queue.drain_flag()).endswith(f" restored {last}"))
                    self.assertEqual(queue.restored(), last)
                    self.hold()

    def test_only_a_drain_file_with_the_ending_names_a_row(self):
        self.assertIsNone(queue.restored())
        os.makedirs(os.path.dirname(queue.drain_flag()))
        stamp = "2026-01-01T00:00:00Z"
        for text, last in ((stamp, None), ("", None), (f"{stamp} restored 0", 0), (f"{stamp} restored 7", 7),
                           (f"{stamp} restored 1234", 1234)):
            with self.subTest(text=text):
                with open(queue.drain_flag(), "w") as f:
                    f.write(text)
                self.assertEqual(queue.restored(), last)

    def test_another_drain_keeps_the_drain_file(self):
        self.sql("PRAGMA user_version=1")
        self.hold()
        before = harness.read_file(queue.drain_flag())
        self.ork("loop", "drain")
        self.assertEqual(harness.read_file(queue.drain_flag()), before)

    def test_the_notice_says_what_waits(self):
        lid = self.loop("running")
        self.sql("PRAGMA user_version=1")
        self.hold()
        [(payload,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        text = json.loads(payload)["reason"]
        for part in ("its unsent rows and claim checks wait", f"paused: L{lid}.", "ork loop cancel L<id>",
                     "ork loop resume L<id>"):
            self.assertIn(part, text)
        self.assertTrue(text.endswith("ork loop drain --off"))
        self.assertEqual(self.events("restored-copy"), [("runner", text)])
        self.assertEqual(text, "ork.db is a restored copy: the queue is drained, its unsent rows and claim checks wait, paused: "
                               f"L{lid}. Cancel what was cancelled or merged after the copy (ork loop cancel L<id>), resume the "
                               "rest (ork loop resume L<id>), then ork loop drain --off")

    def test_the_notice_names_the_jobs_that_were_watching(self):
        for job, on in (("a", True), ("b", False), ("c", True)):
            self.sql("INSERT INTO outbox(kind, payload, state, attempts, next_at, ts) VALUES('issue-watch', ?, 'pending', 0, '', 'x')",
                     json.dumps({"on": on, "job": job}))
        self.sql("PRAGMA user_version=1")
        text = self.hold()
        self.assertIn("paused: no loop. Watching for issues is off now for a, c: before you turn it on", text)
        self.assertIn("take the label ork off issues whose work began after the copy, because the copy does not know those runs", text)
        self.assertTrue(text.strip().endswith("ork loop drain --off"))
        rows = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='issue-watch'")]
        self.assertEqual([r["on"] for r in rows], [False] * 3)

    def test_post_start_holds_the_rows_of_the_copy(self):
        self.assertEqual(str(inspect.signature(post.post_start)), "(c, prof, closed=False, restored=None)")
        self.pending(*["notify", "render", "sync"] * 2)
        dirs = []

        def launch(cfg, loop, seq, role, record):
            dirs.append(tempfile.mkdtemp(dir=self.d))
            record(dirs[-1], role)

        for closed, restored, ids in ((False, 3, [4]), (False, 0, [1, 4]), (True, 3, [4]),
                                      (False, None, [1, 2, 3, 4, 5, 6]), (True, None, [1, 4])):
            with self.subTest(closed=closed, restored=restored):
                self.sql("DELETE FROM loop_units")
                self.sql("UPDATE outbox SET next_at=''")
                with mock.patch.object(post.steps, "unit_launch", launch), core.locked(), \
                        contextlib.closing(schema.db()) as c:
                    post.post_start(c, None, closed, restored)
                self.assertEqual(json.loads(harness.read_file(os.path.join(dirs[-1], "rows.json"))), ids)
                self.assertEqual(os.path.exists(os.path.join(dirs[-1], "gate_closed")),
                                 closed or restored is not None)


class RestoredCopyActsOnNothing(harness.Claims):
    """What a copy still had to send or to verify may be done already: it waits until the user ends the drain."""

    def handed(self):
        """The outbox ids that each post step was handed, once none is open."""
        self.tick()
        while seqs := self.sql("SELECT seq FROM loop_units WHERE role='post' AND outcome IS NULL"):
            self.round(0, seqs[0][0])
        return [json.loads(harness.read_file(os.path.join(d, "rows.json")))
                for (d,) in self.sql("SELECT dir FROM loop_units WHERE role='post' ORDER BY seq")]

    def verifies(self):
        return self.sql("SELECT COUNT(*) FROM loop_units WHERE role='claim_verify'")[0][0]

    def claim_to_verify(self):
        lid = self.start(1)
        self.sql("INSERT INTO claims(loop, kind, target, title, body, evidence, state, ts)"
                 " VALUES(?, 'issue', 'project', 't', 'b', 'src/m.txt:1', 'verifying', 'x')", lid)
        with mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            claimflow._write_json(1, claimflow.CONTEXT, {"forge": "github", "repo": "o/r", "visibility": "PRIVATE",
                                                         "issues": [], "files": []})
        return lid

    def old_rows(self, lid):
        for kind, payload in (("notify", {"reason": "old"}), ("render", {"loop": lid})):
            self.sql("INSERT INTO outbox(kind, loop, payload, state, attempts, next_at, ts)"
                     " VALUES(?, ?, ?, 'pending', 0, '', 'x')", kind, lid, json.dumps(payload))

    def held(self):
        return (self.sql("SELECT state, attempts FROM outbox WHERE id<3 ORDER BY id"),
                self.sql("SELECT state FROM claims"))

    def test_old_rows_and_claims_wait_for_the_end_of_the_drain(self):
        self.old_rows(self.claim_to_verify())
        self.scenario("claim-verify", [{"hang": True}])
        self.sql("PRAGMA user_version=1")
        self.assertEqual(self.handed(), [[3]])
        self.assertIn("ork.db is a restored copy", self.sql("SELECT payload FROM outbox WHERE id=3")[0][0])
        self.ork("loop", "drain")
        self.assertEqual((self.handed(), self.verifies()), ([[3]], 0))
        self.assertEqual(self.held(), ([("pending", 0), ("pending", 0)], [("verifying",)]))
        self.ork("loop", "drain", "--off")
        self.assertEqual((self.handed()[1], self.verifies()), ([1, 2], 1))
        self.ork("loop", "drain")
        with mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            self.assertEqual((queue.draining(), queue.restored()), (True, None))

    def test_a_normal_drain_holds_no_row_and_no_claim(self):
        self.old_rows(self.claim_to_verify())
        self.scenario("claim-verify", [{"hang": True}])
        self.ork("loop", "drain")
        self.assertEqual((self.handed(), self.verifies()), ([[1, 2]], 1))

    def test_an_open_claim_verify_round_is_collected_during_the_hold(self):
        self.claim_to_verify()
        self.scenario("claim-verify", [harness.verdict("confirmed")])
        self.tick(post=False)
        [(d,)] = self.sql("SELECT dir FROM loop_units WHERE role='claim_verify' AND outcome IS NULL")
        self.sql("PRAGMA user_version=1")
        self.until(lambda: harness.read_file(os.path.join(d, "rc")).endswith("\n"), f"rc in {d}")
        self.tick(post=False)
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE role='claim_verify'"), [("ok",)])
        [(state, verdict)] = self.sql("SELECT state, verdict FROM claims")
        self.assertNotEqual(state, "verifying")
        self.assertEqual(verdict, "confirmed")
        with mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            self.assertIsNotNone(queue.restored())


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
