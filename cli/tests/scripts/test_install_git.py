#!/usr/bin/env python3
"""Tests for the oldest git that docs/setup.md and install.sh accept.
Run: python3 -I cli/tests/scripts/test_install_git.py -v"""
import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue706OldestGit(unittest.TestCase):
    """ork runs `git rev-parse --path-format`, which came with git 2.31."""

    def setUp(self):
        with open(os.path.join(harness.ROOT, "docs", "setup.md"), encoding="utf-8") as f:
            self.stated = [line for line in f.read().splitlines() if re.search(r"git \d+\.\d+ or newer", line)]
        self.assertEqual(len(self.stated), 1, self.stated)
        self.oldest = re.search(r"git (\d+\.\d+) or newer", self.stated[0]).group(1)

    def check(self, version):
        """The exit code of install.sh --check and its line about git, on a machine with that version of git."""
        with tempfile.TemporaryDirectory(prefix="install-test-") as d:
            for name, body in (("git", f'echo "git version {version}"'), ("gh", "exit 1")):
                with open(os.path.join(d, name), "w") as f:
                    f.write(f"#!/bin/sh\n{body}\n")
                os.chmod(os.path.join(d, name), 0o755)
            p = subprocess.run(["bash", os.path.join(harness.ROOT, "install.sh"), "--check"], cwd=d, capture_output=True,
                               text=True, env=dict(os.environ, HOME=d, PATH=d + os.pathsep + os.environ["PATH"]))
        return p.returncode, "".join(line for line in p.stdout.splitlines() if "git >=" in line)

    def test_the_installer_refuses_what_is_older_and_takes_the_stated_version(self):
        for version, code, mark in (("2.30.9", 1, "MISS"), (f"{self.oldest}.0", 0, "ok  ")):
            with self.subTest(version=version):
                got, line = self.check(version)
                self.assertEqual((got, line[:4]), (code, mark), line)
                self.assertRegex(line, rf"git >= {re.escape(self.oldest)}(?!\d)")

    def test_the_reason_is_not_a_command_that_older_versions_have(self):
        for text in (self.stated[0], self.check(f"{self.oldest}.0")[1]):
            self.assertNotIn("worktree remove", text)


if __name__ == "__main__":
    unittest.main()
