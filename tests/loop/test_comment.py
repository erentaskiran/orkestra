#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/comment.py.
Run: python3 -I tests/loop/test_comment.py -v"""
import contextlib
import getpass
import io
import json
import os
import re
import socket
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.forge import issues, pull
from orkloop.loop import comment, issue, post
from orkloop.round import inputs
from orkloop.state import core, schema
from orkloop.step import briefing, pullrequest


URL = "https://github.com/o/r.git"
TITLE, BODY = "Connection refused", "Set x."
MARK = "<!-- ork:merged 1 -->"
PROVEN = "failed before the change and passes now"
TOKEN = "ghp_" + "a1" * 15
ZERO = "\N{ZERO WIDTH SPACE}"


class CommentOnIssue(harness.Land):
    def issue(self, **change):
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN", "comments": [], **change}})

    def gh_json(self):
        return json.loads(harness.read_file(self.gh_state))

    def comments(self):
        return self.gh_json()["issues"]["7"]["comments"]

    def wrote(self):
        return [a for a in self.gh_json().get("issue_log", []) if a[:2] == ["issue", "comment"]]

    def rows(self):
        return self.sql("SELECT state, attempts FROM outbox WHERE kind='comment'")

    def told(self, reason):
        found = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return [p["text"] for p in found if p["reason"] == reason]

    @contextlib.contextmanager
    def inside(self, user="nobodyhere", host="nohosthere.example"):
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(getpass, "getuser", lambda: user), \
                mock.patch.object(socket, "gethostname", lambda: host), \
                mock.patch.multiple(core, STATE=self.env["ORK_STATE"], GH=self.env["ORK_GH"],
                                    WT_ROOT=self.env["ORK_WORKTREES"], BRIEFS=self.env["ORK_BRIEFS"]), \
                contextlib.closing(schema.db()) as c:
            yield c

    def scene(self):
        """L1 of a task made from issue #7, its attempt with PR #1 and a commit that holds the word zebrafish."""
        _, wt = self.started()[:2]
        with open(os.path.join(wt, "words.txt"), "w") as f:
            f.write("A zebrafish swims.\n")
        harness.run("git", "-C", wt, "add", "words.txt")
        harness.run("git", "-C", wt, "commit", "-qm", "words")
        self.head = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.sql("UPDATE attempts SET pr=1, head=?", self.head)
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", BODY, issues.digest(TITLE, BODY))
        self.issue()

    def queue(self, c):
        comment.add(c, 1, "merged")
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

    def say(self, words, accept=None, problems=(), head=None, **names):
        """A new comment row for an ACCEPT of words that the two reports prove, and one post step."""
        self.sql("DELETE FROM outbox")
        self.issue()
        self.sql("UPDATE tasks SET accept=?", words)
        seen = {"accept": words if accept is None else accept}
        last = {"problems": list(problems), "head": head or self.head}
        with self.inside(**names) as c, mock.patch.object(briefing, "report", lambda c, lid: seen), \
                mock.patch.object(inputs, "last_verify", lambda c, lid: last):
            self.queue(c)
            self.post_step(c)

    def block(self):
        """(the fence, what stands in it) of the one comment."""
        [body] = self.comments()
        found = re.search(r"\n\n(`{3,})\n(.*)\n\1\Z", body, re.DOTALL)
        return found.group(1), found.group(2)

    def test_a_whole_loop_writes_one_comment_at_the_merge(self):
        harness.run("git", "-C", self.repo, "config", "remote.origin.url", URL)
        harness.run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", URL)
        self.issue()
        self.preflight()
        for kv in ("loop.acceptance=off", "loop.trial_suite=ci", "loop.ci.expect=CI"):
            self.ork("plan-set", "j", "--loop", kv)
        env, connect, opened = self.env, schema.db, []

        def db():
            opened.append(connect())
            return opened[-1]

        before = os.getcwd()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.multiple(core, STATE=env["ORK_STATE"], GH=env["ORK_GH"], WT_ROOT=env["ORK_WORKTREES"],
                                    BRIEFS=env["ORK_BRIEFS"]), mock.patch.object(schema, "db", db):
            os.chdir(self.repo)
            try:
                self.assertIn(cli.main(["issue", "7"]), (0, None))
            finally:
                os.chdir(before)
                for c in opened:
                    c.close()
        self.scenario("brief", [harness.brief_round()])
        self.scenario("contract", [{"out": harness.result(harness.FLOW_CONTRACT)}])
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [harness.review("pass")])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.advance(70)
        self.drive()
        self.assertEqual(self.loop_row()[1], "done")
        self.posts()
        [body] = self.comments()
        self.assertTrue(body.startswith(f"{MARK}\n"), body)
        self.assertIn("#1", body)
        self.assertIn(PROVEN, body)
        self.assertEqual(self.block()[1], harness.BRIEF["accept"])
        self.assertEqual([x[0] for x in self.rows()], ["done"])
        with self.inside() as c:
            loop = c.execute("SELECT * FROM loops WHERE id=1").fetchone()
            pullrequest._merged(c, loop, core.get_attempt(c, loop["attempt"]), "PR #1 merged")
            self.assertEqual(len(self.rows()), 1)
            c.execute("DELETE FROM outbox")
            c.execute("DELETE FROM issue_runs")
            self.queue(c)
        self.assertEqual(self.rows(), [])

    def test_a_lost_answer_and_a_restored_database_write_no_second_comment(self):
        self.scene()
        real = pull.gh

        def lost(*args, **kwargs):
            real(*args, **kwargs)
            return 1, "connection lost"

        with self.inside() as c:
            self.queue(c)
            with mock.patch.object(pull, "gh", lost):
                self.post_step(c)
            self.assertEqual((self.rows(), len(self.comments())), ([("pending", 1)], 1))
            self.advance(70)
            self.post_step(c)
            self.assertEqual((self.rows(), len(self.comments())), ([("done", 2)], 1))
            c.execute("DELETE FROM outbox")
            post.outbox_add(c, "render", 1, {"what": "dossier"})
            self.queue(c)
            self.post_step(c)
        self.assertEqual((self.rows(), len(self.comments()), len(self.wrote())), ([("done", 1)], 1, 1))

    def test_comments_that_cannot_be_read_write_nothing(self):
        self.scene()
        with self.inside() as c, mock.patch.object(issues, "read", side_effect=core.Failed("no answer")):
            self.queue(c)
            self.post_step(c)
        self.assertEqual((self.rows(), self.wrote()), ([("pending", 1)], []))

    def test_a_login_that_cannot_be_read_is_tried_again(self):
        self.scene()
        with self.inside() as c:
            self.queue(c)
            with mock.patch.object(issues, "login", side_effect=core.Failed("no answer")):
                self.post_step(c)
            self.assertEqual((self.rows(), self.wrote(), self.told("comment-other-issue")), ([("pending", 1)], [], []))
            self.advance(70)
            self.post_step(c)
        self.assertEqual((self.rows(), len(self.comments())), ([("done", 2)], 1))

    def three_steps(self, login, **change):
        """How many comments ork writes in three post steps on the issue with change, while gh works as login."""
        self.sql("DELETE FROM outbox")
        self.issue(**change)
        self.gh(login=login, issue_log=[])
        with self.inside() as c:
            self.queue(c)
            for _ in range(3):
                self.post_step(c)
                self.advance(70)
        self.assertEqual(self.rows(), [("done", 1)])
        return len(self.wrote())

    def test_only_a_comment_of_gh_counts_as_the_own_one(self):
        self.scene()
        for login, stranger in (("me", "you"), ("you", "me")):
            for author, count in ((stranger, 1), ("", 1), (login, 0)):
                with self.subTest(login=login, author=author):
                    self.assertEqual(self.three_steps(login, comments=[{"author": author, "body": f"{MARK}\nmk"}]), count)
                    self.assertEqual(self.told("comment-other-issue"), [])

    def test_another_issue_under_the_number_gets_no_comment(self):
        self.scene()
        for login, author, named in (("me", "stranger", "stranger"), ("stranger", "me", "me"), ("me", "", "a deleted account")):
            with self.subTest(login=login, author=author):
                self.assertEqual(self.three_steps(login, author=author), 0)
                [text] = self.told("comment-other-issue")
                for part in ("L1 j T1:", "issue #7 of o/r", f"author is {named} ", f"gh works as {login}"):
                    self.assertIn(part, text)
                self.assertEqual(self.sql("SELECT kind FROM outbox ORDER BY kind"), [("comment",), ("notify",)])
        for change in ({"title": "Another title"}, {"body": "Another text."}, {"url": "https://github.com/o/new/issues/7"}):
            with self.subTest(change=change):
                self.assertEqual(self.three_steps("me", **change), 1)
                self.assertEqual(self.told("comment-other-issue"), [])

    def test_a_deleted_issue_is_tried_for_a_day(self):
        self.scene()
        self.gh(issues={})
        loop = self.loop_row()
        with self.inside() as c:
            self.queue(c)
            for wait in (0, 61, 121, 241, 481):
                self.advance(wait)
                self.post_step(c)
            self.assertEqual(self.rows(), [("pending", 5)])
            self.advance(3500)
            self.post_step(c)
            self.assertEqual(self.rows(), [("pending", 5)])
            self.advance(101)
            self.post_step(c)
            self.assertEqual(self.rows(), [("pending", 6)])
            self.assertEqual(self.sql("SELECT COUNT(*) FROM outbox WHERE kind='notify'"), [(0,)])
            self.advance(86400)
            self.post_step(c)
            self.advance(86400)
            self.post_step(c)
        self.assertEqual(self.rows(), [("failed", 7)])
        [text] = self.told("comment-failed")
        self.assertIn("L1 j T1", text)
        self.assertIn("issue #7", text)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM outbox WHERE kind='notify'"), [(1,)])
        self.assertEqual(self.loop_row(), loop)

    def test_words_stay_inside_their_fence(self):
        self.scene()
        for run in (3, 5):
            words = f"a {'`' * run} b\r\nc\rd\0e{ZERO}f @someone\nfixes #3"
            self.say(words)
            fence, inside = self.block()
            self.assertEqual(len(fence), run + 1)
            self.assertEqual(inside, f"a {'`' * run} b\nc\ndef @someone\nfixes #3")
            self.assertNotRegex(self.comments()[0], "[\r\0]")

    def test_long_words_are_cut(self):
        self.scene()
        self.say("x" * 2200)
        self.assertEqual(self.block()[1], "x" * 2200)
        self.say("x" * 2201)
        self.assertEqual(self.block()[1], "x" * 2200 + "\n[cut after 2200 characters]")

    def test_a_private_value_is_not_written(self):
        self.scene()
        cases = (
            (f"run {TOKEN}", TOKEN, "token"),
            (f"run {TOKEN[:8]}{ZERO}{TOKEN[8:]}", TOKEN[8:], "token"),
            (f"{'x ' * 990}{TOKEN}", TOKEN, "token"),
            ("cat /home/somebody/notes", "somebody", "path"),
            ("su Walrus -c true", "walrus", "user name"),
            ("ssh Otterbox.Lan true", "otterbox", "host name"),
            ("ping OTTERBOX", "otterbox", "host name"),
            ("mail a.person@example.org", "a.person", "mail address"),
        )
        for words, value, kind in cases:
            with self.subTest(words=words[-40:]):
                self.say(words, user="walrus", host="otterbox.lan")
                self.assertEqual((self.comments(), self.wrote(), self.rows()), ([], [], [("done", 1)]))
                [text] = self.told("comment-private")
                self.assertIn("L1 j T1", text)
                self.assertIn("issue #7", text)
                self.assertIn(kind, text)
                self.assertNotIn(value, text.casefold())

    def test_a_name_that_the_merged_files_hold_is_not_private(self):
        self.scene()
        self.say("grep zebrafish words.txt", user="zebrafish")
        self.assertEqual(len(self.comments()), 1)
        self.say("grep quagga words.txt", user="quagga")
        self.assertEqual(self.comments(), [])
        self.say("run abc", user="abc")
        self.assertEqual(len(self.comments()), 1)
        with mock.patch.object(core, "sh", return_value=(128, "")):
            self.assertFalse(comment._in_files(self.repo, self.head, "zebrafish"))

    def test_the_words_about_the_test_need_both_reports(self):
        self.scene()
        self.sql("UPDATE tasks SET accept='make check'")
        fit = {"accept": "make check"}, {"problems": [], "head": self.head}
        cases = ((None, fit[1]), (fit[0], None), ({"accept": "true"}, fit[1]),
                 (fit[0], {"problems": ["red"], "head": self.head}), (fit[0], {"problems": [], "head": "b" * 40}))
        with self.inside() as c:
            loop = c.execute("SELECT * FROM loops WHERE id=1").fetchone()
            for seen, last in (fit, *cases):
                with mock.patch.object(briefing, "report", lambda c, lid: seen), \
                        mock.patch.object(inputs, "last_verify", lambda c, lid: last):
                    key, said, words = comment.TEXTS["merged"](c, loop)
                proven = (seen, last) == fit
                self.assertEqual((key, PROVEN in said, words), ("merged 1", proven, "make check" if proven else ""))
                self.assertIn("#1", said)

    def test_ork_issue_leaves_out_its_own_comment(self):
        mine = f"{MARK}\nork merged #1 for this issue."
        self.issue(comments=[{"author": "me", "body": mine}, {"author": "me", "body": "More."},
                             {"author": "you", "body": mine}])
        with self.inside():
            _, text, others = issue._from_github(self.repo, "o/r", 7)
        self.assertNotIn("<!-- ork:", text)
        self.assertRegex(text, rf"\A{re.escape(BODY)}\n\nComment of [^\n]+:\nMore\.\Z")
        self.assertEqual(others, 1)


if __name__ == "__main__":
    unittest.main()
