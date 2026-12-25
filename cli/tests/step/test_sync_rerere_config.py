#!/usr/bin/env python3
"""The sync step leaves the git config of the user as it is, with rerere on (#660).
Run: python3 -I cli/tests/step/test_sync_rerere_config.py -v"""
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class RerereConfig(harness.SyncBase):
    def git(self, *args, cwd=None, code=0):
        p = subprocess.run(["git", "-C", cwd or self.repo, *args], env=self.env, capture_output=True, encoding="utf-8")
        self.assertEqual(p.returncode, code, f"git {' '.join(args)}: {p.stdout}{p.stderr}")
        return p.stdout.strip()

    def write(self, root, path, text):
        with open(os.path.join(root, path), "w") as f:
            f.write(text)

    def in_sync(self, path, mine, theirs):
        """L1 in phase sync with rerere on: its attempt holds mine in path, the newest base theirs."""
        aid, wt, head = self.approved("src/land.txt")
        self.record(head)
        self.write(wt, path, mine)
        self.git("add", "-A", cwd=wt)
        self.git("commit", "-qm", "more work", cwd=wt)
        head = self.git("rev-parse", "HEAD", cwd=wt)
        self.sql("UPDATE attempts SET head=? WHERE id=?", head, aid)
        self.record(head)
        other = "a.txt" if theirs else "other.txt"
        base = self.push_other(other, theirs or "o\n")
        self.git("fetch", "-q", "origin", "main")
        self.sql("UPDATE loops SET phase='sync', state='running', verified_head=? WHERE id=1", head)
        self.git("config", "rerere.enabled", "true")
        self.git("config", "rerere.autoupdate", "true")
        self.scenario("green", [{"hang": True}])
        self.scenario("review", [{"hang": True}])
        return wt, head, base

    def remember(self, head, base, path, text):
        scratch = os.path.join(self.d, "scratch")
        self.git("worktree", "add", "-q", "--detach", scratch, head)
        self.git("merge", "--no-ff", "--no-edit", base, cwd=scratch, code=1)
        self.write(scratch, path, text)
        self.git("rerere", cwd=scratch)
        self.git("worktree", "remove", "--force", scratch)

    def settle(self):
        self.tick(post=False)
        for _ in range(6):
            opened = self.sql("SELECT seq, kind FROM loop_units WHERE loop=1 AND outcome IS NULL ORDER BY seq")
            if not opened or opened[0][1] == "round":
                return
            self.round(1, opened[0][0], post=False)
        self.fail(f"the loop did not settle: {self.units()}")

    def configs(self, wt):
        common = self.git("rev-parse", "--absolute-git-dir")
        own = self.git("rev-parse", "--absolute-git-dir", cwd=wt)
        home = self.env["HOME"]
        paths = [os.path.join(common, "config"), os.path.join(common, "config.worktree"),
                 os.path.join(own, "config.worktree"), os.path.join(home, ".gitconfig"),
                 os.path.join(home, ".config", "git", "config"), self.env.get("GIT_CONFIG_GLOBAL") or os.devnull]
        return {p: harness.read_file(p) for p in paths}

    def assert_config_kept(self, wt, conflicts):
        before = self.configs(wt)
        self.settle()
        self.assertEqual(len(self.events("sync-conflict")), conflicts, self.units())
        self.assertEqual(self.configs(wt), before)

    def test_a_remembered_resolution_leaves_the_config(self):
        wt, head, base = self.in_sync("a.txt", "mine\n", "theirs\n")
        self.remember(head, base, "a.txt", "both\n")
        self.assert_config_kept(wt, 1)

    def test_a_failed_merge_leaves_the_config(self):
        wt, head, base = self.in_sync("a.txt", "mine\n", None)
        self.git("config", "commit.gpgSign", "true")
        self.git("config", "gpg.program", "false")
        self.assert_config_kept(wt, 0)
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "failed-twice"), self.units())


if __name__ == "__main__":
    unittest.main()
