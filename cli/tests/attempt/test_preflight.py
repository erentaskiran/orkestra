#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/preflight.py.
Run: python3 -I cli/tests/attempt/test_preflight.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Preflight(harness.Base):
    def test_first_attempt_needs_preflight(self):
        self.ork("plan-new", "Other", "--id", "k")
        self.ork("plan-set", "k", "--repo", self.repo, "--landing", "pr", "--suite", "true", "--done-cond", "x")
        self.ork("plan-move", "k", "next")
        self.ork("task-add", "k", "1", "--title", "t", "--accept", "false")
        self.assertIn("ork preflight k", self.ork("attempt-new", "k", "1", code=3))
        self.ork("preflight", "k")
        self.ork("attempt-new", "k", "1")

    def test_stale_local_base_and_moved_paths(self):
        self.task(1)
        other = os.path.join(self.d, "other")
        harness.run("git", "clone", "-q", self.origin, other)
        harness.run("git", "-C", other, "config", "user.name", "o"); harness.run("git", "-C", other, "config", "user.email", "o@o")
        with open(os.path.join(other, "src", "m.txt"), "w") as f:
            f.write("someone else\n")
        harness.run("git", "-C", other, "commit", "-qam", "teammate changed m"); harness.run("git", "-C", other, "push", "-q")
        out = self.ork("preflight", "j")
        self.assertIn("local main is 1 commits behind origin/main", out)
        self.assertIn("touch task paths", out)
        self.assertIn("teammate changed m", out)

    def test_red_suite_on_base_fails_and_none_setup_is_no_setup(self):
        self.ork("plan-set", "j", "--suite", "test -f nope.txt", "--setup", "none")
        out = self.ork("preflight", "j", code=1)
        self.assertIn("the suite fails on the base", out)
        self.assertNotIn("SETUP failed", out)


class Issue615Bare(harness.Base):
    """#615: a local landing merges into a checkout, so preflight refuses a bare repository."""

    def test_a_bare_repository(self):
        bare = os.path.join(self.d, "bare.git")
        harness.run("git", "clone", "-q", "--bare", self.repo, bare)
        harness.run("git", "-C", bare, "config", "user.name", "t"); harness.run("git", "-C", bare, "config", "user.email", "t@t")
        why = f"- {bare} is a bare repository and landing local merges into a checkout: give --repo a checkout, or another --landing"
        self.ork("plan-set", "j", "--repo", bare, "--landing", "local", "--suite", "true", "--done-cond", "x")
        out = self.ork("preflight", "j", code=1)
        self.assertIn("PREFLIGHT FAILED", out)
        self.assertIn(why, out)
        self.ork("plan-set", "j", "--landing", "pr")
        self.assertNotIn("bare repository", self.ork("preflight", "j", "--no-run", code=1))
        self.ork("plan-set", "j", "--repo", self.repo, "--landing", "local")
        self.assertIn("PREFLIGHT OK j", self.ork("preflight", "j"))


class LocalPreflight(harness.Base):
    landing = "local"

    def test_repo_without_remote_passes_preflight(self):
        bare = os.path.join(self.d, "noremote")
        harness.run("git", "init", "-q", "-b", "main", bare)
        harness.run("git", "-C", bare, "config", "user.name", "t"); harness.run("git", "-C", bare, "config", "user.email", "t@t")
        with open(os.path.join(bare, "a.txt"), "w") as f:
            f.write("a\n")
        harness.run("git", "-C", bare, "add", "."); harness.run("git", "-C", bare, "commit", "-qm", "init")
        self.ork("plan-new", "No remote", "--id", "k")
        self.ork("plan-set", "k", "--repo", bare, "--suite", "test -f a.txt", "--done-cond", "x")
        self.ork("plan-move", "k", "next")
        self.ork("task-add", "k", "1", "--title", "t", "--accept", "false")
        self.assertIn("PREFLIGHT OK k", self.ork("preflight", "k"))
        self.ork("attempt-new", "k", "1")

    def test_a_missing_base_is_named(self):
        empty = os.path.join(self.d, "empty")
        harness.run("git", "init", "-q", "-b", "main", empty)
        for repo, base in ((empty, "main"), (self.repo, "gone")):
            with self.subTest(base=base):
                self.ork("plan-set", "j", "--repo", repo, "--base", base)
                out = self.ork("preflight", "j", code=1)
                self.assertIn(f"- base {base} does not exist", out)
                self.assertNotIn("fatal", out)

    def test_task_add_brief_must_be_a_file(self):
        out = self.ork("task-add", "j", "1", "--title", "t", "--accept", "true",
                       "--brief", "ROLE: implement\nTASK: x\n", code=2)
        self.assertIn("is not a file", out)
        self.assertNotIn("Traceback", out)

    def test_briefs_default_under_ork_state(self):
        self.env["HOME"] = os.path.join(self.d, "home")
        self.env.pop("ORK_BRIEFS")
        self.task(1)
        self.assertTrue(os.path.isfile(os.path.join(self.env["ORK_STATE"], "briefs", "j", "T1.md")))
        self.assertFalse(os.path.exists(os.path.join(self.d, "home", ".local", "share", "orkestra", "briefs")))


if __name__ == "__main__":
    unittest.main()
