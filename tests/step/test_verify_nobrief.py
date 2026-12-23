#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/verify.py: the test files of a task without a brief.
Run: python3 -I tests/step/test_verify_nobrief.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

TEST = "import unittest\n\n\nclass X(unittest.TestCase):\n    def test_x(self):\n        self.assertTrue(open('src/x.py').read())\n"
SKIPPED = TEST.replace("    def test_x", "    @unittest.skip('later')\n    def test_x")
ACCEPT = "test -s tests/test_x.py && grep -q 'x = ' src/x.py"


class NoBrief(harness.Flow):
    """The quick start of README.md: a task with an ACCEPT that names a test which does not exist yet, and no brief."""

    def begin(self, *settings):
        self.base = self.started(*settings)[2]
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", ACCEPT)

    def writes(self, i, **files):
        return dict(harness.green(i), write={"src/x.py": f"x = {i}\n", **files})

    def test_green_writes_the_test_and_the_task_merges(self):
        self.begin()
        self.scenario("green", [self.writes(1, **{"tests/test_x.py": SKIPPED, "tests/conftest.py": "p\n"}),
                                dict(self.writes(2, **{"tests/test_x.py": TEST}), sh="rm tests/conftest.py")])
        self.scenario("review", [harness.review("pass")])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"hang": True}])
        self.drive(18)
        [blocked] = self.rounds()
        self.assertIn("(T5): tests/conftest.py\n", blocked)
        self.assertIn("skip added: tests/test_x.py", blocked)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        for role in ("contract", "green", "review"):
            self.assertIn(f"\n## BRIEF\nThis task has no brief.\n\nIts ACCEPT must exit 0 after the change:\n$ {ACCEPT}\n",
                          self.prompts(role)[0])
        self.assertIn("green rule 2 does not cover test files", self.prompts("green")[0])
        self.assertIn(f"`git show {self.base}:<path>`", self.prompts("review")[0])
        self.assertIn("An existing test that is gone or checks less", self.prompts("review")[0])
        self.assertNotIn("TDD IS OFF", self.prompts("contract")[0] + self.prompts("acceptance")[0])

    def test_with_tdd_on_test_files_stay_off_limits(self):
        self.begin("loop.tdd=on")
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.scenario("green", [self.writes(1, **{"tests/test_x.py": TEST}), {"hang": True}])
        self.drive(5)
        self.assertIn("(T5): tests/test_x.py", self.rounds()[0])
        self.assertIn("\n## BRIEF\n(none)\n", self.prompts("green")[0])

    def test_a_brief_that_is_gone_is_no_free_pass(self):
        self.begin()
        self.sql("UPDATE tasks SET brief='/gone/T1.md', brief_text=NULL WHERE job='j' AND n=1")
        self.scenario("green", [self.writes(1, **{"tests/test_x.py": TEST}), {"hang": True}])
        self.drive(6)
        self.wait_rc(1, 6)
        self.sql("UPDATE tasks SET brief=NULL WHERE job='j' AND n=1")
        self.sql("UPDATE loops SET red_head=(SELECT base_sha FROM attempts) WHERE id=1")
        self.drive(7)
        self.assertIn("(T5): tests/test_x.py", self.rounds()[0])
        self.assertEqual(["\n## BRIEF\n(none)\n" in p for p in self.prompts("green")], [True, True])


class NextCommand(harness.LoopJob):
    def test_task_add_names_the_command_that_works(self):
        add = ("task-add", "j", "2", "--title", "t", "--accept", "true")
        self.assertIn("j T2 queued | next: ork loop start j 2\n", self.ork(*add))
        brief = os.path.join(self.d, "b.md")
        with open(brief, "w") as f:
            f.write("ROLE: implement\nEDIT: src/m.txt\n")
        for more in (("--brief", brief), ()):
            self.assertIn("| next: ork brief-check j 2\n", self.ork(*add, *more))


if __name__ == "__main__":
    unittest.main()
