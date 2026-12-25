#!/usr/bin/env python3
"""Tests for what ork says of a comment that GitHub took although gh failed, when the next try meets another login of gh, a
new note, an issue that it cannot read or the issue of a stranger.
Run: python3 -I cli/tests/loop/test_comment_login.py -v"""
import hashlib
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues


TITLE, BODY, ANSWER = "x is not set", "Set x.", {"author": "me", "body": "mk-answer: port 80."}
ASKS = {"status": "question", "questions": ["mk-first?"]}
REFUSAL = {"status": "no", "reason": "mk-reason: it works", "evidence": "mk-evidence: a.txt:1"}
COPY = f"<!-- ork:question {hashlib.sha256(b'1. mk-first?').hexdigest()[:12]} -->\nWhich one?"
FAILS, KILLS = 'echo "connection lost" >&2; exit 1', "kill -9 $PPID"
LOSES_THE_ANSWER = """#!/bin/sh
"${0%%-lost}" "$@" || exit
[ "$1 $2" != "issue comment" ] || { %s; }
"""
WROTE_NONE, MAY_BE = "ork wrote no comment on issue #7", "may be on issue #7"
COULD_NOT = "ork could not write its comment on issue #7"
OLDER_ROW = """UPDATE outbox SET state='pending', next_at='2020-01-01T00:00:00Z',
               payload=json_object('what', json_extract(payload, '$.what'), 'since',
                   json_extract(payload, '$.since'), 'outbox_failed', json('true')) WHERE kind='comment'"""


class CommentAfterALoginChange(harness.Land):
    def github(self, login, *comments, author="me"):
        self.gh(login=login, issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN", "author": author,
                                           "comments": list(comments)}})

    def comments(self):
        return json.loads(harness.read_file(self.gh_state))["issues"]["7"]["comments"]

    def told(self):
        """(the notifications since the last call, the state of the comment row)."""
        texts = [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        new, self.known = texts[self.known:], len(texts)
        return new, self.sql("SELECT state FROM outbox WHERE kind='comment'")[0][0]

    def first_try(self, result, end=FAILS, there=True):
        """L1 parks with result and ork, whose gh works as me, tries to write its comment. GitHub takes the comment, but gh ends
        with end; when the issue is not there, ork cannot read it and sends no comment."""
        self.known = 0
        self.set_clock(1_800_000_000)
        self.scenario("brief", [{"out": harness.result(result)}, {"out": harness.result(REFUSAL)}])
        self.preflight()
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", BODY, issues.digest(TITLE, BODY))
        self.github("me")
        self.env["ORK_GH"] += "-lost"
        with open(self.env["ORK_GH"], "w") as f:
            f.write(LOSES_THE_ANSWER % end)
        os.chmod(self.env["ORK_GH"], 0o755)
        self.start(1, "start")
        self.drive()
        if not there:
            self.gh(issues={})
        self.posts()
        self.assertEqual(self.told()[1], "pending")

    def mine(self, author="me"):
        """The comment of the first try as one of author."""
        [body] = self.comments()
        return {"author": author, "body": body}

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

    def finds_the_question(self, login):
        there = [self.mine(), ANSWER]
        self.github(login, *there)
        self.assertEqual((self.next_try(), self.comments()), (([], "done"), there))
        requests = self.requests()
        self.assertEqual([ANSWER["body"] in x for x in requests], [False, True], requests)

    def refuses_the_copy(self):
        there = self.comments()
        told, state = self.next_try()
        self.assertEqual((len(told), state, self.comments()), (1, "done", there), told)
        self.assertIn(WROTE_NONE, told[0])
        self.assertEqual(len(self.requests()), 1)

    def after_a_day(self):
        """The one notification of six days in which gh, under another login, cannot read the issue."""
        self.gh(login="you", issues={})
        told = [text for _ in range(6) for text in self.next_try(86400)[0]]
        self.assertEqual(len(told), 1, told)
        return told[0]

    def test_the_question_is_found_and_the_answer_below_it_is_read(self):
        self.first_try(ASKS)
        self.finds_the_question("you")

    def test_a_note_that_came_later_does_not_deny_the_question(self):
        self.first_try(ASKS)
        self.ork("loop", "say", "L1", f"1. {ASKS['questions'][0]}")
        self.finds_the_question("me")

    def test_a_reason_is_found_after_a_killed_step_and_by_the_row_of_an_older_ork(self):
        self.first_try(REFUSAL, KILLS)
        there = [self.mine()]
        self.github("you", *there)
        self.assertEqual((self.next_try(), self.comments()), (([], "done"), there))
        self.sql(OLDER_ROW)
        self.github("me", *there)
        self.assertEqual((self.next_try(), self.comments()), (([], "done"), there))

    def test_a_copy_of_a_stranger_is_not_the_question(self):
        self.first_try(ASKS)
        self.github("you", self.mine("stranger"), ANSWER)
        self.refuses_the_copy()

    def test_the_issue_of_a_stranger_with_a_copy_is_not_that_of_the_question(self):
        self.first_try(ASKS, there=False)
        self.github("me", {"author": "stranger", "body": COPY}, {**ANSWER, "author": "stranger"}, author="stranger")
        self.refuses_the_copy()

    def test_a_comment_that_may_stand_there_is_not_denied_after_a_day(self):
        self.first_try(ASKS)
        text = self.after_a_day()
        self.assertIn(MAY_BE, text)
        self.assertIn("ork loop say L1", text)
        self.assertNotIn(COULD_NOT, text)

    def test_a_comment_that_ork_never_sent_is_not_said_to_be_there(self):
        self.first_try(ASKS, there=False)
        text = self.after_a_day()
        self.assertIn(COULD_NOT, text)
        self.assertNotIn(MAY_BE, text)


if __name__ == "__main__":
    unittest.main()
