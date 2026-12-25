#!/usr/bin/env python3
"""Tests for cli/orkloop/guards/proof.py.
Run: python3 -I cli/tests/guards/test_proof.py -v"""
import os
import re
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.brief import lint
from orkloop.guards import proof
from orkloop.plan import spec
from orkloop.state import core


class Issue235NothingRan(harness.Flow):
    """#235: verify refuses a round in which no test ran."""

    def run_verify(self, accept, suite, *plan_loop):
        self.started(*plan_loop)
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", accept)
        self.sql("UPDATE jobs SET suite=? WHERE id='j'", suite)
        self.take_suite()
        self.scenario("green", [harness.green(1), {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-%'")
        return detail

    def assert_fails(self, detail, text):
        self.assertIn("verify-fail", detail)
        self.assertIn("nothing ran", detail)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase, verified_head FROM loops"), [(1, "green", None)])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        [r] = self.rounds()
        self.assertIn(text, r)
        self.assertIn("nothing ran", self.prompts("green")[1])

    def assert_passes(self, detail):
        self.assertIn("verify-pass", detail)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "review"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("verified",)])
        self.assertEqual(self.rounds(), [])

    def test_no_accept_and_no_suite_fails(self):
        detail = self.run_verify("", "")
        self.assertNotIn("no ACCEPT or SUITE to run", detail)
        self.assert_fails(detail, "the task has no ACCEPT and the loop no SUITE")

    def test_ran_zero_tests_in_suite_fails(self):
        detail = self.run_verify("", "printf 'Ran 0 tests in 0.000s\\n\\nOK\\n' >&2")
        self.assert_fails(detail, 'nothing ran: SUITE printed "Ran 0 tests in 0.000s"')

    def test_ran_zero_tests_in_accept_fails(self):
        detail = self.run_verify("printf 'Ran 0 tests in 0.000s\\n\\nOK\\n'", "true")
        self.assert_fails(detail, 'nothing ran: ACCEPT printed "Ran 0 tests in 0.000s"')

    def test_ran_zero_tests_after_unterminated_stdout_fails(self):
        detail = self.run_verify("", "printf x; printf 'Ran 0 tests in 0.000s\\n\\nOK\\n' >&2")
        self.assert_fails(detail, 'nothing ran: SUITE printed "Ran 0 tests in 0.000s"')

    def test_tests_that_ran_still_pass(self):
        detail = self.run_verify("", "printf 'Ran 10 tests in 0.100s\\n\\nOK\\n' >&2")
        self.assert_passes(detail)
        self.assertIn("; SUITE passed", detail)

    def test_empty_junit_report_fails(self):
        detail = self.run_verify("true", "true", "loop.tdd=off", "loop.suite_junit_cmd=printf '<testsuites/>' > {junit}")
        self.assertEqual(self.sql("SELECT count FROM baseline"), [(0,)])
        self.assert_fails(detail, "nothing ran: the loop.suite_junit_cmd report has no test case")

    def test_empty_junit_report_without_baseline_fails(self):
        suite = "if grep -qs 'x = 1' src/x.py; then printf '<testsuites/>' > {junit}; fi"
        detail = self.run_verify("true", "true", "loop.tdd=off", f"loop.suite_junit_cmd={suite}")
        self.assertEqual(self.sql("SELECT count(*) FROM baseline"), [(0,)])
        self.assert_fails(detail, "nothing ran: the loop.suite_junit_cmd report has no test case")

    def test_junit_report_with_a_case_passes(self):
        suite = "printf '<testsuite><testcase classname=\"t\" name=\"a\"/></testsuite>' > {junit}"
        detail = self.run_verify("true", "true", "loop.tdd=off", f"loop.suite_junit_cmd={suite}")
        self.assert_passes(detail)
        self.assertIn("1 test(s) passed", detail)


CARGO_EMPTY = "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; {} filtered out; finished in 0.00s"
OUTPUTS = {
    "skipped": [
        "Ran 1 test in 0.000s\n\nOK (skipped=1)",
        "Ran 1 test in 0.000s\n\nOK (expected failures=1)",
        "Ran 0 tests in 0.000s\n\nOK (skipped=1)",
        "Ran 1 test in 0.000s\n\nOK (skipped=3)",
        "======= 1 skipped, 4 deselected in 0.01s =======",
        "======= 4 deselected, 1 xfailed in 0.01s =======",
        "======= 4 deselected, 1 xpassed in 0.01s =======",
        "test result: ok. 0 passed; 0 failed; 1 ignored; 0 measured; 1 filtered out; finished in 0.00s",
        "=== RUN   TestS\n--- SKIP: TestS (0.00s)\nPASS\nok  \tx\t0.001s",
    ],
    "no test": [
        "Ran 0 tests in 0.000s\n\nNO TESTS RAN",
        "===== 5 deselected in 0.01s =====",
        "===== no tests ran in 0.01s =====",
        "running 0 tests\n\n" + CARGO_EMPTY.format(2),
        "warning: target filter `bins` specified, but no targets matched; this is a no-op",
        "testing: warning: no tests to run\nPASS\nok  \tx\t0.001s",
        "ok  \tx\t0.001s [no tests to run]",
        "?   \tx/n\t[no test files]",
        "=== RUN   TestSub\n--- PASS: TestSub (0.00s)\ntesting: warning: no tests to run\nPASS\n"
        "ok  \ty\t0.001s [no tests to run]",
        "ok  \tx\t0.001s",
    ],
    "passed": [
        "Ran 2 tests in 0.000s\n\nOK (skipped=1)",
        "=== 1 passed, 1 skipped, 3 deselected in 0.01s ===",
        "1 passed, 3 subtests passed in 0.01s",
        "=== RUN   TestP\n=== RUN   TestP/sub\n--- PASS: TestP (0.00s)\n    --- SKIP: TestP/sub (0.00s)\nPASS\n"
        "ok  \tx\t(cached)",
        "=== RUN   TestNN\nhello--- PASS: TestNN (0.00s)\nPASS\nok  \ty\t0.001s",
        CARGO_EMPTY.format(0) + "\ntest result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; "
        "finished in 0.00s",
    ],
    "failed": [
        "Ran 1 test in 0.000s\n\nFAILED (failures=1)",
        "=== 1 failed, 1 passed in 0.02s ===",
        "=== 1 passed, 1 error in 0.02s ===",
        "=== 1 passed, 2 errors in 0.02s ===",
        "test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s",
        "--- FAIL: TestBad (0.00s)\nFAIL\nFAIL\ty\t0.002s\nFAIL",
    ],
}


def coloured(text):
    text = re.sub(r"(\d+ [a-z]+)", "\x1b[1m\\1\x1b[0m", text)
    return "\n".join(f"\x1b[32m{line}\x1b[0m" if line else line for line in text.split("\n"))


class Issue432NamedFiles(unittest.TestCase):
    def test_the_files_a_command_names(self):
        tree = {"tests/test_x.py", "tests/test_y.py", "a b.sh"}
        for command, want in (("python3 -I ./tests/test_x.py K", ["tests/test_x.py"]), ("pytest tests/test_x.py::K::t", ["tests/test_x.py"]),
                              ("python -m unittest tests.test_x.K.t", ["tests/test_x.py"]), ("true", []), ("tests.test_z.K", []),
                              ("sh 'a b.sh' && ./tests/test_y.py tests/test_y.py", ["a b.sh", "tests/test_y.py"]),
                              ("tests/test_x.py 'open", ["tests/test_x.py"])):
            with self.subTest(command=command):
                self.assertEqual(proof.named_files(command, tree), want)

    def test_a_path_through_a_link(self):
        links = {"tests": "cli/tests", "old/tests": "../cli/tests"}
        tree = {"cli/tests/test_x.py", *links}
        for command in ("python3 -I tests/test_x.py K", "pytest ./old/tests/test_x.py::K", "cli/tests/test_x.py tests/test_x.py"):
            with self.subTest(command=command):
                self.assertEqual(proof.named_files(command, tree, links.get), ["cli/tests/test_x.py"])
        self.assertEqual(proof.named_files("tests/gone.py", tree, links.get), [])


class Issue364Passed(unittest.TestCase):
    def test_quoted_outputs(self):
        forms = (str, coloured, lambda x: x.replace("\n", "\r\n"), lambda x: "built 3 files\n" + x)
        for group, outputs in OUTPUTS.items():
            for output in outputs:
                for form in forms:
                    text = form(output)
                    self.assertEqual(proof.result(0, text), group, repr(text))
                    self.assertIs(proof.passed(0, text), group == "passed", repr(text))

    def test_exit_code_alone(self):
        for output in ("", None, "built 3 files"):
            self.assertEqual(proof.result(0, output), "passed", repr(output))
        for output in ("", None, "built 3 files", *(x for group in OUTPUTS.values() for x in group)):
            self.assertEqual(proof.result(1, output), "failed", repr(output))
            self.assertFalse(proof.passed(1, output))


class Issue380OutputAndFlags(unittest.TestCase):
    def test_a_byte_that_is_no_text_does_not_stop_a_check(self):
        self.assertEqual(core.sh(r"printf 'a\377b'; exit 3", check=False), (3, "a\ufffdb"))
        self.assertTrue(proof.passed(*core.sh(r"printf '\377\nRan 1 test in 0.000s\n\nOK\n'")))

    def test_a_failed_command_shows_the_replaced_byte(self):
        with self.assertRaises(core.Failed) as caught:
            core.sh(r"printf 'a\377b'; exit 3")
        self.assertIn("command failed (3)", str(caught.exception))
        self.assertIn("a\ufffdb", str(caught.exception))

    def test_text_that_is_not_ascii_is_unchanged(self):
        self.assertEqual(core.sh(["printf", "Taşkıran ✓"], check=False), (0, "Taşkıran ✓"))

    def test_the_go_flags_that_show_skipped_tests(self):
        for flag, hides in (("-v", False), ("-v=true", False), ("-test.v", False), ("-test.v=true", False), ("", True),
                            ("-v=false", True), ("-v -json", True), ("-v --json", True), ("-v -json=true", True),
                            ("-v --json=true", True)):
            self.assertIs(lint.go_test_hides_skips(f"go test {flag} ./..."), hides, flag)


NOT_RED = "its proof was not seen failing on the base"


class Issue365Rules(unittest.TestCase):
    base, head = "b" * 40, "c" * 40

    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.row_factory = sqlite3.Row
        self.c.execute("CREATE TABLE checks(job TEXT, n INTEGER, kind TEXT, key TEXT, ok INTEGER, detail TEXT,"
                       " ts TEXT)")
        self.c.execute("CREATE TABLE task_promises(job TEXT, n INTEGER, promise TEXT, proof TEXT)")

    def record(self, ok, kind="proof-red", sha=None, job="j", n=1, promise="S-1", command="make a"):
        self.c.execute("INSERT INTO checks VALUES(?,?,?,?,?,?,'')",
                       (job, n, kind, proof.key(promise, command), ok, sha or self.base))

    def seen(self):
        return proof.seen(self.c, "j", 1, "proof-red", "S-1", "make a", self.base)

    def evidence(self, base, head):
        return proof.evidence(self.c, "j", 1, "S-1", "make a", base, head)

    def test_a_go_package_without_test_files_under_cover(self):
        line = "\tx/n\t\tcoverage: 0.0% of statements"
        tested = ("=== RUN   TestP\n--- PASS: TestP (0.00s)\nPASS\ncoverage: 50.0% of statements\n"
                  "ok  \tx\t0.001s\tcoverage: 50.0% of statements")
        for text in (line, line + "\n", line + "\r\n" + line.replace("x/n", "x/m") + "\r\n"):
            self.assertEqual(proof.result(0, text), "no test", repr(text))
            self.assertEqual(proof.result(1, text), "failed", repr(text))
        for text in (f"{line}\n{tested}\n", f"{tested}\n{line}\n"):
            self.assertEqual(proof.result(0, text), "passed", repr(text))

    def test_coloured_cargo_output(self):
        colour = "test result: \x1b[32mok\x1b(B\x1b[m. {} passed; 0 failed; 0 ignored; 0 measured; 2 filtered out"
        self.assertEqual(proof.result(0, colour.format(0)), "no test")
        self.assertEqual(proof.result(0, colour.format(1)), "passed")
        self.assertEqual(proof.result(1, colour.format(0)), "failed")

    def test_seen_reads_the_newest_row_of_exactly_this_proof(self):
        self.assertIsNone(self.seen())
        others = ({"job": "k"}, {"n": 2}, {"kind": "proof-green"}, {"promise": "S-2"}, {"command": "make b"},
                  {"sha": self.head}, {"sha": self.base[:12]})
        for other in others:
            self.record(1, **other)
            self.assertIsNone(self.seen(), other)
        self.record(1)
        self.assertIs(self.seen(), True)
        for other in others:
            self.record(0, **other)
            self.assertIs(self.seen(), True, other)
        self.record(0)
        self.assertIs(self.seen(), False)
        self.record(1)
        self.assertIs(self.seen(), True)

    def test_recorded_ignores_another_job_or_task(self):
        for other in ({"job": "k"}, {"n": 2}):
            self.record(1, **other)
            self.assertFalse(proof.recorded(self.c, "j", 1, "proof-red", "S-1", "make a"), other)
        self.record(0)
        self.assertTrue(proof.recorded(self.c, "j", 1, "proof-red", "S-1", "make a"))

    def test_unseen_ignores_another_job_or_task(self):
        self.c.execute("INSERT INTO task_promises VALUES('j',1,'S-1','make a')")
        message = ["the proof of S-1 was not seen failing on the base: run ork brief-check j 1"]
        self.record(1, job="k")
        self.record(1, n=2)
        self.assertEqual(proof.unseen(self.c, "j", 1), message)
        self.record(1)
        self.record(0, job="k")
        self.record(0, n=2)
        self.assertEqual(proof.unseen(self.c, "j", 1), [])

    def test_evidence(self):
        for red in (None, 0, 1):
            for green in (None, 0, 1):
                self.c.execute("DELETE FROM checks")
                if red is not None:
                    self.record(red)
                if green is not None:
                    self.record(green, kind="proof-green", sha=self.head)
                want = NOT_RED if not red else harness.NOT_GREEN if not green else ""
                self.assertEqual(self.evidence(self.base, self.head), want, (red, green))
        for empty in ("", None):
            self.record(1, sha=empty)
            self.record(1, kind="proof-green", sha=empty)
            self.c.execute("UPDATE checks SET detail=? WHERE rowid > (SELECT MAX(rowid) - 2 FROM checks)", (empty,))
            self.assertEqual(self.evidence(empty, self.head), NOT_RED)
            self.assertEqual(self.evidence(self.base, empty), harness.NOT_GREEN)
            self.assertEqual(self.evidence(empty, empty), NOT_RED)

    def test_statuses(self):
        self.assertEqual(spec.STATUSES[spec.STATUSES.index("in work") + 1], "built")
        self.assertEqual(spec.CLOSED, ("built", "accepted", "dropped", "queued", "in work"))


class Issue365Built(harness.Issue365Base):
    def shown(self, pid="S-1"):
        return self.block(pid)[-1]

    def landed(self, *covers):
        self.approved(*covers)
        self.ork("land", self.aid)

    def assertBuilt(self):
        self.assertEqual(self.shown(), "built: j T1")
        self.assertIn("4 promises: no task 3, built 1", self.show().splitlines())

    def test_built_after_a_local_landing(self):
        self.landed(("S-1", self.red_proof))
        self.assertBuilt()
        self.ork("clean", "--job", "j")
        self.assertBuilt()
        self.ork("close", "j")
        self.assertBuilt()

    def test_built_after_a_merged_pr(self):
        self.ork("plan-set", "j", "--landing", "pr")
        self.landed(("S-1", self.red_proof))
        self.assertEqual(self.attempt()[0], "merged")
        self.assertBuilt()
        self.ork("reconcile", "j")
        self.assertBuilt()

    def test_incomplete_evidence_is_unproven(self):
        self.landed(("S-1", self.red_proof))
        rows, head = self.q("SELECT * FROM checks ORDER BY rowid"), self.attempt()[1]
        changes = []
        for kind, reason in (("proof-red", NOT_RED), ("proof-green", harness.NOT_GREEN)):
            changes += [(f"DELETE FROM checks WHERE kind='{kind}'", reason),
                        (f"UPDATE checks SET detail='{'0' * 40}' WHERE kind='{kind}'", reason),
                        (f"INSERT INTO checks SELECT job, n, kind, key, 0, detail, ts FROM checks WHERE kind='{kind}'",
                         reason)]
        changes += [("UPDATE attempts SET head=''", harness.NOT_GREEN), ("UPDATE attempts SET head=NULL", harness.NOT_GREEN)]
        for change, reason in changes:
            self.assertBuilt()
            self.q(change)
            self.assertEqual(self.shown(), f"unproven: j T1 merged, {reason}", change)
            self.assertNotIn("built", self.show(), change)
            self.q("DELETE FROM checks")
            for row in rows:
                self.q("INSERT INTO checks VALUES(?,?,?,?,?,?,?)", *row)
            self.q("UPDATE attempts SET head=?", head)

    def test_manual_and_part_are_never_built(self):
        self.landed(("S-1", "manual"), ("S-2", "part"))
        self.assertEqual(self.shown(), "needs a look: j T1")
        self.assertEqual(self.shown("S-2"), "no task: only preparation: j T1 merged")
        self.assertNotIn("built", self.show())

    def test_merge_of_gives_the_base(self):
        base = self.base()
        self.landed(("S-1", self.red_proof))
        c = self.connect()
        self.addCleanup(c.close)
        merge = spec.merge_of(c, "j", 1)
        self.assertEqual((merge["head"], merge["base_sha"]), (self.attempt()[1], base))
        self.assertEqual(set(merge.keys()), {"at", "head", "base_sha", "detail", "attempt"})


if __name__ == "__main__":
    unittest.main()
