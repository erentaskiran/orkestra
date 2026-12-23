#!/usr/bin/env python3
"""Tests for scripts/orkloop/state/briefs.py.
Run: python3 -I tests/state/test_briefs.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.state import briefs


class Issue239GlobScope(harness.Base):
    def scope(self, path, entries):
        sys.path.insert(0, os.path.dirname(harness.ORK))
        return briefs.in_scope(path, entries)

    def publish(self, name):
        os.makedirs(os.path.dirname(os.path.join(self.repo, *name.split("/"))), exist_ok=True)
        with open(os.path.join(self.repo, *name.split("/")), "w") as f:
            f.write("x\n")
        harness.run("git", "-C", self.repo, "add", "."); harness.run("git", "-C", self.repo, "commit", "-qm", f"add {name}")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")

    def check(self, brief):
        path = os.path.join(self.d, "b.md")
        with open(path, "w") as f:
            f.write(brief)
        self.ork("task-add", "j", "1", "--title", "t", "--accept", "test -f src/t1.txt", "--brief", path)
        return self.ork("brief-check", "j", "1")

    def verify_nested(self):
        self.task(1)
        at = self.start(1)
        os.makedirs(os.path.join(at["wt"], "src", "a"))
        self.work(at["wt"], "src/t1.txt")
        self.work(at["wt"], "src/a/b.txt")
        return at

    def test_single_star_stays_in_one_segment(self):
        self.assertTrue(self.scope("src/a.py", ["src/*"]))
        self.assertFalse(self.scope("src/a/b.py", ["src/*"]))

    def test_double_star_matches_any_depth(self):
        self.assertTrue(self.scope("src/a/b.py", ["src/**"]))
        self.assertTrue(self.scope("src/a.py", ["src/**"]))

    def test_question_mark_and_slashless_globs(self):
        self.assertFalse(self.scope("src/a/b.py", ["src/?.py", "src/*.py"]))
        self.assertTrue(self.scope("src/a/b.py", ["src/?/b.py"]))
        self.assertTrue(self.scope("src/t1.txt", ["t?.txt"]))
        self.assertTrue(self.scope("tests/deep/x.py", ["*.py"]))
        self.assertFalse(self.scope("tests/deep/x.py", ["*.txt"]))

    def test_plain_entries_unchanged(self):
        self.assertTrue(self.scope("src/a/b.py", ["src"]))
        self.assertTrue(self.scope("src/a/b.py", ["src/"]))
        self.assertTrue(self.scope("a.txt", ["a.txt"]))
        self.assertFalse(self.scope("sub/a.txt", ["a.txt"]))
        self.assertFalse(self.scope("srcx/a.py", ["src"]))

    def test_verify_single_star_rejects_nested_file(self):
        at = self.verify_nested()
        out = self.ork("verify", at["attempt"], code=1)
        self.assertIn("files outside EDIT/CREATE: src/a/b.txt", out)
        line = next(l for l in out.splitlines() if "outside EDIT/CREATE" in l)
        self.assertNotIn("src/t1.txt", line)

    def test_verify_double_star_accepts_nested_file(self):
        with open(self.brief, "w") as f:
            f.write("ROLE: implement\nTASK: add a file\nEDIT: src/**\nCREATE: none\nACCEPT: see task\n")
        at = self.verify_nested()
        self.assertNotIn("outside EDIT/CREATE", self.ork("verify", at["attempt"]))

    def test_brief_check_single_star_matches_one_segment_of_the_base(self):
        self.publish("lib/x/y.txt")
        out = self.check("ROLE: implement\nTASK: x\nEDIT: lib/*\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.assertIn("warning: EDIT lib/* matches nothing on the base", out)
        self.assertIn("BRIEF OK", out)

    def test_brief_check_double_star_matches_nested_base_file(self):
        self.publish("lib/x/y.txt")
        out = self.check("ROLE: implement\nTASK: x\nEDIT: lib/**\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.assertNotIn("matches nothing on the base", out)
        self.assertIn("BRIEF OK", out)

    def test_brief_check_protected_expansion_uses_path_segments(self):
        self.publish(".github/workflows/t.yml")
        out = self.check("ROLE: implement\nTASK: x\nEDIT: src/m.txt, .github/*\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.assertNotIn(".github/workflows/t.yml matches loop.protected_globs", out)


class Issue503LimitLine(harness.Base):
    def problems(self, title, *lines):
        return briefs.limit_problems(title, "ROLE: implement\n" + "\n".join(lines) + "\nEDIT: a\n")

    def test_a_title_that_closes_the_issue_has_no_limit(self):
        with open(self.brief, "a") as f:
            f.write("NOT IN THIS TASK: y\n")
        self.task(1)
        self.assertIn("BRIEF OK", self.ork("brief-check", "j", "1"))
        self.ork("task-add", "j", "1", "--title", "#7: t", "--accept", "test -f src/t1.txt")
        self.assertIn("- the title closes #7, but the brief leaves something out (NOT IN THIS TASK): title the task without "
                      "`#7:` in front and with `(part of #7)` behind, or drop the line",
                      self.ork("brief-check", "j", "1", code=1))

    def test_only_the_fixed_form_is_read(self):
        good = "NOT IN THIS TASK: the gate half"
        for title in ("t", "t (part of #7)", "#7b: t", None):
            self.assertEqual(self.problems(title, good), [])
        self.assertEqual(self.problems("#7: t", "TASK: the gate half is NOT IN THIS TASK: no"), [])
        for line in ("NOT IN THIS TASK:", "NOT IN THIS TASK the gate half", "- NOT IN THIS TASK: x", "Not in this task: x",
                     "  NOT IN THIS TASK: x", "**NOT IN THIS TASK**: x"):
            with self.subTest(line=line):
                [problem] = self.problems("t", good, line)
                self.assertTrue(problem.startswith(f"`{line}` limits nothing: write `NOT IN THIS TASK: <what is left out>`"))
        self.assertEqual(self.problems("t", "```diff", " ```", " NOT IN THIS TASK: x", "-NOT IN THIS TASK: y", "```"), [])
        for fence in ("```", "````", "~~~"):
            with self.subTest(fence=fence):
                self.assertEqual(briefs.limits(f"{fence}text\nNOT IN THIS TASK: an example\n{fence}\n{good}\n"), ["the gate half"])
        self.assertEqual(self.problems("t", good + ",", "  and the X half"),
                         ["`and the X half` is lost: a limit is one line, so write all of it behind `NOT IN THIS TASK:`"])
        self.assertEqual(briefs.limits(f"{good}\n{good} 2 \nNOT IN THIS TASK:\n"), ["the gate half", "the gate half 2"])


if __name__ == "__main__":
    unittest.main()
