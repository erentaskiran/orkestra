#!/usr/bin/env python3
"""Tests for the comments that ork writes for a brief round with a question or a no.
Run: python3 -I cli/tests/loop/test_comment_brief.py -v"""
import contextlib
import getpass
import json
import os
import re
import shutil
import socket
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.brief import render
from orkloop.forge import issues, pull
from orkloop.loop import comment, listing, post
from orkloop.state import core, schema


TITLE, BODY = "x is not set", "Set x."
ASKS = ("ork has questions about this issue. To its author: please answer them in one comment on this issue; ork reads it "
        "within about ten minutes and goes on:")
NO = "ork does not work on this issue and leaves it open. Its reason and evidence:"
HOME = "/home/somebody/notes"


def asks(*questions):
    return {"status": "question", "questions": list(questions)}


REFUSAL = {"status": "no", "reason": "mk-reason: it works", "evidence": "mk-evidence: a.txt:1"}


class CommentOfBrief(harness.Land):
    def issue(self):
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN", "comments": []}})

    def gh_json(self):
        return json.loads(harness.read_file(self.gh_state))

    def comments(self):
        return self.gh_json()["issues"]["7"]["comments"]

    def rows(self):
        return self.sql("SELECT state FROM outbox WHERE kind='comment'")

    def told(self, reason):
        found = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return [p["text"] for p in found if p["reason"] == reason]

    def made_from_issue(self):
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", BODY, issues.digest(TITLE, BODY))
        self.issue()

    def from_issue(self, briefs):
        self.scenario("brief", briefs)
        self.preflight()
        self.made_from_issue()
        self.start(1, "start")

    def go(self):
        self.drive()
        self.posts()

    def parked(self):
        return self.loop_row()[:3]

    def block(self, body):
        found = re.fullmatch(r"<!-- ork:(?P<key>[^>]+) -->\n(?P<said>[^\n]+)\n\n(?P<fence>`{3,})\n(?P<words>.*)\n(?P=fence)",
                             body, re.DOTALL)
        self.assertIsNotNone(found, body)
        return found

    def test_one_loop_writes_one_question_comment_and_one_no_comment(self):
        self.from_issue([{"out": harness.result(asks("mk-first?", "mk-second?"))},
                         {"out": harness.result(asks("mk-third?"))}, {"out": harness.result(REFUSAL)}])
        self.go()
        self.assertEqual(self.parked(), ("brief", "parked", "question"))
        [body] = self.comments()
        found = self.block(body)
        self.assertRegex(found["key"], r"\Aquestion [0-9a-f]{12}\Z")
        self.assertEqual((found["said"], found["words"]), (ASKS, "1. mk-first?\n2. mk-second?"))
        self.ork("loop", "resume", "L1")
        self.go()
        self.assertEqual(self.parked(), ("brief", "parked", "question"))
        self.assertEqual(self.comments(), [body])
        self.ork("loop", "resume", "L1")
        self.go()
        self.assertEqual(self.parked(), ("brief", "parked", "not-for-a-loop"))
        [first, second] = self.comments()
        self.assertEqual(first, body)
        found = self.block(second)
        self.assertRegex(found["key"], r"\Ano [0-9a-f]{12}\Z")
        self.assertEqual((found["said"], found["words"]),
                         (NO, "Reason: mk-reason: it works\nEvidence: mk-evidence: a.txt:1"))
        self.assertEqual(self.gh_json()["issues"]["7"]["state"], "OPEN")
        calls = {tuple(a[:2]) for a in self.gh_json()["issue_log"] if a[0] == "issue"}
        self.assertEqual(calls, {("issue", "view"), ("issue", "comment")})

    def test_a_held_back_question_still_parks_and_the_contract_asks_without_a_comment(self):
        self.scenario("contract", [{"out": harness.result({**asks("mk-contract?"), "criteria": [], "deps": []})}])
        self.from_issue([{"out": harness.result(asks(f"is {HOME} right?"))}, harness.brief_round()])
        self.go()
        self.assertEqual(self.parked(), ("brief", "parked", "question"))
        self.assertEqual((self.comments(), self.rows()), ([], [("done",)]))
        self.assertEqual(len(self.told("question")), 1)
        self.assertEqual(len(self.told("comment-private")), 1)
        self.sql("DELETE FROM outbox WHERE kind='comment'")
        self.ork("loop", "resume", "L1")
        self.go()
        self.assertEqual(self.parked(), ("contract", "parked", "question"))
        self.assertEqual((self.comments(), self.rows()), ([], []))

    def scene(self):
        """L1 of a task from issue #7 after its start step; its base commit holds the word zebrafish."""
        with open(os.path.join(self.repo, "words.txt"), "w") as f:
            f.write("A zebrafish swims.\n")
        harness.run("git", "-C", self.repo, "add", "words.txt")
        harness.run("git", "-C", self.repo, "commit", "-qm", "words")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "HEAD")
        self.started()
        self.made_from_issue()

    def park(self, result, reason=None):
        """An accepted brief round with result, and L1 parked for it."""
        [(seq,)] = self.sql("SELECT MAX(seq) + 1 FROM loop_units WHERE loop=1")
        d = os.path.join(self.d, f"brief-{seq}")
        os.makedirs(d)
        with open(os.path.join(d, "out.json"), "w") as f:
            json.dump({"structured_output": result}, f)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, dir, outcome) VALUES(1, ?, 'round', 'brief', ?, 'ok')", seq, d)
        reason = reason or ("question" if result["status"] == "question" else "not-for-a-loop")
        self.sql("UPDATE loops SET phase='brief', state='parked', park_reason=? WHERE id=1", reason)
        return d

    @contextlib.contextmanager
    def inside(self, user="nobodyhere"):
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(getpass, "getuser", lambda: user), \
                mock.patch.object(socket, "gethostname", lambda: "nohosthere.example"), \
                mock.patch.multiple(core, STATE=self.env["ORK_STATE"], GH=self.env["ORK_GH"],
                                    WT_ROOT=self.env["ORK_WORKTREES"], BRIEFS=self.env["ORK_BRIEFS"]), \
                contextlib.closing(schema.db()) as c:
            yield c

    def queue(self, c, what):
        comment.add(c, 1, what)
        c.commit()

    def post_step(self, c):
        d = os.path.join(self.d, "post")
        os.makedirs(d, exist_ok=True)
        ids = [r["id"] for r in c.execute("SELECT id FROM outbox WHERE state='pending' AND next_at<=?", (post.clock(),))]
        with open(os.path.join(d, "rows.json"), "w") as f:
            json.dump(ids, f)
        post.claim(c, ids)
        c.commit()
        post.step_post(c, {"unit": {"dir": d}, "cfg": post.profile_cfg(c)})

    def say(self, what="question", user="nobodyhere"):
        """A new comment row on an issue without comments, and one post step."""
        self.sql("DELETE FROM outbox")
        self.issue()
        with self.inside(user) as c:
            self.queue(c, what)
            self.post_step(c)
        self.assertEqual(self.rows(), [("done",)])
        return self.comments()

    def text(self, what):
        with self.inside() as c:
            return comment.TEXTS[what](c, c.execute("SELECT * FROM loops WHERE id=1").fetchone())

    def test_nothing_is_written_when_the_loop_has_moved_or_the_round_is_gone(self):
        self.scene()
        for what, result, other in (("question", asks("mk?"), "not-for-a-loop"), ("no", REFUSAL, "question")):
            for change in ("state='running'", "state='cancelled'", f"park_reason='{other}'", "phase='contract'", None):
                with self.subTest(what=what, change=change):
                    d = self.park(result)
                    self.sql("DELETE FROM outbox")
                    self.issue()
                    with self.inside() as c:
                        self.queue(c, what)
                        if change:
                            self.sql(f"UPDATE loops SET {change} WHERE id=1")
                        else:
                            shutil.rmtree(d)
                        self.assertIsNone(comment.TEXTS[what](c, c.execute("SELECT * FROM loops WHERE id=1").fetchone()))
                        self.post_step(c)
                    self.assertEqual((self.comments(), self.rows()), ([], [("done",)]))

    def test_the_key_holds_the_words_and_a_second_try_writes_no_second_comment(self):
        self.scene()
        self.park(asks("mk-one?"))
        key, said, words = self.text("question")
        self.assertEqual((said, words), (ASKS, "1. mk-one?"))
        self.park(asks("mk-one?"))
        self.assertEqual(self.text("question")[0], key)
        real = pull.gh

        def lost(*args, **kwargs):
            real(*args, **kwargs)
            return 1, "connection lost"

        with self.inside() as c:
            self.queue(c, "question")
            with mock.patch.object(pull, "gh", lost):
                self.post_step(c)
            self.assertEqual((self.rows(), len(self.comments())), ([("pending",)], 1))
            self.advance(70)
            self.post_step(c)
            self.assertEqual((self.rows(), len(self.comments())), ([("done",)], 1))
            c.execute("DELETE FROM outbox")
            self.queue(c, "question")
            self.post_step(c)
            self.assertEqual((self.rows(), len(self.comments())), ([("done",)], 1))
            self.park(asks("mk-two?"))
            self.assertNotEqual(self.text("question")[0], key)
            c.execute("DELETE FROM outbox")
            self.queue(c, "question")
            self.post_step(c)
        self.assertEqual(len(self.comments()), 2)

    def test_three_long_questions_stand_uncut_and_four_are_invalid(self):
        self.scene()
        long = [letter * 700 for letter in "abc"]
        self.park(asks(*long))
        [body] = self.say()
        self.assertEqual(self.block(body)["words"], f"1. {long[0]}\n2. {long[1]}\n3. {long[2]}")
        for n in (1, 2, 3):
            self.assertEqual(render.result_errors(asks(*["q?"] * n)), [])
        errors = render.result_errors(asks(*["q?"] * 4))
        self.assertTrue(any("questions" in e for e in errors), errors)

    def test_a_name_is_looked_up_in_the_base_while_there_is_no_head(self):
        self.scene()
        self.assertEqual(self.sql("SELECT head FROM attempts"), [(None,)])
        self.park(asks("grep zebrafish words.txt?"))
        self.assertEqual(len(self.say(user="zebrafish")), 1)
        self.park(asks("grep quagga words.txt?"))
        self.assertEqual(self.say(user="quagga"), [])
        self.assertIn("the user name", self.told("comment-private")[0])

    def test_the_title_and_memory_are_written_and_notes_are_not(self):
        self.scene()
        title, lesson = "a title that the issue shows", "a lesson from project memory"
        noted, ordered = "the user wrote this note", "the orchestrator wrote this"
        self.sql("UPDATE tasks SET title=?", title)
        with self.inside() as c:
            project = listing.project_name(c, "j")[0]
            post.dossier_add(c, 1, post.USER_SECTION, post.USER, noted)
            post.dossier_add(c, 1, post.USER_SECTION, post.ORCHESTRATOR, ordered)
            c.commit()
        self.sql("INSERT INTO memory_entries(project, file, loop, text, state) VALUES(?, 'lessons', 1, ?, 'accepted')",
                 project, lesson)
        for quoted in (title, lesson):
            with self.subTest(quoted=quoted):
                self.park(asks(f"is {quoted} right?"))
                self.assertEqual(len(self.say()), 1)
        for quoted in (noted, ordered):
            with self.subTest(quoted=quoted):
                self.park(asks(f"is {quoted} right?"))
                self.assertEqual(self.say(), [])
                [text] = self.told("comment-private")
                self.assertIn("a line of a note to this loop", text)

    def test_a_merge_without_a_pull_request_writes_nothing(self):
        self.scene()
        self.assertEqual(self.sql("SELECT pr FROM attempts"), [(None,)])
        self.assertIsNone(self.text("merged"))
        self.assertEqual(self.say("merged"), [])

    def test_markup_stays_inside_the_fence(self):
        self.scene()
        question = "is ````` @someone https://example.org/x fixes #3 meant?"
        self.park(asks(question))
        [body] = self.say()
        found = self.block(body)
        self.assertEqual((len(found["fence"]), found["words"], found["said"]), (6, f"1. {question}", ASKS))


if __name__ == "__main__":
    unittest.main()
