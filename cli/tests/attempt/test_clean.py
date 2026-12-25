#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/clean.py.
Run: python3 -I cli/tests/attempt/test_clean.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue270LiveLoopWorktree(harness.Steps):
    def merged(self):
        aid, wt = self.started()[:2]
        [(branch,)] = self.sql("SELECT branch FROM attempts WHERE id=?", aid)
        tip = harness.run("git", "-C", self.repo, "rev-parse", f"refs/heads/{branch}")
        self.sql("UPDATE attempts SET state='merged', head=? WHERE id=?", tip, aid)
        return aid, wt

    def attempt_state(self, aid):
        [(s,)] = self.sql("SELECT state FROM attempts WHERE id=?", aid)
        return s

    def set_loop(self, phase, state):
        self.sql("UPDATE loops SET phase=?, state=? WHERE id=1", phase, state)

    def test_clean_cleanup_and_reconcile_keep_a_live_loops_worktree(self):
        aid, wt = self.merged()
        commands = (("clean", aid), ("clean", "--job", "j"), ("cleanup",), ("reconcile", "j"))
        for phase, state in (("distill", "running"), ("distill", "parked"), ("land", "waiting:merge"),
                             ("contract", "paused")):
            self.set_loop(phase, state)
            for cmd in commands:
                with self.subTest(loop=f"{phase}/{state}", cmd=cmd):
                    out = self.ork(*cmd)
                    self.assertIn(f"keep   {aid} (loop live", out)
                    self.assertNotIn(f"remove {aid}", out)
                    self.assertTrue(os.path.isdir(wt))
                    self.assertTrue(os.path.isfile(os.path.join(wt, ".git")))
                    self.assertEqual(self.attempt_state(aid), "merged")
        self.assertIn(f"keep   {aid} (loop live", self.ork("cleanup", "--dry-run"))

    def test_cancelled_loop_lets_clean_remove_it(self):
        aid, wt = self.merged()
        self.set_loop("distill", "parked")
        self.ork("loop", "cancel", "L1")
        self.assertEqual(self.attempt_state(aid), "merged")
        self.assertIn(f"remove {aid} (merged)", self.ork("clean", aid))
        self.assertFalse(os.path.exists(wt))
        self.assertEqual(self.attempt_state(aid), "cleaned")

    def test_done_loop_lets_reconcile_remove_it(self):
        aid, wt = self.merged()
        self.set_loop("done", "done")
        self.assertIn(f"remove {aid} (merged)", self.ork("reconcile", "j"))
        self.assertFalse(os.path.exists(wt))
        self.assertEqual(self.attempt_state(aid), "cleaned")

    def in_collect_step(self):
        aid, wt = self.started()[:2]
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.tick()
        self.wait_rc(1, 2)
        return aid, wt

    def test_removed_worktree_parks_worktree_missing(self):
        aid, wt = self.in_collect_step()
        harness.run("git", "-C", self.repo, "worktree", "remove", "--force", wt)
        self.assertFalse(os.path.exists(wt))
        self.tick()
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "worktree-missing"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='worktree-missing'")
        self.assertIn(wt, detail)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='git-tamper'"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE detail LIKE '%does not point to%'"), [(0,)])

    def test_deleted_dotgit_in_an_existing_worktree_is_still_git_tamper(self):
        aid, wt = self.in_collect_step()
        os.unlink(os.path.join(wt, ".git"))
        self.tick()
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "git-tamper"))
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE kind='git-tamper' AND detail LIKE '%does not point to%'"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='worktree-missing'"), [(0,)])

    def test_discard_keeps_a_live_loops_attempt_discarded(self):
        aid, wt = self.started()[:2]
        out = self.ork("discard", "j", "--yes", "--reason", "x")
        self.assertIn(f"keep   {aid} (loop live", out)
        self.assertTrue(os.path.isdir(wt))
        self.assertEqual(self.attempt_state(aid), "discarded")
        self.sql("UPDATE loops SET state='cancelled' WHERE id=1")
        self.assertIn(f"remove {aid} (discarded", self.ork("clean", aid))
        self.assertFalse(os.path.exists(wt))
        self.assertEqual(self.attempt_state(aid), "cleaned")


if __name__ == "__main__":
    unittest.main()
