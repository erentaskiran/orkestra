#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/trial.py: a trial merge is not signed, and only a conflict is a conflict.
Run: python3 -I tests/step/test_trial_sign.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue616Loop(harness.TrialSteps):
    def config(self, key, value):
        harness.run("git", "-C", self.repo, "config", key, value)

    def test_a_signature_that_cannot_be_made_does_not_stop_the_trial(self):
        self.approved()
        self.config("commit.gpgsign", "true")
        self.config("gpg.program", "/bin/false")
        self.drive(4)
        self.assertEqual(self.steps()[:2], [self.DUE, self.PASSED])
        self.assertNotIn("sync", [role for role, _ in self.steps()])

    def test_a_merge_that_git_refuses_parks_with_the_text_of_git(self):
        self.approved()
        self.config("merge.verifySignatures", "true")
        self.drive()
        self.assertEqual(self.steps(), [self.DUE, ("trial", "failed"), ("trial", "failed")])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        probes = self.events("merge-probe")
        self.assertTrue(probes)
        for text in probes:
            self.assertNotIn("conflict", text)
            self.assertNotIn("setup", text)
        [(notice,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        self.assertIn("does not have a GPG signature", notice)
        self.assertNotIn("conflict", notice.lower())
        self.assertNotIn("SETUP failed", notice)


if __name__ == "__main__":
    unittest.main()
