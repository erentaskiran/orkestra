#!/usr/bin/env python3
"""Tests for a comment that GitHub took although gh failed, when the login of gh changes before the next try.
Run: python3 -I tests/loop/test_comment_login.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues


TITLE, BODY, ANSWER = "x is not set", "Set x.", "mk-answer: port 80."
ASKS = {"status": "question", "questions": ["mk-first?"]}
REFUSAL = {"status": "no", "reason": "mk-reason: it works", "evidence": "mk-evidence: a.txt:1"}
LOSES_THE_ANSWER = """#!/bin/sh
"${0%-lost}" "$@" || exit
[ "$1 $2" != "issue comment" ] || { echo "connection lost" >&2; exit 1; }
"""


class CommentAfterALoginChange(harness.Land):
    def issue(self, *comments):
        return {"7": {"title": TITLE, "body": BODY, "state": "OPEN", "author": "me", "comments": list(comments)}}

    def seen(self):
        """What a person can see: the comments on the issue, the notifications and the state of the comment row."""
        gh = json.loads(harness.read_file(self.gh_state))
        told = [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return gh["issues"]["7"]["comments"], told, self.sql("SELECT state FROM outbox WHERE kind='comment'")[0][0]

    def second_try(self, result, author):
        """L1 parks with result and gh loses the answer to its comment, which then stands on the issue as one of author, with
        a comment of the issue's author below it; gh gets another login and ork tries again: the new notifications."""
        self.set_clock(1_800_000_000)
        self.scenario("brief", [{"out": harness.result(result)}, {"out": harness.result(REFUSAL)}])
        self.preflight()
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", BODY, issues.digest(TITLE, BODY))
        self.gh(login="me", issues=self.issue())
        self.env["ORK_GH"] += "-lost"
        with open(self.env["ORK_GH"], "w") as f:
            f.write(LOSES_THE_ANSWER)
        os.chmod(self.env["ORK_GH"], 0o755)
        self.start(1, "start")
        self.drive()
        self.posts()
        [body], before, state = self.seen()
        self.assertEqual(state, "pending")
        there = [{"author": author, "body": body}, {"author": "me", "body": ANSWER}]
        self.gh(login="you", issues=self.issue(*there))
        self.advance(70)
        self.posts()
        comments, told, state = self.seen()
        self.assertEqual((comments, told[:len(before)], state), (there, before, "done"))
        return told[len(before):]

    def requests(self):
        """The REQUEST of each brief round, after ork had the time to look at the issue."""
        self.advance(601)
        self.posts()
        self.drive()
        prompts = [harness.read_file(os.path.join(d, "prompt.txt"))
                   for (d,) in self.sql("SELECT dir FROM loop_units WHERE role='brief' ORDER BY seq")]
        return [p.partition("\n## REQUEST\n")[2].partition("\n## BRIEF\n")[0] for p in prompts]

    def test_the_question_is_found_and_the_answer_below_it_is_read(self):
        self.assertEqual(self.second_try(ASKS, "me"), [])
        requests = self.requests()
        self.assertEqual([ANSWER in x for x in requests], [False, True], requests)

    def test_a_reason_that_stands_on_the_issue_is_not_denied(self):
        self.assertEqual(self.second_try(REFUSAL, "me"), [])

    def test_a_copy_of_a_stranger_is_not_the_question(self):
        told = self.second_try(ASKS, "stranger")
        self.assertEqual(len(told), 1, told)
        self.assertIn("ork wrote no comment on issue #7", told[0])
        self.assertEqual(len(self.requests()), 1)


if __name__ == "__main__":
    unittest.main()
