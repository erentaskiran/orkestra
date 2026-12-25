#!/usr/bin/env python3
"""Tests for scripts/orkloop/attempt/review.py.
Run: python3 -I tests/attempt/test_review.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class ReviewGate(harness.Base):
    def test_attempt_set_cannot_approve(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        out = self.ork("attempt-set", at["attempt"], "--state", "approved", code=3)
        self.assertIn("only by ork review", out)
        self.assertIn("dangerously-skip-review", out)

    def test_review_needs_a_review_dispatch(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.assertIn("no review worker was dispatched",
                      self.ork("review", at["attempt"], "--verdict", "pass", code=3))
        self.ork("dispatch", at["attempt"], "--role", "review")
        self.assertIn("APPROVED", self.ork("review", at["attempt"], "--verdict", "pass"))

    def test_skip_review_is_logged_and_shown_at_close(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.ork("review", at["attempt"], "--dangerously-skip-review", code=2)
        self.assertIn("WITHOUT REVIEW", self.ork("review", at["attempt"], "--dangerously-skip-review",
                                                 "--reason", "docs only, user agreed"))
        self.assertIn("review skipped: docs only", self.ork("status"))
        self.ork("land", at["attempt"])
        self.assertIn("Review skipped: j/T1.1 | docs only, user agreed", self.ork("close", "j"))

    def test_commit_after_approval_needs_a_new_review(self):
        self.task(1)
        at = self.through_review(1)
        self.work(at["wt"], "src/t1.txt", "orkestra added docs after the review\n")
        self.assertIn("head moved", self.ork("land", at["attempt"], code=3))
        self.ork("verify", at["attempt"])
        self.assertIn("no review worker was dispatched for j/T1.1 round 1",
                      self.ork("review", at["attempt"], "--verdict", "pass", code=3))
        self.review(at["attempt"], "--verdict", "pass")
        self.assertIn("MERGED", self.ork("land", at["attempt"]))

    def test_round_two_dispatch_carries_the_fix_diff_and_blockers(self):
        self.task(1)
        at = self.start(1)
        old = self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "block", "--blockers", "1")
        new = self.work(at["wt"], "src/t1.txt", "fixed\n")
        self.ork("verify", at["attempt"])
        self.ork("dispatch", at["attempt"], "--role", "review", code=2)
        blockers = os.path.join(self.d, "blockers.txt")
        with open(blockers, "w") as f:
            f.write("- critical | blocks: yes | t1 is wrong\n")
        out = self.ork("dispatch", at["attempt"], "--role", "review", "--previous-blockers", blockers)
        self.assertIn(f"DIFF: git diff {old} {new}", out)
        self.assertIn("ROUND: 2", out)
        self.assertIn("t1 is wrong", out)

    def test_large_fix_after_block_is_a_new_attempt(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "block", "--blockers", "1")
        self.work(at["wt"], "src/t1.txt", "".join(f"line {i}\n" for i in range(30)))
        self.assertIn("limit.fix_lines", self.ork("verify", at["attempt"], code=1))


class ReviewFixes(harness.Base):
    def test_fix_cap_survives_a_second_verify(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "block", "--blockers", "1")
        self.work(at["wt"], "src/t1.txt", "fixed\n")
        self.ork("verify", at["attempt"])
        self.work(at["wt"], "src/t1.txt", "".join(f"line {i}\n" for i in range(200)))
        self.assertIn("limit.fix_lines", self.ork("verify", at["attempt"], code=1))

    def test_newest_brief_check_counts(self):
        self.task(1)
        self.ork("brief-check", "j", "1")
        with open(os.path.join(self.repo, "src", "t1.txt"), "w") as f:
            f.write("already there\n")
        harness.run("git", "-C", self.repo, "add", "."); harness.run("git", "-C", self.repo, "commit", "-qm", "t1 lands elsewhere")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")
        self.ork("brief-check", "j", "1", code=1)
        at = json.loads(self.ork("attempt-new", "j", "1"))
        self.assertIn("brief-check", self.ork("dispatch", at["attempt"], code=3))

    def test_preflight_no_run_does_not_unlock(self):
        self.ork("plan-new", "Other", "--id", "k")
        self.ork("plan-set", "k", "--repo", self.repo, "--landing", "pr", "--suite", "true", "--done-cond", "x")
        self.ork("plan-move", "k", "next")
        self.ork("task-add", "k", "1", "--title", "t", "--accept", "false")
        self.assertIn("does not unlock", self.ork("preflight", "k", "--no-run"))
        self.ork("attempt-new", "k", "1", code=3)

    def test_replace_with_the_wrong_prefix(self):
        self.ork("decide", "j", "one")
        self.ork("decide", "j", "two", "--replace", "P1", code=2)
        self.assertIn("D1", self.ork("decide", "j", "two", "--replace", "D1"))

    def test_skip_resets_the_round_count(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "block", "--blockers", "1")
        self.work(at["wt"], "src/t1.txt", "fix\n")
        self.ork("verify", at["attempt"])
        self.ork("review", at["attempt"], "--dangerously-skip-review", "--reason", "user said so")
        self.work(at["wt"], "src/t1.txt", "fix 2\n")
        self.ork("verify", at["attempt"])
        self.assertIn("ROUND: 1", self.ork("dispatch", at["attempt"], "--role", "review"))


if __name__ == "__main__":
    unittest.main()
