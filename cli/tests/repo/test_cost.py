#!/usr/bin/env python3
"""Tests for the cost of the tests: a class stays within its number in cli/tests/cost.json (check_cost in cli/tests/harness.py).
Run: python3 -I cli/tests/repo/test_cost.py -v"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import orkfork


class Issue344Cost(unittest.TestCase):
    """#344: a class that makes more ork calls or starts more Python processes than its number allows fails."""

    def failures(self, limit, classes=None, forks=True):
        """The failure texts of a class with a test of 3 ork calls and a test of one ork call and one new Python."""
        def calls(case):
            for _ in range(3):
                sys.audit("orkfork.run")

        def starts(case):
            with tempfile.TemporaryDirectory() as state:
                self.assertEqual(orkfork.run(["--help"], dict(os.environ, ORK_STATE=state)).returncode, 0)
            subprocess.run([sys.executable, "-S", "-c", "pass"], check=True)
            subprocess.run(["true"], check=True)

        cls = type("Fixture", (unittest.TestCase,), {"test_a": calls, "test_b": starts, "__module__": __name__})
        name, result = harness.cost_name(cls), unittest.TestResult()
        self.addCleanup(harness.spent.pop, name, None)
        with (mock.patch.dict(harness.COST, limit=limit, classes={name: classes} if classes else {}),
              mock.patch.object(harness, "forks", return_value=forks)):
            harness.spent.pop(name, None)
            unittest.defaultTestLoader.loadTestsFromTestCase(cls).run(result)
        self.assertEqual((result.testsRun, result.errors), (2, []))
        return name, [(case._testMethodName, text) for case, text in result.failures]

    @mock.patch.dict(os.environ)
    def test_a_class_over_its_number_fails(self):
        os.environ.pop("ORK_TEST_SPAWN", None)
        name, failed = self.failures(4)
        self.assertEqual(name, "repo/test_cost.Fixture")
        self.assertEqual([test for test, _ in failed], ["test_b"])
        for text in (f"{name} is too expensive: 5 ork calls and new Python processes so far, 4 allowed", "By test: test_a 3, test_b 2.",
                     "put the new tests into a class of their own, which may spend 4."):
            self.assertIn(text, failed[0][1])
        self.assertEqual([test for test, _ in self.failures(2)[1]], ["test_a", "test_b"])
        for args in ((5,), (2, 5), (2, None, False)):
            self.assertEqual(self.failures(*args)[1], [], args)

    def test_the_list_names_real_classes_over_the_limit(self):
        for name, number in harness.COST["classes"].items():
            path, cls = name.rsplit(".", 1)
            with self.subTest(name=name):
                source = harness.read_file(os.path.join(harness.HERE, path + ".py"))
                self.assertTrue(re.search(rf"(?m)^class {re.escape(cls)}\b", source), f"{name} is gone: take it out of cli/tests/cost.json")
                self.assertGreater(number, harness.COST["limit"], f"{name} needs no entry: take it out of cli/tests/cost.json")


if __name__ == "__main__":
    unittest.main()
