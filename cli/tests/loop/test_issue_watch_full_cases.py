#!/usr/bin/env python3
"""More cases for what ork issue watch tells about full places: three runs that hold them, and an issue that was refused.
Run: python3 -I cli/tests/loop/test_issue_watch_full_cases.py -v"""
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import issue_watch, post, store
from orkloop.state import core, schema
from orkloop.step import pullrequest


T = 1_800_000_000
URL = "https://github.com/o/r.git"


class MorePlaces(harness.Land):
    def setUp(self):
        super().setUp()
        self.set_clock(T)
        harness.run("git", "-C", self.repo, "config", "remote.origin.url", URL)
        harness.run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", URL)
        self.sql("INSERT INTO config VALUES('budget.daily_usd', '50', 'x'), ('loop.merge_by', 'person', 'x')")
        env = self.env
        for patch in (mock.patch.dict(os.environ, env, clear=True),
                      mock.patch.multiple(core, STATE=env["ORK_STATE"], GH=env["ORK_GH"], WT_ROOT=env["ORK_WORKTREES"],
                                          BRIEFS=env["ORK_BRIEFS"])):
            patch.start()
            self.addCleanup(patch.stop)
        self.c = schema.db()
        self.addCleanup(self.c.close)
        self.issues = {}
        with contextlib.redirect_stdout(io.StringIO()):
            issue_watch.cmd("j", "on")

    def issue(self, number):
        self.issues[str(number)] = {"title": "t", "body": "b", "state": "OPEN", "created": store.loop_ts(T + number), "labels": ()}
        self.gh(issues=self.issues)

    def look(self):
        self.advance(3700)
        row = self.c.execute("SELECT * FROM outbox WHERE kind='issue-watch' AND state='pending'").fetchone()
        _, after = post.OUTBOX_KINDS["issue-watch"](self.c, row)
        with core.locked(), self.c:
            after(self.c)

    def looks(self):
        for _ in range(3):
            self.look()
        found = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return [p["text"] for p in found if p["reason"] != store.READY and "all places" in p["text"]]

    def runs(self):
        return [n for (n,) in self.sql("SELECT number FROM issue_runs ORDER BY rowid")]

    def loop(self, lid, state, phase="land", reason=None):
        self.sql("UPDATE loops SET state=?, phase=?, park_reason=? WHERE id=?", state, phase, reason, lid)

    def waits_for_a_person(self, lid, pr):
        self.sql("INSERT INTO attempts(id, job, n, state, head, pr) SELECT job || n, job, n, 'pr_open', 'abc', ? FROM loops"
                 " WHERE id=?", pr, lid)
        self.sql("UPDATE loops SET attempt=job || n WHERE id=?", lid)
        self.loop(lid, "waiting:merge")
        loop = self.c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        pullrequest._ready(self.c, loop, core.get_attempt(self.c, loop["attempt"]))

    def test_a_third_run_that_joins_or_ends_frees_no_place(self):
        self.issue(3)
        self.issue(4)
        self.look()
        self.loop(1, "parked", "green", "question")
        self.issue(5)
        self.look()
        self.assertEqual(self.runs(), [3, 4, 5])
        self.issue(6)
        self.waits_for_a_person(2, 8102)
        self.waits_for_a_person(3, 8103)
        self.assertEqual(len(self.looks()), 1)
        self.loop(1, "running", "green")
        self.look()
        self.waits_for_a_person(1, 8101)
        self.assertEqual(len(self.looks()), 1, "told again after the answered run came back")
        self.loop(2, "cancelled")
        self.assertEqual(len(self.looks()), 1, "told again although two runs still fill the places")

    def test_a_refused_issue_does_not_wait(self):
        self.issue(2)
        self.issues["2"]["edits"] = ["you"]
        self.issue(3)
        self.issue(4)
        self.look()
        self.assertEqual(self.runs(), [3, 4])
        self.waits_for_a_person(1, 8101)
        self.waits_for_a_person(2, 8102)
        self.assertEqual(self.looks(), [])
        self.issue(5)
        self.assertEqual(len(self.looks()), 1)


if __name__ == "__main__":
    unittest.main()
