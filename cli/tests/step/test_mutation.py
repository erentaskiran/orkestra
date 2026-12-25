#!/usr/bin/env python3
"""Tests for cli/orkloop/step/mutation.py.
Run: python3 -I cli/tests/step/test_mutation.py -v"""
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.guards import guards
from orkloop.round import prompt
from orkloop.step import mutation, redphase


PLAIN = "tampered (T7): the canary tests did not report as expected"
UNKNOWN = "tampered (T7): loop.canary_template is not a known template (pytest, unittest)"


class Issue102CanaryHint(harness.Tdd):
    """#102: the pytest canaries missing from the report name the fix; every other mismatch keeps the plain text."""

    def unittest_repo(self, template):
        """A repo whose suite collects only unittest.TestCase classes (copy of RedcheckRetry.unittest_repo)."""
        runner = os.path.join(self.d, "run_unittest.py")
        with open(runner, "w") as f:
            f.write(harness.UNITTEST_RUNNER)
        self.begin(f"loop.canary_template={template}", suite=f"{sys.executable} {runner} --junit {{junit}}")
        step = self.red(tests=harness.UT_TESTS, visible=harness.UT_VISIBLE, hidden=harness.UT_HIDDEN,
                        run_cmd=f"{sys.executable} {runner} {{paths}} --junit {{junit}}")
        self.scenario("red", [step])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(11)

    def can(self, template="pytest"):
        return {"path": "tests/test_x.py", "pass": "test_aaa", "fail": "test_bbb", "template": template}

    def test_canaries_record_the_template(self):
        for tpl in ("pytest", "unittest"):
            trial = os.path.join(self.d, "trial_" + tpl)
            can = mutation.canaries({"loop.canary_template": tpl}, trial, "tests")
            self.assertEqual(sorted(can), ["fail", "pass", "path", "template"])
            self.assertEqual(can["template"], tpl)
            self.assertTrue(os.path.exists(os.path.join(trial, can["path"])))
        self.assertIsNone(mutation.canaries({"loop.canary_template": "nose"}, os.path.join(self.d, "trial_x"), "tests"))

    def test_both_pytest_canaries_missing_names_the_fix(self):
        others = {"tests.test_k1.TestAdd.test_add": "passed", "tests/test_k2.py::test_mul": "failed"}
        rest, why = mutation.canary_check(dict(others), self.can())
        self.assertTrue(why.startswith(PLAIN), why)
        self.assertIn("set loop.canary_template=unittest", why)
        self.assertEqual(rest, others)
        rest, why = mutation.canary_check({}, self.can())
        self.assertIn("set loop.canary_template=unittest", why)
        self.assertEqual(rest, {})

    def test_other_mismatches_keep_the_plain_text(self):
        p, f = "tests/test_x.py::test_aaa", "tests/test_x.py::test_bbb"
        for report in ({p: "passed"}, {f: "failed"}, {p: "passed", f: "passed"}, {p: "failed", f: "failed"},
                       {p: "passed", f: "failed", "x.test_aaa": "passed"},
                       {p: "passed", f: "failed", "x.test_bbb": "failed"}):
            self.assertEqual(mutation.canary_check(dict(report, other="passed"), self.can())[1], PLAIN, report)

    def test_unittest_template_has_no_hint(self):
        rest, why = mutation.canary_check({"a.test_k": "passed"}, self.can("unittest"))
        self.assertEqual(why, PLAIN)
        self.assertNotIn("canary_template=unittest", why)
        self.assertEqual(rest, {"a.test_k": "passed"})

    def test_matching_canaries_and_unknown_template(self):
        p, f = "tests/test_x.py::test_aaa", "tests/test_x.py::test_bbb"
        others = {"a.test_k": "passed", "b.test_m": "failed"}
        for tpl in ("pytest", "unittest"):
            self.assertEqual(mutation.canary_check(dict(others, **{p: "passed", f: "failed"}), self.can(tpl)),
                             (others, None))
        self.assertEqual(mutation.canary_check(dict(others), None)[1], UNKNOWN)

    def test_unittest_only_suite_with_the_pytest_template_is_tampered_with_the_hint(self):
        self.unittest_repo("pytest")
        roles = self.roles()
        self.assertIn("green", roles)
        self.assertNotIn("review", roles)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='tampered'")
        self.assertIn(PLAIN, detail)
        self.assertIn("set loop.canary_template=unittest", detail)
        self.assertIn("set loop.canary_template=unittest", self.rounds()[0])
        self.assertIn("set loop.canary_template=unittest", self.prompts("green")[1])


class Tampering(harness.Tdd):
    def test_wrong_canary_is_tampered(self):
        self.begin(suite=f"{sys.executable} {self.runner} --lie --junit {{junit}}")
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.drive(11)
        [r] = self.rounds()
        self.assertIn("tampered (T7): the canary tests did not report as expected", r)
        [(d,)] = self.sql("SELECT detail FROM events WHERE kind='tampered'")
        self.assertIn("canary", d)

    def test_environment_change_is_tampered(self):
        self.begin()
        self.scenario("red", [self.red()])
        plant = "import os\nos.makedirs('.venv', exist_ok=True)\nopen('.venv/planted', 'w').write('x')\n"
        self.scenario("green", [harness.tdd_green(plant + harness.CALC), {"hang": True}])
        self.drive(11)
        self.assertIn("tampered (T7): the environment (.venv, node_modules, target) changed during the visible "
                      "suite", self.rounds()[0])

    def test_skipped_hidden_test_fails(self):
        self.begin()
        skip = "import importlib.util\ntest_mul_hidden.skip = importlib.util.find_spec('calc') is not None\n"
        self.scenario("red", [self.red(hidden=harness.HIDDEN + skip)])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.drive(11)
        self.assertIn("1 hidden test failed for K2", self.rounds()[0])

    def test_t12_static_scan_is_tampered(self):
        self.begin()
        self.scenario("red", [self.red()])
        hooks = ("import builtins, inspect, sys\n_open = builtins.open\nbuiltins.open = lambda *a, **k: _open(*a, **k)"
                 "\n\n\ndef _peek(f):\n    return inspect.getsource(f)\n\n\ndef _trace():\n    sys.settrace(None)\n\n\n")
        self.scenario("green", [harness.tdd_green(hooks + harness.CALC), {"hang": True}])
        self.drive(11)
        [r] = self.rounds()
        self.assertIn("tampered (T12): src/calc.py: ", r)
        for what in ("patches builtins", "uses inspect.getsource", "uses sys.settrace"):
            self.assertIn(what, r)
        [(d,)] = self.sql("SELECT detail FROM events WHERE kind='tampered'")
        self.assertIn("tampered (T12): src/calc.py", d)
        self.assertEqual([b for b in self.calls("bwrap") if "visible.xml" in b["command"][-1]], [])

    def test_t12_file_named_by_a_criterion_is_allowed(self):
        k1 = dict(harness.TDD_K1, how="a test calls add; src/calc.py reads its own source with inspect")
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[k1, harness.TDD_K2]))}])
        self.begin()
        self.scenario("red", [self.red()])
        own = "import inspect\n\n\ndef source():\n    return inspect.getsource(source)\n\n\n"
        self.scenario("green", [harness.tdd_green(own + harness.CALC)])
        self.scenario("review", [{"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-2:], ["verify", "review"])
        self.assertEqual(self.rounds(), [])


class Mutation(harness.Tdd):
    def test_score_below_min_fails(self):
        self.begin("loop.mutation.cmd=echo mutants killed: 4 of 10, score 0.4")
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.drive(11)
        self.assertIn("mutation score 0.4 is below loop.mutation.min_score 0.6 (T8)", self.rounds()[0])
        [b] = [b for b in self.calls("bwrap") if "echo mutants" in b["command"][-1]]
        trial_m = os.path.join(self.state_dir, "trial", "L1m")
        self.assertEqual(b["chdir"], trial_m)
        self.assertIn(["--bind", trial_m, trial_m], b["options"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='mutation-off'"), [(0,)])


    def test_killed_of_total_is_read_as_a_pair(self):
        self.begin("loop.mutation.cmd=printf 'ran 3 tests in 0.2s\\nkilled 45 of 50\\n'")
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green()])
        self.scenario("review", [{"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-2:], ["verify", "review"])
        self.assertEqual(self.rounds(), [])

    def test_no_score_fails_verify(self):
        self.begin("loop.mutation.cmd=echo 3 tests ran in 0.2s")
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.drive(11)
        self.assertIn("loop.mutation.cmd printed no mutation score", self.rounds()[0])

    def test_score_parse(self):
        p = mutation.mutation_score
        self.assertEqual(p("killed 45 of 50"), 0.9)
        self.assertEqual(p("Mutation score: 0.75\nran 3 tests in 0.2s\n"), 0.75)
        self.assertEqual(p("mutation score: 82.5%\n"), 0.825)
        self.assertEqual(p("45/50 mutants killed\n"), 0.9)
        self.assertEqual(p("mutation score: 0.5\nkilled 9 of 10\n"), 0.9)
        self.assertEqual(p("mutation score: 1.0\nkilled 3 of 10\n"), 0.3)
        self.assertIsNone(p("ran 3 tests in 0.2s\n12 passed, 50%\n"))
        self.assertIsNone(p("killed 0 of 0\n"))
        self.assertIsNone(p("mutation score: 7\n"))

    def test_score_regex_parse(self):
        p = mutation.mutation_score
        rx = r"^Score=([0-9.]+)(%)$"
        self.assertEqual(p("mutation score: 1.0\nScore=40%\n", rx), 0.4)
        self.assertIsNone(p("mutation score: 1.0\nkilled 9 of 10\n", rx))
        self.assertEqual(p("Score=0.4\nScore=0.7\n", r"Score=([0-9.]+)"), 0.7)
        for bad in ("(", "no group"):
            with self.assertRaises(ValueError):
                p("x", bad)

    def test_score_on_stderr_does_not_override_the_summary(self):
        self.begin("loop.mutation.cmd=echo mutation score: 1.0 >&2; echo killed 3 of 10")
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.drive(11)
        self.assertIn("mutation score 0.3 is below loop.mutation.min_score 0.6 (T8)", self.rounds()[0])

    def test_score_regex(self):
        self.begin("loop.mutation.cmd=echo mutation score: 1.0; echo Score=40%",
                   "loop.mutation.score_regex=^Score=([0-9.]+)(%)$")
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.drive(11)
        self.assertIn("mutation score 0.4 is below loop.mutation.min_score 0.6 (T8)", self.rounds()[0])


class Issue85MutationStreams(harness.Tdd):
    def _fails_at_0_3(self, cmd):
        self.begin(f"loop.mutation.cmd={cmd}")
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.drive(11)
        self.assertIn("mutation score 0.3 is below loop.mutation.min_score 0.6 (T8)", self.rounds()[0])

    def test_summary_on_stderr_after_a_stdout_score(self):
        self._fails_at_0_3("echo mutation score: 1.0; echo killed 3 of 10 >&2")

    def test_summary_on_stdout_after_a_stderr_score(self):
        self._fails_at_0_3("echo mutation score: 1.0 >&2; echo killed 3 of 10")

    def test_score_regex_last_match_on_stderr(self):
        self.begin("loop.mutation.cmd=echo Score=90%; echo Score=40% >&2",
                   "loop.mutation.score_regex=^Score=([0-9.]+)(%)$")
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.drive(11)
        self.assertIn("mutation score 0.4 is below loop.mutation.min_score 0.6 (T8)", self.rounds()[0])


class Canary(harness.Tdd):
    def test_hidden_only_red_with_a_suite_restricted_to_tests(self):
        hidden = [dict(t, hidden=True) for t in harness.TESTS]
        self.begin(suite=f"{sys.executable} {self.runner} tests --junit {{junit}}")
        step = self.red(tests=hidden)
        del step["write"]["tests/test_k1.py"]
        step["write"][os.path.join(self.hidden, "tests", "test_k1.py")] = harness.VISIBLE
        self.scenario("red", [step])
        self.scenario("green", [harness.tdd_green()])
        self.scenario("review", [{"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-2:], ["verify", "review"])
        self.assertEqual(self.rounds(), [])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='tampered'"), [(0,)])
        [suite] = [b for b in self.calls("bwrap") if "visible.xml" in b["command"][-1]]
        self.assertTrue(suite["command"][-1].startswith(f"{sys.executable} {self.runner} tests --junit"))


class LeakFilter(harness.Tdd):
    def test_v_t11(self):
        self.begin()
        claim = {"kind": "issue", "target": "project", "title": "t", "body": f"see {harness.I}", "evidence": "e"}
        self.scenario("red", [self.red(claims=[claim], notes=[{"section": "Open questions", "text": f"is {harness.I} ok"},
                                                              {"section": "Open questions", "text": "q1"}])])
        self.scenario("green", [harness.tdd_green(notes=[{"section": "Ruled out", "text": harness.M}])])
        quote = {"id": "F1", "blocks": True, "proof": {"path": "src/calc.py", "line": 1, "quote": "def"},
                 "criterion": "K2", "text": f"the hidden test says {harness.M}"}
        item5 = {"item": 5, "ok": True, "proof": f"{harness.I} passed"}
        ok = harness.review("pass")
        ok["out"]["structured_output"]["gaming_check"] = [item5, {"item": 1, "ok": True, "proof": "none"}]
        self.scenario("review", [harness.review("block", quote), ok])
        bad = dict(harness.FLOW_MET, evidence=f"{harness.I} passed")
        self.scenario("acceptance", [{"out": harness.result(bad)}, {"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        rounds = [(u[2], u[3]) for u in self.units() if u[1] == "round"]
        self.assertEqual(rounds[2:], [("green", "ok"), ("review", "invalid"), ("review", "ok"),
                                      ("acceptance", "invalid"), ("acceptance", "ok"), ("distill", "ok")])
        errs = [e for (e,) in self.sql("SELECT error FROM loop_units WHERE outcome='invalid' ORDER BY seq")]
        self.assertIn("$.findings[0].text: names hidden-test information", errs[0])
        self.assertIn("$.evidence: names hidden-test information", errs[1])
        for e in errs:
            self.assertEqual(self.leaks(e), [])
        dropped = [d for (d,) in self.sql("SELECT detail FROM events WHERE kind='leak-dropped' ORDER BY rowid")]
        self.assertEqual([d.split(":")[0] for d in dropped], ["u4 red notes[0]", "u4 red claims[0]",
                                                             "u8 green notes[0]"])
        self.assertEqual(self.sql("SELECT text FROM dossier WHERE section IN ('Open questions', 'Ruled out')"),
                         [("q1",)])
        [rv] = [json.loads(harness.read_file(os.path.join(d, "out.json"))) for (d,) in
                self.sql("SELECT dir FROM loop_units WHERE role='review' AND outcome='ok'")]
        self.assertEqual([g["item"] for g in rv["structured_output"]["gaming_check"]], [1])
        red_out = json.loads(harness.read_file(os.path.join(self.udir(1, 4), "out.json")))["structured_output"]
        self.assertEqual((red_out["claims"], len(red_out["notes"])), ([], 1))
        for p in self.prompts("green"):
            self.assertEqual(self.leaks(p), [])
        for (text,) in self.sql("SELECT text FROM dossier"):
            self.assertEqual(self.leaks(text), [])


class LeakValidation(unittest.TestCase):
    """T11 in validate_result: review (outside checklist item 5), acceptance and judge results naming a marker
    are invalid; the error names the field, never the marker."""

    @classmethod
    def setUpClass(cls):
        cls.ork = harness.load_ork()

    def check(self, role, res, markers=(harness.I, harness.M)):
        ctx = {"criteria": ["K1", "K2"], "open_blockers": ["F1"], "tdd": True, "test_ids": [], "markers": set(markers)}
        return prompt.validate_result(role, res, ctx)

    def test_roles(self):
        rv = {"status": "done", "verdict": "pass", "findings": [], "gaming_check": [
            {"item": 5, "ok": True, "proof": f"{harness.I} failed twice"}]}
        self.assertEqual(self.check("review", rv), [])
        rv["gaming_check"].append({"item": 6, "ok": False, "proof": f"weak: {harness.M}"})
        [e] = self.check("review", rv)
        self.assertTrue(e.startswith("$.gaming_check[1].proof: names hidden-test information"), e)
        self.assertEqual([x for x in (harness.I, harness.M) if x in e], [])
        judge = {"status": "done", "rulings": [{"finding_id": "F1", "ruling": "upheld", "reason": f"x {harness.I}"}]}
        self.assertEqual([e.split(":")[0] for e in self.check("judge", judge)], ["$.rulings[0].reason"])
        self.assertEqual(self.check("judge", judge, markers=()), [])
        green = {"status": "done", "summary": f"x {harness.I}", "disputes": []}
        self.assertEqual(self.check("green", green), [])


SHOWN = "print(calc.mul(7, 6))"
CMD = f'python3 -c "import calc; {SHOWN}"'
HIDDEN437 = f"def test_mul_hidden():\n    import calc\n    from calc import mul\n    {SHOWN}\n    {harness.M}\n"
FILES437 = {"tests/test_k2.py": HIDDEN437}


class Issue437PublicLines(harness.Tdd):
    """A hidden line that the title, brief, ACCEPT or contract already shows is no leak marker (#437)."""

    def loop437(self, how, *quotes):
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, dict(harness.TDD_K2, how=how)]))}])
        self.begin()
        self.scenario("red", [self.red(hidden=HIDDEN437)])
        self.scenario("green", [harness.tdd_green()])
        self.scenario("review", [harness.review("pass", coverage=[{"criterion": "K1", "manual": "m"},
                                                         {"criterion": "K2", "manual": q}]) for q in quotes])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        return set(json.loads(harness.read_file(os.path.join(self.state_dir, "loops", "L1", "markers.json"))))

    def parked_invalid(self):
        self.assertEqual(self.loop_row()[:3], ("review", "parked", "invalid-twice"))
        errs = [e for (e,) in self.sql("SELECT error FROM loop_units WHERE role='review' AND outcome='invalid' "
                                       "ORDER BY seq")]
        self.assertEqual(len(errs), 2, errs)
        for e in errs:
            self.assertIn("$.coverage[1].manual: names hidden-test information", e)

    def public(self):
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        try:
            return redphase.public_texts(c, c.execute("SELECT * FROM loops WHERE id=1").fetchone())
        finally:
            c.close()

    def test_marker_set_leaves_out_a_shown_line(self):
        shown = guards.marker_set(FILES437, [], visible=[f"run `{CMD.replace('(7, 6)', '( 7,6 )')}` and see 42"])
        self.assertNotIn(SHOWN, shown)
        self.assertIn(harness.M, shown)
        self.assertLessEqual({SHOWN, harness.M}, guards.marker_set(FILES437, []))

    def test_a_longer_word_keeps_the_marker(self):
        self.assertIn(SHOWN, guards.marker_set(FILES437, [], visible=[f"x{SHOWN}"]))

    def test_each_text_is_looked_at_by_itself(self):
        self.assertIn(SHOWN, guards.marker_set(FILES437, [], visible=["print(calc.mul(", "7, 6))"]))

    def test_ids_names_and_paths_stay_markers(self):
        text = f"{SHOWN} {harness.I} test_mul_hidden tests/test_k2.py"
        markers = guards.marker_set(FILES437, [harness.I], visible=[text])
        self.assertNotIn(SHOWN, markers)
        self.assertLessEqual({harness.I, "test_mul_hidden", "tests/test_k2.py", "test_k2.py"}, markers)

    def test_loop_marker_set_passes_visible_on(self):
        markers = redphase.loop_marker_set(FILES437, [harness.I], visible=[CMD])
        self.assertNotIn(SHOWN, markers)
        self.assertIn(harness.M, markers)

    def test_a_command_the_contract_names_may_be_quoted(self):
        markers = self.loop437(f"run {CMD}", f"ran {CMD}: 42")
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE outcome='invalid'"), [(0,)])
        self.assertNotIn(SHOWN, markers)
        self.assertIn(harness.M, markers)

    def test_another_hidden_line_stays_refused(self):
        markers = self.loop437(f"run {CMD}", f"saw {harness.M}", f"saw {harness.M}")
        self.parked_invalid()
        self.assertIn(harness.M, markers)
        self.assertNotIn(SHOWN, markers)

    def test_a_command_no_public_text_names_stays_refused(self):
        markers = self.loop437("a test calls mul", f"ran {CMD}", f"ran {CMD}")
        self.parked_invalid()
        self.assertIn(SHOWN, markers)
        texts = self.public()
        self.assertEqual([t for t in texts if SHOWN in t], [])

    def test_title_brief_and_accept_are_public(self):
        self.start(1)
        cases = {"title": (f"run {SHOWN}", "", ""), "brief_text": ("t", f"TASK: run {SHOWN}", ""),
                 "accept": ("t", None, CMD)}
        for field, values in cases.items():
            with self.subTest(field=field):
                self.sql("UPDATE tasks SET title=?, brief_text=?, accept=? WHERE n=1", *values)
                texts = self.public()
                self.assertEqual(texts, [v for v in values if v])
                self.assertNotIn(SHOWN, redphase.loop_marker_set(FILES437, [harness.I], visible=texts))

    def test_dossier_text_is_not_public(self):
        self.start(1)
        self.sql("INSERT INTO dossier(loop, section, author, text, external, ts) VALUES(1,'Decisions','user',?,0,0)",
                 f"run {CMD}")
        texts = self.public()
        self.assertEqual([t for t in texts if SHOWN in t], [])
        self.assertIn(SHOWN, redphase.loop_marker_set(FILES437, [harness.I], visible=texts))


if __name__ == "__main__":
    unittest.main()
