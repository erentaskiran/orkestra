#!/usr/bin/env python3
"""Tests for the tests of a brief round that stand in the place of something the base has.
Run: python3 -I cli/tests/step/test_briefing_paths.py -v"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.state import config
from orkloop.step import briefing


CFG = {k: config.LOOP_KEYS[k][0] for k in ("loop.test_globs", "loop.protected_globs")}


class BaseFileInTheWay(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix="ork-test-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        _, self.repo = harness.new_repo(d)

    def git(self, *args):
        return harness.run("git", "-C", self.repo, *args)

    def path(self, name):
        return os.path.join(self.repo, name)

    def put(self, name, text="new\n"):
        fakelib.write_text(self.path(name), text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        return self.git("rev-parse", "HEAD")

    def tree(self, sha):
        return set(self.git("ls-tree", "-r", sha).splitlines())

    def check(self, base, tests, good):
        for test in [*tests, good]:
            self.put(test)
        chosen = briefing.chosen(self.repo, [*tests, good], base, CFG)
        self.assertEqual(chosen, [good])
        self.git("reset", "-q")
        self.git("--literal-pathspecs", "add", "-f", "--", *chosen)
        self.git("commit", "-qm", "brief")
        before, after = self.tree(base), self.tree("HEAD")
        self.assertEqual(before - after, set())
        self.assertEqual([line.split("\t")[1] for line in after - before], [good])
        briefing.clean(self.repo, [])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_a_file_at_the_top(self):
        self.put("data", "old\n")
        base = self.commit()
        os.remove(self.path("data"))
        self.check(base, ["data/test_x.py", "data/a/b/test_x.py"], "new/test_good.py")
        self.assertEqual(harness.read_file(self.path("data")), "old\n")

    def test_a_file_inside_a_folder(self):
        self.put("tests/data", "old\n")
        base = self.commit()
        os.remove(self.path("tests/data"))
        self.check(base, ["tests/data/a/test_x.py"], "tests/new/test_good.py")
        self.assertEqual(harness.read_file(self.path("tests/data")), "old\n")

    def test_a_symlink(self):
        self.put("real/keep.txt", "old\n")
        os.symlink("real", self.path("link"))
        base = self.commit()
        os.remove(self.path("link"))
        self.check(base, ["link/test_x.py"], "new/test_good.py")
        self.assertEqual(os.readlink(self.path("link")), "real")

    def test_a_submodule(self):
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.git('rev-parse', 'HEAD')},sub")
        os.mkdir(self.path("sub"))
        self.git("commit", "-qm", "base")
        base = self.git("rev-parse", "HEAD")
        self.check(base, ["sub/test_x.py"], "new/test_good.py")
        self.assertTrue(os.path.isdir(self.path("sub")))

    def test_a_folder_of_the_base(self):
        self.put("tests/test_dir.py/inner/keep.txt", "old\n")
        base = self.commit()
        shutil.rmtree(self.path("tests/test_dir.py"))
        self.check(base, ["tests/test_dir.py"], "tests/new/test_good.py")
        self.assertEqual(harness.read_file(self.path("tests/test_dir.py/inner/keep.txt")), "old\n")


if __name__ == "__main__":
    unittest.main()
