#!/usr/bin/env python3
"""Tests for the step briefcheck in scripts/orkloop/step/briefing.py: a brief is checked before work starts, and its test is seen
failing twice on the base. Run: python3 -I tests/step/test_briefing_check.py -v"""
import json
import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.forge import issues
from orkloop.loop import places, store
from orkloop.round import launch
from orkloop.state import core, schema
from orkloop.step import briefing, redphase


TITLE, BODY = "x is not set", "Set x."
TEST, ACCEPT = "tests/test_x.py", harness.BRIEF["accept"]
HEAD = "=" * 70 + "\n"
LINE = "-" * 70 + "\n"
FAILED = f"F\n{HEAD}FAIL: test_x (__main__.X.test_x)\n{LINE}AssertionError: x is not set\n\n{LINE}Ran 1 test in 0.001s\n\nFAILED (failures=1)\n"
PASSED = f".\n{LINE}Ran 1 test in 0.001s\n\nOK\n"
TRACE = 'Traceback (most recent call last):\n  File "/r/tests/test_x.py", line 2, in <module>\n'
ERRORS = "\n" + LINE + "Ran {} in 0.000s\n\nFAILED (errors=1)\n"
RUST = "\nrunning 1 test\ntest a ... {0}\n\n{1}\ntest result: {0}. 0 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s\n"
ONE_SKIPPED = harness.BRIEF_TEST.replace("\n\nif __name__", '\n    @unittest.skip("later")\n    def test_more(self):\n        pass\n\n\nif __name__')
MARKED = harness.BRIEF_TEST + 'TEXT = """\n<<<<<<< a\n"""\n'
SLOW = harness.BRIEF_TEST.replace("import re\n", "import re\nimport time\n").replace("        try:", "        time.sleep(900)\n        try:")
TOLD = "refused this brief of round u{}"
RIGHT = (
    ("a failed test", 1, FAILED),
    ("an import inside a test", 1, f"E\n{HEAD}ERROR: test_c (__main__.C.test_c)\n{LINE}{TRACE}ModuleNotFoundError: No module named 'new'\n"
     + ERRORS.format("1 test")),
    ("a failed test that speaks of a build", 1, "error: could not compile `x`\nFAIL\tx/p [build failed]\n" + FAILED),
    ("pytest", 1, "FAILED tests/test_x.py::test_x - AssertionError: no such file or directory\n1 failed, 2 passed in 0.02s\n"),
    ("pytest, a fixture imports the new code", 1, "ERROR tests/test_x.py::test_x - ModuleNotFoundError: new\n1 error in 0.02s\n"),
    ("go", 1, "--- FAIL: TestA (0.00s)\n    a_test.go:3: could not compile\nFAIL\nFAIL\tx/p\t0.001s\nFAIL\n"),
    ("cargo", 101, RUST.format("FAILED", "---- a stdout ----\nerror: could not compile `y`\n")),
)
WRONG = (
    ("passed", 0, PASSED, "passes on the base"),
    ("a failed test with exit 0", 0, FAILED, "exit 0 although a test failed"),
    ("another failed test with exit 0", 0, "1 failed in 0.02s\n", "exit 0 although a test failed"),
    ("skipped", 0, f"s\n{LINE}Ran 1 test in 0.000s\n\nOK (skipped=1)\n", "only skips its tests"),
    ("skipped with exit 5", 5, "\n1 skipped in 0.01s\n", "only skips its tests"),
    ("no test, Python 3.10", 0, f"\n{LINE}Ran 0 tests in 0.000s\n\nOK\n", "runs no test"),
    ("no test, Python 3.12", 5, f"\n{LINE}Ran 0 tests in 0.000s\n\nNO TESTS RAN\n", "runs no test"),
    ("no test, pytest", 4, "ERROR: file or directory not found: tests/test_y.py\n\nno tests ran in 0.00s\n", "runs no test"),
    ("setUpClass raises", 1, f"E\n{HEAD}ERROR: setUpClass (__main__.A)\n{LINE}ValueError: x\n" + ERRORS.format("0 tests"), "runs no test"),
    ("setUpClass raises beside a failed test", 1, f"{HEAD}ERROR: setUpClass (__main__.A)\n{LINE}ValueError: x\n{FAILED}", "does not load"),
    ("import error at the top", 1, f"{TRACE}ModuleNotFoundError: No module named 'new'\n", "Catch the error in the test"),
    ("name error at the top", 1, f"{TRACE}NameError: name 'new' is not defined\n", "Catch the error in the test"),
    ("syntax error", 1, '  File "/r/tests/test_x.py", line 2\n    def (\nSyntaxError: invalid syntax\n', "Catch the error in the test"),
    ("missing file", 2, "python3: can't open file '/r/tests/test_y.py': [Errno 2] No such file or directory\n", "Catch the error in the test"),
    ("no pytest", 1, "/usr/bin/python3: No module named pytest\n", "Catch the error in the test"),
    ("no module of that name", 1, "/usr/bin/python3: No module named tests.nonew\n", "Catch the error in the test"),
    ("no package of that name", 1, "/usr/bin/python3: Error while finding module specification for 'tests.nonew' "
     "(ModuleNotFoundError: No module named 'tests')\n", "Catch the error in the test"),
    ("a folder without __main__", 1, "/usr/bin/python3: can't find '__main__' module in '/r/tests'\n", "Catch the error in the test"),
    ("no file for node --test", 1, "Could not find 'nonew.js'\n", "Catch the error in the test"),
    ("no script in npm", 1, 'npm error Missing script: "test"\nnpm error\nnpm error To see a list of scripts, run:\n', "Catch the error in the test"),
    ("no go.mod", 1, "go: go.mod file not found in current directory or any parent directory; see 'go help modules'\n",
     "Catch the error in the test"),
    ("no target in make", 2, "make: *** No rule to make target 'nonew'.  Stop.\n", "Catch the error in the test"),
    ("no makefile", 2, "make: *** No targets specified and no makefile found.  Stop.\n", "Catch the error in the test"),
    ("no class in java", 1, "Error: Could not find or load main class Nonew\nCaused by: java.lang.ClassNotFoundException: Nonew\n",
     "Catch the error in the test"),
    ("no jar", 1, "Error: Unable to access jarfile no.jar\n", "Catch the error in the test"),
    ("no cargo target", 101, "error: no test target named `new`\n", "Catch the error in the test"),
    ("a line with error:", 1, "building\nerror: x\n", "Catch the error in the test"),
    ("unknown class", 1, f"E\n{HEAD}ERROR: New (unittest.loader._FailedTest.New)\n{LINE}AttributeError: no attribute 'New'\n"
     + ERRORS.format("1 test"), "does not load"),
    ("import error in pytest", 2, "_____ ERROR collecting tests/test_x.py _____\nE   ModuleNotFoundError: new\n1 error in 0.05s\n", "does not load"),
    ("go does not build", 1, "# x/p [x/p.test]\np/a_test.go:3:27: undefined: New\nFAIL\tx/p [build failed]\nFAIL\n", "does not load or build"),
    ("go ends without a test", 1, "FAIL\tx/p\t0.001s\nFAIL\n", "shows no failed test"),
    ("cargo does not build", 101, "error[E0432]: unresolved import `x::new`\nerror: could not compile `x` (test \"new\") due to 1 previous error\n",
     "Catch the error in the test"),
    ("green tests and exit 1", 1, PASSED, "shows no failed test"),
    ("missing program", 127, "sh: line 1: pyton3: command not found\n", "cannot start"),
    ("not executable", 126, "sh: tests/test_x.py: Permission denied\n", "cannot start"),
    ("time limit", 124, FAILED, "time limit of 5 min"),
    ("time limit, killed", 137, "", "time limit of 5 min"),
)


class BriefCheckStep(harness.Land):
    def setUp(self):
        super().setUp()
        self.answers, self.ran, self.touches, self.seq = {}, [], None, 100

    def from_issue(self, *steps):
        """Loop L1 from the open issue #7, whose brief rounds are steps, before its start step."""
        self.scenario("brief", list(steps))
        self.scenario("challenge", [{"hang": True}])
        self.preflight()
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN"}})
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, '2026-01-01 10:00')", BODY, issues.digest(TITLE, BODY))
        self.start(1, "start")

    def connect(self):
        """A connection to the database of ork, in this process."""
        for patch in (mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.state_dir)):
            patch.start()
            self.addCleanup(patch.stop)
        c = schema.db()
        self.addCleanup(c.close)
        return c

    def by_hand(self):
        """A loop after its start step, whose steps this process runs with the answers of the test for the commands."""
        _, self.wt, self.base = self.started()[:3]
        self.c = self.connect()
        patch = mock.patch.object(redphase, "step_cmd", self.answer)
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *args):
        return harness.run("git", "-C", self.wt, *args)

    def answer(self, ctx, kind, trial, command, junit_dir=None):
        """step_cmd: (exit code, stdout, stderr) of a command are the next of its answers, or a failed test."""
        ctx["k"] = ctx.get("k", 0) + 1
        self.ran.append((command, kind, trial, ctx["cfg"]["loop.step_timeout_min"], os.path.isfile(os.path.join(trial, TEST))))
        rc, printed, errors = (self.answers.get(command) or [(1, "", FAILED)]).pop(0)
        d = os.path.join(ctx["unit"]["dir"], f"c{ctx['k']}")
        for name, text in (("out.json", printed), ("err.log", errors)):
            fakelib.write_text(os.path.join(d, name), text)
        if self.touches:
            fakelib.write_text(os.path.join(trial, self.touches), command)
        return ctx["k"], rc

    def step(self, change=None, files=None, prepare=None, cfg=None, **answers):
        """The context of the briefcheck after a brief round with this result, which the commit step has passed."""
        self.answers, self.ran = {ACCEPT: answers.get("accept", []), **answers.get("more", {})}, []
        self.git("reset", "-q", "--hard", self.base)
        self.c.execute("DELETE FROM loop_commits")
        self.c.execute("DELETE FROM loop_units WHERE seq>100")
        self.seq += 2
        d = self.udir(1, self.seq)
        result = change if change and change.get("status") else {**harness.BRIEF, **(change or {})}
        fakelib.write_text(os.path.join(d, "out.json"), json.dumps(harness.result(result)))
        self.c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, outcome) VALUES(1, ?, 'round', 'brief', 'brief', ?, 'ok')",
                       (self.seq, d))
        self.c.commit()
        for path, text in ({TEST: harness.BRIEF_TEST} if files is None else files).items():
            fakelib.write_text(os.path.join(self.wt, path), text)
        if prepare:
            prepare()
        loop = self.c.execute("SELECT * FROM loops WHERE id=1").fetchone()
        ctx = {"loop": loop, "wt": self.wt, "cfg": {**store.loop_cfg(self.c, loop), **(cfg or {})}, "pkg": os.path.join(self.d, "pkg"),
               "unit": {"loop": 1, "seq": self.seq + 1, "dir": self.udir(1, self.seq + 1), "unit": "x"}}
        rnd = self.c.execute("SELECT * FROM loop_units WHERE seq=?", (self.seq,)).fetchone()
        briefing.stage(self.c, ctx, rnd)
        sha = None
        if self.git("diff", "--cached", "--name-only"):
            self.git("commit", "-qm", "brief")
            sha = self.git("rev-parse", "HEAD")
            self.c.execute("INSERT INTO loop_commits VALUES(1, 1, ?, 'brief')", (sha,))
            self.c.commit()
        briefing.finish(self.c, ctx, rnd, sha)
        return ctx

    def refused(self, *args, **kw):
        with self.assertRaises(core.Refused) as got:
            briefing.step_briefcheck(self.c, self.step(*args, **kw))
        return str(got.exception)

    def passed(self, *args, **kw):
        return briefing.step_briefcheck(self.c, self.step(*args, **kw))

    def commands(self):
        return [r[0] for r in self.ran]

    def task(self):
        return self.sql("SELECT brief_text, accept, brief FROM tasks WHERE n=1")[0]

    def prompts(self):
        return [c["prompt"] for c in self.calls("claude") if c["role"] == "brief"]

    def errors(self):
        return [e for (e,) in self.sql("SELECT error FROM loop_units WHERE role='brief' AND outcome='invalid' ORDER BY seq")]

    def kill(self, unit):
        self.active(unit)
        fakelib.kill_tree(self.state("units.json")[unit]["pgid"])
        self.until(lambda: self.state("units.json").get(unit, {}).get("ActiveState") != "active", f"{unit} ended")
        self.advance(20)

    def accept_runs(self, n):
        """Wait for run n of ACCEPT. Its unit is active before the fake timeout reads the clock, and a clock that moves in between
        never ends the run; the sandbox starts after that."""
        self.until(lambda: len([b for b in self.calls("bwrap") if b["command"][-1:] == [ACCEPT]]) == n, f"run {n} of ACCEPT")

    def test_what_a_run_shows(self):
        for name, rc, out in RIGHT:
            with self.subTest(name=name):
                self.assertEqual(briefing.run_problem(rc, out, 5), (None, None))
        for name, rc, out, words in WRONG:
            with self.subTest(name=name):
                why, warning = briefing.run_problem(rc, out, 5)
                self.assertIn(words, why or "")
                self.assertIsNone(warning)
        for out in ("x is not set\n", "FAIL src/x.test.js\n  x is not set\n", "not ok 1 - x\n"):
            why, warning = briefing.run_problem(1, out, 5)
            self.assertIsNone(why)
            self.assertIn("no summary of a test runner", warning)

    def test_the_form_of_accept(self):
        self.by_hand()
        other = "python3 -m unittest tests.test_x"
        for accept, words in ((f"{ACCEPT}; true", "`;`"), (f"{ACCEPT} | tail", "`|`"), (f"{ACCEPT} || false", "`||`"),
                              (" && ".join([ACCEPT] * 4), "4 commands"), (f"{ACCEPT} &&", "an empty command")):
            with self.subTest(accept=accept):
                self.assertIn(f"joined by `&&`, but it has {words}", self.refused({"accept": accept}))
                self.assertEqual(set(self.commands()), {ACCEPT})
        self.assertEqual(briefing._commands("a\nb")[1][-12:], "a line break")
        for accept, want in ((f"{ACCEPT} -k 'a;  b|c || d'", None), (f"{ACCEPT}  &&  {other}", [ACCEPT, other])):
            with self.subTest(accept=accept):
                self.passed({"accept": accept})
                self.assertEqual(self.commands(), [cmd for cmd in want or [accept] for _ in range(2)])
        self.assertEqual(briefing._commands("a 'x\ny' && b")[0], ["a 'x\ny'", "b"])

    def test_accept_runs_each_test(self):
        self.by_hand()
        deep = "tests/new/test_x.py"
        for accept, runs in ((f"python3 {deep}", True), ("python3 -m unittest tests.new.test_x.X", True), ("run ./tests/new/", True),
                             ("run ./tests/new/...", True), ("run --in=tests/new", False), ("run tests/new/test_x2.py", False),
                             ("run tests", False), ("run my-test_x", False)):
            with self.subTest(accept=accept):
                self.assertEqual(briefing._names(accept, deep), runs)
        text = self.refused({"tests": [TEST, "tests/test_y.py"]}, {TEST: harness.BRIEF_TEST, "tests/test_y.py": harness.BRIEF_TEST})
        self.assertIn("ACCEPT does not run the test tests/test_y.py", text)
        self.assertNotIn(f"does not run the test {TEST}", text)

    def test_each_rule_on_the_test_files(self):
        self.by_hand()

        def linked():
            os.makedirs(os.path.join(self.wt, "tests"), exist_ok=True)
            os.symlink("../a.txt", os.path.join(self.wt, "tests", "test_link.py"))

        for path, files, prepare, words in (
                ("check/new.py", {"check/new.py": "n"}, None, "loop.test_globs"),
                ("tests/conftest.py", {"tests/conftest.py": "n"}, None, "loop.protected_globs"),
                ("a.txt", {"a.txt": "n"}, None, "the base has a file of that name"),
                ("a.txt/test_x.py", {}, None, "its path collides with a.txt of the base"),
                ("tests/test_gone.py", {}, None, "no regular file"), ("tests/sub", {"tests/sub/test_a.py": "n"}, None, "no regular file"),
                ("tests/test_link.py", {}, linked, "no regular file")):
            with self.subTest(path=path):
                text = self.refused({"tests": [path]}, files, prepare)
                line = next(x for x in text.splitlines() if x.startswith(f"- the result names the test {path}, but it is not committed"))
                self.assertIn(words, line)
                self.assertEqual("no regular file" in line, words == "no regular file")
                self.assertIn("no test is committed", text)
                self.assertEqual(self.ran, [])
        cfg = {"loop.test_globs": "**/test_*.py", "loop.protected_globs": "ci/**"}
        for path, old, words in (("data/test_x.py", "data", "its path collides with data of the base"),
                                 ("data/new/test_x.py", "data", "its path collides with data of the base"),
                                 (TEST, f"{TEST}/a.txt", f"its path collides with the folder {TEST} of the base"),
                                 ("data/test_x.py", "data2", "no regular file"), (TEST, "tests/test_x.py2", "no regular file")):
            with self.subTest(path=path, old=old):
                why = briefing._left_out(path, {old}, cfg)
                self.assertIn(words, why)
                self.assertEqual("no regular file" in why, words == "no regular file")
                self.assertNotIn("globs", why)
        self.assertIn("- the result names the test tests/test_gone.py", self.refused({"tests": [TEST, "tests/test_gone.py"]}))
        self.assertEqual(self.commands(), [ACCEPT, ACCEPT])

    def test_each_rule_on_the_texts_and_the_runs(self):
        self.by_hand()
        quick = {"loop.quick_check": "lint {base}"}
        for name, words, kw in (
                ("text of the brief", "asks for an attribution line", {"change": {"problem": "Generated with a tool"}}),
                ("skip", f"skip added: {TEST}:", {"files": {TEST: ONE_SKIPPED}}),
                ("conflict marker", f"the test {TEST} has a line like a conflict marker", {"files": {TEST: MARKED}}),
                ("quick check", "E501 too long", {"cfg": quick, "more": {f"lint {self.base}": [(1, "E501 too long\n", "")]}}),
                ("passes in run 2", "Run 2 of 2, exit 0", {"accept": [(1, "", FAILED), (0, "", PASSED)]}),
                ("passes in run 1", "Run 1 of 2, exit 0", {"accept": [(0, "", PASSED), (1, "", FAILED)]}),
                ("second command", "`run test_x` cannot start", {"change": {"accept": f"{ACCEPT} && run test_x"},
                                                                 "more": {"run test_x": [(127, "", "sh: run: not found\n")]}})):
            with self.subTest(name=name):
                text = self.refused(**kw)
                self.assertIn(words, text)
                self.assertIn(words.partition(",")[0] if "Run" not in words else "passes on the base",
                              text if name == "quick check" else core.tail(text, 1))
                self.assertIn("this round cannot write one", text)
        self.touches = "target/built"
        text = self.refused()
        self.assertIn("ACCEPT changes .venv, node_modules or target", text)
        self.assertEqual(self.commands(), [ACCEPT, ACCEPT])

    def test_a_run_that_does_not_work_is_no_fault_of_the_brief(self):
        self.by_hand()
        broken = [(1, "", "bwrap: No such file\n")]
        for name, words, kw in (
                ("SETUP", "SETUP failed", {"cfg": {"job.setup": "make"}, "more": {"make": [(2, "", "no rule\n")]}}),
                ("quick check", "loop.quick_check did not work", {"cfg": {"loop.quick_check": "lint"}, "more": {"lint": [(127, "", "")]}}),
                ("sandbox", "the sandbox of ACCEPT did not work", {"accept": broken}),
                ("no exit code", "the sandbox of ACCEPT did not work", {"accept": [(None, "", "")]})):
            with self.subTest(name=name), self.assertRaises(core.Failed) as got:
                self.passed(**kw)
            self.assertIn(words, str(got.exception))
        self.assertIn("does not load its test", self.refused(accept=[(1, "said\n", "bwrap: No such file or directory\n")]))
        for name in ("out.json", briefing.inputs.BRIEF_FILE):
            ctx = self.step()
            fakelib.write_text(os.path.join(self.udir(1, self.seq), name), "{")
            with self.assertRaisesRegex(core.Failed, "cannot be read"):
                briefing.step_briefcheck(self.c, ctx)
        failed = {"kind": "step", "role": "briefcheck", "outcome": "failed", "dir": self.d}
        for rc, want in (("1", False), ("3", True)):
            fakelib.write_text(os.path.join(self.d, "rc"), rc)
            self.assertEqual(briefing.steps.after.red_refused(failed), want)

    def test_what_a_pass_leaves(self):
        self.by_hand()
        for result in ({"status": "question", "questions": ["Which port?"]}, {"status": "no", "reason": "r", "evidence": "e"}):
            got = self.passed(result)
            self.assertEqual((got["event"], self.ran, "report" in got), ("pass", [], False))
        self.assertIsNone(briefing.report(self.c, 1))
        got = self.passed({"accept": f"{ACCEPT} && run test_x", "may_change": ["src/x.py", TEST, "gone.txt"]}, cfg={"job.setup": "make"},
                          accept=[(1, "one", FAILED), (1, "two", FAILED)], more={"run test_x": [(1, "odd\n", ""), (1, "even\n", "")],
                                                                                 "make": [(0, "", "")]})
        self.assertEqual(self.commands(), ["make", ACCEPT, ACCEPT, "run test_x", "run test_x"])
        trial = os.path.join(self.state_dir, "trial", "L1")
        self.assertEqual({r[1:] for r in self.ran[1:]}, {("suite", trial, "5.0", True)})
        self.assertFalse(os.path.exists(trial))
        with mock.patch.object(briefing.lint, "text_problems", return_value=([], ["odd text"])):
            self.assertIn("odd text", self.passed()["report"]["warnings"])
        for n, out in ((201, got), (203, {"event": "pass", "detail": "no brief"})):
            fakelib.write_text(os.path.join(self.udir(1, n), "out.json"), json.dumps(out))
            self.c.execute("INSERT INTO loop_units(loop, seq, kind, role, dir, outcome) VALUES(1, ?, 'step', 'briefcheck', ?, 'ok')",
                           (n, self.udir(1, n)))
        seen = briefing.report(self.c, 1)
        self.assertEqual(sorted(seen), ["accept", "head", "output", "text", "warnings"])
        self.assertEqual(self.git("diff", "--name-only", self.base, seen["head"]), TEST)
        self.assertIn(f"FIXED TESTS: {TEST}", seen["text"].splitlines())
        self.assertEqual(seen["accept"], f"{ACCEPT} && run test_x")
        for word, there in (("two", True), ("even", True), ("one", False), ("odd", False)):
            self.assertEqual(word in seen["output"], there, word)
        self.assertTrue(any("run test_x" in w and "no summary" in w for w in seen["warnings"]), seen["warnings"])

    def test_the_message_of_a_park_holds_every_short_reason(self):
        reasons = [f"reason {n} {'why ' * 60}\n{'output ' * 900}" for n in range(8)]
        text = f"u12 brief: {core.tail(briefing._refusal(reasons), 3)}"
        line = store.why_line(text)
        self.assertFalse(line.endswith(" ..."), line)
        for n in range(8):
            self.assertIn(f"reason {n} why", line)
        self.assertNotIn("output", line)

    def test_the_place_and_the_order_of_the_step(self):
        self.assertTrue(places.heavy("briefcheck", {}))
        self.assertEqual(places.RANK["briefcheck"], places.RANK["redcheck"])
        done = {"role": "brief", "outcome": "ok"}
        for phase, want in (("brief", ("commit", "briefcheck")), ("contract", ("commit",))):
            self.assertEqual(launch.round_steps({"attempt": "a", "phase": phase}, done), want)

    def test_refused_repaired_challenge(self):
        bad = f"{ACCEPT} && true"
        self.from_issue(harness.brief_round({"accept": bad}, write={TEST: ONE_SKIPPED}), harness.brief_round())
        self.drive(stop_at=5)
        self.assertEqual((self.loop_row()[:2], self.task()), (("brief", "running"), (None, "true", None)))
        self.drive(stop_at=8)
        self.assertEqual(self.roles(), [("start", "ok"), ("brief", "invalid"), ("commit", "ok"), ("briefcheck", "failed"), ("brief", "ok"),
                                        ("commit", "ok"), ("briefcheck", "ok"), ("challenge", None)])
        [error] = self.errors()
        first, second = self.prompts()
        self.assertNotIn("ork refused this brief", first)
        brief, _, errors = second.partition("\n## VALIDATION ERRORS (L4)\n")
        for words in (f"skip added: {TEST}:", "`true` passes on the base", "$ true\n", "this round cannot write one"):
            self.assertIn(words, error)
            self.assertIn(words, errors)
        for words in ("redcheck", "tests[]"):
            self.assertNotIn(words, error)
        for words in (TOLD.format(2), f"ACCEPT: {bad}"):
            self.assertIn(words, brief)
        c = self.connect()
        seen = briefing.report(c, 1)
        self.assertEqual([(seen["head"],)], self.sql("SELECT sha FROM loop_commits ORDER BY rowid DESC LIMIT 1"))
        self.assertEqual((seen["text"], seen["accept"]), self.task()[:2])
        self.assertIn("x is not set", seen["output"])
        runs = [b for b in self.calls("bwrap") if b["command"][-1] == ACCEPT]
        self.assertEqual([b["chdir"] for b in runs], [self.trial] * 4)
        self.assertTrue(all(["--ro-bind", self.trial, self.trial] in b["options"] and ["--unshare-net"] in b["options"] for b in runs))
        self.assertEqual(briefing.refused(c, 1, None), "")

    def test_refused_twice_parks_and_a_later_round_still_knows_why(self):
        asked = {"status": "question", "questions": ["Which port?"]}
        self.from_issue(harness.brief_round({"accept": f"{ACCEPT} New"}), {"hang": True},
                        harness.brief_round({"tests": ["check/new.py"], "problem": "x is still not set"}, write={"check/new.py": "n"}),
                        {"out": harness.result(asked)}, {"hang": True})
        self.drive(stop_at=5)
        self.until(lambda: len(self.prompts()) == 2, "the round that is lost")
        self.kill("ork-L1-u5")
        self.drive()
        self.assertEqual(self.roles()[1:], [("brief", "invalid"), ("commit", "ok"), ("briefcheck", "failed"), ("brief", "lost"),
                                            ("brief", "invalid"), ("commit", "ok"), ("briefcheck", "failed")])
        self.assertEqual(self.loop_row()[:3], ("brief", "parked", "invalid-twice"))
        self.assertEqual(self.task(), (None, "true", None))
        [(told,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        for words in ("no test is committed", "the result names the test check/new.py", "it matches no glob of loop.test_globs"):
            self.assertIn(words, told)
        self.assertIn("does not load or build its test: ERROR: New", self.errors()[0])
        after_loss = self.prompts()[2]
        for words in (TOLD.format(2), f"ACCEPT: {ACCEPT} New", "Why:\nthe briefcheck step u4", "unittest.loader._FailedTest"):
            self.assertIn(words, after_loss)
        self.ork("loop", "resume", "L1")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("brief", "parked", "question"))
        self.assertEqual(self.roles()[8:], [("brief", "ok"), ("commit", "ok"), ("briefcheck", "ok")])
        self.ork("loop", "resume", "L1", "--phase", "brief")
        self.drive(stop_at=12)
        self.until(lambda: len(self.prompts()) == 5, "the round after the question")
        for prompt in self.prompts()[3:]:
            for words in (TOLD.format(6), "TASK: x is still not set", "the result names the test check/new.py"):
                self.assertIn(words, prompt)
        self.assertIn("Which port?", self.prompts()[4])

    def test_a_killed_step_runs_again_and_a_run_that_hangs_ends(self):
        self.from_issue(harness.brief_round(write={TEST: SLOW}), {"hang": True})
        self.drive(stop_at=4)
        self.accept_runs(1)
        self.kill("ork-L1-u4")
        self.tick(post=False)
        self.accept_runs(2)
        self.advance(301)
        self.drive(stop_at=6)
        self.assertEqual(self.roles(), [("start", "ok"), ("brief", "invalid"), ("commit", "ok"), ("briefcheck", "lost"),
                                        ("briefcheck", "failed"), ("brief", None)])
        self.until(lambda: len(self.prompts()) == 2, "the next brief round")
        self.assertIn("reaches the time limit of 5 min", self.prompts()[1])
        self.assertEqual(os.listdir(os.path.join(self.state_dir, "trial")), [])


if __name__ == "__main__":
    unittest.main()
