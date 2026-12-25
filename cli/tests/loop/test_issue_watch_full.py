#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/issue_watch.py: what the user is told when runs that only a person can move fill the places.
Run: python3 -I cli/tests/loop/test_issue_watch_full.py -v"""
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import issue, issue_watch, post, store
from orkloop.state import core, schema
from orkloop.step import pullrequest


T = 1_800_000_000
URL = "https://github.com/o/r.git"
OLDER = ("on", "job", "since", "names", "told", "issues", "outbox_failed")


class FullPlaces(harness.Land):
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

    def issue(self, number, *labels):
        self.issues[str(number)] = {"title": "t", "body": "b", "state": "OPEN", "created": store.loop_ts(T + number),
                                    "labels": labels}
        self.gh(issues=self.issues)

    def look(self):
        """One look at the issues, more than an hour after the last one."""
        self.advance(3700)
        row = self.c.execute("SELECT * FROM outbox WHERE kind='issue-watch' AND state='pending'").fetchone()
        _, after = post.OUTBOX_KINDS["issue-watch"](self.c, row)
        with core.locked(), self.c:
            after(self.c)

    def told(self):
        found = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return [p["text"] for p in found if p["reason"] != store.READY]

    def loop(self, lid, state, phase="land", reason=None):
        self.sql("UPDATE loops SET state=?, phase=?, park_reason=? WHERE id=?", state, phase, reason, lid)

    def pull(self, lid, pr):
        """Loop lid waits in its land step for the checks of its open pull request."""
        self.sql("INSERT INTO attempts(id, job, n, state, head, pr) SELECT job || n, job, n, 'pr_open', 'abc', ? FROM loops"
                 " WHERE id=?", pr, lid)
        self.sql("UPDATE loops SET attempt=job || n WHERE id=?", lid)
        self.loop(lid, "waiting:merge")

    def ready(self, lid):
        """The land step finds that a person can merge the pull request of loop lid now."""
        loop = self.c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        pullrequest._ready(self.c, loop, core.get_attempt(self.c, loop["attempt"]))

    def names(self, text, words, others=()):
        for word in words:
            self.assertRegex(text, rf"\b{word}\b")
        for word in others:
            self.assertNotRegex(text, rf"\b{word}\b")

    def test_told_once_while_an_issue_waits_for_a_person(self):
        with contextlib.redirect_stdout(io.StringIO()):
            issue_watch.cmd("j", "on")
        [(payload,)] = self.sql("SELECT payload FROM outbox WHERE kind='issue-watch'")
        older = {k: v for k, v in json.loads(payload).items() if k in OLDER}
        self.sql("UPDATE outbox SET payload=? WHERE kind='issue-watch'",
                 json.dumps({**older, "stuck": None, "stuck_told": "L8 j T8 (#1): parked, conflict; L9 j T9 (#2): paused"}))
        self.issue(3)
        self.issue(4)
        self.issue(9, "ork-found")
        self.look()
        self.assertEqual(self.sql("SELECT number FROM issue_runs ORDER BY rowid"), [(3,), (4,)])
        for lid, pr in ((1, 8101), (2, 8102)):
            self.pull(lid, pr)
            self.ready(lid)
        for _ in range(3):
            self.look()
        self.assertEqual(self.told(), [], "told although no issue waits")

        self.issue(5)
        for first, second in (("waiting:merge", "running"), ("running", "waiting:merge"), ("waiting:admission", "running"),
                              ("waiting:merge", "waiting:merge")):
            self.loop(1, first)
            self.loop(2, second)
            self.look()
        self.assertEqual(len(self.told()), 1, self.told())
        self.names(self.told()[0], ("L1", "L2", "8101", "8102"))
        for state, phase, reason in (("parked", "land", "pr-closed"), ("running", "green", None), ("parked", "green", "failed-twice")):
            self.loop(1, state, phase, reason)
            for _ in range(3):
                self.look()
            self.assertEqual(len(self.told()), 1, f"told again with L1 {state} {reason}, although no place got free: {self.told()}")

        self.loop(1, "cancelled")
        issue.start(self.c, "j", 5)
        self.assertEqual(self.sql("SELECT number FROM issue_runs ORDER BY rowid"), [(3,), (4,), (5,)])
        self.issue(6)
        self.pull(3, 8103)
        for what, by, phase in (("waits for ork's own merge", "ork", "land"), ("waits for its checks", "person", "land"),
                                ("is merged and writes its lessons", "person", "distill")):
            self.sql("""UPDATE loops SET config=json_set(config, '$."loop.merge_by".value', ?) WHERE id=3""", by)
            if phase == "distill":
                self.ready(3)
                self.sql("UPDATE attempts SET state='merged' WHERE pr=8103")
                self.loop(3, "running", phase)
            for _ in range(3):
                self.look()
            self.assertEqual(len(self.told()), 1, f"told although L3 {what}: {self.told()}")
        self.loop(3, "paused", "green")
        for _ in range(3):
            self.look()
        self.assertEqual(len(self.told()), 2, f"not told once more after L3 got the place of L1: {self.told()}")
        self.names(self.told()[1], ("L2", "L3", "8102"), ("L1", "8101"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM issue_runs"), [(3,)])


if __name__ == "__main__":
    unittest.main()
