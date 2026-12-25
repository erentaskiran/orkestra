#!/usr/bin/env python3
"""Tests for cli/orkloop/brief/impact.py.
Run: python3 -I cli/tests/brief/test_impact.py -v"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.brief import impact
from orkloop.state import config


REPO = harness.ROOT
FILES = {
    "src/timer.py": "import os\nDEFAULT_WAIT = 30 * 60\ndef wait_for(seconds):\n    return seconds\nclass Clock:\n    pass\n",
    "src/other.py": "LIMIT = 30 * 60 + 60\n",
    "tests/test_folded.py": "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(limit(), str(30 * 60 + 60))\n",
    "tests/test_product.py": "WAIT = 30 * 60\nX = 1\nAGAIN = 30 * 60\n",
    "tests/test_literal.py": "import unittest\n\nZ = 1860\n",
    "tests/test_fstring.py": 'ARG = f"RuntimeMaxSec={30 * 60 + 60}"\n',
    "tests/test_negative.py": "N = -(30 * 60)\n",
    "tests/test_unrelated.py": (
        "A = 29 * 60\nB = 18000\nC = 1800.0\nD = True\nE = minutes * 60\nF = \"RuntimeMaxSec=1800\"\n"
        "G = 5 // 0\nH = -(2 ** 3) % 7\n\n\ndef wait_for():\n    return 0\n\n\nwait_for()\n"
    ),
    "tests/test_names.py": "import os\nfrom src.timer import wait_for\n",
    "tests/test_import.py": "import src.timer\n\nsrc.timer.wait_for(1)\n",
    "tests/sub/test_attr.py": "from src import timer as t\n\nt.os\nc = t.Clock()\n",
    "tests/test_doc.py": '"""Covers loop.step_timeout_m and kind=\'merge-wait\'."""\n',
    "tests/test_kind_sql.py": 'Q = "SELECT detail FROM events WHERE kind=\'merge-wait\'"\n',
    "tests/test_kind_dict.py": 'H = [{"kind": "merge-wait", "n": 1}]\nI = {**H[0], "kind": "merge-wait"}\n',
    "tests/test_kind_kw.py": 'x = 1\nclaim(kind="merge-wait")\n',
    "tests/test_kind_other.py": 'A = "kind=\'merge-wait-long\'"\nB = "merge-waiting"\nC = {"kind": "merge"}\n',
    "tests/test_config.py": 'ARGS = ["--loop", "loop.step_timeout_m=5"]\n',
    "tests/test_broken.py": "def broken(:\n",
}


class Issue240PinnedTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="impact-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.write(FILES)

    def write(self, files):
        for rel, text in files.items():
            full = os.path.join(self.root, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write(text)

    def hits(self, edit, changes):
        return impact.pinned_tests(self.root, edit, changes)

    def paths(self, hits):
        return {h[0] for h in hits}

    def test_subexpression_folding(self):
        h = self.hits(["src/timer.py"], ["1800"])
        for t in (("tests/test_folded.py", 6), ("tests/test_product.py", 1), ("tests/test_fstring.py", 1)):
            self.assertIn(t + ("value 1800: 30 * 60",), h)
        self.assertEqual(sum(1 for x in h if x[0] == "tests/test_product.py"), 1)
        self.assertNotIn("tests/test_literal.py", self.paths(h))
        self.assertNotIn("tests/test_unrelated.py", self.paths(h))

    def test_whole_expression_folding(self):
        h = self.hits(["src/timer.py"], ["1860"])
        self.assertIn(("tests/test_folded.py", 6, "value 1860: 30 * 60 + 60"), h)
        self.assertIn(("tests/test_literal.py", 3, "value 1860: 1860"), h)
        self.assertIn(("tests/test_fstring.py", 1, "value 1860: 30 * 60 + 60"), h)
        self.assertNotIn("tests/test_product.py", self.paths(h))

    def test_negative(self):
        self.assertEqual(self.hits([], ["-1800"]), [("tests/test_negative.py", 1, "value -1800: -(30 * 60)")])

    def test_not_ints(self):
        for tok in ("1", "1800"):
            self.assertNotIn("tests/test_unrelated.py", self.paths(self.hits([], [tok])))

    def test_names_from_edit_files(self):
        h = self.hits(["src/timer.py"], [])
        self.assertIn(("tests/test_names.py", 2, "name wait_for from src/timer.py"), h)
        self.assertIn(("tests/test_import.py", 3, "name wait_for from src/timer.py"), h)
        self.assertIn(("tests/sub/test_attr.py", 4, "name Clock from src/timer.py"), h)
        self.assertEqual(self.paths(h), {"tests/test_names.py", "tests/test_import.py", "tests/sub/test_attr.py"})

    def test_names_ignore_globs_missing_and_tests(self):
        self.assertEqual(self.hits(["src/missing.py", "src/*.py"], []), [])
        self.write({"tests/helper.py": "def f():\n    return 1\n", "tests/test_uses_helper.py": "from tests_helper_module import f\nfrom helper import f\n"})
        self.assertEqual(self.hits(["tests/helper.py"], []), [])

    def test_symbol_token(self):
        self.assertEqual(self.hits([], ["wait_for"]), [
            ("tests/test_import.py", 3, "name wait_for"),
            ("tests/test_names.py", 2, "name wait_for"),
            ("tests/test_unrelated.py", 15, "name wait_for"),
        ])

    def test_scope(self):
        h = self.hits(["src/timer.py", "tests/test_folded.py", "tests/sub/*.py"], ["1800"])
        self.assertNotIn("tests/test_folded.py", self.paths(h))
        self.assertIn("tests/test_product.py", self.paths(h))
        for edit in (["src/timer.py", "tests/sub/*.py"], ["src/timer.py", "tests/sub"], ["src/timer.py", "tests/sub/"]):
            self.assertNotIn("tests/sub/test_attr.py", self.paths(self.hits(edit, [])))
        self.assertNotIn("src/other.py", self.paths(self.hits(["src/timer.py"], ["1860"])))

    def test_kinds(self):
        h = self.hits([], ["merge-wait"])
        self.assertIn(("tests/test_kind_sql.py", 1, "kind merge-wait"), h)
        self.assertIn(("tests/test_kind_dict.py", 1, "kind merge-wait"), h)
        self.assertIn(("tests/test_kind_kw.py", 2, "kind merge-wait"), h)
        self.assertNotIn("tests/test_kind_other.py", self.paths(h))
        self.assertNotIn("tests/test_doc.py", self.paths(h))

    def test_config_key(self):
        self.assertEqual(self.hits([], ["loop.step_timeout_m"]), [("tests/test_config.py", 1, "string loop.step_timeout_m")])

    def test_shape(self):
        h = self.hits(["src/timer.py"], ["1800", "1860", "merge-wait"])
        self.assertEqual(h, sorted(h))
        keys = [(p, w) for p, _, w in h]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(self.hits([], []), [])
        self.assertEqual(self.hits(["src/missing.py", "src/*.py"], []), [])

    def test_quiet(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.hits(["src/timer.py"], ["1800"])
        self.assertEqual(out.getvalue(), "")

    def test_the_test_directories_come_from_the_settings(self):
        default = config.LOOP_KEYS["loop.test_globs"][0]
        for globs, want in ((default, ["tests"]), ("test_*.py, app/tests/**, **/tests/**, x/*/**", ["app/tests", "tests"]), ("", ["tests"])):
            with self.subTest(globs=globs):
                self.assertEqual(impact.test_folders(globs), want)

    def test_a_folder_that_is_a_link(self):
        want = self.hits(["src/timer.py"], ["1800"])
        os.symlink("tests", os.path.join(self.root, "old"))
        os.symlink(os.path.dirname(self.root), os.path.join(self.root, "outside"))
        self.assertEqual(impact.pinned_tests(self.root, ["src/timer.py"], ["1800"], ["old", "outside", "tests"]), want)

    def test_real_repo(self):
        h = impact.pinned_tests(REPO, ["cli/orkloop/loop/store.py", "cli/tests/harness.py"], ["parked", "3600", "loop.tdd"], impact.test_folders("test_*.py, cli/tests/**"))
        self.assertTrue(h)
        self.assertTrue(all(isinstance(x, tuple) and len(x) == 3 for x in h))


if __name__ == "__main__":
    unittest.main()
