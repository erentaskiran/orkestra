#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/answer.py: the owner answers the question of a brief round on the issue.
Run: python3 -I cli/tests/loop/test_answer.py -v"""
import contextlib
import getpass
import json
import os
import shutil
import socket
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import gate
from orkloop.forge import issues
from orkloop.loop import answer, comment, issue, post, store
from orkloop.state import core, schema


T = 1_800_000_000
TITLE, BODY = "x is not set", "Set x."
BEFORE = "Written before the question."
PARKED = ("brief", "parked", "question")
CLAIM = "Found by ork loop L9 (claim 3). It looks like this issue:\n\nx"
STEP = 601


def asks(*questions):
    return {"status": "question", "questions": list(questions)}


def by(author, body, **more):
    return {"author": author, "body": body, **more}


class AnswerOnIssue(harness.Land):
    def setUp(self):
        super().setUp()
        self.set_clock(T)

    def write_issue(self, *comments, **change):
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN", "comments": list(comments), **change}})

    def edit(self, **change):
        """Change fields of the issue on GitHub."""
        row = self.gh_json()["issues"]["7"]
        self.gh(issues={"7": {**row, **change}})

    def reply(self, *comments):
        self.edit(comments=[*self.comments(), *comments])

    def gh_json(self):
        return json.loads(harness.read_file(self.gh_state))

    def comments(self):
        return self.gh_json()["issues"]["7"]["comments"]

    def made_from_issue(self):
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", BODY, issues.digest(TITLE, BODY))
        self.write_issue()

    def stored(self):
        return self.sql("SELECT text, hash FROM issue_runs")[0]

    def rows(self):
        """(state, attempts, seconds until it is due) of each answer row."""
        with open(os.path.join(self.fake, "clock")) as f:
            now = float(f.read())
        return [(state, attempts, store.loop_epoch(at) - now)
                for state, attempts, at in self.sql("SELECT state, attempts, next_at FROM outbox WHERE kind='answer' ORDER BY id")]

    def states(self):
        return [state for state, _, _ in self.rows()]

    def told(self, *reasons):
        found = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return [p["text"] for p in found if p["reason"] in (reasons or (p["reason"],))]

    def calls_of_gh(self, fresh=True):
        """The first two words of each gh call since the last fresh look."""
        path = os.path.join(self.d, "gh-calls")
        found = [json.loads(line)[:2] for line in (harness.read_file(path) or "").splitlines()]
        if fresh:
            open(path, "w").close()
        return found

    @contextlib.contextmanager
    def inside(self):
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(getpass, "getuser", lambda: "nobodyhere"), \
                mock.patch.object(socket, "gethostname", lambda: "nohosthere.example"), \
                mock.patch.multiple(core, STATE=self.env["ORK_STATE"], GH=self.env["ORK_GH"],
                                    WT_ROOT=self.env["ORK_WORKTREES"], BRIEFS=self.env["ORK_BRIEFS"]), \
                contextlib.closing(schema.db()) as c:
            yield c

    def post_step(self, c, wait=0):
        """One post step for what is due wait seconds from now."""
        if wait:
            self.advance(wait)
        d = os.path.join(self.d, "post")
        os.makedirs(d, exist_ok=True)
        ids = [r["id"] for r in c.execute("SELECT id FROM outbox WHERE state='pending' AND kind<>'notify' AND next_at<=?",
                                          (post.clock(),))]
        with open(os.path.join(d, "rows.json"), "w") as f:
            json.dump(ids, f)
        post.claim(c, ids)
        c.commit()
        post.step_post(c, {"unit": {"dir": d}, "cfg": {**post.profile_cfg(c), "memory.sync_cmd": "unset"}})

    def park(self, result, reason="question"):
        """An accepted brief round with result, and L1 parked for it; its folder."""
        [(seq,)] = self.sql("SELECT MAX(seq) + 1 FROM loop_units WHERE loop=1")
        d = os.path.join(self.d, f"brief-{seq}")
        os.makedirs(d)
        with open(os.path.join(d, "out.json"), "w") as f:
            json.dump({"structured_output": result}, f)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, dir, outcome) VALUES(1, ?, 'round', 'brief', ?, 'ok')", seq, d)
        self.sql("UPDATE loops SET phase='brief', state='parked', park_reason=? WHERE id=1", reason)
        return d

    def ask(self, c, *comments, text=BODY, question="mk?", what="question"):
        """L1 parked with a new question, comments on the issue, and the post step that writes the comment of ork."""
        d = self.park(asks(question))
        self.sql("DELETE FROM outbox")
        self.sql("DELETE FROM events")
        self.sql("UPDATE issue_runs SET text=?", text)
        self.write_issue(*comments)
        comment.add(c, 1, what)
        c.commit()
        self.post_step(c)
        self.calls_of_gh()
        return d

    def waits(self):
        self.assertEqual((self.loop_row()[:3], self.states(), self.told()), (PARKED, ["pending"], []))

    def resumed(self):
        self.assertEqual((self.loop_row()[:2], self.states()), (("brief", "running"), ["done"]))

    def test_one_loop_goes_on_with_the_answers(self):
        self.scenario("brief", [{"out": harness.result(asks("mk-first?"))}, {"out": harness.result(asks("mk-second?"))}])
        self.preflight()
        self.made_from_issue()
        self.start(1, "start")
        self.drive()
        self.posts()
        self.assertEqual(self.loop_row()[:3], PARKED)
        self.assertEqual(self.rows(), [("pending", 0, 600)])
        self.reply(by("you", "mk-stranger"), by("me", "mk-one\nmk-line"), by("me", "mk-two"))
        self.calls_of_gh()
        self.advance(590)
        self.posts()
        self.assertEqual((self.calls_of_gh(), self.loop_row()[:3]), ([], PARKED))
        self.advance(11)
        self.posts()
        self.drive()
        self.assertEqual(self.events("auto-resumed"), [])
        [detail] = self.events("resumed")
        self.assertIn("brief", detail)
        self.assertIn("#7", detail)
        prompts = [harness.read_file(os.path.join(d, "prompt.txt"))
                   for (d,) in self.sql("SELECT dir FROM loop_units WHERE role='brief' ORDER BY seq")]
        self.assertEqual(len(prompts), 2)
        asked = prompts[1].partition("\n## REQUEST\n")[2].partition("\n## BRIEF\n")[0]
        for line in ("mk-one", "mk-line", "mk-two"):
            self.assertIn(f"\n| {line}\n", f"{asked}\n")
        self.assertNotIn("mk-stranger", prompts[1])
        [above] = [line for line in prompts[1].splitlines() if line.startswith("An earlier brief round")]
        for place in ("USER NOTES", "ORCHESTRATOR NOTES", "REQUEST"):
            self.assertIn(place, above)
        self.assertEqual(self.loop_row()[:3], PARKED)
        text, digest = self.stored()
        self.assertEqual(digest, issues.digest(TITLE, BODY))
        with self.inside() as c:
            self.assertEqual(issue._from_github(self.repo, "o/r", 7)[1], text)
            row = issue.run_of(c, "j", 1)
            self.assertIsNone(gate.issue_moved(self.repo, row))
        self.reply(by("me", "mk-late"))
        self.advance(7200)
        self.posts()
        self.assertEqual((self.loop_row()[:3], self.states(), self.stored()), (PARKED, ["done"], (text, digest)))
        with self.inside():
            for change in ({"title": "y"}, {"title": TITLE, "body": "y"}):
                self.edit(**change)
                self.assertIsNotNone(gate.issue_moved(self.repo, row))

    def test_what_makes_a_row_and_what_is_an_answer(self):
        self.started()
        self.made_from_issue()
        early = by("me", BEFORE, edits=["me"])
        with self.inside() as c:
            self.ask(c, early, by("you", "early stranger"))
            self.assertEqual(self.rows(), [("pending", 0, 600)])
            mark = self.comments()[-1]
            c.execute("DELETE FROM outbox")
            comment.add(c, 1, "question")
            c.commit()
            self.post_step(c)
            self.assertEqual((self.rows(), self.comments()[-1]), ([("pending", 0, 600)], mark))
            self.assertEqual(len(self.comments()), 3)
            for nothing in ([], [by("you", "stranger")], [by("app/bot", "bot")], [mark], [by("you", mark)], [by("me", CLAIM)]):
                with self.subTest(nothing=nothing):
                    self.edit(comments=[early, mark, *nothing])
                    self.post_step(c, STEP)
                    self.waits()
                    self.assertEqual(self.stored()[0], BODY)
            self.edit(comments=[early, by("you", "stranger"), mark, by("me", CLAIM), by("me", "Port 80."), mark, by("me", "Or 81.")])
            self.post_step(c, STEP)
            self.resumed()
            want = issue._from_github(self.repo, "o/r", 7)[1]
        self.assertEqual(self.stored()[0], want)
        for part in (BEFORE, CLAIM, "Port 80.", "Or 81."):
            self.assertEqual(want.count(f":\n{part}"), 1)
        self.assertNotIn(comment.MARK, want)
        self.assertNotIn("stranger", want)

    def test_no_row_without_a_question_comment(self):
        self.started()
        self.made_from_issue()
        with self.inside() as c:
            self.ask(c, question="is /home/somebody/notes right?")
            self.assertEqual((self.comments(), self.rows()), ([], []))
            self.ask(c, what="merged")
            self.assertEqual(self.rows(), [])
            self.park({"status": "no", "reason": "it works", "evidence": "a.txt:1"}, "not-for-a-loop")
            comment.add(c, 1, "no")
            c.commit()
            self.post_step(c)
        self.assertEqual((len(self.comments()), self.rows()), (1, []))

    def test_an_answer_that_the_text_holds_already_is_none(self):
        self.started()
        self.made_from_issue()
        with self.inside() as c:
            self.ask(c)
            self.reply(by("me", "Old answer."))
            old = issue._from_github(self.repo, "o/r", 7)[1]
            self.ask(c, *self.comments(), text=old)
            self.assertEqual(len(self.comments()), 2)
            self.post_step(c, STEP)
            self.waits()
            self.reply(by("me", "New answer."))
            self.post_step(c, STEP)
            self.resumed()
        self.assertEqual([self.stored()[0].count(x) for x in ("Old answer.", "New answer.")], [1, 1])

    def test_looks_without_an_answer_and_the_waits(self):
        self.started()
        self.made_from_issue()
        with self.inside() as c:
            self.ask(c)
            for _ in range(80):
                self.post_step(c, 600)
                self.assertEqual(self.rows(), [("pending", 0, 600)])
            self.assertEqual(self.calls_of_gh().count(["issue", "view"]), 80)
            self.waits()
            c.execute("UPDATE outbox SET attempts=5000 WHERE kind='answer'")
            post.claim(c, [r["id"] for r in c.execute("SELECT id FROM outbox WHERE kind='answer'")])
            c.commit()
        self.assertEqual(self.rows(), [("pending", 5001, 3600)])
        for kind in ("answer", "comment", "sync", "notify"):
            self.assertEqual([post.retry_s(kind, n) for n in range(1, 6)], [60, 120, 240, 480, 960])
        for n in (6, 60, 5000):
            self.assertTrue(960 < post.retry_s("answer", n) <= 3600)
        self.assertEqual([post.retry_s("notify", n) for n in (6, 149, 150, 5000)], [1800, 1800, 86400, 86400])

    def test_text_resume_and_row_are_one_transaction(self):
        self.started()
        self.made_from_issue()
        with self.inside() as c:
            self.ask(c)
            self.reply(by("me", "Port 80."))
            before = self.loop_row(), self.stored()
            with mock.patch.object(core, "event", side_effect=RuntimeError("cut")), self.assertRaises(RuntimeError):
                self.post_step(c, STEP)
            c.rollback()
            self.assertEqual((self.loop_row(), self.stored()), before)
            self.assertEqual(self.states(), ["pending"])
            self.sql("UPDATE loops SET total_rounds=18")
            self.post_step(c, STEP)
            self.resumed()
            text = self.stored()[0]
            [detail] = self.events("resumed")
            self.assertRegex(detail, r"loop\.max_total_rounds \d+ -> 19\Z")
            self.sql("UPDATE loops SET state='parked', park_reason='question'")
            self.sql("UPDATE outbox SET state='pending' WHERE kind='answer'")
            self.sql("UPDATE issue_runs SET text=?", BODY)
            self.post_step(c, STEP)
            self.resumed()
            self.assertEqual(self.stored()[0], text)
            real = issues.read
            for change in ("state='cancelled'", "state='running', park_reason=NULL"):
                with self.subTest(change=change):
                    self.ask(c)
                    self.reply(by("me", "Port 80."))

                    def moved(*args):
                        got = real(*args)
                        self.sql(f"UPDATE loops SET {change}")
                        return got

                    with mock.patch.object(issues, "read", moved):
                        self.post_step(c, STEP)
                    self.assertEqual((self.states(), self.stored()[0], self.events("resumed")), (["done"], BODY, []))
                    self.assertEqual(self.loop_row()[1], change.split("'")[1])

    def test_a_loop_that_does_not_wait_for_the_question_asks_nothing(self):
        self.started()
        self.made_from_issue()
        moves = {"resumed": lambda d: self.sql("UPDATE loops SET state='running', park_reason=NULL"),
                 "cancelled": lambda d: self.sql("UPDATE loops SET state='cancelled'"),
                 "parked": lambda d: self.sql("UPDATE loops SET park_reason='loop-error'"),
                 "second question": lambda d: self.park(asks("mk-other?")),
                 "same question again": lambda d: self.park(asks("mk?")), "gone": shutil.rmtree}
        with self.inside() as c:
            for name, move in moves.items():
                for hook in (False, True):
                    with self.subTest(name=name, hook=hook):
                        d = self.ask(c)
                        self.reply(by("me", "Port 80."))
                        move(d)
                        loop = self.loop_row()
                        if hook:
                            row = c.execute("SELECT * FROM outbox WHERE kind='answer'").fetchone()
                            post.row_failed(c, row, "no answer", 5)
                            c.commit()
                        else:
                            self.post_step(c, STEP)
                        self.assertEqual((self.calls_of_gh(), self.states(), self.told()), ([], ["done"], []))
                        self.assertEqual((self.loop_row(), self.stored()[0]), (loop, BODY))
            self.ask(c)
            self.reply(by("me", "Port 80."))
            flag = os.path.join(self.state_dir, "loops", "drain")
            os.makedirs(os.path.dirname(flag), exist_ok=True)
            open(flag, "w").close()
            for _ in range(7):
                self.post_step(c, STEP)
            self.assertEqual((self.calls_of_gh(), self.rows()), ([], [("pending", 0, 600)]))
            self.waits()
            os.remove(flag)
            self.post_step(c, STEP)
            self.resumed()

    def test_the_look_ends_with_one_notification(self):
        self.started()
        self.made_from_issue()
        reply = by("me", "Port 80.")
        ends = {"closed": lambda: self.edit(state="CLOSED"), "body": lambda: self.edit(body="Set y."),
                "title": lambda: self.edit(title="y"), "question gone": lambda: self.edit(comments=[reply]),
                "edited": lambda: self.edit(comments=[self.comments()[0], {**reply, "edits": ["you"]}]),
                "renamed by another": lambda: self.edit(renames=["you"]),
                "early comment edited": lambda: self.edit(comments=[by("me", "x", edits=[None]), self.comments()[0]])}
        real = issues.read
        with self.inside() as c:
            for name, end in ends.items():
                with self.subTest(name=name):
                    self.ask(c)
                    self.reply(reply)
                    end()
                    for _ in range(3):
                        self.post_step(c, STEP)
                    [text] = self.told()
                    self.assertEqual(self.told("answer-ended"), [text])
                    for part in ("L1", "#7", "ork loop say L1", "ork loop resume L1"):
                        self.assertIn(part, text)
                    self.assertEqual((self.loop_row()[:3], self.states(), self.stored()[0]), (PARKED, ["done"], BODY))
            self.ask(c)
            self.reply(reply)

            def edited_after(*args):
                got = real(*args)
                self.edit(comments=[self.comments()[0], {**reply, "edits": ["you"]}])
                return got

            with mock.patch.object(issues, "read", edited_after):
                self.post_step(c, STEP)
            self.assertEqual((self.loop_row()[:3], len(self.told("answer-ended"))), (PARKED, 1))

    def test_an_issue_that_cannot_be_read(self):
        self.started()
        self.made_from_issue()
        silent = mock.patch.object(issues, "read", side_effect=core.Failed("GitHub did not answer"))
        with self.inside() as c:
            self.ask(c)
            quiet = issues.read(self.repo, "o/r", 7)

            def pass_time(seconds):
                end = store.loop_clock() + seconds
                while store.loop_clock() < end:
                    [(_, _, wait)] = self.rows()
                    self.assertLessEqual(wait, 3600)
                    self.post_step(c, max(1, wait))

            with mock.patch.object(issues, "read", return_value=quiet), mock.patch.object(issues, "editors", return_value=[]):
                pass_time(86400)
            with silent:
                tried = []
                for _ in range(5):
                    [(_, _, wait)] = self.rows()
                    tried.append(wait)
                    self.post_step(c, wait)
                self.assertEqual(tried, [600, 60, 120, 240, 480])
                pass_time(7200 - 900)
                self.waits()
                pass_time(5 * 86400)
            self.assertEqual((len(self.told()), len(self.told("answer-unread"))), (1, 1))
            for part in ("L1", "#7", "ork loop resume L1"):
                self.assertIn(part, self.told()[0])
            self.assertEqual((self.loop_row()[:3], self.states()), (PARKED, ["pending"]))
            self.post_step(c, 3600)
            self.assertEqual(self.rows(), [("pending", 0, 600)])
            with silent:
                pass_time(2 * 86400)
            self.assertEqual(len(self.told("answer-unread")), 2)
            self.gh(issues={})
            self.post_step(c, 3600)
            self.assertEqual((self.loop_row()[:3], self.states()), (PARKED, ["pending"]))
            self.write_issue(*[x["body"] for x in quiet["comments"]], by("me", "Port 80."))
            self.post_step(c, 3600)
            self.resumed()

    def test_a_deleted_account_answers_nothing(self):
        self.started()
        self.made_from_issue()
        with self.inside() as c:
            self.ask(c)
            self.reply(by("me", "Port 80."))
            real = issues.read(self.repo, "o/r", 7)
            nobody = [{**x, "author": ""} for x in real["comments"]]
            for change in ({"comments": nobody}, {"comments": nobody, "author": ""}, {"author": ""}):
                self.ask(c)
                with self.subTest(change=change), mock.patch.object(issues, "read", return_value={**real, **change}):
                    self.no_question(c)

    def no_question(self, c):
        """Three post steps end the look with one notification, and nothing is taken as an answer."""
        for _ in range(3):
            self.post_step(c, STEP)
        self.assertEqual((self.loop_row()[:3], self.states(), self.stored()[0]), (PARKED, ["done"], BODY))
        [text] = self.told()
        self.assertEqual(self.told("answer-ended"), [text])
        self.assertIn("ork's question is gone", text)

    def test_a_mark_of_a_stranger_is_not_the_question(self):
        self.started()
        self.made_from_issue()
        old, new = by("me", BEFORE), by("me", "Port 80.")
        with self.inside() as c:
            for stranger in ("you", ""):
                with self.subTest(stranger=stranger):
                    self.ask(c)
                    [mark] = self.comments()
                    copy = by(stranger, mark)
                    self.edit(comments=[copy, old, mark])
                    self.post_step(c, STEP)
                    self.waits()
                    self.assertEqual(self.stored()[0], BODY)
                    self.reply(new)
                    self.post_step(c, STEP)
                    self.resumed()
                    self.ask(c)
                    self.edit(comments=[copy, new])
                    self.no_question(c)

    def test_the_kind_is_known_to_the_post_step(self):
        self.assertIs(post.OUTBOX_KINDS["answer"], answer.look)
        self.assertIs(post.OUTBOX_FAILED["answer"], answer.failed)


if __name__ == "__main__":
    unittest.main()
