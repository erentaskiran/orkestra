#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/pullrequest.py: the names of loop.ci.expect at the moment of the merge.
Run: python3 -I tests/step/test_pullrequest_expect.py -v"""
import fcntl
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import gitea, pull
from orkloop.loop import store
from orkloop.state import core
from orkloop.step import pullrequest, trial


A, B = "test 1/2", "test 2/2"
ABSENT = f"{B} (expected, not posted)"


def check(name, bucket="pass"):
    return {"name": name, "state": bucket.upper(), "bucket": bucket, "link": harness._link(77, 1)}


class Started:
    """A land step that read its config before `ork loop resume --set` changed the expected checks."""

    def begin(self):
        """The connection and ctx of a land step that starts now."""
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        loop = c.execute("SELECT * FROM loops").fetchone()
        return c, {"loop": loop, "cfg": store.loop_cfg(c, loop),
                   "unit": c.execute("SELECT * FROM loop_units ORDER BY id DESC").fetchone()}

    def expect_both(self):
        self.ork("loop", "resume", "L1", "--set", f"loop.ci.expect={A};{B}")

    def go_on(self, step, c, ctx, ci=False):
        """step(c, ctx, job, attempt) of a started land step; ci: its trial left the suite to the PR's checks."""
        with mock.patch.dict(os.environ, self.env), mock.patch.multiple(
                core, STATE=self.state_dir, GH=self.env["ORK_GH"],
                GITEA_ENV=self.env.get("ORK_GITEA_ENV")), mock.patch.multiple(
                trial, _moved=mock.Mock(return_value=None), _left_to_ci=mock.Mock(return_value=ci)):
            got = step(c, ctx, core.get_job(c, "j"), core.get_attempt(c, ctx["loop"]["attempt"]))
        self.assertFalse(self.merged(), "merged without a check that was expected before the merge")
        return got

    def opens(self, module, name, when, cancel=False):
        """The land step that opens the PR; the names change, and the loop is cancelled, at the first forge call that
        when(args) names."""
        self.approved("src/land.txt", "l\n", f"loop.ci.expect={A}")
        c, ctx = self.begin()
        real, done = getattr(module, name), []

        def meanwhile(*args, **kw):
            if when(args) and not done:
                done.append(args)
                self.expect_both()
                if cancel:
                    self.ork("loop", "cancel", "L1")
            return real(*args, **kw)
        with mock.patch.object(module, name, meanwhile):
            return self.go_on(lambda c, ctx, job, at: pullrequest._cmd_land(c, ctx, at, {}), c, ctx)


class Issue424NamesAtTheMerge(Started, harness.Land):
    def merged(self):
        return self.prs()["1"]["state"] != "OPEN"

    def test_the_step_of_an_open_pr(self):
        merge = pull.pr_merge

        def merge_under_the_state_lock(*args, **kw):
            with open(os.path.join(self.state_dir, "ork.lock"), "w") as f, self.assertRaises(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return merge(*args, **kw)

        def step(c, ctx, job, at):
            with mock.patch.object(pull, "pr_merge", merge_under_the_state_lock):
                return pullrequest._github(c, ctx, job, at, {})
        self.gh(checks=[check(A, "pending")])
        aid, _, head = self.approved("src/land.txt", "l\n", f"loop.ci.expect={A}")
        self.drive()
        c, ctx = self.begin()
        self.gh(checks=[check(A)])
        locked, waited = core.locked, []

        def set_while_it_waits(key="state"):
            if key == "state" and not waited:
                waited.append(key)
                self.expect_both()
            return locked(key)
        with mock.patch.object(core, "locked", set_while_it_waits):
            got = self.go_on(step, c, ctx)
        self.assertEqual(got["event"], "merge-pending")
        self.assertIn(ABSENT, got["detail"])
        with self.subTest("a skipped check is no proof when the trial left the suite to the checks"):
            [(branch,)] = self.sql("SELECT branch FROM attempts WHERE id=?", aid)
            self.gh(checks=[check(A), check(B, "skipping")],
                    runs=[{"id": 77, "sha": head, "branch": branch, "event": "pull_request"}])
            got = self.go_on(step, c, ctx, ci=True)
            self.assertEqual(got["event"], "trial-due")
            self.assertIn(f"{B} did not pass (skipping)", got["detail"])
        self.gh(checks=[check(A)])
        with self.subTest("ork reconcile while the loop is paused"):
            self.ork("loop", "pause", "L1")
            self.assertIn(ABSENT, self.ork("reconcile", "j"))
        with self.subTest("a loop cancelled while its step waits for the lock"):
            self.ork("loop", "cancel", "L1")
            self.assertIn(ABSENT, self.go_on(step, c, ctx)["detail"])

    def test_a_loop_cancelled_and_its_attempt_approved_by_hand(self):
        self.gh(checks=[check(A)])
        aid, _, _ = self.approved("src/land.txt", "l\n")
        self.expect_both()
        c, ctx = self.begin()
        locked, waited = core.locked, []

        def take_over_while_it_waits(key="state"):
            if key != "state" and not waited:
                waited.append(key)
                self.ork("loop", "cancel", "L1")
                self.ork("verify", aid)
                self.ork("review", aid, "--dangerously-skip-review", "--reason", "by hand")
            return locked(key)
        with mock.patch.object(core, "locked", take_over_while_it_waits):
            err, printed = self.go_on(lambda c, ctx, job, at: pullrequest._cmd_land(c, ctx, at, {}), c, ctx)
        self.assertIsNone(err)
        self.assertIn(ABSENT, printed)

    def test_the_step_that_opens_the_pr(self):
        self.gh(checks=[check(A)])
        err, printed = self.opens(pull, "gh", lambda args: args[:2] == ("pr", "create"))
        self.assertIsNone(err)
        self.assertIn(ABSENT, printed)


class Issue424Gitea(Started, harness.GiteaLand):
    def merged(self):
        return self.gitea.prs[1]["merged"]

    def approved(self, *args):
        got = super().approved(*args)
        self.gitea.statuses[got[2]] = [{"context": A, "status": "success"}]
        return got

    def test_the_step_that_opens_the_pr(self):
        err, _ = self.opens(gitea.Gitea, "call", lambda args: args[1:3] == ("GET", "/pulls/1"), cancel=True)
        self.assertIn(ABSENT, str(err))

    def test_an_unreadable_gitea_head_says_nothing_about_the_checks(self):
        for detail, want in (("PR #1 not merged: PR head ? (HTTP 502) is not the verified head 0123456789ab", True),
                             ("PR #1 not merged: PR head 0123456789ab (HTTP 200) is not the verified head ba9876543210", False)):
            with self.subTest(detail=detail):
                self.assertIs(pullrequest._unread({"event": "merge-pending", "detail": detail}), want)


if __name__ == "__main__":
    unittest.main()
