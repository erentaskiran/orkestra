#!/usr/bin/env python3
"""Tests that only the line in a test file allows its starts of ork.py, and that the number in it is exact.
Run: python3 -I cli/tests/repo/test_cold_starts_exact.py -v"""
import ast
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

GUARD = os.path.join("doubles", "test_orkfork.py")
START = "run([sys.executable, harness.ORK, 'plans'])\n"
TWO = 'COLD_STARTS = 2, "the exit of the process is what it tests"\n'
RUN = """import os, runpy, sys
os.pidfd_open = getattr(os, "pidfd_open", None)
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")"""


def without_line(source):
    lines = source.splitlines(keepends=True)
    for x in reversed(ast.parse(source).body):
        if isinstance(x, ast.Assign) and [ast.unparse(y) for y in x.targets] == ["COLD_STARTS"]:
            del lines[x.lineno - 1:x.end_lineno]
    return "".join(lines)


class Issue738ExactLine(unittest.TestCase):
    """#738: the guard runs in a copy of the tests, under the real names of the files."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ork-cold-")
        self.addCleanup(tmp.cleanup)
        self.tests = os.path.join(tmp.name, "tests")
        os.symlink(os.path.join(harness.ROOT, "cli", "orkloop"), os.path.join(tmp.name, "orkloop"))
        for pattern in ("cost.json", "*.py", "bin/*.py", "live/*.py", "*/test_*.py"):
            for name in glob.glob(pattern, root_dir=harness.HERE):
                os.makedirs(os.path.dirname(os.path.join(self.tests, name)), exist_ok=True)
                shutil.copyfile(os.path.join(harness.HERE, name), os.path.join(self.tests, name))

    def write(self, name, source):
        with open(os.path.join(self.tests, name), "w", encoding="utf-8") as f:
            f.write(source)

    def guard(self):
        p = subprocess.run([sys.executable, "-I", "-c", RUN, os.path.join(self.tests, GUARD),
                            "Issue332ColdStartGuards.test_direct_starts_are_the_known_ones"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=120)
        return p.returncode, p.stdout

    def test_each_file_that_loses_its_line_is_named(self):
        lost = []
        for name in glob.glob("**/*.py", root_dir=self.tests, recursive=True):
            with open(os.path.join(self.tests, name), encoding="utf-8") as f:
                source = f.read()
            if without_line(source) != source:
                self.write(name, without_line(source))
                lost.append(name)
        self.assertLessEqual({"harness.py", os.path.join("live", "scenarios.py")}, set(lost))
        code, out = self.guard()
        self.assertEqual(code, 1, out)
        for name in lost:
            self.assertIn(name, out)

    def test_the_number_in_the_line_is_not_an_upper_limit(self):
        name = os.path.join("plan", "test_added.py")
        for starts, want in ((2, 0), (1, 1)):
            with self.subTest(starts=starts):
                self.write(name, TWO + START * starts)
                code, out = self.guard()
                self.assertEqual(code, want, out)
                if want:
                    self.assertIn(name, out)
                    self.assertIn("COLD_STARTS = ", out)

    def test_the_guard_names_no_central_list(self):
        with open(os.path.join(harness.HERE, GUARD), encoding="utf-8") as f:
            self.assertIsNone(re.search(r"\bDIRECT\b", f.read()))


if __name__ == "__main__":
    unittest.main()
