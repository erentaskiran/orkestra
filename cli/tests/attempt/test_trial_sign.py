#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/trial.py: a trial merge is not signed, and only a conflict is a conflict.
Run: python3 -I cli/tests/attempt/test_trial_sign.py -v"""
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue616ByHand(harness.Issue365Base):
    gh = harness.ReconcileSteps.gh

    def git(self, *args, cwd=None, code=0):
        p = subprocess.run(["git", "-C", cwd or self.repo, *args], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return p.stdout.strip()

    def put(self, wt, name, text):
        os.makedirs(os.path.dirname(os.path.join(wt, *name.split("/"))), exist_ok=True)
        return self.work(wt, name, text)

    def approved_with(self, path, text):
        """T1 approved with src/t1.txt and a commit that writes text to path."""
        self.tracked()
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        head = self.put(at["wt"], path, text)
        self.ork("verify", self.aid)
        self.review(self.aid, "--round", "1", "--verdict", "pass")
        return head

    def assert_conflict(self):
        out = self.ork("land", self.aid, code=1)
        self.assertIn("conflict with the newest base", out)
        self.assertEqual(self.attempt()[0], "failed")

    def test_a_signature_that_cannot_be_made_does_not_stop_the_trial(self):
        self.ork("plan-set", "j", "--landing", "pr")
        self.approved()
        self.git("config", "commit.gpgsign", "true")
        self.git("config", "gpg.program", "/bin/false")
        out = self.ork("land", self.aid)
        self.assertNotIn("TRIAL MERGE FAILED", out)
        self.assertEqual(list(self.gh()["prs"]), ["1"])
        self.assertNotEqual(self.attempt()[0], "failed")

    def test_a_merge_that_git_refuses_is_not_the_attempts_fault(self):
        self.ork("plan-set", "j", "--landing", "pr")
        self.approved()
        self.git("config", "merge.verifySignatures", "true")
        out = self.ork("land", self.aid, code=1)
        self.assertIn("not the attempt's fault", out)
        self.assertIn("does not have a GPG signature", out)
        self.assertNotIn("conflict", out.lower())
        self.assertNotIn("SETUP failed", out)
        self.assertEqual(self.attempt()[0], "approved")
        self.git("config", "--unset", "merge.verifySignatures")
        self.ork("land", self.aid)
        self.assertEqual(list(self.gh()["prs"]), ["1"])

    def test_two_contents_of_one_file_are_a_conflict(self):
        self.approved_with("src/a.txt", "mine\n")
        self.put(self.repo, "src/a.txt", "theirs\n")
        self.assert_conflict()

    def test_a_conflict_that_rerere_stages_is_a_conflict(self):
        head = self.approved_with("src/a.txt", "mine\n")
        self.put(self.repo, "src/a.txt", "theirs\n")
        self.git("config", "rerere.enabled", "true")
        self.git("config", "rerere.autoupdate", "true")
        scratch = os.path.join(self.d, "scratch")
        self.git("worktree", "add", "-q", "--detach", scratch, "main")
        self.git("merge", "--no-ff", "--no-edit", head, cwd=scratch, code=1)
        self.put(scratch, "src/a.txt", "both\n")
        self.git("reset", "-q", "--hard", "main", cwd=scratch)
        self.git("merge", "--no-ff", "--no-edit", head, cwd=scratch, code=1)
        self.assertEqual(self.git("ls-files", "-u", cwd=scratch), "")
        self.git("worktree", "remove", "--force", scratch)
        self.assert_conflict()

    def test_a_folder_that_the_base_split_is_a_conflict(self):
        self.put(self.repo, "src/d/one", "one\n")
        self.put(self.repo, "src/d/two", "two\n")
        with open(self.brief, "w") as f:
            f.write("ROLE: implement\nTASK: add a file\nEDIT: src/*, src/d/*\nCREATE: none\nACCEPT: see task\n")
        self.approved_with("src/d/three", "three\n")
        for name, to in (("one", "src/x"), ("two", "src/y")):
            os.makedirs(os.path.join(self.repo, *to.split("/")))
            self.git("mv", f"src/d/{name}", f"{to}/{name}")
        self.git("commit", "-qm", "split d")
        self.assert_conflict()


if __name__ == "__main__":
    unittest.main()
