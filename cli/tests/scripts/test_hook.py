#!/usr/bin/env python3
"""Tests for .githooks/pre-commit.
Run: python3 -I tests/scripts/test_hook.py -v"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


FILES = (".githooks/pre-commit", "scripts/check_comments.py", "scripts/ratchet.py", "ruff.toml")
OTHER = "import sys\nsys.exit(\"second check\" if \"scripts/bad.py\" in sys.argv else 0)\n"
RUFF = "#!/bin/sh\n[ \"$1\" = --version ] && echo \"ruff $(cat \"$0.version\")\" || cat scripts/found.json\n"


class PreCommit(unittest.TestCase):
    """The hook, with two check scripts, as git runs it before a commit, and as ork loop runs it with the base commit, over a ruff that prints
    scripts/found.json of the tree it looks at."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="hook-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.repo, self.bin = os.path.join(self.d, "repo"), os.path.join(self.d, "bin")
        for name in FILES:
            os.makedirs(os.path.dirname(os.path.join(self.repo, name)), exist_ok=True)
            shutil.copy(os.path.join(harness.ROOT, name), os.path.join(self.repo, name))
        os.mkdir(self.bin)
        with open(os.path.join(harness.ROOT, "scripts", "ratchet.py")) as f:
            version = next(line.split('"')[1] for line in f if line.startswith("VERSION = "))
        for name, text in (("ruff", RUFF), ("ruff.version", version)):
            with open(os.path.join(self.bin, name), "w") as f:
                f.write(text)
        os.chmod(os.path.join(self.bin, "ruff"), 0o755)
        self.env = dict(os.environ, PATH=f"{self.bin}:/usr/bin:/bin", GIT_CONFIG_GLOBAL="/dev/null")
        self.write("scripts/a.py", "def f():\n    return 1\n")
        self.write("scripts/check_second.py", OTHER)
        self.found()
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("config", "core.hooksPath", ".githooks")

    def write(self, name, text):
        with open(os.path.join(self.repo, name), "w") as f:
            f.write(text)

    def found(self, *more, size=11):
        """What ruff finds in scripts/a.py: the size of f, and one line for each text in more."""
        found = [("C901", f"`f` is too complex ({size} > 10)"), *(("F821", text) for text in more)]
        self.write("scripts/found.json", json.dumps([{"filename": "scripts/a.py", "code": code, "message": text, "location": {"row": 1}}
                                                     for code, text in found]))

    def run_(self, *argv):
        p = subprocess.run(argv, cwd=self.repo, env=self.env, capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr

    def git(self, *args):
        return self.run_("git", "-c", "user.name=t", "-c", "user.email=t@t", *args)

    def loop(self):
        return self.run_(".githooks/pre-commit", "HEAD")

    def test_a_commit_by_hand(self):
        self.found("Undefined name `x`", size=12)
        self.write("scripts/b.py", "x = 1\n")
        with open(os.path.join(self.repo, "logo.png"), "wb") as f:
            f.write(b"\x89PNG\0\xff")
        self.git("add", "scripts/b.py", "logo.png")
        self.assertEqual(self.git("commit", "-qm", "b and an image, a is not staged"), (0, ""))
        code, out = self.git("commit", "-qam", "worse")
        self.assertEqual(code, 1)
        self.assertIn("FAILED scripts/a.py:1 f: F821 Undefined name `x`, 0 -> 1", out)
        self.found(size=12)
        code, out = self.git("commit", "-qam", "only longer")
        self.assertEqual(code, 0)
        self.assertIn("SIZE scripts/a.py:1 f: complexity 11 -> 12 (limit 10)", out)
        self.assertNotIn("FAILED", out)
        self.write("scripts/b.py", "x = 1  # one\n")
        code, out = self.git("commit", "-qam", "a comment")
        self.assertEqual(code, 1)
        self.assertIn("scripts/b.py:1:", out)
        os.remove(os.path.join(self.bin, "ruff"))
        self.write("scripts/b.py", "x = 2\n")
        code, out = self.git("commit", "-qam", "no ruff")
        self.assertEqual(code, 1)
        self.assertIn("uv tool install ruff==", out)

    def test_a_round_of_a_loop(self):
        self.assertEqual(self.loop(), (0, ""))
        self.found(size=12)
        code, out = self.loop()
        self.assertEqual(code, 0)
        self.assertIn("SIZE scripts/a.py:1 f: complexity 11 -> 12 (limit 10)", out)
        self.found()
        self.write("scripts/new.py", "x = 1  # one\n")
        code, out = self.loop()
        self.assertEqual(code, 1)
        self.assertIn("scripts/new.py:1:", out)
        self.assertNotIn("second check", out)
        self.write("scripts/bad.py", "")
        self.assertIn("second check", self.loop()[1])
        self.found("Undefined name `x`")
        for name in FILES[1:3]:
            self.write(name, "")
        code, out = self.loop()
        self.assertEqual(code, 1)
        self.assertIn("F821 Undefined name `x`, 0 -> 1", out)
        self.assertIn("scripts/new.py:1:", out)
        os.remove(os.path.join(self.bin, "ruff"))
        self.assertEqual(self.loop()[0], 2)
        self.assertEqual(self.run_(".githooks/pre-commit", "no-such-commit")[0], 2)

    def test_a_name_that_is_no_file_is_not_opened(self):
        """The sandbox of a round puts a device over files such as .bash_profile, and git still lists them."""
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(os.path.join(self.d, "s"))
        os.symlink(os.path.join(self.d, "s"), os.path.join(self.repo, ".bash_profile"))
        self.assertIn(".bash_profile", self.git("status", "--short")[1])
        self.assertEqual(self.loop(), (0, ""))


if __name__ == "__main__":
    unittest.main()
