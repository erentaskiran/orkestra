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
WRONG = {
    "live/no_line.py": START,
    "too_many.py": LINE + START * 2,
    "plan/test_too_few.py": LINE,
    "plan/test_no_reason.py": "COLD_STARTS = 1\n" + START,
    "plan/test_empty_reason.py": 'COLD_STARTS = 1, ""\n' + START,
}
RUN = """import os, runpy, sys
os.pidfd_open = getattr(os, "pidfd_open", None)
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")"""


class Issue738OwnLine(unittest.TestCase):
    """#738: the guard runs in a copy of the tests in which each file has a twin under a name that no list can know.
    It only reads files, so RUN lets it run also on a system without pidfd, where its class is left out."""

    def guard(self, added, *more):
        """The exit code and the output of the guard beside these new files and the tests that match more."""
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
        for name, source in added.items():
            with open(os.path.join(tests, name), "w", encoding="utf-8") as f:
                f.write(source)
        p = subprocess.run([sys.executable, "-I", "-c", RUN, os.path.join(tests, GUARD),
                            "Issue332ColdStartGuards.test_direct_starts_are_the_known_ones"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=120)
        return p.returncode, p.stdout

    def test_the_line_in_the_file_is_all_that_a_start_needs(self):
        code, out = self.guard({"plan/test_added.py": LINE + START}, "*/*.py")
        self.assertEqual(code, 0, out)

    def test_each_file_without_a_true_line_is_named_and_learns_how_to_write_it(self):
        for added, *more in [({name: source},) for name, source in WRONG.items()] + [(WRONG, "*/*.py")]:
            with self.subTest(files=list(added)):
                code, out = self.guard(added, *more)
                self.assertEqual(code, 1, out)
                for text in (*added, "COLD_STARTS = ", "self.ork"):
                    self.assertIn(text, out)


if __name__ == "__main__":
    unittest.main()
