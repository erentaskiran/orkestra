#!/usr/bin/env python3
"""Tests for a comment that GitHub took although gh failed: a private text while GitHub cannot be read, and the comment
about the merge.
Run: python3 -I cli/tests/loop/test_comment_unread.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues


TITLE, BODY, ANSWER = "x is not set", "Set x.", {"author": "me", "body": "mk-answer: port 80."}
QUESTION = "mk-first?"
LOSES_THE_ANSWER = """#!/bin/sh
"${0%-lost}" "$@" || exit
[ "$1 $2" != "issue comment" ] || { echo "connection lost" >&2; exit 1; }
"""
MAY_BE = "may be on issue #7"


class CommentThatCannotBeRead(harness.Land):
    def github(self, login, *comments):
        self.gh(login=login, issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN", "author": "me",
                                           "comments": list(comments)}})

    def comments(self):
        return json.loads(harness.read_file(self.gh_state))["issues"]["7"]["comments"]

    def told(self):
        """(the notifications since the last call, the state of the comment row)."""
        texts = [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        new, self.known = texts[self.known:], len(texts)
        return new, self.sql("SELECT state FROM outbox WHERE kind='comment'")[0][0]

    def from_issue(self):
        """A task from issue #7 and a gh that works as me and loses the answer to every comment."""
        self.known = 0
        self.set_clock(1_800_000_000)
        self.preflight()
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", BODY, issues.digest(TITLE, BODY))
        self.github("me")
        self.env["ORK_GH"] += "-lost"
        with open(self.env["ORK_GH"], "w") as f:
            f.write(LOSES_THE_ANSWER)
        os.chmod(self.env["ORK_GH"], 0o755)

    def next_try(self, wait=70):
        self.advance(wait)
        self.posts()
        return self.told()

    def requests(self):
        """The REQUEST of each brief round, after ork had the time to look at the issue."""
        self.advance(601)
        self.posts()
        self.drive()
        prompts = [harness.read_file(os.path.join(d, "prompt.txt"))
                   for (d,) in self.sql("SELECT dir FROM loop_units WHERE role='brief' ORDER BY seq")]
        return [p.partition("\n## REQUEST\n")[2].partition("\n## BRIEF\n")[0] for p in prompts]

    def after_a_day(self):
        """The one notification of six days in which gh, under another login, cannot read the issue."""
        self.gh(login="you", issues={})
        told = [text for _ in range(6) for text in self.next_try(86400)[0]]
        self.assertEqual(len(told), 1, told)
        return told[0]

    def private_question(self):
        """GitHub took the question of L1, then a note with a line of it came; the comments of the issue with an answer."""
        self.from_issue()
        asks = {"status": "question", "questions": [QUESTION]}
        refusal = {"status": "no", "reason": "mk-reason: it works", "evidence": "mk-evidence: a.txt:1"}
        self.scenario("brief", [{"out": harness.result(asks)}, {"out": harness.result(refusal)}])
        self.start(1, "start")
        self.drive()
        self.posts()
        self.assertEqual(self.told()[1], "pending")
        [body] = self.comments()
        self.ork("loop", "say", "L1", f"1. {QUESTION}")
        return [{"author": "me", "body": body}, ANSWER]

    def test_a_private_text_is_not_denied_while_github_cannot_be_read(self):
        there = self.private_question()
        for unread in ({"login": "me", "issues": {}}, {"login": ""}):
            with self.subTest(unread=unread):
                self.github("me", *there)
                self.gh(**unread)
                self.assertEqual(self.next_try(3600), ([], "pending"))
        self.github("me", *there)
        self.assertEqual((self.next_try(3600), self.comments()), (([], "done"), there))
        self.assertEqual([ANSWER["body"] in x for x in self.requests()], [False, True])

    def test_a_private_text_may_be_there_after_a_day(self):
        self.private_question()
        text = self.after_a_day()
        self.assertIn(MAY_BE, text)
        self.assertIn("ork loop say L1", text)
        self.assertNotIn("ork wrote no comment on issue #7", text)

    def merged(self):
        """L1 of a task from issue #7 merges, and gh loses the answer to the comment about it."""
        self.from_issue()
        for kv in ("loop.acceptance=off", "loop.trial_suite=ci", "loop.ci.expect=CI"):
            self.ork("plan-set", "j", "--loop", kv)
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

    def finds_the_merge(self, login):
        [body] = self.comments()
        there = [{"author": "me", "body": body}]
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
        self.assertIn(MAY_BE, text)
        self.assertNotIn("ork could not write its comment on issue #7", text)


if __name__ == "__main__":
    unittest.main()
