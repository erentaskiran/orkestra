#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/create.py.
Run: python3 -I cli/tests/attempt/test_create.py -v"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue314WorktreeLock(harness.WorktreeLocks):
    def test_preflight_and_brief_check_lock_git_not_the_suite(self):
        self.set_suite(f"{sys.executable} {self.probe} {self.log} && test -f a.txt")
        self.lines()
        self.ork("preflight", "j")
        self.assertEqual(self.lines(), ["add held", "suite free", "remove held", "prune held"])
        self.task(1)
        self.lines()
        self.ork("brief-check", "j", "1")
        self.assertEqual(self.lines(), ["add held", "remove held", "prune held"])
        self.assertEqual(len(self.locks()), 1)

    def test_clean_takes_the_repo_lock_before_the_state_lock(self):
        at = self.landed()
        out = self.ork_behind_state_lock("clean", at["attempt"])
        self.assertIn("remove j/T1.1", out)
        self.assertEqual(self.lines(), ["remove held", "prune held"])
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertEqual(len(self.locks()), 1)

    def test_close_takes_the_repo_lock_before_the_state_lock(self):
        at = self.landed()
        out = self.ork_behind_state_lock("close", "j")
        self.assertIn("Closed: j", out)
        got = self.lines()
        self.assertEqual(set(got), {"add held", "remove held", "prune held"})
        self.assertEqual(got.count("add held"), 1)
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertEqual(len(self.locks()), 1)

    def test_reconcile_takes_the_repo_lock_before_the_state_lock(self):
        at = self.landed()
        seen_path = os.path.join(self.d, "seen.json")
        p = subprocess.run([sys.executable, "-I", self.record, os.path.dirname(harness.ORK), seen_path, "reconcile", "j"],
                           env=self.env, capture_output=True, text=True, timeout=180)
        self.assertEqual(p.returncode, 0, f"{p.stdout}\n{p.stderr}")
        self.assertIn("remove j/T1.1", p.stdout)
        self.assertEqual(self.lines(), ["remove held", "prune held"])
        with open(seen_path) as f:
            seen = json.load(f)
        self.assertIn([self.repo, []], seen)
        for key, held in seen:
            if "state" in held:
                self.assertEqual(key, "state", f"{key} locked while the state lock was held")
        self.assertFalse(os.path.exists(at["wt"]))

    def test_discard_takes_the_repo_lock_before_the_state_lock(self):
        self.task(1)
        at = self.start(1)
        self.lines()
        self.ork_behind_state_lock("discard", "j", "--yes", "--reason", "x")
        self.assertEqual(self.lines(), ["remove held", "prune held"])
        self.assertFalse(os.path.exists(at["wt"]))

    def test_cleanup_takes_the_repo_lock_before_the_state_lock(self):
        at = self.landed()
        out = self.ork_behind_state_lock("cleanup")
        self.assertIn("remove j/T1.1", out)
        self.assertEqual(self.lines(), ["remove held", "prune held"])
        self.assertFalse(os.path.exists(at["wt"]))

    def test_land_does_not_wait_for_its_own_lock(self):
        self.task(1)
        at = self.through_review(1)
        self.lines()
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertEqual(self.lines(), ["add held", "remove held", "prune held"])


if __name__ == "__main__":
    unittest.main()
