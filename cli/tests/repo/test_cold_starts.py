#!/usr/bin/env python3
"""Tests for the line with which a test file says how often it starts ork.py as a process, and why.
Run: python3 -I cli/tests/repo/test_cold_starts.py -v"""
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

GUARD = os.path.join("doubles", "test_orkfork.py")
START = "run([sys.executable, harness.ORK, 'plans'])\n"
LINE = 'COLD_STARTS = 1, "the exit of the process is what it tests"\n'
RUN = """import os, runpy, sys
os.pidfd_open = getattr(os, "pidfd_open", None)
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")"""


class Issue738OwnLine(unittest.TestCase):
    """#738: the guard runs in a copy of the tests in which each file has a twin under a name that no list can know.
    It only reads files, so RUN lets it run also on a system without pidfd, where its class is left out."""

    def guard(self, source, *more):
        """The exit code and the output of the guard beside a new test file with this source and the tests that match more."""
        tmp = tempfile.TemporaryDirectory(prefix="ork-cold-")
        self.addCleanup(tmp.cleanup)
        tests = os.path.join(tmp.name, "tests")
        os.makedirs(os.path.join(tests, "plan"))
        os.symlink(os.path.join(harness.ROOT, "cli", "orkloop"), os.path.join(tmp.name, "orkloop"))
        for pattern in ("cost.json", "*.py", "bin/*.py", "live/*.py", GUARD, *more):
            for name in glob.glob(pattern, root_dir=harness.HERE):
                os.makedirs(os.path.dirname(os.path.join(tests, name)), exist_ok=True)
                for copy in {name, name if name == GUARD else "_twin".join(os.path.splitext(name))}:
                    shutil.copyfile(os.path.join(harness.HERE, name), os.path.join(tests, copy))
        with open(os.path.join(tests, "plan", "test_added.py"), "w", encoding="utf-8") as f:
            f.write(source)
        p = subprocess.run([sys.executable, "-I", "-c", RUN, os.path.join(tests, GUARD),
                            "Issue332ColdStartGuards.test_direct_starts_are_the_known_ones"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=120)
        return p.returncode, p.stdout

    def test_the_line_in_the_file_is_all_that_a_start_needs(self):
        code, out = self.guard(LINE + START, "*/*.py")
        self.assertEqual(code, 0, out)

    def test_a_file_without_a_true_line_fails_and_learns_how_to_write_it(self):
        for case, source in (("no line", START), ("more starts than it says", LINE + START * 2), ("fewer starts than it says", LINE),
                             ("no reason", "COLD_STARTS = 1\n" + START), ("empty reason", 'COLD_STARTS = 1, ""\n' + START)):
            with self.subTest(case=case):
                code, out = self.guard(source)
                self.assertEqual(code, 1, out)
                for text in ("plan/test_added.py", "COLD_STARTS = ", "self.ork"):
                    self.assertIn(text, out)


if __name__ == "__main__":
    unittest.main()
