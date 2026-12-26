#!/usr/bin/env python3
"""Tests for ork issue --new: a text on stdin becomes an issue and its loop.
Run: python3 -I cli/tests/loop/test_issue_new.py -v"""
import contextlib
import fcntl
import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.state import core, schema


HERE, OTHER = "https://github.com/o/r.git", "https://github.com/o/other.git"
TITLE = "The export loses the last line: \"a\" & 'b', Grüße"
BODY = "    a | b  \n\nIt is *lost* then:\n- `x` $(id)\n--- @nobody #5  "
TEXT = f"{TITLE}\n\n{BODY}\n"
ADDRESS = "https://github.com/o/r/issues/"


class IssueNew(harness.Land):
    def setUp(self):
        super().setUp()
        for url in (HERE, OTHER):
            harness.run("git", "-C", self.repo, "config", "--add", f"url.{self.origin}.insteadOf", url)
        self.origin_is(HERE)

    def origin_is(self, url):
        harness.run("git", "-C", self.repo, "config", "remote.origin.url", url)

    def new(self, text, *more, argv=("issue", "--new")):
        """(exit code, stdout, stderr) of cli.main in this process, started in the repository with text on stdin."""
        out, err, before = io.StringIO(), io.StringIO(), os.getcwd()
        env, connect, opened = self.env, schema.db, []

        def db():
            opened.append(connect())
            return opened[-1]

        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.multiple(core, STATE=env["ORK_STATE"], GH=env["ORK_GH"], WT_ROOT=env["ORK_WORKTREES"],
                                    BRIEFS=env["ORK_BRIEFS"]), mock.patch.object(schema, "db", db), \
                mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(text.encode()), encoding="utf-8")):
            os.chdir(self.repo)
            try:
                code = cli.main([*argv, *more])
            except SystemExit as e:
                code = e.code
            finally:
                os.chdir(before)
                for c in opened:
                    c.close()
        return code, out.getvalue(), err.getvalue()

    def issues(self):
        return json.loads(harness.read_file(self.gh_state) or "{}").get("issues", {})

    def loops(self):
        return self.sql("SELECT l.id, l.job, l.state, r.number FROM loops l JOIN issue_runs r ON r.job=l.job AND r.n=l.n ORDER BY l.id")

    def answers(self, got, code, *words):
        self.assertEqual(got[0], code, got)
        for word in words:
            self.assertIn(word, got[1] + got[2])

    @contextlib.contextmanager
    def broken(self, *calls):
        paths = [os.path.join(self.d, f"broken-{call}") for call in calls]
        for path in paths:
            with open(path, "w"):
                pass
        yield
        for path in paths:
            os.remove(path)

    def test_the_text_goes_out_as_it_is_and_gets_a_loop(self):
        with self.broken("api-user", "issue-create", "issue-list", "repo-view"):
            self.answers(self.new(TEXT), 1, "GitHub did not answer: oops")
        self.assertEqual((self.issues(), self.loops()), ({}, []))
        self.answers(self.new(TEXT, "--job=j"), 0, "#1", f"{ADDRESS}1", "L1")
        self.answers(self.new("Say hello\n"), 0, "#2", f"{ADDRESS}2", "L2")
        self.answers(self.new("x" * 201 + "\nsecond line\n"), 0, "#3", f"{ADDRESS}3", "L3")
        sent = [(i["title"], i["body"].strip("\n"), i["labels"], i["repo"].removeprefix("github.com/")) for i in self.issues().values()]
        self.assertEqual(sent, [(TITLE, BODY, [], "o/r"), ("Say hello", "Say hello", [], "o/r"), ("x" * 201, "second line", [], "o/r")])
        self.assertEqual(self.loops(), [(n, "j", "queued", n) for n in (1, 2, 3)])

    def test_a_refusal_after_the_opening_names_the_way_on(self):
        self.gh(prs={"12": {"state": "OPEN", "body": "Fixes #1", "head": "x", "base": "main"}})
        got = self.new(TEXT, "--job=j")
        self.answers(got, 3, "pull request #12 closes issue #1")
        self.assertRegex(got[1] + got[2], r"ork issue 1 --job[= ]j\b")
        self.assertEqual((list(self.issues()), self.loops()), (["1"], []))

    def test_the_same_text_goes_on_with_the_first_issue(self):
        with self.broken("pr-list"):
            got = self.new(TEXT, "--job=j")
        self.answers(got, 1, "GitHub did not answer: oops", "#1")
        self.assertRegex(got[1] + got[2], r"ork issue 1 --job[= ]j\b")
        self.assertEqual((list(self.issues()), self.loops()), (["1"], []))
        self.sql("INSERT INTO jobs(id, title, state, repo, base, landing, suite) VALUES('k','k','next',?,'main','pr','true')", self.repo)
        self.advance(500)
        self.answers(self.new(TEXT, "--job=k"), 0, "already", "#1", f"{ADDRESS}1", "L1")
        self.answers(self.new(TEXT, "--job=k"), 3, "already", "#1", "taken by L1")
        self.assertEqual((list(self.issues()), self.loops()), (["1"], [(1, "k", "queued", 1)]))
        self.origin_is(OTHER)
        self.answers(self.new(TEXT, "--job=j"), 0, "#2", "L2")
        self.origin_is(HERE)
        self.advance(700)
        self.answers(self.new(TEXT, "--job=j"), 0, "#3", "L3")
        self.assertEqual([i["repo"].removeprefix("github.com/") for i in self.issues().values()], ["o/r", "o/other", "o/r"])

    def test_two_at_once_open_one_issue(self):
        start, flock, second = subprocess.Popen.__init__, fcntl.flock, []

        def at_once(p, args, *more, **kw):
            if "create" in args and not second:
                second.append("waits for the first")
                with mock.patch.object(fcntl, "flock", lambda f, how: flock(f, how | fcntl.LOCK_NB)), contextlib.suppress(BlockingIOError):
                    second[0] = self.new(TEXT, "--job=j")
            return start(p, args, *more, **kw)

        with mock.patch.object(subprocess.Popen, "__init__", at_once):
            first = self.new(TEXT, "--job=j")
        self.assertEqual((len(second), list(self.issues())), (1, ["1"]), (first, second))

    def test_a_dry_run_says_where_the_text_will_stand(self):
        long = "ü" * 200
        for visibility, public in (("PUBLIC", True), ("PRIVATE", False)):
            self.gh(visibility=visibility)
            code, out, err = self.new(TEXT, "--job=j", "--dry-run")
            self.assertEqual((code, out.count("\n")), (0, 1), (out, err))
            said = json.loads(out)
            self.assertEqual({**said, "body": said["body"].strip("\n")}, {"repo": "o/r", "public": public, "title": TITLE, "body": BODY})
        with self.broken("repo-view"):
            code, out, err = self.new(long, "--dry-run")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(json.loads(out), {"repo": "o/r", "public": None, "title": long, "body": long})
        self.assertEqual((self.issues(), self.loops()), ({}, []))

    def test_what_opens_nothing(self):
        own, shaped = "agent-token-of-the-user", "ghp_" + "a1B2" * 6
        with open(self.token, "w") as f:
            f.write(own + "\n")
        cases = [(" \n\n", 2, ()), ("x" * 201 + "\n", 2, ()), (f"Use {shaped}\nin the test", 3, ()), (f"Use this\nas {own}.", 3, ())]
        cases += [(text, code, ("--dry-run",)) for text, code, _ in cases]
        for text, code, more in cases:
            with self.subTest(text=text[:20], more=more):
                got = self.new(text, "--job=j", *more)
                self.answers(got, code)
                for secret in (own, shaped):
                    self.assertNotIn(secret, got[1] + got[2])
                self.assertEqual(self.issues(), {})
        for argv in (("issue", "7", "--new"), ("issue", "7", "--dry-run"), ("issue", "take", "7", "--dry-run"),
                     ("issue", "watch", "j", "on", "--dry-run"), ("issue",)):
            with self.subTest(argv=argv):
                self.gh(issues={"7": {"title": "t", "body": "b", "state": "OPEN"}})
                self.answers(self.new(TEXT, argv=argv), 2)
                self.assertEqual((list(self.issues()), self.loops()), (["7"], []))
        self.gh(issues={})
        self.sql("UPDATE jobs SET state='draft'")
        self.answers(self.new(TEXT, "--job=j"), 3, "job j is draft")
        self.sql("UPDATE jobs SET state='next'")
        self.origin_is("https://example.org/o/r.git")
        for more in ((), ("--dry-run",)):
            self.answers(self.new(TEXT, "--job=j", *more), 3, "not on github.com")
        self.assertEqual((self.issues(), self.loops()), ({}, []))

    def test_the_reference_describes_it(self):
        text = harness.read_file(os.path.join(harness.ROOT, "docs", "cli.md"))
        self.assertEqual([word for word in ("ork issue --new", "--dry-run") if word not in text], [])


if __name__ == "__main__":
    unittest.main()
