#!/usr/bin/env python3
"""Tests for scripts/orkloop/forge/issues.py.
Run: python3 -I tests/forge/test_issues.py -v"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues
from orkloop.state import core

NOT_ASCII = "Gr\u00fc\u00dfe \u0130 \u2603"
PINNED = "1bcafab21a817c4129b9343f31c9981ffa14b409aabf364712420dd0cd12286a"
WORDS = ("close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved")


class ReadIssue(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="ork-test-")
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        _, self.repo = harness.new_repo(self.d)
        self.gh = os.path.join(self.d, "gh")
        os.symlink(os.path.join(harness.HERE, "fake_gh.py"), self.gh)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("FAKE_GH_STATE", None)
        os.environ.pop("FAKE_ORIGIN", None)
        patch = mock.patch.object(core, "GH", self.gh)
        patch.start()
        self.addCleanup(patch.stop)

    def state(self, **knobs):
        with open(os.path.join(self.d, "gh.json"), "w") as f:
            json.dump({"n": 0, "prs": {}, **knobs}, f)

    def script(self, out, err="", code=0):
        """A gh that prints exactly these bytes."""
        path = os.path.join(self.d, "scripted")
        for suffix, text in ((".out", out), (".err", err)):
            with open(path + suffix, "wb") as f:
                f.write(text.encode())
        with open(path, "w") as f:
            f.write(f'#!/bin/sh\ncat "$0.out"\ncat "$0.err" >&2\nexit {code}\n')
        os.chmod(path, 0o755)
        core.GH = path

    def answer(self, **change):
        return {"number": 7, "title": "t", "body": "b", "state": "OPEN", "url": "https://github.com/o/r/issues/7",
                "author": {"login": "a"}, "comments": [{"author": {"login": "c"}, "body": "x", "createdAt": "now"}],
                **change}

    def calls(self, function, *args):
        with mock.patch.object(subprocess, "run", wraps=subprocess.run) as run:
            function(*args)
        return [c for c in run.call_args_list if c.args[0][0] == core.GH]

    def test_whole_issue(self):
        url = "https://github.com/o/r/issues/"
        self.state(issues={
            "7": {"title": "T", "body": "B", "state": "OPEN", "author": "ann",
                  "comments": ["mine", {"author": "bob", "body": "theirs"}]},
            "8": {"title": "U", "state": "CLOSED", "author": "", "comments": [{"author": "", "body": "gone"}]}})
        self.assertEqual(issues.read(self.repo, "o/r", 7), {
            "number": 7, "title": "T", "body": "B", "state": "OPEN", "author": "ann", "url": url + "7",
            "comments": [{"author": "me", "body": "mine", "created": "2026-01-01T00:00:00Z"},
                         {"author": "bob", "body": "theirs", "created": "2026-01-01T00:00:01Z"}]})
        self.assertEqual(issues.read(self.repo, "o/r", 8), {
            "number": 8, "title": "U", "body": "", "state": "CLOSED", "author": "", "url": url + "8",
            "comments": [{"author": "", "body": "gone", "created": "2026-01-01T00:00:00Z"}]})
        self.script(json.dumps(self.answer(author=None)))
        self.assertEqual(issues.read(self.repo, "o/r", 7)["author"], "")

    def test_pull_request_is_refused(self):
        self.state(prs={str(n): {"state": state, "head": "h", "base": "main"}
                        for n, state in ((1, "OPEN"), (2, "CLOSED"), (3, "MERGED"))})
        for n in (1, 2, 3):
            with self.subTest(n=n), self.assertRaises(core.Refused) as e:
                issues.read(self.repo, "o/r", n)
            self.assertEqual(str(e.exception), f"#{n} of o/r is a pull request, not an issue")
        for name in ("pull/x", "x/pull"):
            self.script(json.dumps(self.answer(url=f"https://github.com/{name}/issues/7")))
            self.assertEqual(issues.read(self.repo, name, 7)["number"], 7)

    def test_unusable_issue(self):
        self.state()
        with self.assertRaises(core.Failed) as e:
            issues.read(self.repo, "o/r", 99999)
        self.assertEqual(str(e.exception), "issue #99999: GitHub did not answer: GraphQL: Could not resolve to an issue "
                         "or pull request with the number of 99999. (repository.issue)")
        cases = [("oops", "no JSON"), ("[]", "no field number"), (json.dumps(self.answer(number=8)), "number 8"),
                 (json.dumps(self.answer(state="MERGED")), "MERGED"), (json.dumps(self.answer(title=None)), "title")]
        for key in self.answer():
            cases.append((json.dumps({k: v for k, v in self.answer().items() if k != key}), f"no field {key}"))
        for key in ("author", "body", "createdAt"):
            comment = {k: v for k, v in self.answer()["comments"][0].items() if k != key}
            cases.append((json.dumps(self.answer(comments=[comment])), f"no field {key}"))
        cases.append((json.dumps(self.answer(author={})), "no field login"))
        for out, word in cases:
            self.script(out)
            with self.subTest(out=out), self.assertRaises(core.Failed) as e:
                issues.read(self.repo, "o/r", 7)
            self.assertTrue(str(e.exception).startswith("issue #7: GitHub did not answer: "))
            self.assertIn(word, str(e.exception))

    def test_login_and_closers_never_default(self):
        self.state()
        self.assertEqual(issues.login(self.repo), "me")
        self.assertEqual(issues.closers(self.repo, "o/r", 12), [])
        self.state(login="ann")
        self.assertEqual(issues.login(self.repo), "ann")
        closers = lambda repo: issues.closers(repo, "o/r", 12)
        for function, outs in ((issues.login, ("oops", "[]", "{}", '{"login": ""}', '{"login": null}')),
                               (closers, ("oops", "{}", "[1]", '[{"number": 1}]', '[{"body": "Fixes #12"}]'))):
            for out, code in [(out, 0) for out in outs] + [("[]", 1)]:
                self.script(out, code=code)
                with self.subTest(out=out, code=code), self.assertRaisesRegex(core.Failed, "^.+: GitHub did not answer: ."):
                    function(self.repo)

    def test_time_limit(self):
        for function, args, start in ((issues.read, ("o/r", 7), "issue #7: "), (issues.login, (), ""),
                                      (issues.closers, ("o/r", 7), "")):
            words = {issues.read: "issue view", issues.login: "api user", issues.closers: "pr list"}[function]
            with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 60)) as run:
                with self.assertRaises(core.Failed) as e:
                    function(self.repo, *args)
            self.assertEqual(run.call_args.kwargs["timeout"], 60)
            self.assertTrue(str(e.exception).startswith(start))
            self.assertTrue(str(e.exception).endswith(f"GitHub did not answer: gh {words} gave no answer in 60 s"))

    def test_closing_words(self):
        refs = ("#12", "Own/Repo#12", "https://github.com/OWN/repo/issues/12")
        bodies = [f"{word}{colon} {ref}." for word in WORDS for word in (word, word.upper(), word.title())
                  for colon in ("", ":") for ref in refs]
        others = ["Fixes #123", "fixes https://github.com/own/repo/issues/123", "fixes x/y#12", "see #12",
                  "prefixes #12", "fixing #12", "fixes xown/repo#12", "fixes https://github.com/x/y/issues/12"]
        for body, want in [(body, [1]) for body in bodies] + [(body, []) for body in others]:
            self.script(json.dumps([{"number": 1, "body": body}]))
            with self.subTest(body=body):
                self.assertEqual(issues.closers(self.repo, "own/repo", 12), want)

    def test_all_open_pull_requests(self):
        prs = {str(n): {"state": "OPEN", "head": f"h{n}", "base": "main", "body": "Fixes #12"}
               for n in range(40, 0, -1)}
        prs.update({str(n): {"state": state, "head": "x", "base": "main", "body": "Fixes #12"}
                    for n, state in ((50, "CLOSED"), (51, "MERGED"))})
        self.state(prs=prs)
        self.assertEqual(issues.closers(self.repo, "o/r", 12), list(range(1, 41)))

    def test_slug(self):
        cases = (("https://github.com/Owner/Name.git", "owner/name"), ("https://github.com/Owner/Name", "owner/name"),
                 ("git@github.com:Owner/Name.git", "owner/name"), ("ssh://git@github.com/Owner/Name.git", "owner/name"),
                 ("https://example.org/github.com/name.git", None), ("git@github.com.example.org:o/n.git", None),
                 (None, None))
        for url, want in cases:
            harness.run("git", "-C", self.repo, "remote", "remove", "origin")
            harness.run("git", "-C", self.repo, "remote", "add", "origin", url or "unused")
            if url is None:
                harness.run("git", "-C", self.repo, "remote", "remove", "origin")
                harness.run("git", "-C", self.repo, "remote", "add", "other", "https://github.com/o/n.git")
            with self.subTest(url=url):
                self.assertEqual(issues.slug(self.repo), want)
            if url is None:
                harness.run("git", "-C", self.repo, "remote", "add", "origin", "unused")

    def test_digest(self):
        self.assertEqual(issues.digest("title", "body"), PINNED)
        base = issues.digest("abc", "def")
        for title, body in (("xbc", "def"), ("abx", "def"), ("abc", "dex"), ("abc", "def "), ("def", "abc"),
                            ("abcd", "ef")):
            with self.subTest(title=title, body=body):
                self.assertNotEqual(issues.digest(title, body), base)
        for sep in ("\n", "\0", '", "'):
            self.assertNotEqual(issues.digest("a" + sep, "b"), issues.digest("a", sep + "b"))

    def test_locale_does_not_matter(self):
        self.script(json.dumps(self.answer(title=NOT_ASCII, body=NOT_ASCII), ensure_ascii=False))
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from orkloop.forge import issues; "
                "from orkloop.state import core; core.GH = sys.argv[2]; got = issues.read(sys.argv[3], 'o/r', 7); "
                "print(issues.digest(got['title'], got['body']))")
        env = dict(os.environ, LC_ALL="C", PYTHONCOERCECLOCALE="0")
        out = subprocess.run([sys.executable, "-X", "utf8=0", "-B", "-c", code, os.path.join(harness.ROOT, "scripts"),
                              core.GH, self.repo], env=env, check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, issues.digest(NOT_ASCII, NOT_ASCII))

    def test_warning_changes_nothing(self):
        for function, args, out in ((issues.read, ("o/r", 7), self.answer()), (issues.login, (), {"login": "a"}),
                                    (issues.closers, ("o/r", 12), [{"number": 1, "body": "fixes #12"}])):
            self.script(json.dumps(out))
            quiet = function(self.repo, *args)
            self.script(json.dumps(out), err="warning: a new release of gh\n")
            self.assertEqual(function(self.repo, *args), quiet)

    def test_repository_and_host_are_named(self):
        os.environ.update(GH_REPO="evil.example/x/y", GH_HOST="evil.example")
        self.state(issues={"7": {"title": "T", "state": "OPEN"}})
        for function, args, option, value in ((issues.read, ("o/r", 7), "--repo", "github.com/o/r"),
                                              (issues.closers, ("o/r", 7), "--repo", "github.com/o/r"),
                                              (issues.login, (), "--hostname", "github.com")):
            (call,) = self.calls(function, self.repo, *args)
            argv = call.args[0]
            self.assertEqual(argv[argv.index(option) + 1], value)
            if function is issues.closers:
                self.assertEqual(argv[argv.index("--limit") + 1], "1000")
                self.assertNotIn("--search", argv)
        short = [subprocess.run([core.GH, "issue", "view", "7", "--repo", repo, "--json", "number,url"],
                                check=True, capture_output=True, text=True).stdout for repo in ("o/r", "github.com/o/r")]
        self.assertEqual(*short)

    def test_merge_closes_the_named_issue(self):
        self.state(issues={n: {"title": "T", "state": "OPEN"} for n in ("7", "70")})
        harness.run("git", "-C", self.repo, "checkout", "-qb", "work")
        harness.run("git", "-C", self.repo, "commit", "-q", "--allow-empty", "-m", "work")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "work")
        head = harness.run("git", "-C", self.repo, "rev-parse", "HEAD")
        harness.run(self.gh, "pr", "create", "--head", "work", "--base", "main", "--title", "t", "--body", "Fixes #7")
        harness.run(self.gh, "pr", "merge", "1", "--merge", "--match-head-commit", head)
        self.assertEqual([issues.read(self.repo, "o/r", n)["state"] for n in (7, 70)], ["CLOSED", "OPEN"])

    def test_the_open_issues_of_the_login(self):
        rows = {str(n): {"title": "t", "state": "OPEN", "created": f"2026-01-01T00:00:{n:02d}Z", "labels": ["Ork"]} for n in range(1, 42)}
        rows["40"]["state"], rows["41"]["author"] = "CLOSED", "you"
        self.state(issues=rows)
        found = issues.mine(self.repo, "o/r")
        self.assertEqual([x["number"] for x in found], list(range(1, 40)))
        self.assertEqual(found[0], {"number": 1, "created": "2026-01-01T00:00:01Z", "updated": "2026-01-01T00:00:01Z",
                                    "name": "o/r", "labels": {"ork"}})
        for most, whole in ((40, True), (39, False), (38, False)):
            with self.subTest(most=most), mock.patch.object(issues, "MOST", most):
                if whole:
                    self.assertEqual(len(issues.mine(self.repo, "o/r")), 39)
                else:
                    self.assertRaises(core.Failed, issues.mine, self.repo, "o/r")
        good = {"number": 7, "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "x", "labels": [], "url": "https://github.com/o/r/issues/7"}
        for bad in ({}, [{**good, "createdAt": "now"}], [{**good, "labels": None}], [{**good, "url": "x"}], [{"number": 7}]):
            with self.subTest(bad=bad):
                self.script(json.dumps(bad))
                self.assertRaises(core.Failed, issues.mine, self.repo, "o/r")


if __name__ == "__main__":
    unittest.main()
