#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/land.py: the GitHub issue behind the task when the loop merges.
Run: python3 -I tests/step/test_land_issue.py -v"""
import argparse
import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issue_claim, issues
from orkloop.loop import issue
from orkloop.state import core
from orkloop.step import land


URL, REF = "https://github.com/o/r.git", "refs/ork/issues/7"
TITLE, BODY = "Connection refused", "Keep the last line."


class IssueLoop(harness.Land):
    def issue(self, state):
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": state}})

    def issue_state(self):
        return json.loads(harness.read_file(self.gh_state))["issues"]["7"]["state"]

    def from_issue(self):
        """L1 approved, of a task made from issue #7, which its pull request closes."""
        self.issue("OPEN")
        self.sql("UPDATE tasks SET title='#7: t'")
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", BODY, issues.digest(TITLE, BODY))
        self.approved()


class IssueAtTheMerge(IssueLoop):
    def test_a_closed_issue_parks_and_an_open_one_merges(self):
        self.from_issue()
        self.issue("CLOSED")
        self.drive()
        for backoff in (10, 20, 40, 60):
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
            self.advance(backoff)
            self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending"] * 4 + ["land-refused"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "refused-5-times"))
        refused = self.events("merge-refused")
        self.assertEqual(len(refused), 5)
        [(payload,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        for text in (*refused, payload):
            self.assertIn("j/T1.1 not merged: issue #7 is closed; ", text)
            self.assertNotIn(TITLE, text)
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.issue("OPEN")
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.ork("loop", "resume", "L1")
        self.drive()
        self.assertEqual(self.verdicts()[5:], ["merged"])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.loop_row()[1], "done")
        self.assertEqual(self.issue_state(), "CLOSED")

    def test_a_merge_that_is_done_is_recorded(self):
        self.from_issue()
        self.gh(hang_after_merge=True)
        self.scenario("distill", [{"hang": True}])
        self.drive(4)
        self.until(lambda: self.prs().get("1", {}).get("state") == "MERGED", "the fake forge merged")
        self.active("ork-L1-u4")
        harness.fakelib.kill_tree(self.state("units.json")["ork-L1-u4"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u4", {}).get("ActiveState") != "active", "step scope ended")
        self.assertEqual((self.issue_state(), self.sql("SELECT state FROM attempts")), ("CLOSED", [("pr_open",)]))
        self.gh(hang_after_merge=False)
        self.advance(20)
        self.drive(6)
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.events("merge-refused"), [])


class ClaimInUse(IssueLoop):
    """Two orks, each with its own state folder, and one bare repository as origin. L1 belongs to this one."""

    def setUp(self):
        super().setUp()
        harness.run("git", "-C", self.repo, "config", "remote.origin.url", URL)
        harness.run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", URL)
        self.theirs = os.path.join(self.d, "theirs")
        shutil.copytree(self.state_dir, self.theirs)

    @contextlib.contextmanager
    def inside(self, state=None):
        """Calls in this process use the state folder of this ork, or state."""
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.multiple(core, STATE=state or self.state_dir, GH=self.env["ORK_GH"]):
            yield

    def give(self, state):
        """The ork with the state folder state has the claim; its commit."""
        with self.inside(state):
            commit = issue_claim.own(self.origin)
        harness.run("git", "-C", self.origin, "update-ref", REF, commit)
        return commit

    def ref(self):
        """The commit that has the claim at origin, "" without one."""
        return harness.run("git", "-C", self.origin, "for-each-ref", "--format=%(objectname)", REF)

    def take(self, code=0):
        return self.ork("issue", "take", "7", "--job", "j", code=code)

    def take_inside(self):
        """(Failed or Refused or None, what was printed) of a take in this process."""
        out = io.StringIO()
        with self.inside(), contextlib.redirect_stdout(out):
            try:
                issue.cmd_issue(argparse.Namespace(what="take", number="7", job="j"))
            except (core.Failed, core.Refused) as e:
                return e, out.getvalue()
        return None, out.getvalue()

    def test_a_take_before_the_push_and_back(self):
        self.from_issue()
        mine, theirs = self.give(self.state_dir), self.give(self.theirs)
        self.assertNotEqual(mine, theirs)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        self.assertEqual(harness.run("git", "-C", self.origin, "for-each-ref", "--format=%(refname)", "refs/heads"), "refs/heads/main")
        self.assertEqual((self.prs(), self.ref()), ({}, theirs))
        [(payload,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        self.assertIn(f"j/T1.1 not pushed: issue #7 is taken by another ork (claim {theirs[:12]}); ", payload)
        self.assertIn("ork issue take 7", payload)
        said = self.take()
        self.assertIn("this ork has the claim now", said)
        self.assertIn(theirs[:12], said)
        self.assertNotIn("pull request", said)
        self.assertEqual(self.ref(), mine)
        self.assertIn("claimed by this ork already", self.take())
        self.assertEqual(self.ref(), mine)
        before = len(self.roles())
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.ork("loop", "resume", "L1")
        self.drive()
        self.assertEqual((self.loop_row()[1], self.sql("SELECT state FROM attempts")), ("done", [("merged",)]))
        self.assertEqual({role for role, _ in self.roles()[before:]} & {"verify", "review", "acceptance", "green"}, set())
        self.posts()
        self.assertEqual(self.ref(), "")
        self.assertIn("claimed by nobody; run ork issue 7", self.take())
        self.assertEqual(self.ref(), "")

    def test_a_take_between_the_push_and_the_merge(self):
        self.gh(checks=harness.PENDING)
        self.from_issue()
        mine = self.give(self.state_dir)
        self.drive()
        self.assertEqual((self.loop_row()[:2], self.prs()["1"]["state"]), (("land", "waiting:merge"), "OPEN"))
        with mock.patch.dict(self.env, ORK_STATE=self.theirs):
            said = self.take()
        parts = ("this ork has the claim now", mine[:12], "can still arrive", "open pull request that closes it: #1\n")
        self.assertEqual(sorted(map(said.index, parts)), [said.index(part) for part in parts])
        self.assertNotRegex(said, r"(?i)\bclose (it|the|pull|#)")
        theirs = self.ref()
        self.assertNotIn(theirs, ("", mine))
        self.gh(checks=harness.GREEN)
        for backoff in (10, 20, 40, 60, 60):
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
            self.advance(backoff)
            self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "refused-5-times"))
        refused = self.events("merge-refused")
        self.assertEqual((len(refused), len(set(refused))), (5, 1))
        self.assertIn(f"j/T1.1 not merged: issue #7 is taken by another ork (claim {theirs[:12]}); ", refused[0])
        self.assertEqual((self.prs()["1"]["state"], self.ref()), ("OPEN", theirs))

    def test_an_origin_that_refuses_the_connection(self):
        harness.run("git", "-C", self.repo, "config", "remote.origin.url", "git://127.0.0.1:1/r.git")
        with self.inside(), self.assertRaises(core.Failed) as e:
            issue_claim.elsewhere(self.repo, 7)
        self.assertNotIn("another ork", str(e.exception))
        self.assertIn("Connection refused", str(e.exception))
        verdict = land._transient(e.exception)
        self.assertEqual(verdict["event"], "merge-pending")
        self.assertRegex(verdict["detail"], f"^network: the claim {REF} cannot be read: ")

    def test_a_claim_that_changes_during_the_take(self):
        real = issue_claim.holder
        with self.inside(os.path.join(self.d, "third")):
            third = issue_claim.own(self.origin)
        for then in (third, ""):
            old, reads = self.give(self.theirs), []

            def holder(*args, then=then, reads=reads):
                found = real(*args)
                if not reads:
                    harness.run("git", "-C", self.origin, "update-ref", *([REF, then] if then else ["-d", REF]))
                reads.append(found)
                return found
            with self.subTest(then=then), mock.patch.object(issue_claim, "holder", holder):
                error, said = self.take_inside()
                self.assertIsInstance(error, core.Refused)
                self.assertIn("run it again", str(error))
                self.assertEqual((reads[0], said, self.ref()), (old, "", then))

    def test_a_server_that_refuses_the_take(self):
        theirs = self.give(self.theirs)
        path = os.path.join(self.origin, "hooks", "update")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        harness.fakelib.write_text(path, "#!/bin/sh\necho policy: ask the owner\nexit 1\n")
        os.chmod(path, 0o755)
        error, said = self.take_inside()
        self.assertIsInstance(error, core.Failed)
        self.assertRegex(str(error), f"^did not take the claim {REF}: .*policy: ask the owner")
        self.assertEqual((said, self.ref()), ("", theirs))

    def test_the_pull_requests_are_read_after_the_change(self):
        mine, seen = self.give(self.state_dir), []
        self.give(self.theirs)
        with mock.patch.object(issues, "closers", lambda *args: seen.append((args[1:], self.ref())) or []):
            self.assertIsNone(self.take_inside()[0])
        self.assertEqual(seen, [(("o/r", 7), mine)])
        self.give(self.theirs)
        harness.fakelib.write_text(os.path.join(self.d, "broken-pr-list"), "")
        said = self.take(code=1)
        self.assertIn("this ork has the claim now", said)
        self.assertIn("GitHub did not answer: oops", said)
        self.assertEqual(self.ref(), mine)

    def test_the_words_of_the_command(self):
        for argv in (("take",), ("take", "x"), ("take", "0")):
            self.assertIn("ork issue take <n>", self.ork("issue", *argv, code=2))
        self.sql("UPDATE jobs SET landing='local'")
        self.assertIn("job j lands with local", self.take(code=3))

    def test_by_hand_without_a_claim(self):
        self.from_issue()
        aid = self.sql("SELECT id FROM attempts")[0][0]
        self.give(self.state_dir)
        self.ork("loop", "cancel", "L1")
        self.posts()
        self.assertEqual(self.ref(), "")
        self.orks(["verify", aid], ["review", aid, "--dangerously-skip-review", "--reason", "by hand"])
        theirs = self.give(self.theirs)
        self.assertIn(f"{aid} not pushed: issue #7 is taken by another ork", self.ork("land", aid, code=1))
        self.assertEqual((self.prs(), self.ref()), ({}, theirs))
        harness.run("git", "-C", self.origin, "update-ref", "-d", REF)
        self.assertIn(f"MERGED {aid} as PR #1", self.ork("land", aid))
        self.assertEqual(self.ref(), "")


if __name__ == "__main__":
    unittest.main()
