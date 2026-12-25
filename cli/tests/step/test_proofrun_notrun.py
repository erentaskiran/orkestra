#!/usr/bin/env python3
"""Tests for the lines of Python and of a shell that say that the command of a finding did not run, in _not_run and
_rerun_findings of cli/orkloop/step/proofrun.py (#637).
Run: python3 -I cli/tests/step/test_proofrun_notrun.py -v"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.step import proofrun, steps


PIPED = "python3 -m nopytest626 -q tests/x.py 2>&1 | tail -3"
GONE = "/usr/bin/python3: No module named nopytest626"
SPEC = "/usr/bin/python3: Error while finding module specification for 'M.sub' (ModuleNotFoundError: No module named 'M')"
NO_PATH = ("/usr/bin/python3: Error while finding module specification for 'M.py' (ModuleNotFoundError: __path__ attribute "
           "not found on 'M' while trying to find 'M.py')")
PACKAGE = "/usr/bin/python3: No module named M.__main__; 'M' is a package and cannot be directly executed"
NO_MODULE = (
    ("python3 -m nopytest626 -q tests/x.py", 1, GONE),
    (PIPED, 0, GONE),
    ("python -m nopytest626", 1, GONE),
    (".venv/bin/python -m nopytest626", 1, ".venv/bin/python: No module named nopytest626"),
    ("/usr/bin/python3 -m nopytest626 | cat", 0, GONE),
    ("python3.10 -m nopytest626", 1, "/usr/bin/python3.10: No module named nopytest626"),
    ("'.venv/bin/python' -m 'nopytest626'", 1, GONE),
    ("python3 -I -W ignore -X dev -m nopytest626", 1, GONE),
    ("python3 -W 'ignore:a b' -Xdev -m nopytest626", 1, GONE),
    ("python3 -Im nopytest626", 1, GONE),
    ("python3 -mnopytest626", 1, GONE),
    ("python3 \\\n  -B \\\n  -m nopytest626", 1, GONE),
    ("cd src && python3 -m nopytest626", 1, GONE),
    ("cd src; python3 -m nopytest626; true", 0, GONE),
    ("(python3 -m nopytest626)", 1, GONE),
    ("PYTHONPATH=src python3 -m nopytest626", 1, GONE),
    ("bash -c 'python3 -m nopytest626'", 1, GONE),
    ("bash -c \"python3 -m nopytest626\" | tail -3", 0, GONE),
    ("python3 -m json.tool x.json; python3 -m nopytest626 | cat", 0, GONE),
    ("python3 -m M.sub", 1, "/usr/bin/python3: No module named M.sub"),
    ("python3 -m M.sub | cat", 0, SPEC),
    ("python3 -m M.py", 1, NO_PATH),
    ("python3 -m M", 1, PACKAGE),
    ("python3 -m M.sub", 1, "/usr/bin/python3: No module named M.sub.__main__; 'M.sub' is a package and cannot be"),
)
SHELL = (
    "bash: line 1: nope626: command not found",
    "bash: nope626: command not found",
    "/usr/bin/bash: line 1: nope626: command not found",
    "bash: line 1: ./x: Permission denied",
    "bash: line 1: ./x: No such file or directory",
    "bash: line 1: tests/x.py::T: No such file or directory",
    "bash: line 1: ./x: Is a directory",
    "bash: line 1: ./x: cannot execute: required file not found",
    "bash: ./x: /nope: bad interpreter: No such file or directory",
    "bash: line 1: exec: nope626: not found",
    "bash: -c: line 1: syntax error near unexpected token `then'",
    "bash: -c: line 2: syntax error: unexpected end of file",
    "bash: -c: line 1: unexpected EOF while looking for matching `\"'",
    "bash: eval: line 1: syntax error near unexpected token `then'",
    "/bin/sh: line 1: nope626: command not found",
    "sh: 1: nope626: not found",
    "dash: 1: nope626: not found",
    "/bin/dash: 1: ./x: Permission denied",
    "dash: 1: Syntax error: \"then\" unexpected",
    "zsh:1: command not found: nope626",
    "zsh: command not found: nope626",
    "/usr/bin/zsh:1: command not found: nope626",
    "zsh:1: permission denied: ./x",
    "zsh:1: no such file or directory: ./x",
    "zsh:1: ./x: bad interpreter: /nope: no such file or directory",
    "zsh:1: parse error near `then'",
    "zsh:1: unmatched \"",
    "./run.sh: line 3: nope: command not found",
    "./run.sh: line 3: ./x: Permission denied",
    "./run.sh: line 3: syntax error near unexpected token `fi'",
    "./run.sh: 3: nope: not found",
    "./run.sh: 3: Syntax error: \"fi\" unexpected",
    "./run.sh:3: command not found: nope",
)
REFUTED = (
    ("python3 -m M -q", 1, "ModuleNotFoundError: No module named 'M.gone'"),
    ("python3 -m M -q", 1, "ModuleNotFoundError: No module named 'M_extra'"),
    ("python3 -m M -q", 1, "ModuleNotFoundError: No module named 'other'"),
    ("python3 -m M -q | tail -3", 0, "ModuleNotFoundError: No module named 'other.M'"),
    ("python3 -m M.sub", 1, "ModuleNotFoundError: No module named 'M.gone'"),
    ("python3 -c 'import M'", 1, "ModuleNotFoundError: No module named 'M'"),
    ("python3 src/x.py -m M", 1, "ModuleNotFoundError: No module named 'M'"),
    ("python3 src/x.py", 1, "ModuleNotFoundError: No module named 'x'"),
    ("grep -m M src/x.py", 1, "No module named M"),
    ("python3 -m M", 0, "M ran"),
    ("bash x", 0, "bash: warning: setlocale: LC_ALL: cannot change locale (xx_YY): No such file or directory"),
    ("bash x", 0, "bash: line 1: warning: here-document at line 1 delimited by end-of-file (wanted `E')"),
    ("bash x", 0, "bash version 5 found"),
    ("bash x", 0, "bash: 3 programs checked"),
    ("bash x", 1, "bash: line 1: kill: (99) - No such process"),
    ("ls x", 1, "ls: cannot access 'x': No such file or directory"),
    ("cat x", 1, "cat: x: Permission denied"),
    ("cat x", 0, "the text: bash: line 1: nope626: command not found"),
    ("python3 x.py", 1, "  File \"x.py\", line 3\nSyntaxError: invalid syntax"),
)


class Issue637NotRun(harness.Proofs, harness.Flow):
    def judge(self, cmd, rc, expect="never printed", **files):
        """(stands, dismissed) of one finding whose command left this exit code and these files in its c<k>."""
        def step_command(ctx, k, *_):
            d = os.path.join(ctx["unit"]["dir"], f"c{k}")
            os.makedirs(d, exist_ok=True)
            for name, file in (("out", "out.json"), ("err", "err.log")):
                harness.fakelib.write_text(os.path.join(d, file), files.get(name, ""))
            return rc

        dismissed = {}
        with mock.patch.object(steps, "step_command", step_command):
            stands = proofrun._rerun_findings({"unit": {"dir": self.d}}, self.d,
                                              [harness.finding("F1", cmd=cmd, expect=expect)], dismissed)
        return stands, list(dismissed)

    def test_the_table(self):
        shell = tuple((cmd, rc, line) for line in SHELL for cmd, rc in (("./run.sh 2>&1 | tail -3", 0), ("./run.sh", 1)))
        for cmd, rc, line in NO_MODULE + shell:
            for files in ({"out": f"before\n{line}\nafter\n"}, {"out": "no newline", "err": line + "\n"}):
                with self.subTest(cmd=cmd, rc=rc, files=files):
                    self.assertEqual(self.judge(cmd, rc, **files), ([f"F1: {line}"[:204]], []))
            with self.subTest(cmd=cmd, rc=rc, shown=line):
                self.assertEqual(self.judge(cmd, rc, expect="shown", out=f"{line}\nshown\n"), ([], []))
        for cmd, rc, line in REFUTED:
            with self.subTest(cmd=cmd, rc=rc, refuted=line):
                self.assertEqual(self.judge(cmd, rc, out=f"before\n{line}\nafter\n"), ([], ["F1"]))

    def test_a_piped_python_without_the_module_leads_to_a_green_round(self):
        self.started()
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.scenario("green", [harness.green(1), harness.green(2)])
        self.scenario("review", [harness.review("block", harness.finding("F1", cmd=PIPED, expect="1 failed")),
                                 harness.review("pass")])
        merged = "SELECT count(*) FROM events WHERE kind='merged'"
        proofs = "SELECT seq, dir FROM loop_units WHERE role='proofs' ORDER BY seq"
        for _ in range(60):
            if self.roles().count("review") == 2:
                break
            self.drive(stop_at=self.sql("SELECT coalesce(max(seq), 0) + 1 FROM loop_units")[0][0])
        self.assertEqual([self.roles().count(r) for r in ("green", "review", "proofs")], [2, 2, 1])
        self.assertEqual(self.sql(merged), [(0,)])
        with open(os.path.join(self.sql(proofs)[0][1], "out.json"), encoding="utf-8") as f:
            detail = json.load(f)["detail"]
        self.assertRegex(detail, r"these findings stand, as their command could not run: F1: \S*python\S*: "
                                 r"No module named nopytest626$")
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual([self.roles().count(r) for r in ("green", "review", "proofs")], [2, 2, 2])
        self.assertEqual(self.sql("SELECT verdict, blockers, dismissed FROM reviews ORDER BY round"),
                         [("block", 1, 0), ("pass", 0, 0)])
        self.assertEqual(self.sql("SELECT count(*) FROM events WHERE kind='proof-dismissed'"), [(0,)])
        self.assertEqual(self.sql(merged), [(1,)])


if __name__ == "__main__":
    unittest.main()
