#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/control.py, a block by hand.
Run: python3 -I cli/tests/loop/test_control_byhand.py -v"""
import contextlib
import itertools
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import control, phase as phase_mod, store
from orkloop.round import inputs
from orkloop.state import core
from orkloop.step import land


class Issue576BlockByHand(harness.RepairRedCI):
    """#576: a resume goes past a block that a person recorded with `ork review` only by `--phase land`, and that is recorded."""

    def test_a_block_recorded_with_ork_review(self):
        """The loop's review passed the head and its acceptance could not tell; a person blocks the head and verifies it again."""
        aid, _, head = self.approved()
        self.sql("UPDATE attempts SET state='verified'")
        self.sql("UPDATE loops SET phase='acceptance', state='parked', park_reason='cannot-tell'")
        self.sql("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, 'pass', 'L1 u1', ?)", aid, head)
        self.sql("INSERT INTO dispatches(attempt, role, round, head) VALUES(?, 'review', 1, ?)", aid, head)
        self.ork("review", aid, "--verdict", "block", "--blockers", "2")
        self.ork("verify", aid)
        past = f"the block of a review by hand at {head[:12]} (open blockers: 2)"
        for command in (("--phase", "acceptance"), ()):
            self.assertIn(f"L1 cannot resume in acceptance past {past}; --phase review reviews it again\n",
                          self.ork("loop", "resume", "L1", *command, code=3))
        self.assertEqual((self.loop_row()[:3], self.state_of_attempt()), (("acceptance", "parked", "cannot-tell"), "verified"))
        self.sql("UPDATE loops SET phase='land'")
        said = f"ork loop resume L1 --phase land overrides {past}"
        self.assertEqual(self.ork("loop", "resume", "L1", "--phase", "land"),
                         f"{said}; ork status lists it as a skipped review\nL1 resumed\n")
        self.assertEqual(self.state_of_attempt(), "approved")
        self.assertIn(f"Decided for you: {aid} review skipped: {said}\n", self.ork("status"))
        self.sql("UPDATE loops SET state='parked', park_reason='merge-wait-max'")
        self.assertEqual(self.ork("loop", "resume", "L1"), "L1 resumed\n")
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='review-skipped'"), [(aid, said)])

    def test_a_loop_that_runs_does_not_land_past_a_block(self):
        """The block came while the acceptance round ran or the loop was paused, and the head was verified again."""
        aid, _, head = self.approved()
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            for state in ("running", "paused"):
                for last, want in ((("block", None), "verified"), (("block", "L1 u4"), "approved"), (("pass", None), "approved")):
                    with self.subTest(state, last=last):
                        c.execute("UPDATE attempts SET state='verified'")
                        c.execute("UPDATE loops SET phase='acceptance', state=?", (state,))
                        c.execute("DELETE FROM reviews")
                        c.executemany("INSERT INTO reviews(attempt, verdict, thread, head) VALUES(?, ?, ?, ?)",
                                      [(aid, "pass", "L1 u3", head), (aid, *last, head)])
                        loop = c.execute("SELECT * FROM loops").fetchone()
                        cfg = store.loop_cfg(c, loop)
                        store.loop_apply(c, loop, phase_mod.loop_transition(store.loop_state(c, loop, cfg), "acceptance-met", cfg))
                        self.assertEqual(c.execute("SELECT state FROM attempts").fetchone()[0], want)
                        if want == "verified":
                            with self.assertRaisesRegex(core.Refused, f"a review by hand blocked {head[:12]}; ork loop resume L1 --phase"):
                                land._land(c, {"loop": loop, "unit": None})
            c.execute("UPDATE attempts SET state='verified'")
            c.execute("UPDATE loops SET phase='land', state='running'")
            loop = c.execute("SELECT * FROM loops").fetchone()
            store.loop_apply(c, loop, phase_mod.loop_transition(store.loop_state(c, loop, cfg), "trial-pass", cfg))
            self.assertEqual(c.execute("SELECT state FROM attempts").fetchone()[0], "verified")

    def test_a_review_that_began_before_the_block_does_not_end_it(self):
        """One whole loop: the block comes while the review round runs, whose pass is recorded after it. The next review ends it."""
        seen = [{"criterion": "K1", "manual": "m"}]
        aid = self.review_runs([harness.review("pass", coverage=seen)] * 2)
        self.ork("verify", aid)
        self.drive()
        self.assertEqual((self.loop_row()[:3], self.state_of_attempt()), (("land", "parked", "failed-twice"), "verified"))
        self.assertEqual(self.sql("SELECT verdict FROM reviews ORDER BY rowid"), [("pass",), ("block",)])
        self.ork("loop", "resume", "L1", "--phase", "review")
        self.drive()
        self.assert_merged()
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='review-skipped'"), [])

    def review_runs(self, reviews):
        """The attempt of a loop whose first review round runs, blocked by a person since the round began."""
        k1 = {"id": "K1", "text": "x is set", "proof": "manual", "how": "read src/x.py", "generatable": False}
        met = {"out": harness.result({"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"}],
                                      "request_met": "met", "evidence": "all met"})}
        self.scenario("contract", [{"out": harness.result({"status": "done", "criteria": [k1], "deps": []})}])
        self.scenario("green", [{"write": {"src/x.py": "x = 1\n"},
                                 "out": harness.result({"status": "done", "summary": "g", "disputes": []})}])
        self.scenario("review", reviews)
        self.scenario("acceptance", [met] * 2)
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.gh(checks=harness.GREEN)
        aid = self.started()[0]
        self.tick(post=False)
        while not (seq := self.sql("SELECT seq FROM loop_units WHERE role='review'")):
            self.round(1, self.sql("SELECT MAX(seq) FROM loop_units WHERE loop=1")[0][0], post=False)
        self.wait_rc(1, seq[0][0])
        self.sql("INSERT INTO dispatches(attempt, role, round, head) SELECT id, 'review', 1, head FROM attempts")
        self.ork("review", aid, "--verdict", "block", "--blockers", "2")
        return aid

    def test_which_review_is_the_newest(self):
        """A block by hand since the round began stays behind the row of the round; the kind of its event is the attempt's state."""
        aid, _, head = self.approved()
        start, unit = ("L1", "unit-start", "u4 review m session s"), {"id": 1, "seq": 4, "role": "review", "dir": self.d, "model": "m"}
        first, second = (aid, "review_block", ""), (aid, "kept", "")
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            loop = c.execute("SELECT * FROM loops").fetchone()
            for name, events, thread, want in (
                    ("the first block", [start, first], None, "block"), ("the second one", [start, second], None, "block"),
                    ("no start is known", [first], None, "block"), ("before the round", [first, start], None, "pass"),
                    ("of the loop", [start, first], "L1 u3", "pass")):
                with self.subTest(name):
                    c.execute("DELETE FROM reviews")
                    c.execute("DELETE FROM events")
                    c.executemany("INSERT INTO events(ref, kind, detail) VALUES(?, ?, ?)", events)
                    c.execute("INSERT INTO reviews(attempt, verdict, thread, head) VALUES(?, 'block', ?, ?)", (aid, thread, head))
                    inputs._review_rows(c, loop, unit, {"verdict": "pass", "findings": []}, "review-pass")
                    self.assertEqual([r[0] for r in c.execute("SELECT verdict FROM reviews ORDER BY rowid")],
                                     ["pass", "block"] if want == "block" else ["block", "pass"])

    def test_which_blocks_stand(self):
        """A block that is not of a review of this loop stands until a later review of the head."""
        aid, _, head = self.approved()
        own, other = "L1 u4", harness.OTHER_HEAD
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            loop = c.execute("SELECT * FROM loops").fetchone()
            for name, reviews, past in (
                    ("without --thread", [("pass", own, head), ("block", None, head)], True),
                    ("with --thread", [("pass", own, head), ("block", "a-session", head)], True),
                    ("of another loop", [("pass", own, head), ("block", "L10 u4", head)], True),
                    ("the loop reviewed it again", [("block", None, head), ("pass", own, head)], False),
                    ("a person passed it since", [("block", None, head), ("pass", None, head)], False),
                    ("a person skipped the review since", [("block", None, head), ("skipped", "why", head)], False),
                    ("a judge overruled the block of the loop", [("pass", own, head), ("block", own, head)], True),
                    ("of another head than the one that lands", [("pass", own, head), ("block", None, other)], False),
                    ("a repair that no review saw", [("block", None, other)], True)):
                said = "review L1 u4" if name.startswith("a judge") else "by hand"
                for state, phase in itertools.product(("verified", "approved"), ("acceptance", "land", "review", "green")):
                    with self.subTest(name, state=state, phase=phase):
                        c.execute("UPDATE attempts SET state=?", (state,))
                        c.execute("DELETE FROM reviews")
                        c.executemany("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, ?, ?, ?)",
                                      [(aid, *r) for r in reviews])
                        new = {"phase": phase, "open_blockers": [], "reached": ["review", "acceptance", "land"]}
                        if past and phase == "acceptance":
                            with self.assertRaisesRegex(core.Refused, f"{said} at .*; --phase review reviews it again, --phase land"):
                                control.past_block(c, loop, new)
                        else:
                            self.assertEqual(said in control.past_block(c, loop, new), past and phase == "land")
            c.execute("DELETE FROM reviews")
            c.execute("INSERT INTO reviews(attempt, verdict, blockers, head) VALUES(?, 'block', 2, ?)", (aid, head))
            with self.assertRaisesRegex(core.Refused, r"by hand at .* \(open blockers: F1\); --phase green repairs it, --phase review"):
                control.past_block(c, loop, dict(new, phase="acceptance", open_blockers=[{"id": "F1"}]))
            for verdict, at, past in (("pass", other, False), ("skipped", other, False), ("pass", head, True)):
                with self.subTest("a repair by hand", verdict=verdict, at=at):
                    c.execute("UPDATE attempts SET state='approved', head=?", (other,))
                    c.execute("DELETE FROM reviews")
                    rows = [(aid, "block", head), (aid, verdict, at)]
                    c.executemany("INSERT INTO reviews(attempt, verdict, head) VALUES(?, ?, ?)", rows[::-1] if past else rows)
                    self.assertEqual("by hand" in control.past_block(c, loop, dict(new, phase="land")), past)


class Issue615NotVerified(harness.RepairRedCI):
    """#615: a resume into a phase that verify does not follow names `ork verify` while the attempt is review_block."""

    ROW = "SELECT phase, state, park_reason, config FROM loops"

    def kept_as_it_is(self):
        return [self.sql(q) for q in (self.ROW, "SELECT * FROM attempts", "SELECT * FROM reviews")]

    def test_each_phase_that_verify_does_not_follow(self):
        aid = self.approved()[0]
        way = f"ork verify {aid}"
        for seq, phase in enumerate(("green", "review", "acceptance", "land"), 20):
            self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, outcome) VALUES(1, ?, 'step', 'x', ?, 'ok')", seq, phase)
        self.sql("UPDATE attempts SET state='review_block'")
        for phase in ("review", "acceptance", "land"):
            for state, at, args in (("parked", "green", ("--phase", phase)), ("parked", phase, ()),
                                    ("parked", phase, ("--add-rounds", "2")), ("paused", phase, ()),
                                    ("paused", phase, ("--set", "loop.step_timeout_min=7"))):
                with self.subTest(phase=phase, state=state, args=args):
                    self.sql("UPDATE loops SET phase=?, state=?", at, state)
                    before = self.kept_as_it_is()
                    self.assertIn(way, self.ork("loop", "resume", "L1", *args, code=3))
                    self.assertEqual(self.kept_as_it_is(), before)
        self.assertIn(way, self.ork("land", aid, code=3))
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            loop = c.execute("SELECT * FROM loops").fetchone()
            with self.assertRaisesRegex(core.Refused, way):
                land._land(c, {"loop": loop, "unit": None})
        self.sql("UPDATE loops SET phase='land', state='parked'")
        self.assertEqual(self.ork("loop", "resume", "L1", "--phase", "green"), "L1 resumed\n")

    def test_after_ork_verify_land_merges_with_its_override(self):
        aid, _, head = self.approved()
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.gh(checks=harness.GREEN)
        self.sql("UPDATE attempts SET state='verified'")
        self.sql("INSERT INTO dispatches(attempt, role, round, head) VALUES(?, 'review', 1, ?)", aid, head)
        self.ork("review", aid, "--verdict", "block", "--blockers", "2")
        self.sql("UPDATE loops SET state='parked', park_reason='failed-twice'")
        self.assertIn(f"ork verify {aid}", self.ork("loop", "resume", "L1", "--phase", "land", code=3))
        self.ork("verify", aid)
        self.assertIn("ork loop resume L1 --phase land overrides", self.ork("loop", "resume", "L1", "--phase", "land"))
        self.drive()
        self.assert_merged()
        self.assertEqual(len(self.sql("SELECT 1 FROM reviews WHERE verdict='skipped'")), 1)
        self.assertEqual(len(self.sql("SELECT 1 FROM events WHERE kind='review-skipped'")), 1)


if __name__ == "__main__":
    unittest.main()
