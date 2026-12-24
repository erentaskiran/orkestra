#!/usr/bin/env python3
"""Tests for a comment that GitHub took although gh failed: a private text while GitHub cannot be read, and the comment
about the merge.
Run: python3 -I tests/loop/test_comment_unread.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness
import test_comment_login as login_test
from orkloop.forge import issues


class CommentThatCannotBeRead(harness.Land):
    github = login_test.CommentAfterALoginChange.github
    comments = login_test.CommentAfterALoginChange.comments
    told = login_test.CommentAfterALoginChange.told
    first_try = login_test.CommentAfterALoginChange.first_try
    mine = login_test.CommentAfterALoginChange.mine
    next_try = login_test.CommentAfterALoginChange.next_try
    requests = login_test.CommentAfterALoginChange.requests
    after_a_day = login_test.CommentAfterALoginChange.after_a_day

    def private_question(self):
        self.first_try(login_test.ASKS)
        there = [self.mine(), login_test.ANSWER]
        self.ork("loop", "say", "L1", f"1. {login_test.ASKS['questions'][0]}")
        return there

    def test_a_private_text_is_not_denied_while_github_cannot_be_read(self):
        there = self.private_question()
        for unread in ({"login": "me", "issues": {}}, {"login": ""}):
            with self.subTest(unread=unread):
                self.github("me", *there)
                self.gh(**unread)
                self.assertEqual(self.next_try(3600), ([], "pending"))
        self.github("me", *there)
        self.assertEqual((self.next_try(3600), self.comments()), (([], "done"), there))
        self.assertEqual([login_test.ANSWER["body"] in x for x in self.requests()], [False, True])

    def test_a_private_text_may_be_there_after_a_day(self):
        self.private_question()
        text = self.after_a_day()
        self.assertIn(login_test.MAY_BE, text)
        self.assertIn("ork loop say L1", text)
        self.assertNotIn(login_test.WROTE_NONE, text)

    def merged(self):
        """L1 of a task from issue #7 merges, and gh loses the answer to the comment about it."""
        self.known = 0
        self.set_clock(1_800_000_000)
        self.preflight()
        for kv in ("loop.acceptance=off", "loop.trial_suite=ci", "loop.ci.expect=CI"):
            self.ork("plan-set", "j", "--loop", kv)
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", login_test.BODY,
                 issues.digest(login_test.TITLE, login_test.BODY))
        self.github("me")
        self.env["ORK_GH"] += "-lost"
        with open(self.env["ORK_GH"], "w") as f:
            f.write(login_test.LOSES_THE_ANSWER % login_test.FAILS)
        os.chmod(self.env["ORK_GH"], 0o755)
        self.scenario("brief", [harness.brief_round()])
        self.scenario("contract", [{"out": harness.result(harness.FLOW_CONTRACT)}])
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [harness.review("pass")])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.start(1, "start")
        self.drive()
        self.advance(70)
        self.drive()
        self.assertEqual(self.loop_row()[1], "done")
        self.posts()
        [body] = self.comments()
        self.assertIn(harness.BRIEF["accept"], body)
        self.assertEqual(self.told()[1], "pending")
        return self.comments()

    def finds_the_merge(self, login):
        there = [self.mine()]
        self.github(login, *there)
        self.assertEqual((self.next_try(3600), self.comments()), (([], "done"), there))

    def test_the_merge_is_found_after_a_change_of_login(self):
        self.merged()
        self.finds_the_merge("you")

    def test_the_merge_is_found_when_its_text_became_private(self):
        self.merged()
        self.ork("loop", "say", "L1", harness.BRIEF["accept"])
        self.finds_the_merge("me")

    def test_the_merge_may_be_there_after_a_day(self):
        self.merged()
        text = self.after_a_day()
        self.assertIn(login_test.MAY_BE, text)
        self.assertNotIn(login_test.COULD_NOT, text)


if __name__ == "__main__":
    unittest.main()
