#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/sync.py: the copy kept before a merge in progress is aborted (#682).
Run: python3 -I tests/step/test_sync_copy.py -v"""
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

NEW = "n\u00e9w a\nb.txt"


class CopyBeforeAbort(harness.SyncBase):
    def git(self, *args, cwd=None, code=0):
        p = subprocess.run(["git", "-C", cwd or self.repo, *args], env=self.env, capture_output=True, encoding="utf-8",
                           errors="replace")
        self.assertEqual(p.returncode, code, f"git {' '.join(args)}: {p.stdout}{p.stderr}")
        return p.stdout

    def text(self, root, path, text):
        with open(os.path.join(root, path), "w") as f:
            f.write(text)

    def in_merge(self):
        """L1 in phase sync, and a merge of the newest base left in progress in its worktree."""
        aid, wt, head = self.approved("src/land.txt")
        self.record(head)
        for path, text in {".gitignore": "*.log\n", "a.txt": "mine\n", "gone.txt": "mine\n", "keep.txt": "k\n"}.items():
            self.text(wt, path, text)
        self.git("add", "-A", cwd=wt)
        self.git("commit", "-qm", "more work", cwd=wt)
        head = self.git("rev-parse", "HEAD", cwd=wt).strip()
        self.sql("UPDATE attempts SET head=? WHERE id=?", head, aid)
        self.record(head)
        for path in ("a.txt", "gone.txt", "brought.txt"):
            base = self.push_other(path, "theirs\n")
        self.git("fetch", "-q", "origin", "main")
        self.sql("UPDATE loops SET phase='sync', state='running', verified_head=? WHERE id=1", head)
        self.scenario("green", [{"hang": True}])
        self.git("merge", "--no-ff", "--no-edit", base, cwd=wt, code=1)
        return wt, head, base

    def settle(self):
        self.tick(post=False)
        for _ in range(6):
            opened = self.sql("SELECT seq, kind FROM loop_units WHERE loop=1 AND outcome IS NULL ORDER BY seq")
            if not opened or opened[0][1] == "round":
                return
            self.round(1, opened[0][0], post=False)
        self.fail(f"the loop did not settle: {self.loop_row()}")

    def state_of(self, wt):
        gitdir = self.git("rev-parse", "--absolute-git-dir", cwd=wt).strip()
        out = {}
        for path in (os.path.join(gitdir, "MERGE_HEAD"), os.path.join(gitdir, "index"),
                     *(os.path.join(wt, p) for p in ("a.txt", "gone.txt", "keep.txt", "brought.txt"))):
            with open(path, "rb") as f:
                out[path] = f.read()
        return out

    def test_the_copy_holds_the_tracked_files_as_on_the_disk(self):
        wt, head, base = self.in_merge()
        self.text(wt, "a.txt", "by hand\n")
        self.text(wt, NEW, "staged new\n")
        self.text(wt, "forced.log", "ignored\n")
        self.text(wt, "keep.txt", "staged edit\n")
        self.git("add", "-f", "--", NEW, "forced.log", "keep.txt", cwd=wt)
        os.remove(os.path.join(wt, "gone.txt"))
        self.text(wt, "loose.txt", "loose\n")
        self.git("init", "-q", "nested", cwd=wt)
        self.settle()
        [(ref, detail)] = self.sql("SELECT ref, detail FROM events WHERE kind='sync-kept'")
        self.assertEqual(ref, "L1")
        command = detail[detail.index("git show "):]
        sha = command.split()[-1]
        self.assertEqual(self.git("rev-list", "--parents", "-n1", sha).split(), [sha, head])
        names = self.git("diff", "--name-only", "--no-renames", "-z", head, sha).split("\0")[:-1]
        self.assertEqual(sorted(names), sorted(["a.txt", NEW, "forced.log", "keep.txt", "gone.txt", "brought.txt"]))
        for path, text in {"a.txt": "by hand\n", NEW: "staged new\n", "forced.log": "ignored\n",
                           "keep.txt": "staged edit\n"}.items():
            self.assertEqual(self.git("show", f"{sha}:{path}"), text)
        self.assertEqual(self.git("ls-tree", "--name-only", sha, "gone.txt"), "")
        self.assertIn(sha, self.git("for-each-ref", "--format=%(objectname)", "refs/ork/").split())
        shown = subprocess.run(command, shell=True, cwd=self.repo, env=self.env, capture_output=True, text=True,
                               errors="replace")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("+by hand", shown.stdout)
        self.assertEqual(harness.read_file(os.path.join(wt, "loose.txt")), "loose\n")
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT base_sha FROM attempts"), [(base,)])
        self.assertEqual(self.git("rev-parse", "MERGE_HEAD", cwd=wt).strip(), base)

    def test_a_copy_that_fails_leaves_the_merge_as_it_is(self):
        wt, _head, _base = self.in_merge()
        self.text(wt, "a.txt", "by hand\n")
        before = self.state_of(wt)
        locked = os.path.join(wt, "keep.txt")
        os.chmod(locked, 0)
        try:
            self.settle()
        finally:
            os.chmod(locked, 0o644)
        errors = [e for (e,) in self.sql("SELECT error FROM loop_units WHERE role='sync'")]
        self.assertTrue(errors)
        for error in errors:
            self.assertIn("cannot keep a copy", error)
            self.assertIn("Permission denied", error)
        self.assertEqual(self.state_of(wt), before)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='sync-kept'"), [(0,)])
        self.assertEqual(self.git("for-each-ref", "refs/ork/sync-kept/"), "")


if __name__ == "__main__":
    unittest.main()
