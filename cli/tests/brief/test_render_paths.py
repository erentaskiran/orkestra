#!/usr/bin/env python3
"""Tests for how scripts/orkloop/brief/render.py spells the paths of a brief.
Run: python3 -I tests/brief/test_render_paths.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.brief import render
from orkloop.state import briefs


DONE = {"status": "done", "problem": "p", "evidence": "e", "requirements": [{"id": "R1", "text": "r"}],
        "tests": ["tests/a.py"], "accept": "python3 -I tests/a.py", "may_change": ["src/a.py"], "upkeep": "u"}
FIELDS = ("may_change", "must_not_change")
SPELLINGS = (("./src/x.py", "src/x.py", ["src/x.py"], ["src/y.py"]),
             ("src//x.py", "src/x.py", ["src/x.py"], ["x.py"]),
             ("./src/./x.py", "src/x.py", ["src/x.py"], ["x.py"]),
             ("./docs/", "docs/", ["docs/r.md"], ["src/r.md"]),
             ("docs/.", "docs/", ["docs/r.md"], ["src/r.md"]),
             ("./x.py", "x.py", ["x.py"], ["src/x.py"]),
             ("./src/*.py", "src/*.py", ["src/x.py"], ["src/a/x.py"]),
             ("./src/*/", "src/*/", ["src/a/x.py"], ["src/x.py"]),
             ("./**/x.py", "**/x.py", ["x.py", "src/a/x.py"], ["src/y.py"]),
             ("./*.py", "/*.py", ["x.py"], ["src/x.py"]),
             (".//a?.py", "/a?.py", ["ab.py"], ["src/ab.py"]))


def text_of(may, keep, tests=("tests/a.py",)):
    result = dict(DONE, may_change=may, must_not_change=keep)
    return render.brief_text(result, "t", list(tests), lambda p: p.startswith("src"))


def entries(text, *heads):
    return [e for line in text.splitlines() for head in heads if line.startswith(head + ": ")
            for e in line[len(head) + 2:].split(", ") if e != "none"]


def kept(text):
    lines = text.splitlines()
    out = []
    for line in lines[lines.index("DO NOT TOUCH:") + 1:] if "DO NOT TOUCH:" in lines else ():
        if not line.startswith("- "):
            break
        out.append(line[2:])
    return out


def both(text):
    return entries(text, "EDIT", "CREATE"), kept(text)


class SpelledPaths(unittest.TestCase):
    def test_each_spelling_in_both_fields(self):
        for spelled, want, inside, outside in SPELLINGS:
            for got in both(text_of([spelled], [spelled])):
                with self.subTest(spelled=spelled):
                    self.assertEqual(got, [want])
                    self.assertEqual([p for p in inside + outside if briefs.in_scope(p, got)], inside)

    def test_an_entry_stands_once(self):
        two = ["./src/x.py", "src/x.py"]
        self.assertEqual(both(text_of(two, two)), (["src/x.py"], ["src/x.py"]))

    def test_a_fixed_test_stands_only_under_fixed_tests(self):
        for spelled in ("./tests/a.py", "tests//a.py"):
            with self.subTest(spelled=spelled):
                text = text_of([spelled, "src/x.py"], [])
                self.assertEqual(briefs.brief_paths(text), ["src/x.py"])
                self.assertIn("FIXED TESTS: tests/a.py", text.splitlines())

    def test_without_such_spellings_the_text_stays(self):
        text = text_of(["src/a.py", "docs/", "src/*/", "*.py"], ["docs/", "src/*/", "*.py"])
        self.assertEqual(text, "ROLE: implement\nTITLE: t\nTASK: p\nEVIDENCE: e\nREQUIREMENTS:\n- R1 r\nUPKEEP: u\n"
                               "DO NOT TOUCH:\n- docs/\n- src/*/\n- *.py\nEDIT: src/a.py, src/*/\nCREATE: docs/, *.py\n"
                               "FIXED TESTS: tests/a.py\nACCEPT: python3 -I tests/a.py\n")
        self.assertNotIn("DO NOT TOUCH", text_of(["src/a.py"], []))

    def test_what_must_not_change_may_be_a_sentence(self):
        keep = ["src/a.py: the tries and waits of all rows", "What a // comment means", "The names, and the order",
                "`src/b.py`", "a,b", "./src//c.py", "EDIT: x", "ACCEPT: true", "src/c.py"]
        result = dict(DONE, must_not_change=keep + keep[:2])
        self.assertEqual(render.result_errors(result), [])
        text = text_of(["./my docs/x.md"], result["must_not_change"])
        self.assertEqual(kept(text), [*keep[:5], "src/c.py", *keep[6:8]])
        self.assertEqual(briefs.brief_paths(text), ["my docs/x.md"])
        self.assertEqual([x for x in text.splitlines() if x.startswith("ACCEPT:")], [f"ACCEPT: {DONE['accept']}"])
        for bad in (" a: b", "a ", "none", ".", "/", "*", "**/*", "/etc/x: why", "a/../b: why", "x" * 701, "a\nb",
                    "```", "--- a/x"):
            with self.subTest(bad=bad):
                errs = render.result_errors(dict(DONE, must_not_change=[bad]))
                self.assertTrue(errs and all("must_not_change" in e for e in errs), errs)
        for field in ("tests", "may_change"):
            for bad in ("a,b", "a: why", "a`b"):
                with self.subTest(field=field, bad=bad):
                    self.assertTrue(render.result_errors(dict(DONE, **{field: [bad]})))

    def test_the_spellings_cost_no_second_round(self):
        spelled = ["./src/x.py", "src//x.py", "docs/.", "./*.py"]
        self.assertEqual(render.result_errors(dict(DONE, may_change=spelled, must_not_change=spelled)), [])


if __name__ == "__main__":
    unittest.main()
