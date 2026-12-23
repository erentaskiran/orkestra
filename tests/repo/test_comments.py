#!/usr/bin/env python3
"""Tests for repo/comments.
Run: python3 -I tests/repo/test_comments.py -v"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class NoComments(unittest.TestCase):
    CHECK = os.path.join(os.path.dirname(harness.HERE), "scripts", "check_comments.py")

    def lint(self, name, text):
        d = tempfile.mkdtemp(prefix="ork-comments-")
        self.addCleanup(shutil.rmtree, d)
        path = os.path.join(d, name)
        with open(path, "w") as f:
            f.write(text)
        return subprocess.run([sys.executable, self.CHECK, path], capture_output=True, text=True)

    def test_repo_has_no_comment_lines(self):
        r = subprocess.run([sys.executable, self.CHECK], cwd=os.path.dirname(harness.HERE), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_flags_line_and_trailing_comments(self):
        r = self.lint("a.py", "x = 1\n# a\ny = 2  # b\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.py:2:", r.stderr)
        self.assertIn("a.py:3:", r.stderr)
        r = self.lint("a.sh", "#!/bin/sh\n# a\necho hi  # b\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.sh:2:", r.stderr)
        self.assertIn("a.sh:3:", r.stderr)
        self.assertNotIn("a.sh:1:", r.stderr)

    def test_hash_in_strings_and_shebang_pass(self):
        self.assertEqual(self.lint("a.py", "#!/usr/bin/env python3\nx = '# no'\ny = \"a # b\"\n").returncode, 0)
        self.assertEqual(self.lint("a.sh", "#!/bin/sh\necho '# no' \"a # b\" ${#x} $#\n").returncode, 0)
        self.assertEqual(self.lint("a.txt", "# not code\n").returncode, 0)

    def test_a_staged_image_does_not_stop_the_hook(self):
        d = tempfile.mkdtemp(prefix="ork-comments-")
        self.addCleanup(shutil.rmtree, d)
        with open(os.path.join(d, "a.png"), "wb") as f:
            f.write(b"\x89PNG\xff")
        for argv in (["git", "init", "-q"], ["git", "add", "a.png"]):
            subprocess.run(argv, cwd=d, check=True)
        r = subprocess.run([sys.executable, self.CHECK, "--staged"], cwd=d, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()
