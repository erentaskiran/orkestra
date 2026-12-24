#!/usr/bin/env python3
"""The sync step leaves the git config of the user as it is, with rerere on (#660).
Run: python3 -I tests/step/test_sync_rerere_config.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import test_sync_rerere



def borrowed(name):
    return getattr(test_sync_rerere.RememberedResolution, name)


class RerereConfig(harness.SyncBase):
    git, fill, in_sync, remember = borrowed("git"), borrowed("fill"), borrowed("in_sync"), borrowed("remember")
    resolutions, settle, said = borrowed("resolutions"), borrowed("settle"), borrowed("said")

    def configs(self, wt):
        common = self.git("rev-parse", "--absolute-git-dir")
        own = self.git("rev-parse", "--absolute-git-dir", cwd=wt)
        home = self.env["HOME"]
        paths = [os.path.join(common, "config"), os.path.join(common, "config.worktree"),
                 os.path.join(own, "config.worktree"), os.path.join(home, ".gitconfig"),
                 os.path.join(home, ".config", "git", "config"), self.env.get("GIT_CONFIG_GLOBAL") or os.devnull]
        return {p: harness.read_file(p) for p in paths}

    def assert_config_kept(self, wt, event):
        before = self.configs(wt)
        self.settle()
        self.assertEqual(len(self.events("sync-conflict")), event, self.said())
        self.assertEqual(self.configs(wt), before)

    def test_a_remembered_resolution_leaves_the_config(self):
        wt, head, base = self.in_sync({"a.txt": "mine\n"}, {"a.txt": "theirs\n"})
        self.remember(head, base, {"a.txt": "both\n"})
        self.assert_config_kept(wt, 1)

    def test_a_failed_merge_leaves_the_config(self):
        wt, head, base = self.in_sync({}, {"other.txt": "o\n"})
        self.git("config", "commit.gpgSign", "true")
        self.git("config", "gpg.program", "false")
        self.assert_config_kept(wt, 0)
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "failed-twice"), self.said())


if __name__ == "__main__":
    unittest.main()
