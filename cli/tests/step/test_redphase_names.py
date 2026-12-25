#!/usr/bin/env python3
"""Tests for the file names that scripts/orkloop/step/redphase.py reads from git.
Run: python3 -I tests/step/test_redphase_names.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


SETUP = "mkdir -p .venv && echo env > .venv/pkg"


class Issue608Names(harness.Tdd):
    def test_setup_runs_again_after_red_changed_a_dependency_file_with_a_non_ascii_name(self):
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as f:
            f.write(".venv/\n")
        self.ork("plan-set", "j", "--setup", SETUP)
        contract = dict(harness.TDD_CONTRACT, deps=[{"file": "ü.lock", "change": "add a package"}])
        self.scenario("contract", [{"out": harness.result(contract)}])
        self.begin()
        red = self.red()
        red["write"]["ü.lock"] = "pkg\n"
        self.scenario("red", [red])
        self.scenario("green", [{"hang": True}])
        self.drive(9)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE 'u7 step setup%'")
        self.assertIn("SETUP ran in the loop worktree", detail)
        self.assertNotIn("SETUP not re-run", detail)


if __name__ == "__main__":
    unittest.main()
