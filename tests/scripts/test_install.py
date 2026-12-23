#!/usr/bin/env python3
"""Tests for install.sh.
Run: python3 -I tests/scripts/test_install.py -v"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue434Requirements(unittest.TestCase):
    """--check outside a repository, with doubles for git and gh."""

    def check(self, version):
        with tempfile.TemporaryDirectory(prefix="install-test-") as d:
            git = f'[ "$1" = --version ] && echo "git version {version}"'
            for name, body in (("git", git), ("gh", "exit 1")):
                with open(os.path.join(d, name), "w") as f:
                    f.write(f"#!/bin/sh\n{body}\n")
                os.chmod(os.path.join(d, name), 0o755)
            p = subprocess.run(["bash", os.path.join(harness.ROOT, "install.sh"), "--check"], cwd=d, capture_output=True,
                               text=True, env=dict(os.environ, HOME=d, PATH=d + os.pathsep + os.environ["PATH"]))
        return p.returncode, p.stdout

    def test_git_is_judged_by_its_version(self):
        for version, code, mark in (("2.56.0", 0, "ok  "), ("2.17.1", 0, "ok  "), ("3.0.1", 0, "ok  "),
                                    ("2.39.3 (Apple Git-145)", 0, "ok  "), ("2.16.9", 1, "MISS"), ("1.99.0", 1, "MISS")):
            with self.subTest(version=version):
                got, out = self.check(version)
                self.assertIn(f"{mark}  git >= 2.17", out)
                self.assertEqual(got, code, out)


if __name__ == "__main__":
    unittest.main()
