#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/control.py, a block that a judge overruled.
Run: python3 -I tests/loop/test_control_overruled.py -v"""
import contextlib
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import control
from orkloop.state import core

SEEN = [{"criterion": "K1", "manual": "m"}]


def acceptance(result):
    return {"out": harness.result({"status": "done", "per_criterion": [{"id": "K1", "result": result, "evidence": "e"}],
                                   "request_met": result, "evidence": "e"})}


class OverruledBlock(harness.RepairRedCI):
    """A head whose last review says block is merged only by a person's decision, also after a judge overruled it."""

    def judged(self, *after):
        """One whole loop: review pass, acceptance not met, green, review block F1, green disputes F1, the judge overrules
        it, verify, and then the reviews after."""
        k1 = {"id": "K1", "text": "x is set", "proof": "manual", "how": "read src/x.py", "generatable": False}
        self.scenario("contract", [{"out": harness.result({"status": "done", "criteria": [k1], "deps": []})}])
        dispute = {"status": "done", "summary": "g", "disputes": [{"finding_id": "F1", "evidence": "it is fine"}]}
        self.scenario("green", [harness.green(1), harness.green(2), {"out": harness.result(dispute)}])
        self.scenario("review", [harness.review("pass", coverage=SEEN),
                                 harness.review("block", harness.finding("F1"), coverage=SEEN), *after])
        self.scenario("judge", [{"out": harness.result({"status": "done", "rulings": [
            {"finding_id": "F1", "ruling": "overruled", "reason": "fine"}]})}])
        self.scenario("acceptance", [acceptance("not met"), acceptance("met")])
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        aid = self.started()[0]
        self.gh(checks=harness.GREEN)
        self.drive()
        return aid

    def assert_done_and_merged(self):
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assert_merged()

    def snapshot(self):
        return (self.sql("SELECT * FROM loops"), self.state_of_attempt(), self.sql("SELECT * FROM reviews"))

    def test_a_parked_loop_is_merged_only_by_a_persons_decision(self):
        invalid = {"out": harness.result({"status": "done"})}
        aid = self.judged(invalid, invalid)
        self.assertEqual(self.loop_row()[:3], ("review", "parked", "invalid-twice"))
        [(head,)] = self.sql("SELECT verified_head FROM loops")
        [(verdict, thread, at)] = self.sql("SELECT verdict, thread, head FROM reviews ORDER BY rowid DESC LIMIT 1")
        self.assertEqual((verdict, at), ("block", head))
        self.assertEqual(self.sql("SELECT open_blockers FROM loops"), [("[]",)])
        before = self.snapshot()
        self.assertIn(f"L1 cannot resume in acceptance past the block of review {thread} at {head[:12]} (open blockers: none); "
                      "--phase review reviews it again\n",
                      self.ork("loop", "resume", "L1", "--phase", "acceptance", code=3))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.prs(), {})
        self.ork("review", aid, "--dangerously-skip-review", "--reason", "read it myself")
        self.ork("loop", "resume", "L1", "--phase", "acceptance")
        self.drive()
        self.assert_done_and_merged()
        [(why,)] = self.sql("SELECT thread FROM reviews WHERE verdict='skipped'")
        self.assertIn("read it myself", why)

    def test_a_loop_that_does_not_park_reviews_again(self):
        self.judged(harness.review("pass", coverage=SEEN))
        roles = [role for role, _ in self.roles()]
        after = roles[roles.index("judge"):]
        self.assertLess(after.index("verify"), after.index("review"))
        self.assertLess(after.index("review"), after.index("land"))
        self.assertEqual(self.sql("SELECT verdict FROM reviews ORDER BY rowid"), [("pass",), ("block",), ("pass",)])
        self.assert_done_and_merged()
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='review-skipped'"), [])

    def test_a_loop_parked_in_acceptance_is_refused_without_phase(self):
        aid, _, head = self.approved()
        self.park_with("acceptance", "verified")
        self.sql("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, 'block', 'L1 u4', ?)", aid, head)
        before = self.snapshot()
        self.assertIn(f"past the block of review L1 u4 at {head[:12]} (open blockers: none); --phase review reviews it again",
                      self.ork("loop", "resume", "L1", code=3))
        self.assertEqual(self.snapshot(), before)

    @contextlib.contextmanager
    def loop_db(self):
        aid, _, head = self.approved()
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            yield c, c.execute("SELECT * FROM loops").fetchone(), aid, head

    def only_reviews(self, c, aid, *reviews):
        c.execute("DELETE FROM reviews")
        c.executemany("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, ?, ?, ?)",
                      [(aid, *r) for r in reviews])

    def past(self, c, loop, phase, blockers=()):
        new = {"phase": phase, "open_blockers": [{"id": b} for b in blockers], "reached": ["review", "acceptance"]}
        return control.past_block(c, loop, new)

    def test_land_records_it_once(self):
        with self.loop_db() as (c, loop, aid, head):
            self.only_reviews(c, aid, ("block", "L1 u4", head))
            said = f"ork loop resume L1 --phase land overrides the block of review L1 u4 at {head[:12]} (open blockers: none)"
            self.assertEqual(self.past(c, loop, "land"), said)
            for phase in ("land", "acceptance"):
                self.assertEqual(self.past(c, loop, phase), "")
            self.assertEqual([tuple(r) for r in c.execute("SELECT thread, head FROM reviews WHERE verdict='skipped'")],
                             [(said, head)])
            self.assertEqual([r[0] for r in c.execute("SELECT detail FROM events WHERE kind='review-skipped'")], [said])

    def test_green_is_offered_only_with_an_open_blocker(self):
        with self.loop_db() as (c, loop, aid, head):
            for at in (head, harness.OTHER_HEAD):
                for thread in ("L1 u4", None):
                    with self.subTest(at=at, thread=thread):
                        self.only_reviews(c, aid, ("block", thread, at))
                        with self.assertRaises(core.Refused) as refused:
                            self.past(c, loop, "acceptance")
                        self.assertNotIn("--phase green", str(refused.exception))
                        with self.assertRaisesRegex(core.Refused, "--phase green repairs it"):
                            self.past(c, loop, "acceptance", ["F1"])

    def test_what_overrides_nothing(self):
        other = harness.OTHER_HEAD
        with self.loop_db() as (c, loop, aid, head):
            block = ("block", "L1 u4", head)
            for name, reviews, state, now in (
                    ("the loop passed it since", [block, ("pass", "L1 u6", head)], "verified", head),
                    ("a person passed it since", [block, ("pass", None, head)], "approved", head),
                    ("a repair by hand that passed", [("pass", None, other), block], "approved", other),
                    ("a repair by hand without review", [("skipped", "why", other), block], "approved", other),
                    ("live after a failed verify", [block], "live", head),
                    ("merged", [block], "merged", head)):
                for phase in ("acceptance", "land"):
                    with self.subTest(name, phase=phase):
                        c.execute("UPDATE attempts SET state=?, head=?", (state, now))
                        self.only_reviews(c, aid, *reviews)
                        self.assertEqual(self.past(c, loop, phase), "")
                        self.assertEqual(c.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], len(reviews))


if __name__ == "__main__":
    unittest.main()
