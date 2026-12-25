#!/usr/bin/env python3
"""Tests for ork issue: who edited the issue, and one repository under two names.
Run: python3 -I cli/tests/loop/test_issue_own.py -v"""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.forge import issues
from orkloop.state import core, schema


TITLE, BODY = "Connection refused", "Keep the last line."
OLD, NOW = "https://github.com/o/oldname.git", "https://github.com/o/r.git"
OTHER = "https://github.com/o/other.git"
ADDRESS = "https://github.com/O/R/issues/7"


class Issue638(harness.Land):
    def setUp(self):
        super().setUp()
        self.origin_of(self.repo, NOW)
        self.reach_only_the_double(self.repo)
        self.issue()

    def reach_only_the_double(self, repo):
        """Every address on github.com leads to the bare repository of the test."""
        for url in (OLD, NOW, OTHER):
            harness.run("git", "-C", repo, "config", "--add", f"url.{self.origin}.insteadOf", url)

    origin_of = staticmethod(lambda repo, url: harness.run("git", "-C", repo, "config", "remote.origin.url", url))

    def issue(self, **change):
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN", **change}})

    def run_ork(self, *argv, cwd=None):
        """(exit code, stdout, stderr) of cli.main in this process, started in cwd."""
        out, err, before = io.StringIO(), io.StringIO(), os.getcwd()
        env, connect, opened = self.env, schema.db, []

        def db():
            opened.append(connect())
            return opened[-1]

        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.multiple(core, STATE=env["ORK_STATE"], GH=env["ORK_GH"], WT_ROOT=env["ORK_WORKTREES"],
                                    BRIEFS=env["ORK_BRIEFS"]), mock.patch.object(schema, "db", db):
            os.chdir(cwd or self.repo)
            try:
                code = cli.main(list(argv))
            except SystemExit as e:
                code = e.code
            finally:
                os.chdir(before)
                for c in opened:
                    c.close()
        return code, out.getvalue(), err.getvalue()

    def refused(self, *words, argv=("issue", "7"), code=3):
        before = self.dump()
        got, out, err = self.run_ork(*argv)
        self.assertEqual((got, out), (code, ""), err)
        for word in words:
            self.assertIn(word, err)
        self.assertEqual(self.dump(), before)

    def starts(self, *argv):
        code, out, err = self.run_ork(*(argv or ("issue", "7")))
        self.assertEqual((code, err), (0, ""))
        return out

    def dump(self):
        return [self.sql(f"SELECT * FROM {t}") for t in ("tasks", "issue_runs", "loops", "loop_queue", "events", "jobs")]

    def reset(self):
        for table in ("issue_runs", "loops", "loop_queue", "attempts", "events"):
            self.sql(f"DELETE FROM {table}")
        self.sql("DELETE FROM tasks WHERE title<>'t'")
        self.sql("DELETE FROM jobs WHERE id<>'j'")

    def job(self, name, origin):
        repo = os.path.join(self.d, name)
        if not os.path.exists(repo):
            harness.run("git", "init", "-q", repo)
            harness.run("git", "-C", repo, "remote", "add", "origin", origin)
            self.reach_only_the_double(repo)
        self.sql("INSERT INTO jobs(id, title, state, repo, base, landing, suite) VALUES(?,?,'next',?,'main','pr','true')",
                 name, name, repo)
        return repo

    def merged(self, job, n):
        self.sql("INSERT INTO attempts(id, job, n, a, role, state, head) VALUES(?,?,?,1,'implement','merged','abc')",
                 f"{job}/T{n}.1", job, n)
        self.sql("UPDATE loops SET state='done', phase='done' WHERE job=?", job)
        self.sql("DELETE FROM loop_queue")

    def test_what_somebody_else_edited_is_refused(self):
        mine = {"author": "me", "body": "More."}
        cases = (({"edits": ["me", "you"]}, "you"), ({"edits": ["me", "you", "me"]}, "you"),
                 ({"edits": [None]}, "a deleted account"), ({"renames": ["you"]}, "you"), ({"renames": [None]}, "a deleted account"),
                 ({"comments": [{**mine, "edits": ["you"]}]}, "you"), ({"comments": [{**mine, "edits": [None]}]}, "a deleted account"))
        for change, who in cases:
            with self.subTest(change=change):
                self.issue(**change)
                self.refused(f"issue #7 was edited by {who}", "open an issue of your own")

    def test_own_edits_and_edits_of_other_comments_refuse_nothing(self):
        self.issue(edits=["me", "me"], renames=["me"], comments=[{"author": "you", "body": "x", "edits": ["you"]},
                                                                {"author": "me", "body": "y", "edits": ["me"]}])
        self.assertIn("1 comment of other people left out", self.starts())
        self.assertEqual([len(x) for x in self.dump()[:4]], [2, 1, 1, 1])

    def test_a_list_that_is_not_whole_is_failed(self):
        mine = {"author": "me", "body": "More."}
        cases = ({"edits": ["me"], "edits_total": 101}, {"renames": ["me"], "renames_total": 101},
                 {"comments": [mine], "comments_total": 101}, {"comments": [{**mine, "edits": ["me"], "edits_total": 101}]})
        for change in cases:
            with self.subTest(change=change):
                self.issue(**change)
                self.refused("GitHub did not answer", "is too long for one answer", code=1)

    def test_an_answer_that_cannot_be_read_is_failed(self):
        ask = issues._ask
        for answer in ({}, {"data": None}, {"data": {"repository": None}}, {"data": {"repository": {"issue": None}}},
                       {"data": {"repository": {"issue": {}}}}):
            with self.subTest(answer=answer):
                def broken(repo, what, *args):
                    return answer if args[:2] == ("api", "graphql") else ask(repo, what, *args)

                with mock.patch.object(issues, "_ask", broken):
                    self.refused("GitHub did not answer", code=1)

    def test_the_text_is_read_before_the_edits(self):
        ask, asked = issues._ask, []

        def noted(repo, what, *args):
            asked.append(args)
            return ask(repo, what, *args)

        with mock.patch.object(issues, "_ask", noted):
            self.starts()
        self.assertEqual([x[:2] for x in asked[1:3]], [("issue", "view"), ("api", "graphql")])
        self.assertEqual(asked[2][2:4], ("--hostname", "github.com"))

    def test_an_address_that_is_not_this_issue_is_failed(self):
        for url in ("https://example.org/o/r/issues/7", "https://github.com/o/r/issues/8", "https://github.com/o/issues/7", "x"):
            with self.subTest(url=url):
                self.issue(url=url)
                self.refused("is not that of this issue on github.com", code=1)

    def test_two_names_of_one_repository(self):
        for first, second in ((OLD, NOW), (NOW, OLD)):
            with self.subTest(first=first):
                self.reset()
                self.issue(url=ADDRESS)
                one, two = f"one{first == OLD}", f"two{first == OLD}"
                repo = self.job(one, first)
                self.job(two, second)
                self.starts("issue", "7", "--job", one)
                self.assertEqual(self.sql("SELECT repo FROM issue_runs"), [("o/r",)])
                self.refused("issue #7 is taken by", argv=("issue", "7", "--job", two))
                gh, self.env["ORK_GH"] = self.env["ORK_GH"], "/gone"
                for argv, cwd in ((("issue", "show", "7", "--job", one), None), (("issue", "show", "7"), repo)):
                    code, out, err = self.run_ork(*argv, cwd=cwd)
                    self.assertEqual((code, err), (0, ""))
                    self.assertIn(f"{one} T1", out)
                self.env["ORK_GH"] = gh
                self.merged(one, 1)
                self.refused("issue #7 is solved", argv=("issue", "7", "--job", two))

    def test_a_row_from_before_the_rename_still_counts(self):
        self.issue(url=ADDRESS)
        self.origin_of(self.repo, OLD)
        self.starts("issue", "7", "--job", "j")
        self.sql("UPDATE issue_runs SET repo='o/oldname'")
        self.refused("issue #7 is taken by", argv=("issue", "7", "--job", "j"))
        self.merged("j", 2)
        self.refused("issue #7 is solved", argv=("issue", "7", "--job", "j"))

    def test_an_origin_that_changes_while_github_is_asked(self):
        self.issue(url=ADDRESS)
        self.origin_of(self.repo, OLD)
        closers = issues.closers

        def moved(*args):
            self.origin_of(self.repo, OTHER)
            return closers(*args)

        with mock.patch.object(issues, "closers", moved):
            self.refused("the origin of job j is no longer o/oldname", argv=("issue", "7", "--job", "j"))


if __name__ == "__main__":
    unittest.main()
