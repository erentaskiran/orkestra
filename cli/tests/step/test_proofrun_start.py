#!/usr/bin/env python3
"""Tests for the look of the collect step whether the commands of a contract can start, in
scripts/orkloop/step/proofrun.py (#623).
Run: python3 -I tests/step/test_proofrun_start.py -v"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import collect
from orkloop.state import core
from orkloop.step import proofrun, redphase


SUITE = "true || tool623 -s arg623 src/part623.py && .venv/bin/deep623 || python3 -m timeit"
ACCEPT = "python3 -m accept623 -q"
BRIEF = "EDIT: src/x.py\n"
ERRORS = "\n## VALIDATION ERRORS (L4)\n"
STARTS = ("cat not-there.txt", "python3 -m newpkg623", "python3 -m tool623.part", "./bin/new", "false",
          "git show {base}:src/x.py", "python3 -m arg623", "python3 -m part623", "python3 -m src", "python3 -m git",
          ACCEPT, "python3 -W ignore -m timeit -n 1 pass", "cd src && python3 -m tool623")


def contract(*commands, status="done", **more):
    criteria = [dict(harness.FLOW_K1, id=f"K{i}", how=f"run `{cmd}` and see x") for i, cmd in enumerate(commands, 1)]
    return dict(harness.FLOW_CONTRACT, status=status, criteria=criteria, **more)


class Issue623Start(harness.Flow):
    def begin(self, *contracts):
        """Drive a loop with SUITE through these contract rounds to its green round. The job has another SUITE by then."""
        self.ork("plan-set", "j", "--suite", SUITE)
        self.started()
        self.ork("plan-set", "j", "--suite", "true || other623")
        self.sql("UPDATE tasks SET brief_text=?, accept=?", BRIEF, ACCEPT)
        self.scenario("contract", [{"out": harness.result(k)} for k in contracts])
        self.scenario("green", [{"hang": True}])
        self.drive(stop_at=2 + 2 * len(contracts))

    def asked(self):
        return [b["command"][-1] for b in self.calls("bwrap") if "find_spec" in b["command"][-1]]

    def test_a_contract_that_cannot_start_goes_back_once(self):
        note = {"section": "Open questions", "text": "note of the refused contract"}
        claim = {"kind": "task", "target": "project", "title": "claimed623", "body": "b", "evidence": "src/x.py:1"}
        self.begin(contract("nope623 -q", "python3 -I -m tool623 -q tests", "cat src/x.py", notes=[note], claims=[claim]),
                   contract("nope623 -v"))
        self.assertEqual(self.units()[1:], [
            (2, "round", "contract", "invalid"), (3, "step", "collect", "ok"),
            (4, "round", "contract", "ok"), (5, "step", "collect", "ok"), (6, "round", "green", None)])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        first, second = self.prompts("contract")
        for prompt in (first, second):
            asked = prompt.partition("\n## BRIEF\n")[2].partition("\n## DOSSIER")[0]
            for text in (BRIEF, f"SUITE:\n$ {SUITE}\n", f"ACCEPT:\n$ {ACCEPT}"):
                self.assertIn(text, asked)
            self.assertNotIn("other623", prompt)
        self.assertNotIn(ERRORS, first)
        errors = second.partition(ERRORS)[2]
        self.assertIn("K1: `nope623 -q`: the program nope623 ", errors)
        self.assertRegex(errors, "K2: `python3 -I -m tool623 -q tests`: .* no module tool623")
        self.assertIn(f"the way the SUITE does: {SUITE}", errors)
        self.assertNotIn("K3", errors)
        self.assertNotIn("cat src/x.py", errors)
        [asked] = self.asked()
        self.assertTrue(asked.startswith("python3 -I -c "), asked)
        [green] = self.prompts("green")
        self.assertIn("nope623 -v", green)
        self.assertNotIn("nope623 -q", green)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM dossier WHERE text LIKE '%refused contract%'"), [(0,)])
        self.assertEqual(self.sql("SELECT cl.state, t.state FROM claims cl JOIN tasks t ON t.n=cl.task_n"),
                         [("refused", "cancelled")])

    def test_every_other_command_is_taken_at_once(self):
        self.begin(contract(*STARTS))
        self.assertEqual(self.units()[1:], [(2, "round", "contract", "ok"), (3, "step", "collect", "ok"),
                                            (4, "round", "green", None)])
        [asked] = self.asked()
        self.assertTrue(asked.endswith(" timeit"), asked)

    def test_the_tools_of_a_suite(self):
        for suite, tools in (("pytest -q", {"pytest"}), (".venv/bin/pytest -q tests/app", {"pytest"}),
                             ("python3 -m pytest -q lib", {"python3", "pytest"}), ("uv run pytest app", {"uv", "pytest"}),
                             ("python3 -m unittest discover -s app", {"python3", "unittest"}),
                             ("PYTHONPATH=src pytest '' app", {"pytest"}), ("(cd app && tox)\nnox -s x", {"cd", "tox", "nox"}),
                             ("pytest 2>&1 | tail -5; ruff check 'a; b'", {"pytest", "tail", "ruff"}),
                             ("make test", {"make"}), ("", set()), ("pytest 'open", set())):
            with self.subTest(suite=suite):
                self.assertEqual(proofrun.suite_tools(suite), tools)

    def look(self, cmd, answer=proofrun.MISSING, status="done", **cfg):
        """(what cannot_start says of a contract with cmd, the queries) when the sandbox gives this answer."""
        end = answer if isinstance(answer, Exception) else (1, answer)
        folder = os.path.join(self.d, "path623")
        os.makedirs(folder, exist_ok=True)
        for name in ("python", "python3", "python3.11"):
            if not os.path.exists(os.path.join(folder, name)):
                os.symlink(sys.executable, os.path.join(folder, name))
        ctx = {"loop": {"id": 1, "attempt": 1}, "wt": self.d,
               "cfg": {"loop.acceptance": "on", "loop.step_path": folder, "job.suite": "pytest -q", **cfg}}
        with mock.patch.object(collect, "loop_contract", lambda *_: contract(cmd, status=status)), \
                mock.patch.object(core, "get_attempt", lambda *_: {"base_sha": "b" * 40}), \
                mock.patch.object(redphase, "step_cmd", side_effect=[end]) as step_cmd:
            return proofrun.cannot_start(None, ctx), [call.args[1:] for call in step_cmd.call_args_list]

    def test_which_commands_are_asked_and_what_an_answer_means(self):
        for python in ("python", "python3", "python3.11", "python3 -I", "python3 -X dev -W ignore::UserWarning -bb"):
            with self.subTest(python=python):
                why, [(kind, where, query)] = self.look(f"{python} -m pytest -q x")
                self.assertIn("no module pytest", why or "")
                self.assertEqual((kind, where), ("proofs", self.d))
                self.assertTrue(query.startswith(f"{python} -c "), query)
        for answer in (0, 1, 2, 124, 126, 127, 137, None, core.Failed("out of memory")):
            with self.subTest(answer=answer):
                why, queries = self.look("python3 -m pytest", answer)
                self.assertEqual((why, len(queries)), (None, 1))
        for cmd in ("python3 -m pytest.x", "python3 -m pytest-x", "python3 -m pytest/x", "python3 x.py -m pytest",
                    "python3 -c pass -m pytest", "./python3 -m pytest", "python3 -m $X", "cd . && python3 -m pytest"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.look(cmd), (None, []))

    def test_when_nothing_is_asked(self):
        for more in ({"status": "question"}, {"loop.acceptance": "off"}):
            for cmd in ("nope623", "python3 -m pytest"):
                with self.subTest(more=more, cmd=cmd):
                    self.assertEqual(self.look(cmd, **more), (None, []))
        self.assertEqual(self.look("python3 -m pytest", **{"loop.step_path": ".venv/bin:/usr/bin"}), (None, []))


if __name__ == "__main__":
    unittest.main()
