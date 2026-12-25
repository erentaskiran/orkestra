#!/usr/bin/env python3
"""Tests for cli/orkloop/step/start.py: the GitHub issue behind the task before the first round.
Run: python3 -I cli/tests/step/test_start_issue.py -v"""
import contextlib
import fcntl
import json
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import create
from orkloop.forge import issue_claim, issues
from orkloop.loop import store
from orkloop.state import core
from orkloop.step import start


TITLE, BODY = "Connection refused", "Keep the last line."
REF = "refs/ork/issues/7"
CHANGED = "the title or text of issue #7 changed since the work began; "


class IssueStep(harness.Land):
    """A task made from issue #7 and its start step."""

    def setUp(self):
        super().setUp()
        self.preflight()
        self.issue()

    def issue(self, **change):
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN", **change}})

    def row(self, n, created="2026-01-01 10:00", repo="o/r", number=7):
        self.sql("INSERT OR REPLACE INTO issue_runs VALUES('j', ?, ?, ?, ?, ?, ?)", n, repo, number, BODY,
                 issues.digest(TITLE, BODY), created)

    def begin(self, lid=1):
        """The verdict of the start step of loop lid, run in this process."""
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.multiple(core, STATE=self.env["ORK_STATE"], GH=self.env["ORK_GH"], WT_ROOT=self.env["ORK_WORKTREES"]), \
                contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
            return start.step_start(c, {"loop": loop, "cfg": store.loop_cfg(c, loop), "unit": None})

    def attempts(self):
        return self.sql("SELECT id FROM attempts ORDER BY id")


class IssueAtTheStart(IssueStep):
    def two(self):
        """Task 1 with a loop L1 and task 2 with a younger loop L2, both made from issue #7."""
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        for n in (1, 2):
            self.row(n)
            self.start(n, "start")

    def refused(self, lid, *words):
        before = self.attempts()
        got = self.begin(lid)
        self.assertEqual(got["event"], "start-refused", got)
        for word in words:
            self.assertIn(word, got["detail"])
        self.assertNotIn("\n", got["detail"])
        self.assertNotIn(TITLE, got["detail"])
        self.assertEqual(self.attempts(), before)
        return got["detail"]

    def begins(self, lid):
        self.assertEqual(self.begin(lid)["event"], "started")

    def asked(self):
        return "issue_log" in json.loads(harness.read_file(self.gh_state))

    def test_an_edit_in_the_queue_parks_and_its_undo_starts(self):
        self.row(1)
        self.ork("loop", "enqueue", "j", "1")
        self.issue(body=f"{BODY} ")
        self.drive()
        for parks in (1, 2):
            self.assertEqual(self.loop_row()[:3], ("start", "parked", "start-refused"))
            self.assertEqual(self.attempts(), [])
            self.assertEqual(self.units(), [(k, "step", "start", "ok") for k in range(1, parks + 1)])
            told = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
            self.assertEqual(len(told), parks)
            self.assertIn(CHANGED, told[-1][0])
            if parks == 1:
                self.ork("loop", "resume", "L1")
                self.drive()
        self.issue()
        self.scenario("brief", [{"hang": True}])
        self.ork("loop", "resume", "L1")
        self.drive(4)
        self.assertEqual(self.units()[2:], [(3, "step", "start", "ok"), (4, "round", "brief", None)])
        self.assertEqual(self.attempts(), [("j/T1.1",)])

    def test_an_answer_that_cannot_be_read_fails_the_step(self):
        self.row(1)
        self.start(1, "start")
        self.gh(issues={})
        with self.assertRaisesRegex(core.Failed, "^issue #7: GitHub did not answer: "):
            self.begin()
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("start", "parked", "failed-twice"))
        self.assertEqual(self.units(), [(k, "step", "start", "failed") for k in (1, 2)])
        self.assertIn("issue #7: GitHub did not answer: ", self.sql("SELECT error FROM loop_units WHERE seq=2")[0][0])
        self.assertEqual(self.attempts(), [])

    def test_closed_or_changed_is_refused(self):
        self.row(1)
        self.start(1, "start")
        for change, said in (({"state": "CLOSED"}, "issue #7 is closed; "), ({"title": "x"}, CHANGED), ({"body": ""}, CHANGED)):
            with self.subTest(change=change):
                self.issue(**change)
                self.assertTrue(self.refused(1, "ork loop resume", "ork loop cancel").startswith(said))

    def test_a_task_without_a_row_asks_nothing(self):
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.row(2)
        self.issue(state="CLOSED")
        self.sql("UPDATE tasks SET title='#7: t' WHERE n=1")
        self.start(1, "start")
        self.begins(1)
        self.assertFalse(self.asked())

    def test_only_the_younger_of_two_loops_gives_way(self):
        self.two()
        self.refused(2, "j T1", "at work in L1;")
        for other in ({"number": 8}, {"repo": "o/other"}):
            self.row(1, **other)
            self.begins(2)
        self.row(1)
        self.assertEqual(self.attempts(), [("j/T2.1",)])
        self.begins(1)

    def test_an_attempt_without_a_loop_is_at_work(self):
        self.two()
        self.begins(1)
        self.sql("UPDATE loops SET state='cancelled' WHERE id=1")
        self.refused(2, "at work in j/T1.1;")
        self.sql("UPDATE attempts SET state='kept'")
        self.begins(2)

    def test_a_later_task_that_is_merged_refuses(self):
        self.two()
        self.begins(1)
        self.sql("UPDATE loops SET state='done' WHERE id=1")
        self.sql("UPDATE attempts SET state='merged', head=base_sha")
        for created in ("2026-01-01 10:01", "2026-01-01 10:00"):
            self.row(1, created=created)
            self.refused(2, "j T1", "made later and is merged")
        self.row(1, created="2026-01-01 09:59")
        self.begins(2)


class ClaimAtTheStart(IssueStep):
    def setUp(self):
        super().setUp()
        self.row(1)
        self.start(1, "start")

    def commit(self, state):
        """The claim of the ork with the state folder state."""
        with mock.patch.object(core, "STATE", state):
            return issue_claim.own(self.repo)

    def push(self, commit):
        harness.run("git", "-C", self.repo, "push", "-q", "origin", f"{commit}:{REF}")

    def ref(self):
        return harness.run("git", "-C", self.origin, "for-each-ref", "--format=%(objectname)", REF)

    def test_a_free_claim_is_taken_and_an_own_one_kept(self):
        for attempt in ([("j/T1.1",)], [("j/T1.1",)]):
            self.assertEqual(self.begin()["event"], "started")
            self.assertEqual((self.ref(), self.attempts()), (self.commit(self.state_dir), attempt))

    def test_an_own_claim_before_the_first_attempt(self):
        mine = self.commit(self.state_dir)
        self.push(mine)
        self.assertEqual((self.begin()["event"], self.ref()), ("started", mine))

    def test_a_foreign_claim_is_refused(self):
        theirs = self.commit(os.path.join(self.d, "theirs"))
        self.push(theirs)
        got = self.begin()
        self.assertEqual((got["event"], self.attempts(), self.ref()), ("start-refused", [], theirs))
        self.assertTrue(got["detail"].startswith(f"issue #7 is taken by another ork (claim {theirs[:12]})"), got)
        self.assertIn("ork issue take 7", got["detail"])
        self.assertNotIn("--force-with-lease", got["detail"])

    def test_a_claim_that_cannot_be_read_or_taken_fails_the_step(self):
        harness.run("git", "-C", self.origin, "config", "transfer.hideRefs", "refs/ork")
        with self.assertRaisesRegex(core.Failed, f"^did not take the claim {REF}: .*deny updating a hidden ref"):
            self.begin()
        os.rename(self.origin, self.origin + ".gone")
        with self.assertRaisesRegex(core.Failed, f"^the claim {REF} cannot be read: "):
            self.begin()
        self.assertEqual(self.attempts(), [])

    def test_a_loop_that_was_cancelled_meanwhile_takes_none(self):
        self.sql("UPDATE loops SET state='cancelled'")
        self.assertEqual(self.begin(), {"event": "start-refused", "detail": "L1 is cancelled"})
        self.assertEqual((self.attempts(), self.ref()), ([], ""))

    def test_the_locks_from_the_look_to_the_attempt(self):
        real, make, seen = core.sh, create.cmd_attempt_new, []

        def busy(name):
            with open(os.path.join(self.state_dir, core.lock_name(name)), "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return False
                except BlockingIOError:
                    return True

        def watched(cmd, *args, **kw):
            if REF in " ".join(cmd):
                seen.append((cmd[3], busy("state"), busy("issue-claim")))
            return real(cmd, *args, **kw)

        def made(a):
            seen.append(("attempt", busy("state"), busy("issue-claim")))
            make(a)
        with mock.patch.object(core, "sh", watched), mock.patch.object(create, "cmd_attempt_new", made):
            self.begin()
        self.assertEqual(seen, [(what, False, True) for what in ("ls-remote", "push", "ls-remote", "attempt")])


if __name__ == "__main__":
    unittest.main()
