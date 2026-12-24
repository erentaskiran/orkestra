#!/usr/bin/env python3
"""Tests for the end of the tries of scripts/orkloop/loop/takeback.py.
Run: python3 -I tests/loop/test_takeback_end.py -v"""
import contextlib
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import pull
from orkloop.loop import post, takeback
from orkloop.state import core, schema


START, HOUR, DAY = 1_000_000, 3600, 86400
ONE, TWO = "j/T1.1", "j/T2.1"
AUTO, KEPT = ("auto-merge", "pr"), ("kept", "")
CALLED = "merge-called", "PR #1 at " + "b" * 40


class TakeBackEnd(harness.Land):
    @contextlib.contextmanager
    def scene(self, *attempts):
        """ork.db and the double of gh in this process, with only these attempts of a closed job. Attempt n has pull request
        n, which waits with an auto-merge of an older ork."""
        self.set_clock(START)
        with mock.patch.object(core, "STATE", self.state_dir), mock.patch.object(core, "GH", self.env["ORK_GH"]), \
                mock.patch.dict(os.environ, ORK_CLOCK=self.env["ORK_CLOCK"]), contextlib.closing(schema.db()) as c:
            for table in ("attempts", "events", "outbox"):
                c.execute(f"DELETE FROM {table}")
            c.execute("UPDATE jobs SET landing='pr', state='done'")
            self.gh(n=2, prs={n: {"base": "main", "head": "main", "state": "OPEN", "auto": True} for n in ("1", "2")})
            for aid in attempts:
                self.left(c, aid)
            yield c

    def left(self, c, aid):
        n = int(aid[3])
        c.execute("INSERT INTO attempts(id, job, n, a, pr, head, state) VALUES(?, 'j', ?, 1, ?, ?, 'kept')", (aid, n, n, "a" * 40))
        self.happened(c, aid, AUTO, KEPT)

    def happened(self, c, aid, *events):
        for kind, detail in events:
            core.event(c, "j", aid, kind, detail)
        c.commit()

    @contextlib.contextmanager
    def folder_gone(self):
        os.rename(self.repo, self.repo + "-gone")
        try:
            yield
        finally:
            os.rename(self.repo + "-gone", self.repo)

    def one_pass(self, c):
        """What a tick does here, and then a post step with the rows that are due."""
        if takeback.due(c):
            with core.locked():
                takeback.add_rows(c)
                c.commit()
        d = os.path.join(self.d, "post")
        os.makedirs(d, exist_ok=True)
        ids = [r["id"] for r in c.execute("SELECT id FROM outbox WHERE state='pending' AND next_at<=?", (post.clock(),))]
        with open(os.path.join(d, "rows.json"), "w") as f:
            json.dump(ids, f)
        post.claim(c, ids)
        c.commit()
        post.step_post(c, {"unit": {"dir": d}, "cfg": post.profile_cfg(c)})

    def tries(self, c, at):
        """The passes from at seconds after the start on in which one row has all its tries."""
        for later in (0, 61, 182, 423, 904):
            self.set_clock(START + at + later)
            self.one_pass(c)

    def rows(self, aid=ONE):
        found = self.sql("SELECT state, payload FROM outbox WHERE kind='takeback' ORDER BY id")
        return [state for state, payload in found if json.loads(payload)["attempt"] == aid]

    def told(self, aid=ONE):
        return [text for text in self.notifies() if aid in text]

    def taken_back(self):
        return [ref for (ref,) in self.sql("SELECT ref FROM events WHERE kind='merge-taken-back'")]

    def assert_fails(self, c, days, count, aid=ONE):
        """Row number count of aid gets its tries that many days after the start, and all of them fail."""
        self.tries(c, int(days * DAY))
        self.assertEqual(self.rows(aid), ["failed"] * count, f"the rows of {aid}, {days} days after the first try")

    def assert_ended(self, c, count, days=7, aid=ONE):
        """No later pass tries aid again or says one more thing about it."""
        said = self.notifies()
        for later in (days * DAY + 2 * HOUR, (days + 1) * DAY, (days + 30) * DAY, (days + 400) * DAY):
            self.tries(c, later)
            self.assertEqual(self.rows(aid), ["failed"] * count, f"the rows of {aid}, {later / DAY:.2f} days after the first try")
        self.assertEqual(takeback.due(c), [])
        self.assertEqual(self.notifies(), said)

    def test_the_tries_end_when_the_folder_is_gone(self):
        with self.scene(ONE) as c, self.folder_gone():
            for count, days in enumerate((*(n / 20 for n in range(30)), 3, 6.5), 1):
                self.assert_fails(c, days, count)
            self.assert_ended(c, 32)
            self.assertEqual((len(self.told()), self.taken_back()), (1, []), self.notifies())

    def test_the_tries_end_when_github_never_answers(self):
        with self.scene(ONE) as c, mock.patch.object(pull, "gh", return_value=(1, "HTTP 502")):
            for count, days in enumerate((0, 4, 6.5), 1):
                self.assert_fails(c, days, count)
            self.assert_ended(c, 3)
            self.assertEqual((len(self.told()), self.taken_back()), (1, []), self.notifies())

    def test_the_one_notification_says_when_the_tries_end(self):
        with self.scene(ONE) as c, self.folder_gone():
            self.assert_fails(c, 0, 1)
            [text] = self.told()
            self.assertIn(f"PR #1 of {ONE}: ork could not take back the merge", text)
            self.assertRegex(text, r"(?i)\b(seven|7) days\b")

    def test_a_folder_that_comes_back_within_the_time(self):
        with self.scene(ONE) as c:
            with self.folder_gone():
                self.assert_fails(c, 0, 1)
                self.assert_fails(c, 5, 2)
            self.set_clock(START + 6 * DAY)
            self.one_pass(c)
            self.assertEqual((self.rows(), self.taken_back()), (["failed", "failed", "done"], [ONE]))
            self.assertFalse(self.prs()["1"].get("auto"), self.prs())

    def test_a_newer_merge_call_has_a_time_of_its_own(self):
        for before, new in (((0,), 500), ((0, 6), 6.1)):
            with self.subTest(before=before, new=new), self.scene(ONE) as c, self.folder_gone():
                for count, days in enumerate(before, 1):
                    self.assert_fails(c, days, count)
                if new > 7:
                    self.assert_ended(c, len(before))
                self.happened(c, ONE, CALLED, KEPT)
                self.assert_fails(c, new, len(before) + 1)
                self.assertEqual(len(self.told()), 2, self.notifies())
                self.assert_fails(c, new + 6.5, len(before) + 2)
                self.assert_ended(c, len(before) + 2, days=int(new) + 8)
                self.assertEqual(len(self.told()), 2, self.notifies())

    def test_a_row_that_waits_when_the_time_is_over_keeps_its_tries(self):
        with self.scene(ONE) as c, self.folder_gone():
            self.assert_fails(c, 0, 1)
            self.set_clock(START + int(6.9 * DAY))
            self.one_pass(c)
            self.assertEqual(self.rows(), ["failed", "pending"])
            self.assert_fails(c, 8, 2)
            self.assertEqual(self.sql("SELECT attempts FROM outbox WHERE kind='takeback' ORDER BY id"), [(5,), (5,)])
            self.assert_ended(c, 2, days=8)

    def test_each_attempt_has_a_time_of_its_own(self):
        with self.scene(ONE) as c, self.folder_gone():
            self.assert_fails(c, 0, 1)
            self.set_clock(START + 6 * DAY)
            self.left(c, TWO)
            self.assert_fails(c, 6, 1, TWO)
            self.assertEqual(self.rows(), ["failed"] * 2)
            self.assert_fails(c, 8, 2, TWO)
            self.assert_fails(c, 12.5, 3, TWO)
            self.assertEqual(self.rows(), ["failed"] * 2, "the first attempt ended before")
            self.assert_ended(c, 3, days=13, aid=TWO)
            self.assertEqual((len(self.told(ONE)), len(self.told(TWO))), (1, 1), self.notifies())

    def test_the_rows_of_an_ork_that_knew_no_end(self):
        """The row that is there after the update says nothing about the first try, and it can be older than seven days."""
        for state, told, days in (("failed", True, (0.1, 0.2, 5)), ("failed", True, (8, 8.1, 13)), ("failed", False, (30, 35)),
                                  ("pending", False, (0, 0.1, 5)), ("pending", True, (8, 8.1, 13))):
            with self.subTest(state=state, told=told, days=days), self.scene(ONE) as c, self.folder_gone():
                event, there = takeback.owed(c)[0]["event"], state == "failed"
                post.outbox_add(c, takeback.KIND, None, {"attempt": ONE, "pr": 1, "event": event, "told": told, "outbox_failed": True})
                c.execute("UPDATE outbox SET state=?", (state,))
                c.commit()
                for count, day in enumerate(days, 1 + there):
                    self.assert_fails(c, day, count)
                self.assert_ended(c, len(days) + there, days=int(days[0]) + 8)
                self.assertEqual((len(self.told()), self.taken_back()), (0 if there or told else 1, []), self.notifies())

    def test_the_docs_name_the_time(self):
        text = harness.read_file(os.path.join(harness.ROOT, "docs", "landing.md"))
        self.assertRegex(text, r"(?i)\b(seven|7) days\b")


if __name__ == "__main__":
    unittest.main()
