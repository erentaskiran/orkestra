#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/pullrequest.py: the login of gh or git ended while a loop lands.
Run: python3 -I tests/step/test_pullrequest_login.py -v"""
import json
import os
import shlex
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import pull
from orkloop.loop import waits
from orkloop.step import pullrequest

LOGIN = "To get started with GitHub CLI, please run:  gh auth login"
CI = {"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}


class LoginEnded(harness.Land):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.d, "logged-out")
        gh = os.path.join(self.d, "gh-login")
        with open(gh, "w") as f:
            f.write(f"#!/bin/sh\nif [ -e {shlex.quote(self.out)} ]; then echo {shlex.quote(LOGIN)} >&2; exit 4; fi\n"
                    f"exec {shlex.quote(self.env['ORK_GH'])} \"$@\"\n")
        os.chmod(gh, 0o755)
        self.env["ORK_GH"] = gh

    def logged_out(self, yes):
        if yes:
            open(self.out, "w").close()
        else:
            os.remove(self.out)

    def last(self):
        [(s,)] = self.sql("SELECT MAX(seq) FROM loop_units WHERE role='land' AND outcome='ok'")
        return json.loads(harness.read_file(os.path.join(self.udir(1, s), "out.json")))

    def assert_waits(self, detail):
        self.assertEqual(self.last(), {"event": "merge-pending", "detail": detail})
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))

    def test_the_loop_waits_and_lands_after_the_login(self):
        self.gh(checks=[CI])
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.approved()
        self.logged_out(True)
        self.drive()
        self.assert_waits(f"network: {LOGIN}")
        self.assertEqual(self.prs(), {})
        self.logged_out(False)
        self.advance(60)
        self.drive()
        self.assert_waits("PR #1 open, waiting for checks: CI")
        self.logged_out(True)
        unread = (f"network: PR #1 not merged: PR head ? ({LOGIN}) is not the verified head "
                  + self.sql("SELECT head FROM attempts")[0][0][:12])
        for _ in range(pullrequest.REFUSALS + 1):
            self.advance(60)
            self.drive()
            self.assert_waits(unread)
        self.advance(3 * 3600)
        self.drive()
        [text] = [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]
        self.assertIn("L1 merge wait over 2 h", text)
        self.assertTrue(text.endswith(f": {unread}"), text)
        self.logged_out(False)
        self.gh(prs={"1": {**self.prs()["1"], "checks": [{**CI, "bucket": "pass"}]}})
        self.advance(60)
        self.drive()
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.events("parked"), [])


class LoginRule(unittest.TestCase):
    AT = {"pr": 4, "head": "a" * 40}
    VIEW = (0, json.dumps({"headRefOid": "a" * 40, "baseRefName": "main"}))

    def checks(self, *answers):
        with mock.patch.object(pull, "gh", side_effect=answers):
            return pull.pr_checks({"repo": "/r", "base": "main"}, self.AT)

    def test_only_an_outage_a_limit_or_an_ended_login_waits(self):
        for text, waits_ in ((LOGIN, True),
                             ("HTTP 401: Bad credentials (https://api.github.com/graphql)\nTry authenticating with:  gh "
                              "auth login -h github.com", True),
                             ("HTTP 403: API rate limit exceeded for user ID 1. (https://api.github.com/graphql)", True),
                             ("You have exceeded a secondary rate limit. Please wait a few minutes", True),
                             ("error connecting to api.github.com\ncheck your internet connection", True),
                             ("HTTP 500: Internal Server Error (https://api.github.com/graphql)", True),
                             ("GraphQL: Resource not accessible by personal access token (repository.pullRequest)", False),
                             ("GraphQL: Could not resolve to a Repository with the name 'x/y'. (repository)", False),
                             ("HTTP 403: Must have admin rights to Repository. (https://api.github.com/graphql)", False),
                             ("", False)):
            first = text.split("\n")[0] or "no output"
            with self.subTest(text=text):
                with self.assertRaises(pull.Failed) as caught:
                    self.checks((1, text))
                said = f"PR #4 not merged: PR head ? ({first}) is not the verified head aaaaaaaaaaaa"
                self.assertEqual(str(caught.exception), said)
                want = {"event": "merge-pending", "detail": f"network: {said}"} if waits_ else None
                self.assertEqual(pullrequest._network_verdict(said), want)
                self.assertEqual(self.checks(self.VIEW, (1, text)), ([f"GitHub did not answer: {first}"], []))

    def test_too_many_requests_waits_without_the_words_rate_limit(self):
        """#577: from gh, from git and from a forge or proxy that ork asks itself."""
        for line in ("HTTP 429: Too Many Requests (https://git.example.test/api/graphql)", "gh: slow down (HTTP 429)",
                     "fatal: unable to access 'https://git.example.test/x/y.git/': The requested URL returned error: 429",
                     "PR #4 not merged: HTTP 429", "Gitea gave no PR (HTTP 429): slow down"):
            with self.subTest(waits=line):
                self.assertEqual(pullrequest._network_verdict(f"command failed (1)\n{line}"),
                                 {"event": "merge-pending", "detail": f"network: {line}"})
        for line in ("HTTP 422: Validation Failed (https://git.example.test/api)", "PR #429 not merged: HTTP 405 not allowed",
                     "The requested URL returned error: 403"):
            with self.subTest(refused=line):
                self.assertIsNone(pullrequest._network_verdict(line))
        self.assertIsNotNone(pullrequest._network_verdict("HTTP 403: Forbidden\nHTTP 429: Too Many Requests"))

    def test_no_checks_reported_is_an_empty_list(self):
        with mock.patch.object(pull, "git", return_value=""):
            self.assertEqual(self.checks(self.VIEW, (1, "no checks reported on the 'x' branch")), ([], []))

    def test_a_moved_head_is_still_refused(self):
        with self.assertRaises(pull.Failed) as caught:
            self.checks((0, json.dumps({"headRefOid": "b" * 40})))
        said = "PR #4 not merged: PR head bbbbbbbbbbbb is not the verified head aaaaaaaaaaaa"
        self.assertEqual(str(caught.exception), said)
        self.assertIsNone(pullrequest._network_verdict(said))

    def test_a_refused_merge_and_git(self):
        for line in ("fatal: Authentication failed for 'https://github.com/x/y.git/'",
                     "fatal: could not read Username for 'https://github.com': No such device or address",
                     "gh: Bad credentials (HTTP 401)"):
            self.assertEqual(pullrequest._network(f"git push failed\n{line}"), line)
        for line in ("remote: Permission to x/y.git denied to z.",
                     "X Pull request x/y#4 is not mergeable: the base branch policy prohibits the merge.",
                     "GraphQL: Protected branch rules not configured for this branch (enablePullRequestAutoMerge)",
                     "This API operation needs the \"repo\" scope. To request it, run:  gh auth refresh -h github.com -s "
                     "repo"):
            self.assertIsNone(pullrequest._network(line), line)

    def test_first_line(self):
        for out, want in (("one", "one"), ("one\ntwo\n", "one"), ("\n \n one\ntwo", "one"), ("x" * 300, "x" * 200),
                          ("", "no output"), (" \n\t\n", "no output")):
            self.assertEqual(pull.first_line(out), want)

    def test_merge_why_ends_the_notification_of_a_merge_wait(self):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE loop_units(loop, seq, kind, role, ended, dir)")
        c.execute("CREATE TABLE events(ref, kind, detail)")
        with tempfile.TemporaryDirectory() as d:
            def step(seq, role, out, ended="2026-01-01T00:00:00Z"):
                path = os.path.join(d, str(seq))
                os.mkdir(path)
                if out is not None:
                    with open(os.path.join(path, "out.json"), "w") as f:
                        f.write(out)
                c.execute("INSERT INTO loop_units VALUES(1, ?, 'step', ?, ?, ?)", (seq, role, ended, path))

            def shown(want):
                self.assertEqual(waits.merge_why(c, 1), want)
                with mock.patch.object(waits.core, "event"), mock.patch.object(waits.tick_mod, "notify") as notify, \
                        mock.patch.object(waits, "loop_clock", return_value=3 * 3600):
                    waits.wait_long(c, {"id": 1, "job": "j"}, "merge", 0, {"notify.wait_hours": "2"}, "unused")
                [call] = notify.call_args_list
                self.assertEqual(call.args[3], f"L1 merge wait over 2 h (since {waits.loop_ts(0)})"
                                 + (f": {want}" if want else ""))

            shown("")
            step(1, "land", json.dumps({"event": "merge-pending", "detail": "a\nland says"}))
            shown("land says")
            step(2, "trial", json.dumps({"event": "merge-pending", "detail": "b\ntrial says\n"}))
            shown("trial says")
            step(3, "verify", json.dumps({"detail": "other"}))
            step(4, "land", json.dumps({"detail": "still open"}), None)
            shown("trial says")
            for seq, out in ((5, None), (6, "no json"), (7, "{}")):
                step(seq, "land", out)
                shown("")


if __name__ == "__main__":
    unittest.main()
