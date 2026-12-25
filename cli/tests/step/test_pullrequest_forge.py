#!/usr/bin/env python3
"""Tests for cli/orkloop/step/pullrequest.py and attempt/landing.py: the forge did the work or is well again, but its
answer was lost or was an HTML page.
Run: python3 -I cli/tests/step/test_pullrequest_forge.py -v"""
import json
import os
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.step import pullrequest

EOF = 'Post "https://api.github.com/graphql": EOF'
HTML = "invalid character '<' looking for beginning of value"
REFUSED = ("GraphQL: No commits between main and x (createPullRequest)\nhttps://github.com/o/r/pull/9",
           'a pull request for branch "x/pull/9" into branch "main" already exists:')


def bad_gh(case, create, text):
    """Until the file `well` exists, gh says text and exits 1; create "done" lets `pr create` do its work first, "skipped"
    not. Returns the path of that file."""
    well, gh = os.path.join(case.d, "well"), os.path.join(case.d, "bad-gh")
    real = shlex.quote(case.env["ORK_GH"])
    work = f'[ "$1 $2" = "pr create" ] && {real} "$@" >/dev/null; ' if create == "done" else ""
    with open(gh, "w") as f:
        f.write(f'#!/bin/sh\n[ -e {shlex.quote(well)} ] && exec {real} "$@"\n{work}cat {shlex.quote(gh)}.txt >&2; exit 1\n')
    os.chmod(gh, 0o755)
    case.env["ORK_GH"] = gh
    say(case, text)
    return well


def say(case, text):
    with open(os.path.join(case.d, "bad-gh.txt"), "w") as f:
        f.write(text + "\n")


class AnswerLost(harness.Land):
    def test_the_loop_finds_its_pull_request_and_outlasts_a_page(self):
        self.gh(checks=harness.PENDING)
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.approved()
        well = bad_gh(self, "done", EOF)
        self.drive()
        self.assertEqual((list(self.prs()), self.sql("SELECT state, pr FROM attempts")), (["1"], [("approved", None)]))
        open(well, "w").close()
        self.advance(70)
        self.drive()
        self.assertEqual((list(self.prs()), self.sql("SELECT state, pr FROM attempts")), (["1"], [("pr_open", 1)]))
        os.remove(well)
        say(self, HTML)
        for _ in range(pullrequest.REFUSALS + 1):
            self.advance(70)
            self.drive()
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        open(well, "w").close()
        self.gh(checks=harness.GREEN)
        self.advance(70)
        self.drive()
        self.assertEqual((list(self.prs()), self.prs()["1"]["state"], self.events("parked")), (["1"], "MERGED", []))


class CreateRefused(harness.Base):
    def test_another_pull_request_in_a_refusal_is_not_taken(self):
        self.task(1)
        aid = self.through_review(1)["attempt"]
        bad_gh(self, "skipped", "")
        for text in REFUSED:
            with self.subTest(text):
                say(self, text)
                self.assertIn(text, self.ork("land", aid, code=1))
                self.assertIsNone(json.loads(self.ork("attempt-show", aid))["pr"])


if __name__ == "__main__":
    unittest.main()
