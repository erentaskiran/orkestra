#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/tree.py.
Run: python3 -I cli/tests/attempt/test_tree.py -v"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import tree


class Issue584InTheWay(unittest.TestCase):
    """What a merge of a branch would take from the user without a word. The merge itself then shows that this is true.
    GIT_TRACE makes each git write to stderr, as a warning does."""

    def put(self, path, text):
        os.makedirs(os.path.dirname(os.path.join(self.repo, path)), exist_ok=True)
        with open(os.path.join(self.repo, path), "w") as f:
            f.write(text)

    def test_in_the_way(self):
        scratch = tempfile.TemporaryDirectory(prefix="ork-test-")
        self.addCleanup(scratch.cleanup)
        self.repo = scratch.name

        def git(*args):
            return harness.run("git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@localhost", *args)
        git("init", "-q", "-b", "main")
        self.put(".gitignore", "*own*\nç*\n")
        self.put("known/b", "a\n")
        self.put("own.old", "a\n")
        os.symlink("known", os.path.join(self.repo, "link"))
        git("add", "-f", ".")
        git("commit", "-qm", "a")
        for i, (name, adds, mine, lost) in enumerate((
                ("the same file", "own.env", "own.env", ["own.env"]),
                ("a name that git quotes", "ç d", "ç d", ["ç d"]),
                ("a name that starts with a space", " own", " own", [" own"]),
                ("a name that is no UTF-8", "own\udcff", "own\udcff", ["own\udcff"]),
                ("a name that git could read as a pattern", ":own", ":own/a", [":own/a"]),
                ("a file where the branch has a folder", "own/a/b", "own", ["own"]),
                ("a folder where the branch has a file", "own", "own/a/b", ["own/a/b"]),
                ("another file in the same folder", "own/b", "own/a", []),
                ("a tracked link to a folder that becomes a folder", "link/b", None, []),
                ("the base has added it too", "both", None, []),
                ("the base has stopped tracking it", "new", "own.old", []),
                ("no file of the user", "own.env", None, []))):
            with self.subTest(name):
                git("checkout", "-q", "-B", f"t{i}", "main")
                if adds == "link/b":
                    os.remove(os.path.join(self.repo, "link"))
                self.put(adds, "branch\n")
                git("add", "-f", "-A")
                git("commit", "-qm", "b")
                git("checkout", "-q", "-B", f"m{i}", "main")
                if adds == "both":
                    self.put(adds, "branch\n")
                    git("add", adds)
                    git("commit", "-qm", "c")
                if mine == "own.old":
                    git("rm", "-q", "--cached", mine)
                    git("commit", "-qm", "c")
                if mine:
                    self.put(mine, "mine\n")
                self.assertEqual(git("status", "--porcelain"), "")
                with mock.patch.dict(os.environ, GIT_TRACE="1"):
                    self.assertEqual(tree.in_the_way(self.repo, f"t{i}"), lost)
                git("merge", "-q", "--no-ff", "-m", "m", f"t{i}")
                full = os.path.join(self.repo, mine or adds)
                kept = os.path.isfile(full) and harness.read_file(full) == "mine\n"
                self.assertEqual(kept, bool(mine and not lost))
                git("clean", "-qfdx")

    def test_a_name_that_is_no_text_can_be_said(self):
        self.assertEqual(tree.listed(["a\udcff", "b", "c", "d"]), "a\ufffd, b, c and 1 more")


if __name__ == "__main__":
    unittest.main()
