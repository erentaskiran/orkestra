#!/usr/bin/env python3
"""Tests for the gh calls of ork issue --new: what gh is asked, and that no call runs under the state lock.
Run: python3 -I cli/tests/loop/test_issue_new_calls.py -v"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.state import core


COLD_STARTS = 1, "ork issue --new reads the text from stdin, which self.ork cannot give"

GUARD = """#!{python}
import fcntl, os, sys
with open({lock!r}, "w") as f:
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        with open({held!r}, "a") as out:
            out.write(" ".join(sys.argv[1:3]) + "\\n")
os.execv({gh!r}, [{gh!r}, *sys.argv[1:]])
"""


class IssueNewCalls(harness.Land):
    def setUp(self):
        super().setUp()
        url = "https://github.com/o/r.git"
        harness.run("git", "-C", self.repo, "config", "--add", f"url.{self.origin}.insteadOf", url)
        harness.run("git", "-C", self.repo, "config", "remote.origin.url", url)
        self.log, self.held = os.path.join(self.d, "gh-calls"), os.path.join(self.d, "held")
        guard = os.path.join(self.d, "guard")
        with open(guard, "w") as f:
            f.write(GUARD.format(python=sys.executable, lock=os.path.join(self.env["ORK_STATE"], core.lock_name()),
                                 held=self.held, gh=self.env["ORK_GH"]))
        os.chmod(guard, 0o755)
        self.env["ORK_GH"] = guard
        with open(self.log, "w"):
            pass

    def new(self, *more):
        p = subprocess.run([sys.executable, "-I", harness.ORK, "issue", "--new", "--job=j", *more], input="Say hello\n",
                           cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def asked(self):
        return [json.loads(line) for line in harness.read_file(self.log).splitlines()]

    def test_the_visibility_is_asked_for_the_repository_of_the_job(self):
        self.new("--dry-run")
        views = [a for a in self.asked() if a[:2] == ["repo", "view"]]
        self.assertTrue(views)
        for a in views:
            self.assertTrue({"o/r", "github.com/o/r"} & set(a[2:]), a)
            self.assertFalse([x for x in a if x == "-R" or x.startswith("--repo")], a)
            self.assertEqual(a[a.index("--json") + 1], "visibility")

    def test_no_gh_call_runs_under_the_state_lock(self):
        self.new("--dry-run")
        self.new()
        self.assertIn(["issue", "create"], [a[:2] for a in self.asked()])
        self.assertEqual(harness.read_file(self.held) or "", "")


if __name__ == "__main__":
    unittest.main()
