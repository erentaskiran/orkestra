#!/usr/bin/env python3
"""Tests for scripts/orkloop/attempt/prepare.py.
Run: python3 -I tests/attempt/test_prepare.py -v"""
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Fixes(harness.Base):
    def test_setup_runs_in_fresh_worktrees(self):
        flag = "test -f $(git rev-parse --git-dir)/built"
        self.ork("plan-set", "j", "--setup", "touch $(git rev-parse --git-dir)/built", "--suite", flag,
                 "--done", flag)
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        subprocess.run("touch $(git rev-parse --git-dir)/built", shell=True, cwd=at["wt"], check=True)
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--round", "1", "--verdict", "pass")
        self.ork("land", at["attempt"])
        self.assertIn("Closed: j", self.ork("close", "j"))

    def test_merged_leftover_does_not_break_reconcile(self):
        self.task(1); self.task(2, after="1")
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        with open(os.path.join(at["wt"], "src", "wip.txt"), "w") as f:
            f.write("wip\n")
        out = self.ork("reconcile", "j")
        self.assertIn("keep   j/T1.1", out)
        self.assertIn("T2", self.ork("ready", "j"))
        self.assertNotIn("T1 ", self.ork("ready", "j"))

    def test_drop_task_then_close(self):
        self.task(1); self.task(2)
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        self.ork("close", "j", code=3)
        self.assertIn("1/2 merged", self.ork("plans"))
        self.ork("task-set", "j", "2", "cancelled", "--note", "user dropped it")
        self.assertIn("1/1 merged", self.ork("plans"))
        self.assertIn("j | 1/1 tasks merged", self.ork("status"))
        self.assertIn("Closed: j", self.ork("close", "j"))

    def test_brief_survives_missing_file(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "a.txt", "changed\n")
        os.remove(self.brief)
        self.assertIn("outside EDIT/CREATE: a.txt", self.ork("verify", at["attempt"], code=1))
        self.assertIn("EDIT: src/*", self.ork("attempt-show", at["attempt"], "--brief"))
        self.assertIn('"base_sha"', self.ork("attempt-show", at["attempt"]))


if __name__ == "__main__":
    unittest.main()
