#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/trial.py: the checks of a branch with a pull request into another base (#506).
Run: python3 -I tests/step/test_trial_otherbase.py -v"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import pull
from orkloop.step import trial

CHECK = {"name": "CI", "state": "SUCCESS", "bucket": "pass", "link": "https://github.com/o/r/actions/runs/7/job/1"}


class Issue506OtherBase(harness.TrialSteps):
    def test_a_closed_pull_request_into_another_base(self):
        self.gh(checks=self.CI)
        _, _, head = self.approved("src/land.txt", "l\n", "loop.trial_suite=moved", "loop.ci.expect=CI")
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.assertEqual((self.steps()[-1], self.suites()), (("land", "merge-pending"), []))
        own = {**self.prs()["1"], "checks": [CHECK]}
        self.gh(prs={"1": own, "2": {**own, "base": "dev", "state": "CLOSED"}},
                runs=[{"id": 7, "sha": head, "branch": own["head"], "event": "pull_request"}])
        self.advance(60)
        self.drive()
        self.assertEqual(self.steps()[-3:], [self.DUE, self.PASSED, ("land", "merged")])
        self.assertEqual(self.suites(), ["trial"])


class Issue506PullRequests(unittest.TestCase):
    AT = {"pr": 4, "head": "a" * 40, "branch": "ork/j/T1"}

    def unproven(self, prs, bucket="pass"):
        """trial._ci_unproven for a check of run 7 when gh answers prs for the branch's pull requests, and the calls."""
        answers = {"checks": [{**CHECK, "bucket": bucket}], "run": [{"databaseId": 7}], "list": prs}
        calls = []

        def gh(*a, **k):
            calls.append(a)
            self.assertEqual(k, {"repo": "/r", "check": False})
            answer = answers["run" if a[0] == "run" else a[1]]
            return answer if isinstance(answer, tuple) else (0, json.dumps(answer))
        with mock.patch.object(pull, "gh", gh):
            got = trial._ci_unproven({"cfg": {"loop.ci.expect": "CI"}}, {"repo": "/r", "base": "release"}, self.AT)
        return got, calls

    def test_each_answer(self):
        own, older, other = ({"number": n, "baseRefName": base}
                             for n, base in ((4, "release"), (3, "release"), (5, "main")))
        into = "PR #{} of ork/j/T1 goes into {}, not release"
        gone = "PR #4 is not among the pull requests of ork/j/T1", True
        unread = "GitHub did not answer for the pull requests of ork/j/T1", False
        for prs, want in (([own], None), ([own, older], None),
                          ([own, other], (into.format(5, "main"), True)), ([other, own], (into.format(5, "main"), True)),
                          ([{**own, "baseRefName": "main"}], (into.format(4, "main"), True)),
                          ([own, {"number": 5}], (into.format(5, None), True)), ([older], gone), ([], gone),
                          ((1, "HTTP 502"), unread), ((1, json.dumps([own])), unread), ((0, ""), unread),
                          ((0, '[{"number": 4, "baseRef'), unread), ((0, "{}"), unread)):
            with self.subTest(prs=prs):
                got, calls = self.unproven(prs)
                self.assertEqual(got, want)
                self.assertEqual([a[:2] for a in calls], [("pr", "checks"), ("run", "list"), ("pr", "list")])
        self.assertEqual(calls[-1], ("pr", "list", "--head", "ork/j/T1", "--state", "all", "--limit", "1000", "--json",
                                     "number,baseRefName"))
        self.assertEqual(len(self.unproven([own], "skipping")[1]), 2)


if __name__ == "__main__":
    unittest.main()
