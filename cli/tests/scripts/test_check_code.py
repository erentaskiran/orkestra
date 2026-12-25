#!/usr/bin/env python3
"""Tests for tools/check_code.py.
Run: python3 -I cli/tests/scripts/test_check_code.py -v"""
import contextlib
import io
import os
import re
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

sys.path.insert(0, os.path.join(harness.ROOT, "tools"))
import check_code


class EveryCheck(unittest.TestCase):
    """What each function in CHECKS needs, so that the list can grow; a new check needs no new test."""

    def test_it_says_where_it_comes_from_and_what_to_do(self):
        for check in check_code.CHECKS:
            line = (check.__doc__ or "").split("\n")[0]
            self.assertRegex(line, rf"^{check.__name__} \(#\d+\): .+; .+", "the docstring starts with `<name> (#<issue>): <what is wrong>; <what to do>`")

    def test_it_catches_its_bad_example_and_passes_the_good_one(self):
        names = {check.__name__ for check in check_code.CHECKS}
        self.assertEqual((set(check_code.BAD), set(check_code.GOOD)), (names, names), "each check has one text in BAD and one in GOOD")
        for name in names:
            with self.subTest(name=name):
                bad, good = (check_code.look("cli/orkloop/x.py", text[name], {}) for text in (check_code.BAD, check_code.GOOD))
                self.assertTrue([line for line in bad if f" {name} (#" in line], f"{name} does not catch its BAD example")
                self.assertEqual([line for line in good if f" {name} (#" in line], [])

    def test_the_repository_passes_within_two_seconds(self):
        out, start = io.StringIO(), time.process_time()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(harness.ROOT)
        with contextlib.redirect_stdout(out):
            code = check_code.main([])
        spent = time.process_time() - start
        self.assertEqual((code, out.getvalue()), (0, ""))
        self.assertLess(spent, 2, "all checks together need too long: make the newest one cheaper, or delete one")

    def test_each_exception_has_a_reason_and_is_needed(self):
        for key, reason in check_code.ALLOWED.items():
            name, path, where = key
            with self.subTest(key=key):
                self.assertRegex(reason, r"\w+ \w+")
                found = check_code.look(path, harness.read_file(os.path.join(harness.ROOT, path)), {})
                self.assertTrue([line for line in found if re.search(rf" {re.escape(where)}: {name} \(#", line)], "nothing to allow: take it out")

    def test_decode_knows_each_way_to_ask_for_text(self):
        for way in ("text=True", "encoding='utf-8'", "universal_newlines=True"):
            self.assertEqual(len(check_code.look("cli/orkloop/x.py", f"subprocess.run(cmd, {way})\n", {})), 1, way)

    def test_only_an_exception_excuses_a_finding(self):
        text = "def f():\n" + "".join(f"    {line}\n" for line in check_code.BAD["decode"].splitlines())
        self.assertRegex(check_code.look("cli/orkloop/x.py", text, {})[0], r"^FAILED cli/orkloop/x\.py:2 f: decode \(#380\): ")
        self.assertEqual(check_code.look("cli/orkloop/x.py", text, {("decode", "cli/orkloop/x.py", "f"): "it reads its own output"}), [])
        self.assertEqual(len(check_code.look("cli/orkloop/x.py", text, {("decode", "cli/orkloop/x.py", "g"): "another function"})), 1)
        self.assertEqual(check_code.look("cli/tests/x.py", text, {}), [])


if __name__ == "__main__":
    unittest.main()
