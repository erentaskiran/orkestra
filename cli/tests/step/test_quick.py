#!/usr/bin/env python3
"""Tests for cli/orkloop/step/quick.py.
Run: python3 -I cli/tests/step/test_quick.py -v"""
import os
import shlex
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.state import core
from orkloop.step import quick


class QuickCheckEnds(unittest.TestCase):
    """quick.finding over each way in which the command can end, and what green is told."""

    def ends(self, rc, printed="", errors="", minutes="60"):
        with tempfile.TemporaryDirectory() as d:
            cfg = {"loop.quick_check": "lint {base}", "loop.step_timeout_min": minutes}
            ctx = {"cfg": cfg, "loop": {"attempt": "a"}, "unit": {"dir": d}}

            def step_cmd(ctx, kind, trial, cmd):
                self.assertEqual((kind, trial, cmd), ("suite", "tree", "lint abc"))
                self.minutes = float(ctx["cfg"]["loop.step_timeout_min"])
                os.mkdir(os.path.join(d, "c1"))
                for name, text in (("out.json", printed), ("err.log", errors)):
                    with open(os.path.join(d, "c1", name), "w") as f:
                        f.write(text)
                return 1, rc
            with mock.patch.object(quick.redphase, "step_cmd", step_cmd), \
                    mock.patch.object(core, "get_attempt", return_value={"base_sha": "abc"}):
                try:
                    return quick.finding(None, ctx, "tree")
                finally:
                    self.assertIs(ctx["cfg"], cfg)

    def test_a_finding_and_a_pass(self):
        self.assertIsNone(self.ends(0, "all good"))
        self.assertEqual(self.minutes, 10)
        self.assertEqual(self.ends(1, "f: 14 -> 15\n"), "the quick check failed (exit 1):\n$ lint abc\nf: 14 -> 15")
        self.assertIn("\n1 of 30\n", self.ends(1, "".join(f"{i} of 30\n" for i in range(1, 31))))
        self.assertIn("f: 14 -> 15", self.ends(1, "", "f: 14 -> 15\n", minutes="0.5"))
        self.assertEqual(self.minutes, 0.5)

    def test_a_command_that_did_not_work_is_no_finding(self):
        for rc, printed, errors in ((2, "", "bad config"), (124, "f: 14 -> 15", ""), (126, "", "denied"), (127, "", "not found"),
                                    (137, "", ""), (None, "", ""), (1, "", ""), (1, "", "bwrap: no namespace")):
            with self.subTest(rc=rc, printed=printed, errors=errors), self.assertRaises(core.Failed) as e:
                self.ends(rc, printed, errors)
            self.assertIn(f"loop.quick_check did not work (exit {'-' if rc is None else rc};", str(e.exception))
            self.assertIn(printed or errors or "no output", str(e.exception))

    def test_the_error_names_the_limit_that_ended_the_command(self):
        for minutes, limit in (("60", "10"), ("5", "5"), ("0.5", "0.5")):
            with self.subTest(minutes=minutes), self.assertRaisesRegex(core.Failed, f"124 is the limit of {limit} min"):
                self.ends(124, minutes=minutes)
            self.assertEqual(self.minutes, float(limit))

    def test_no_quick_check(self):
        for cfg in ({}, {"loop.quick_check": "unset"}, {"loop.quick_check": " "}):
            self.assertEqual((quick.command(cfg, "abc"), quick.note(cfg, "abc")), ("", ""))


class QuickCheckLoop(harness.Flow):
    """A loop with loop.quick_check, with and without loop.suite_junit_cmd."""

    def begin(self, check, *settings):
        self.trace = os.path.join(self.d, "trace")
        self.base = self.started(f"loop.quick_check={check}", *settings)[2]
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", f"echo accept >> {shlex.quote(self.trace)}")
        self.scenario("green", [harness.green(1), harness.green(2)])
        self.scenario("review", [{"hang": True}])

    def test_a_finding_goes_back_to_green_before_accept(self):
        self.begin("git diff --quiet {base} -- src/x.py; ! grep -Hn 'x = 1' src/x.py")
        self.drive(10)
        self.assertEqual(self.roles()[3:], ["green", "commit", "verify", "green", "commit", "verify", "review"])
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(1,)])
        [finding] = self.rounds()
        self.assertIn("- the quick check failed (exit 1):", finding)
        self.assertIn("src/x.py:1:x = 1", finding)
        with open(self.trace) as f:
            self.assertEqual(f.read(), "accept\n")
        first, second = self.prompts("green")
        self.assertIn(f"## QUICK CHECK\n{quick.NOTE.split('{cmd}')[0]}git diff --quiet {self.base} -- src/x.py", first)
        self.assertIn("src/x.py:1:x = 1", second)
        self.assertNotIn("QUICK CHECK", self.prompts("contract")[0] + self.prompts("review")[0])

    def test_a_broken_command_parks_without_another_green_round(self):
        self.begin("echo no linter here; exit 127", "loop.suite_junit_cmd=true {junit}")
        self.drive()
        self.assertEqual(self.roles()[3:], ["green", "commit", "verify", "verify"])
        self.assertEqual(self.loop_row()[:3], ("verify", "parked", "failed-twice"))
        [(why,)] = self.sql("SELECT error FROM loop_units ORDER BY seq DESC LIMIT 1")
        self.assertIn("loop.quick_check did not work (exit 127;", why)
        self.assertIn("no linter here", why)


if __name__ == "__main__":
    unittest.main()
