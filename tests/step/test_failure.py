#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/failure.py.
Run: python3 -I tests/step/test_failure.py -v"""
import json
import os
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import inputs
from orkloop.step import failure


RULE_EQ, RULE_DASH = "=" * 70, "-" * 70
BLOCK_B = [
    RULE_EQ, "FAIL: test_no_comments (__main__.NoComments.test_no_comments)", RULE_DASH,
    "Traceback (most recent call last):",
    '  File "tests/test_ork.py", line 10, in test_no_comments',
    "AssertionError: 1 != 0 : comment lines are not allowed",
    RULE_DASH, "Ran 112 tests in 3.2s", "", "FAILED (failures=1)"]
ID_B = "test_no_comments (__main__.NoComments.test_no_comments)"
ASSERT_B = "AssertionError: 1 != 0 : comment lines are not allowed"


def xargs_output():
    return "\n".join(["Ran 5 tests in 0.1s", "", "OK"] + BLOCK_B + ["." * 70] * 30 + ["Ran 48 tests in 1.0s", "", "OK"])


class Issue182FailureExcerpt(harness.Flow, harness.Land):
    """#182: the text of a failed ACCEPT, SUITE or land trial suite names the failing tests and shows their
    failure blocks, although the end of the output is other test files' OK lines."""

    def suite_cmd(self, guard=""):
        shown = "; ".join(f"printf '%s\\n' {shlex.quote(line)}" for line in BLOCK_B)
        return guard + "{ { echo head-line; " + shown + "; for i in $(seq 40); do echo ok-$i; done; } >&2; exit 3; }"

    def test_unit_xargs_shaped_output(self):
        res = failure.failure_excerpt(xargs_output())
        self.assertIsInstance(res, tuple)
        ids, excerpt = res
        self.assertIsInstance(ids, list)
        self.assertIsInstance(excerpt, str)
        self.assertEqual(ids, [ID_B])
        self.assertIn("FAIL: " + ID_B, excerpt)
        self.assertIn(ASSERT_B, excerpt)
        self.assertLess(excerpt.index(ASSERT_B), excerpt.index("--- tail ---"))
        self.assertLess(excerpt.index(ASSERT_B), excerpt.rindex("Ran 48 tests"))

    def test_unit_error_blocks_and_duplicates(self):
        text = "\n".join([
            RULE_EQ, "FAIL: test_a (m.C.test_a)", RULE_DASH, "Traceback", "AssertionError: a-broke", RULE_DASH,
            RULE_EQ, "ERROR: test_b (m.C.test_b)", RULE_DASH, "Traceback", "KeyError: b-broke", RULE_DASH,
            "Ran 2 tests", "FAILED (failures=1, errors=1)", "FAIL: test_a (m.C.test_a)"])
        ids, excerpt = failure.failure_excerpt(text)
        self.assertEqual(ids, ["test_a (m.C.test_a)", "test_b (m.C.test_b)"])
        self.assertIn("AssertionError: a-broke", excerpt)
        self.assertIn("KeyError: b-broke", excerpt)
        self.assertLess(excerpt.index("a-broke"), excerpt.index("b-broke"))

    def test_unit_long_block_is_cut(self):
        trace = [f"frame-{i}" for i in range(100)]
        text = "\n".join([RULE_EQ, "FAIL: test_a (m.C.test_a)", RULE_DASH] + trace + [RULE_DASH, "Ran 1 test"] + [f"after-{i}" for i in range(20)])
        ids, excerpt = failure.failure_excerpt(text)
        self.assertEqual(ids, ["test_a (m.C.test_a)"])
        self.assertIn("frame-0", excerpt)
        self.assertNotIn("frame-99", excerpt)
        self.assertIn("more lines)", excerpt)

    def test_unit_pytest_output(self):
        text = "\n".join(["E       assert 1 == 2", "FAILED tests/t.py::test_a - assert 1 == 2", "1 failed in 0.1s"])
        ids, excerpt = failure.failure_excerpt(text)
        self.assertEqual(ids, ["tests/t.py::test_a"])
        self.assertIn("FAILED tests/t.py::test_a - assert 1 == 2", excerpt)
        self.assertIn("E       assert 1 == 2", excerpt)

    def test_unit_no_markers_is_the_tail(self):
        ids, excerpt = failure.failure_excerpt("\n".join(f"line-{i}" for i in range(1, 51)))
        self.assertEqual(ids, [])
        self.assertIn("line-50", excerpt)
        self.assertNotIn("line-1\n", excerpt + "\n")
        self.assertNotIn("line-40", excerpt)

    def test_unit_failed_files_line_is_kept(self):
        text = "\n".join(["start", "failed: tests/test_ork.py"] + [f"ok-{i}" for i in range(30)])
        ids, excerpt = failure.failure_excerpt(text)
        self.assertEqual(ids, [])
        self.assertIn("failed: tests/test_ork.py", excerpt)
        self.assertLess(excerpt.index("failed: tests/test_ork.py"), excerpt.index("ok-29"))

    def test_verify_names_the_failing_test(self):
        self.accept, self.suite = "", self.suite_cmd()
        self.started()
        self.sql("UPDATE tasks SET accept='' WHERE job='j' AND n=1")
        self.sql("UPDATE jobs SET suite=? WHERE id='j'", self.suite)
        self.take_suite()
        self.scenario("green", [harness.green(1), {"hang": True}])
        self.drive(7)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        [r] = self.rounds()
        self.assertIn("- SUITE failed (exit 3): " + ID_B + "\n$ ", r)
        self.assertIn("NoComments.test_no_comments", r)
        self.assertIn(ASSERT_B, r)
        self.assertIn(ASSERT_B, self.prompts("green")[1])
        self.assertIn("NoComments.test_no_comments", self.prompts("green")[1])
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-fail%'")
        self.assertIn("NoComments.test_no_comments", detail)
        [(verify_dir,)] = self.sql("SELECT dir FROM loop_units WHERE role='verify'")
        with open(os.path.join(verify_dir, inputs.VERIFY_FILE)) as f:
            problems = json.load(f)["problems"]
        self.assertTrue(all(isinstance(p, str) for p in problems))
        self.assertTrue(any(p.startswith("SUITE failed (exit 3): ") for p in problems))

    def test_land_trial_names_the_failing_test(self):
        self.ork("plan-set", "j", "--suite", self.suite_cmd("test ! -f src/land.txt || "))
        self.approved("src/land.txt", "l\n", "loop.max_syncs=0")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "red-suite"))
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE role='trial' AND outcome='ok'")
        with open(os.path.join(self.udir(1, seq), "out.json")) as f:
            verdict = json.load(f)
        self.assertEqual(verdict["event"], "land-suite-red")
        detail = verdict["detail"]
        self.assertIn("suite fails on the newest base (exit 3): " + ID_B, detail)
        self.assertIn(ASSERT_B, detail)


if __name__ == "__main__":
    unittest.main()
