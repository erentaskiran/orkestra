#!/usr/bin/env python3
"""Tests for cli/orkloop/step/failure.py.
Run: python3 -I cli/tests/step/test_failure.py -v"""
import json
import os
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import inputs, prompt
from orkloop.state import config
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


class LongFailure(unittest.TestCase):
    """The text of a failed command stays small whatever the command prints: it goes into every later prompt."""

    def block(self, name, line):
        return [RULE_EQ, f"FAIL: {name}", RULE_DASH, "Traceback (most recent call last):", line, "", RULE_DASH,
                "Ran 1 test in 0.1s", "", "FAILED (failures=1)"]

    def text(self, lines):
        return failure.failure_text("SUITE failed", 1, "run-the-suite", "\n".join(lines))

    def test_the_next_green_round_reads_the_failure_with_a_very_long_line(self):
        line = "AssertionError: 'x' unexpectedly found in '" + "y" * 300000 + "' : end-of-line"
        newest = "u9 verify failed at abc:\n- " + self.text(self.block(ID_B, line))
        got = prompt.build_prompt("green", {"loop": 1, "unit": 10, "request": "R", "brief": "B", "contract": "C",
                                            "rounds": ["u5 verify failed at abc:\n- old", newest]},
                                  int(config.LOOP_KEYS["loop.context_budget"][0]))
        self.assertIn(newest, got)
        self.assertIn("SUITE failed (exit 1): " + ID_B + "\n$ run-the-suite\n", got)
        self.assertIn("AssertionError: 'x' unexpectedly found in 'yyy", got)
        self.assertIn("y [...] y", got)
        self.assertIn("yyy' : end-of-line", got)
        self.assertLess(len(newest), 5000)

    def test_every_part_has_a_limit(self):
        long = "z" * 300000
        for name, lines in {
                "tail only": [long] * 10,
                "failed files": ["failed: " + long, "ok"],
                "pytest lines": [f"E       assert {i} == {'z' * 90}" for i in range(9000)] + ["FAILED t.py::test_a - x"],
                "a parameter in the id": self.block(f"test_a (m.T.test_a) (text='{long}')", "AssertionError"),
                "many ids": [x for i in range(3000) for x in self.block(f"test_{i} (m.T.test_{i})", "AssertionError")],
        }.items():
            with self.subTest(name):
                self.assertLess(len(self.text(lines)), 25000)

    def test_the_first_failure_and_the_last_lines_stay(self):
        lines = self.block("test_first (m.T.test_first)", "AssertionError: first") + [
            f"E       assert {i} == {'z' * 90}" for i in range(9000)] + ["last line"]
        _, excerpt = failure.failure_excerpt("\n".join(lines))
        self.assertIn("AssertionError: first", excerpt)
        self.assertIn("characters left out", excerpt)
        self.assertTrue(excerpt.endswith("\nlast line"))

    def test_each_of_several_failures_keeps_its_name_and_its_error(self):
        diff = ["  ğ😀" + "y" * 2000] * 30
        for name, wide in {"the error first": (0, 30), "the error last": (30, 0), "between": (3, 27)}.items():
            lines = [x for i in range(10) for x in self.block(
                f"test_{i} (m.T.test_{i})", "\n".join([*diff[:wide[0]], f"ValueError: ş{i}.", *diff[:wide[1]]]))]
            if name == "between":
                lines = [x.replace("y" * 2000, "y" * 80) for x in lines]
            text = self.text(lines)
            with self.subTest(name):
                self.assertEqual([i for i in range(10) if f"FAIL: test_{i} (m.T.test_{i})\n" not in text
                                  or f"ValueError: ş{i}." not in text], [])
                self.assertLess(len(text), 25000)

    def test_the_ids_are_whole_and_forty_usual_ones_stand_in_the_first_line(self):
        long = f"test_a (m.T.test_a) (text='{'z' * 1500}')"
        self.assertEqual(failure.failure_excerpt("\n".join(self.block(long, "AssertionError")))[0], [long])
        ids = [f"test_a_name_of_usual_length_{i} (__main__.Issue100Name.test_a_name_of_usual_length_{i})"
               for i in range(40)]
        first = self.text([x for i in ids for x in self.block(i, "AssertionError")]).split("\n")[0]
        self.assertEqual(first, "SUITE failed (exit 1): " + ", ".join(ids))

    def test_a_usual_failure_is_not_changed(self):
        line = "AssertionError: " + "w" * 900
        ids, excerpt = failure.failure_excerpt("\n".join(self.block(ID_B, line)))
        self.assertEqual(ids, [ID_B])
        self.assertEqual(excerpt.split("\n")[:3], ["FAIL: " + ID_B, "Traceback (most recent call last):", line])
        self.assertNotIn("[...", excerpt)
        lines = self.block("test_wide (m.T.test_wide)", "\n".join(["  " + "w" * 300] * 30)) + [
            x for i in range(8) for x in self.block(f"test_{i} (m.T.test_{i})", "AssertionError")]
        self.assertNotIn("left out", self.text(lines))
        self.assertEqual(self.text(["short"]), "SUITE failed (exit 1):\n$ run-the-suite\nshort")


RUNNER = """\
##[group]Run python3 -m setup
FAIL: another step (not.this.one)
##[endgroup]
##[group]Run python3 -m suite
^[[36;1mpython3 -m suite^[[0m
##[endgroup]
{output}
##[error]Process completed with exit code 1.
##[group]Run actions/upload-artifact@v4
error: after the failure"""
UNITTEST = """\
======================================================================
FAIL: test_exit_code (test_shell.Wrapper.test_exit_code) (shell='sh')
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/opt/hostedtoolcache/Python/3.10.22/x64/lib/python3.10/unittest/case.py", line 59, in testPartExecutor
    yield
  File "/opt/hostedtoolcache/Python/3.10.22/x64/lib/python3.10/unittest/case.py", line 591, in run
    self._callTestMethod(testMethod)
  File "/opt/hostedtoolcache/Python/3.10.22/x64/lib/python3.10/unittest/case.py", line 549, in _callTestMethod
    method()
  File "/home/runner/work/proj/proj/tests/test_shell.py", line 942, in test_exit_code
    self.assertEqual(got[1], got[0])
AssertionError: Lists differ: ['1'] != ['2']
"""
PYTEST = """\
tests/test_a.py ..\x1b[31mF\x1b[0m
=================================== FAILURES ===================================
__________________________________ test_total __________________________________
    def test_total():
>       assert total([1, 2]) == 4
\x1b[1m\x1b[31mE       assert 3 == 4\x1b[0m
/home/runner/work/proj/proj/tests/test_a.py:9: AssertionError
=========================== short test summary info ============================
FAILED tests/test_a.py::test_total - assert 3 == 4"""
CARGO = """\
test tests::adds ... ok
test tests::totals ... FAILED

failures:

---- tests::totals stdout ----
thread 'tests::totals' panicked at src/lib.rs:12:9:
assertion `left == right` failed
  left: 3
 right: 4

test result: FAILED. 1 passed; 1 failed; 0 ignored"""


def ci_log(output, job="test (3.10) 2/6"):
    """output as the log of a failed job, as `gh run view --job <id> --log-failed` prints it."""
    lines = RUNNER.format(output=output).split("\n")
    return "".join(f"{job}\tUNKNOWN STEP\t{chr(0xfeff) if n == 0 else ''}2026-12-23T00:20:{n % 60:02}.1218200Z {line}\n"
                   for n, line in enumerate(lines))


class Issue463LogExcerpt(unittest.TestCase):
    def excerpt(self, output, **kw):
        return failure.log_excerpt(failure.log_text(ci_log(output)), **kw)

    def test_the_test_and_its_assertion_for_each_runner(self):
        quiet = "\n".join(f"slowest: {n} s" for n in range(200))
        for runner, output, name, *parts in (
                ("unittest", UNITTEST, "test_exit_code", "FAIL: test_exit_code (test_shell.Wrapper.test_exit_code)",
                 "AssertionError: Lists differ: ['1'] != ['2']", 'File "tests/test_shell.py", line 942'),
                ("pytest", PYTEST, "test_total", "FAILED tests/test_a.py::test_total", "E       assert 3 == 4"),
                ("cargo", CARGO, "tests::totals", "test tests::totals ... FAILED", "panicked at src/lib.rs:12:9",
                 "  left: 3", " right: 4")):
            with self.subTest(runner):
                headline, excerpt = self.excerpt(f"{quiet}\n{output}\n{quiet}")
                for part in (name, *parts):
                    self.assertIn(part, excerpt)
                self.assertTrue(failure.SIGN.search(headline), headline)
                for part in ("slowest: 100 s", "\x1b", "^[[", "UNKNOWN STEP", "00:20:", "another step",
                             "after the failure", "/home/runner"):
                    self.assertNotIn(part, excerpt)

    def test_the_headline_names_the_test_and_the_assertion(self):
        self.assertEqual(self.excerpt(UNITTEST)[0],
                         "FAIL: test_exit_code (test_shell.Wrapper.test_exit_code) (shell='sh'); "
                         "AssertionError: Lists differ: ['1'] != ['2']")

    def test_the_size_is_limited(self):
        output = "FAIL: first\n" + "Error: x\n" * 5000 + "AssertionError: " + "y" * 30000
        headline, excerpt = self.excerpt(output, limit=4000)
        self.assertLess(len(excerpt), 4100)
        self.assertLess(len(headline), 500)
        self.assertLessEqual(max(map(len, excerpt.split("\n"))), 300)
        for part in ("FAIL: first", "characters left out", "AssertionError: yyy", " [...] "):
            self.assertIn(part, excerpt)

    def test_a_log_without_a_known_word_or_mark_is_its_tail(self):
        text = failure.log_text("\n".join(f"line {n}" for n in range(100)))
        headline, excerpt = failure.log_excerpt(text)
        self.assertEqual((headline, excerpt.split("\n")), ("line 99", [f"line {n}" for n in range(60, 100)]))
        self.assertEqual(failure.log_text(""), "")

    def test_escapes_go_and_a_regular_expression_stays(self):
        self.assertEqual(failure.log_text("^[[2J^[[?25l^[[1;31mred^[[0m \x1b[2Kx re '^[[a-z]' '^[A-Z]'"),
                         "red x re '^[[a-z]' '^[A-Z]'")


if __name__ == "__main__":
    unittest.main()
