#!/usr/bin/env python3
"""Tests for cli/orkloop/step/redphase.py.
Run: python3 -I cli/tests/step/test_redphase.py -v"""
import json
import os
import re
import shutil
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import collect, prompt as prompt_mod
from orkloop.state import core
from orkloop.step import redphase


BAD = harness.CALC.replace("a * b", "a * b + 1")
SETUP = "mkdir -p .venv && echo env > .venv/pkg"


class RedToReview(harness.Tdd):
    def test_red_commit_setup_redcheck_verify(self):
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as f:
            f.write(".venv/\n")
        self.ork("plan-set", "j", "--setup", SETUP)
        aid, wt, base = self.begin()[:3]
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green()])
        self.scenario("review", [harness.review("pass")])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.roles(), ["start", "contract", "collect", "setup", "red", "commit", "setup",
                                        "redcheck", "green", "commit", "verify", "review", "collect", "proofs",
                                        "acceptance", "collect", "land", "trial", "land", "distill", "collect"])
        self.assertTrue(all(u[3] == "ok" for u in self.units()), self.units())
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        [(red_head,)] = self.sql("SELECT red_head FROM loops")
        self.assertEqual(harness.run("git", "-C", wt, "log", "-1", "--format=%s", red_head), "t")
        self.assertEqual(harness.run("git", "-C", wt, "log", "-1", "--format=%b", red_head), "L1 u5 red")
        self.assertEqual(harness.run("git", "-C", wt, "show", "--name-only", "--format=", red_head), "tests/test_k1.py")
        self.assertEqual(self.sql("SELECT role FROM loop_commits ORDER BY rowid"), [("red",), ("green",)])
        log = harness.run("git", "-C", self.repo, "log", "--all", "-p")
        self.assertEqual(self.leaks(log), [])
        self.assertFalse(os.path.exists(os.path.join(wt, "tests", "test_k2.py")))
        [(path, sha, ids)] = self.sql("SELECT path, sha, test_ids FROM hidden")
        self.assertEqual((path, json.loads(ids)), ("tests/test_k2.py", [harness.I]))
        self.assertTrue(os.path.isfile(os.path.join(self.hidden, path)))
        setups = [b for b in self.calls("bwrap") if b["command"][-1] == SETUP]
        self.assertEqual(len(setups), 2 + 4)
        self.assertEqual(setups[0]["chdir"], os.path.join(self.state_dir, "trial", "L1"))
        self.assertEqual(setups[1]["chdir"], wt)
        self.assertNotIn("--unshare-net", [o[0] for o in setups[1]["options"]])
        self.assertIn(" SETUP not re-run", self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail "
                                                    "LIKE 'u7 step setup%'")[0][0])
        self.assertFalse(os.path.exists(os.path.join(wt, ".ork-tmp")))
        self.assertTrue(os.path.isfile(os.path.join(wt, ".venv", "pkg")))
        rc = [b for b in self.calls("bwrap") if "--junit" in b["command"][-1] and "redcheck.xml" in b["command"][-1]]
        self.assertEqual(len(rc), 1)
        self.assertIn("tests/test_k1.py tests/test_k2.py", rc[0]["command"][-1])
        hid = [b for b in self.calls("bwrap") if "hidden.xml" in b["command"][-1]]
        trial_h = os.path.join(self.state_dir, "trial", "L1h")
        self.assertEqual(hid[0]["chdir"], trial_h)
        self.assertRegex(hid[0]["command"][-1], r"tests/test_k2\.py tests/test_[0-9a-f]{12}\.py --junit")
        self.assertIn("--unshare-net", [o[0] for o in hid[0]["options"]])
        self.assertEqual(os.listdir(os.path.join(self.state_dir, "trial")), [])
        [rp] = self.prompts("review")
        self.assertIn(f"## HIDDEN RESULTS PER TEST\n- {harness.I} (K2): passed\n", rp)
        self.assertIn("## VISIBLE TEST RESULTS\n- tests.test_k1.test_add: passed\n\n", rp)
        [gp] = self.prompts("green")
        self.assertEqual(self.leaks(gp), [])
        self.assertIn("## HIDDEN RESULTS PER CRITERION\n(none)", gp)
        [redp] = self.prompts("red")
        self.assertIn(f"## HIDDEN DIR\n{self.hidden}", redp)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='mutation-off'"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='cleaned'"), [(1,)])
        for (text,) in self.sql("SELECT text FROM dossier"):
            self.assertEqual(self.leaks(text), [])

    def test_hidden_failure_reaches_green_as_a_count(self):
        self.begin()
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(BAD), {"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase FROM loops"), [(1, "green")])
        [r] = self.rounds()
        self.assertIn("- 1 hidden test failed for K2", r)
        self.assertEqual(self.leaks(r), [])
        gp = self.prompts("green")[1]
        self.assertIn("## HIDDEN RESULTS PER CRITERION\n- K2: 1 hidden test(s) failed\n", gp)
        self.assertEqual(self.leaks(gp), [])
        [per] = [json.loads(harness.read_file(os.path.join(d, "hidden.json"))) for (d,) in
                 self.sql("SELECT dir FROM loop_units WHERE role='verify'")]
        self.assertEqual(per, [{"id": harness.I, "criterion": "K2", "outcome": "failed"}])


class Redcheck(harness.Tdd):
    def test_uncovered_criterion_and_hidden_ratio(self):
        k3 = dict(harness.TDD_K2, id="K3", text="div divides")
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, k3]))}])
        self.begin("loop.hidden_ratio=0.5")
        self.scenario("red", [self.red(), self.red()])
        self.drive()
        e = self.red_refused("K3 has no test and its proof is not manual (T4)")
        self.assertIn("hidden tests cover 1 of 3 criteria, below loop.hidden_ratio 0.5 (T2)", e)
        self.assertEqual(self.roles()[-1], "redcheck")

    def test_test_passing_on_base_fails_red(self):
        self.begin()
        passing = "def test_add():\n    assert True\n"
        self.scenario("red", [self.red(visible=passing), self.red(visible=passing)])
        self.drive()
        e = self.red_refused("tests[0] tests.test_k1.test_add is passed on the base, not failing (T3)")
        self.assertNotIn("tests[1]", e)

    def test_property_tests(self):
        k2 = dict(harness.TDD_K2, generatable=True)
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, k2]))}])
        self.begin("loop.property_tests=on")
        self.scenario("red", [self.red(), self.red()])
        self.drive()
        self.red_refused("K2 is generatable and has no property test (T10)")

    def test_property_lib_missing_means_not_required(self):
        k2 = dict(harness.TDD_K2, generatable=True)
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, k2]))}])
        self.begin("loop.property_lib=nosuchlib_q7")
        self.scenario("red", [self.red()])
        self.scenario("green", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.roles()[-2:], ["redcheck", "green"])
        probe = [b for b in self.calls("bwrap") if "import nosuchlib_q7" in b["command"][-1]]
        self.assertEqual(len(probe), 1)


KEEP = "def test_keep():\n    assert 1 + 1 == 2\n"
MORE = "def test_more():\n    assert 2 * 2 == 4\n"
K3 = {"id": "K3", "text": "add stays unchanged", "proof": "test", "how": "an existing test still passes",
      "generatable": False}
KT = {"id": "tests.test_keep.test_keep", "path": "tests/test_keep.py", "criterion": "K3", "hidden": False,
      "kind": "example"}
CHANGED = "; an existing test counts only while its file is unchanged since the base"


class Issue273BaselineTests(harness.Tdd):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, "tests"))
        with open(os.path.join(self.repo, "tests", "test_keep.py"), "w") as f:
            f.write(KEEP)
        with open(os.path.join(self.repo, "tests", "test_more.py"), "w") as f:
            f.write(MORE)
        harness.run("git", "-C", self.repo, "add", "tests")
        harness.run("git", "-C", self.repo, "commit", "-qm", "existing tests")
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, K3]))}])

    def commit(self, name, text):
        with open(os.path.join(self.repo, "tests", name), "w") as f:
            f.write(text)
        harness.run("git", "-C", self.repo, "add", "tests")
        harness.run("git", "-C", self.repo, "commit", "-qm", name)

    def refused(self, step, what):
        self.scenario("red", [step, step])
        self.drive()
        return self.red_refused(what)

    def detail(self):
        return self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%step redcheck ok%'")[0][0]

    def test_existing_test_covers_unchanged_criterion(self):
        self.begin()
        self.scenario("red", [self.red(tests=harness.TESTS + [KT])])
        self.scenario("green", [harness.tdd_green()])
        self.scenario("review", [{"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-5:], ["redcheck", "green", "commit", "verify", "review"])
        self.assertEqual(self.rounds(), [])
        self.assertIn("redcheck ok pass: 2 new test(s) fail on the base; 1 existing test(s) pass on the base; "
                      "3 criteria covered; covered by existing tests only: K3", self.detail())

    def test_existing_only_criterion_is_outside_ratio_and_property_rule(self):
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, dict(K3, generatable=True)]))}])
        self.begin("loop.hidden_ratio=0.5", "loop.property_tests=on")
        self.scenario("red", [self.red(tests=harness.TESTS + [KT])])
        self.scenario("green", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.roles()[-2:], ["redcheck", "green"])

    def test_new_passing_tests_are_still_refused(self):
        self.begin()
        step = self.red(tests=harness.TESTS + [KT, dict(KT, id="tests.test_keep.test_keep2")])
        step["write"]["tests/test_keep.py"] = KEEP + "\n\ndef test_keep2():\n    assert True\n"
        e = self.refused(step, "tests[3] tests.test_keep.test_keep2 is passed on the base, not failing (T3)")
        self.assertIn("tests[2] tests.test_keep.test_keep is passed on the base, not failing (T3)" + CHANGED, e)

    def test_existing_id_under_another_unchanged_path(self):
        self.begin()
        step = self.red(tests=harness.TESTS + [dict(KT, path="tests/test_more.py"),
                                       dict(KT, id="tests.test_keep.test_k3_new")])
        step["write"]["tests/test_keep.py"] = ("def test_keep():\n    assert True\n\n\n"
                                               "def test_k3_new():\n    from calc import add\n"
                                               "    assert add(0, 0) == 0\n")
        self.refused(step, "tests[2] tests.test_keep.test_keep is not in the report on the base (T3)")

    def test_hidden_test_may_not_be_existing(self):
        self.begin()
        step = self.red(tests=harness.TESTS + [dict(KT, hidden=True)])
        step["write"][os.path.join(self.hidden, "tests", "test_keep.py")] = (
            "def test_keep():\n    from calc import add\n    assert add(1, 1) == 2\n")
        step["sh"] = "rm -f tests/test_keep.py"
        e = self.refused(step, "tests[2] (hidden) is an existing test; a hidden test must be new (T3)")
        self.assertNotIn("test_keep", e)

    def test_unchanged_criterion_still_needs_a_test(self):
        self.begin()
        self.refused(self.red(tests=harness.TESTS), "K3 has no test and its proof is not manual (T4)")

    def test_directory_path_is_not_an_existing_test(self):
        self.begin()
        step = self.red(tests=harness.TESTS + [dict(KT, path="tests")])
        step["write"]["tests/test_keep.py"] = "def test_keep():\n    assert True\n"
        self.refused(step, "tests[2] tests.test_keep.test_keep is passed on the base, not failing (T3)" + CHANGED)

    def test_existing_test_does_not_satisfy_property_rule(self):
        k2 = dict(harness.TDD_K2, generatable=True)
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, k2, K3]))}])
        self.begin("loop.property_tests=on")
        prop = {"id": "tests.test_more.test_more", "path": "tests/test_more.py", "criterion": "K2",
                "hidden": False, "kind": "property"}
        self.refused(self.red(tests=harness.TESTS + [KT, prop]), "K2 is generatable and has no property test (T10)")

    def test_skipped_existing_test_is_refused(self):
        self.commit("test_skip.py", "def test_skip():\n    assert True\n\n\ntest_skip.skip = True\n")
        self.begin()
        skip = dict(KT, id="tests.test_skip.test_skip", path="tests/test_skip.py")
        self.refused(self.red(tests=harness.TESTS + [skip]),
                     "tests[2] tests.test_skip.test_skip is skipped on the base, not failing (T3)")

    def test_baseline_failing_test_counts_as_new(self):
        self.commit("test_bad.py", "def test_bad():\n    from calc import add\n    assert add(1, 2) == 3\n")
        self.begin()
        bad = dict(KT, id="tests.test_bad.test_bad", path="tests/test_bad.py")
        self.scenario("red", [self.red(tests=harness.TESTS + [bad])])
        self.scenario("green", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.roles()[-2:], ["redcheck", "green"])
        self.assertIn("redcheck ok pass: 3 new test(s) fail on the base; 3 criteria covered", self.detail())

    def test_role_text_states_the_rule(self):
        red = " ".join(prompt_mod.role_text("red").split())
        self.assertIn("An existing test that already passes on the base may instead cover a criterion that "
                      "existing behaviour stays unchanged", red)
        self.assertIn("leave its file unchanged", red)
        self.assertIn("A hidden test is always new.", red)
        self.assertIn("may be proved by an existing test that passes today", " ".join(prompt_mod.role_text("contract").split()))


KS = {"id": "K3", "text": "only src/calc.py changes", "proof": "cmd",
      "how": "run `git status --porcelain`, expect only src/calc.py", "generatable": False}
KM = dict(KS, proof="manual", scope=True)
ST = {"id": "tests.test_scope.test_scope", "path": "tests/test_scope.py", "criterion": "K3", "hidden": False,
      "kind": "example"}
SCOPE = ("import subprocess\n\n\ndef test_scope():\n"
         "    out = subprocess.run(['git', 'diff', '--name-only'], capture_output=True, text=True).stdout\n"
         "    assert out.split() == ['src/calc.py']\n")
NO_TEST = "names K3, a file-scope criterion ork checks itself; write no test for it"
MARKED = "K3 [manual, file scope] only src/calc.py changes"
AFTER_REDCHECK = ["redcheck", "green", "commit", "verify", "review", "collect", "proofs", "acceptance", "collect",
                  "land"]


class Issue279ScopeTests(harness.Tdd):
    def setUp(self):
        super().setUp()
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, KS]))}])

    def crit(self, how, proof="cmd"):
        return dict(KS, proof=proof, how=how)

    def contract(self):
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        c.row_factory = sqlite3.Row
        try:
            return collect.loop_contract(c, 1)["criteria"]
        finally:
            c.close()

    def finish(self, **review_args):
        self.scenario("green", [harness.tdd_green()])
        self.scenario("review", [harness.review("pass", **review_args)])
        self.scenario("acceptance", [{"out": harness.result(dict(harness.FLOW_MET, per_criterion=harness.FLOW_MET["per_criterion"] + [
            {"id": "K3", "result": "met", "evidence": "e"}]))}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))

    def detail(self, like):
        return self.sql(f"SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%step {like} ok%'")[0][0]

    def git_status_commands(self):
        return [b["command"][-1] for b in self.calls("bwrap") if "git status" in b["command"][-1]]

    def contract_section(self, prompt):
        return prompt.split("## CONTRACT", 1)[1].split("\n## ", 1)[0]

    def test_git_working_tree_commands_are_file_scope(self):
        for how in ("run `git status --porcelain`, expect one line", "run `git diff --name-only` and see calc",
                    "`git -C . diff --stat`", "`git --no-pager -c core.quotepath=off diff HEAD~1`",
                    "`git --git-dir=.git status`", "`git --work-tree . diff --name-only loop-fixes...HEAD`",
                    "`/usr/bin/git status -s`", "`git diff --name-only main | sort`",
                    "run git status and see one line"):
            with self.subTest(how=how):
                self.assertTrue(collect.file_scope(self.crit(how)))
        with self.subTest(proof="manual"):
            self.assertTrue(collect.file_scope(self.crit("read `git diff`", "manual")))
        with self.subTest(normalised=True):
            self.assertTrue(collect.file_scope(KM))

    def test_other_criteria_are_not_file_scope(self):
        for k in (self.crit("run `pytest -q tests/test_k1.py`, expect 1 passed"),
                  self.crit("run `git log --oneline -1` and see the subject"),
                  self.crit("run `git grep -n add src`"),
                  self.crit("run `gitk`"),
                  self.crit("run `git diff --no-index want.txt out.txt`, expect no output"),
                  self.crit("a test asserts `git diff --name-only` lists calc", "test"),
                  self.crit("read the diff", "manual"), harness.TDD_K1, harness.TDD_K2):
            with self.subTest(how=k["how"], proof=k["proof"]):
                self.assertFalse(collect.file_scope(k))

    def test_scope_criteria_marks_only_file_scope(self):
        self.assertEqual(collect.scope_criteria([harness.TDD_K1, KS, harness.TDD_K2]), [harness.TDD_K1, KM, harness.TDD_K2])
        self.assertEqual(KS["proof"], "cmd")
        self.assertNotIn("scope", KS)

    def test_contract_text_marks_file_scope(self):
        text = collect.loop_contract_text({"status": "done", "criteria": [harness.TDD_K1, KM, dict(KM, id="K4", generatable=True)],
                                         "deps": []})
        self.assertIn("K1 [test] add adds (how: a test calls add)", text)
        self.assertIn(MARKED + " (how: run `git status --porcelain`, expect only src/calc.py)", text)
        self.assertIn("K4 [manual, generatable, file scope] only src/calc.py changes", text)

    def test_contract_text_shows_the_contract_as_written(self):
        self.assertEqual(collect.loop_contract_text({"criteria": [harness.TDD_K1, KS], "deps": []}),
                         "K1 [test] add adds (how: a test calls add)\n"
                         "K3 [cmd] only src/calc.py changes (how: run `git status --porcelain`, expect only "
                         "src/calc.py)")

    def test_scope_criterion_needs_no_test_and_the_loop_lands(self):
        self.begin()
        self.scenario("red", [self.red()])
        self.finish()
        roles = self.roles()
        self.assertEqual(roles[roles.index("redcheck"):roles.index("land") + 1], AFTER_REDCHECK)
        self.assertIn("redcheck ok pass: 2 new test(s) fail on the base; 2 criteria covered", self.detail("redcheck"))
        self.assertIn("0 contract command(s) run", self.detail("proofs"))
        self.assertEqual(self.git_status_commands(), [])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='cmd-not-run'"), [(0,)])
        [(text,)] = self.sql("SELECT text FROM dossier WHERE section='Contract'")
        self.assertIn("K3 [cmd] only src/calc.py changes", text)
        for role in ("red", "review", "acceptance"):
            self.assertIn(MARKED, self.prompts(role)[0])
        self.assertEqual(self.contract(), [harness.TDD_K1, harness.TDD_K2, KM])

    def test_tdd_off_keeps_the_cmd_criterion(self):
        one_case = "printf '<testsuite><testcase classname=\"t\" name=\"a\"/></testsuite>' > {junit}"
        self.begin("loop.tdd=off", suite=one_case)
        self.finish(coverage=[{"criterion": k, "manual": "m"} for k in ("K1", "K2", "K3")])
        self.assertNotIn("red", self.roles())
        self.assertEqual(self.contract(), [harness.TDD_K1, harness.TDD_K2, KS])
        self.assertIn("1 contract command(s) run", self.detail("proofs"))
        self.assertEqual(self.git_status_commands(), ["git status --porcelain"])
        [ap] = self.prompts("acceptance")
        self.assertIn("K3 [cmd] only src/calc.py changes", ap)
        self.assertNotIn("file scope", self.contract_section(ap))

    def test_red_test_for_scope_criterion_is_refused(self):
        self.begin()
        step = self.red(tests=harness.TESTS + [ST])
        step["write"]["tests/test_scope.py"] = SCOPE
        self.scenario("red", [step, step])
        self.drive()
        self.red_refused("tests[2] tests.test_scope.test_scope " + NO_TEST + ": remove it from tests/test_scope.py "
                         "with Edit or Write and leave it out of tests[] (#279)")

    def test_hidden_test_for_scope_criterion_is_refused_without_its_id(self):
        self.begin()
        step = self.red(tests=harness.TESTS + [dict(ST, hidden=True)])
        step["write"][os.path.join(self.hidden, "tests", "test_scope.py")] = SCOPE
        self.scenario("red", [step, step])
        self.drive()
        e = self.red_refused("tests[2] (hidden) " + NO_TEST + " and leave it out of tests[] (#279)")
        self.assertNotIn("test_scope", e)

    def test_plain_cmd_criterion_still_needs_a_test(self):
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[
            harness.TDD_K1, harness.TDD_K2, self.crit("run `git log --oneline -1` and see the subject")]))}])
        self.begin()
        self.scenario("red", [self.red(), self.red()])
        self.drive()
        self.red_refused("K3 has no test and its proof is not manual (T4)")

    def test_role_text_states_the_rule(self):
        red_first = ("Every criterion whose proof is not manual (test, cmd and output alike) needs at least one "
                     "test; ork's redcheck refuses red otherwise (T4).")
        rules = {
            "contract": (4, "Do not write criteria about which files the change touches or about `git status` or "
                            "`git diff` output; ork checks file scope. In a TDD loop, a `cmd` criterion whose "
                            "command is `git status` or `git diff` counts as `manual` and CONTRACT marks it "
                            "`file scope`."),
            "red": (1, red_first + " A criterion CONTRACT marks `file scope` gets no test; ork refuses red if a "
                                   "test names it."),
            "review": (6, "A finding about a criterion CONTRACT marks `file scope` (which files the change "
                          "touches) never blocks; ork checks file scope."),
            "acceptance": (5, "A criterion CONTRACT marks `file scope` is ork's too: judge it `met` with evidence "
                              "`ork checks file scope` and never answer `cannot tell` for it. It does not make "
                              "`request_met` 'not met' or 'cannot tell'."),
        }
        for role, (n, want) in rules.items():
            with self.subTest(role=role):
                text = " ".join(prompt_mod.role_text(role).split("\n## " + role + "\n", 1)[1].split())
                rule = text.split(f" {n}. ", 1)[1].split(f" {n + 1}. ", 1)[0]
                self.assertIn(want, rule)

    def test_retry_without_the_scope_test_lands(self):
        self.begin()
        first = self.red(tests=harness.TESTS + [ST])
        first["write"]["tests/test_scope.py"] = SCOPE
        second = self.red()
        second["write"]["tests/test_scope.py"] = ""
        self.scenario("red", [first, second])
        self.finish()
        roles = self.roles()
        self.assertEqual(roles.count("redcheck"), 2)
        last = len(roles) - 1 - roles[::-1].index("redcheck")
        self.assertEqual(roles[last:roles.index("land") + 1], AFTER_REDCHECK)
        self.assertIn("remove it from tests/test_scope.py",
                      self.prompts("red")[1].split("## VALIDATION ERRORS (L4)", 1)[1])
        self.assertEqual([o for (o,) in self.sql("SELECT outcome FROM loop_units WHERE role='red' ORDER BY seq")],
                         ["invalid", "ok"])

    def test_auto_without_baseline_keeps_the_cmd_criterion(self):
        self.started()
        self.finish(coverage=[{"criterion": k, "manual": "m"} for k in ("K1", "K2", "K3")])
        self.assertNotIn("red", self.roles())
        self.assertEqual(self.contract(), [harness.TDD_K1, harness.TDD_K2, KS])
        self.assertIn("1 contract command(s) run", self.detail("proofs"))


SB = dict(KS, how="run git status and see only src/calc.py")
ST_GIT = dict(KS, proof="test", how="a test runs `git diff --name-only` and asserts only src/calc.py")


class Issue301ScopeDetection(harness.Tdd):
    contract = Issue279ScopeTests.contract
    finish = Issue279ScopeTests.finish
    detail = Issue279ScopeTests.detail

    def setUp(self):
        super().setUp()
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, SB]))}])

    @staticmethod
    def error(k, i=2):
        return (f"$.criteria[{i}].proof: {k['id']} is {k['proof']}, but the first backticked command in its how is "
                "`git status` or `git diff`: if the criterion is about which files the change touches, drop it "
                "(ork checks file scope); if the test only runs git in its own fixture or quotes the command as "
                "data, keep it and reword how so its first backticked span is not a git status or git diff "
                "command (#301)")

    def validate(self, k, tdd=True):
        return prompt_mod.validate_result("contract", dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, k]),
                                      {"criteria": [], "tdd": tdd})

    def test_bare_prose_cmd_is_file_scope(self):
        for how in (SB["how"], "Inspect the diff against base main (git diff --name-only) and confirm it",
                    "Run Git status and read the list.", "git  diff shows only src/calc.py",
                    "run git status and see one line"):
            with self.subTest(how=how):
                self.assertIs(collect.file_scope(dict(SB, how=how)), True)

    def test_other_criteria_are_not_file_scope(self):
        span = "run `python3 -I tests/test_k1.py`, expect OK; git diff lists only src/calc.py"
        for k in (dict(SB, how="run git diff --no-index want.txt out.txt, expect no output"),
                  dict(SB, how="run git log and see the subject"), dict(SB, how="read the diff"),
                  dict(SB, how="run git diff-tree HEAD and see one line"), dict(SB, how=span),
                  dict(SB, how="the digit status is shown"), dict(SB, proof="manual"),
                  dict(SB, proof="manual", how="Inspect the diff (git diff --name-only) and confirm it"),
                  dict(SB, proof="test"), dict(SB, proof="output"), dict(SB, how=None), dict(SB, how="")):
            with self.subTest(how=k["how"], proof=k["proof"]):
                self.assertIs(collect.file_scope(k), False)

    def test_scope_command_rule(self):
        self.assertIs(prompt_mod.scope_command("run git status"), False)
        self.assertIs(prompt_mod.scope_command("run git status", prose=True), True)
        self.assertIs(prompt_mod.scope_command("run `git status`"), True)
        self.assertIs(prompt_mod.scope_command("run `ls`; git status", prose=True), False)
        self.assertIs(prompt_mod.scope_command(None, prose=True), False)
        self.assertIs(prompt_mod.scope_command("", prose=True), False)
        self.assertEqual(prompt_mod.GIT_SCOPE_COMMANDS, ("status", "diff"))
        self.assertIn("--git-dir", prompt_mod.GIT_VALUE_OPTIONS)
        self.assertIs(prompt_mod.scope_command, prompt_mod.scope_command)

    def test_contract_refuses_test_and_output_scope_criteria(self):
        for proof in ("test", "output"):
            with self.subTest(proof=proof):
                k = dict(ST_GIT, proof=proof)
                self.assertEqual(self.validate(k), [self.error(k)])
        self.assertEqual(self.error(ST_GIT), "$.criteria[2].proof: K3 is test, but the first backticked command "
                         "in its how is `git status` or `git diff`: if the criterion is about which files the "
                         "change touches, drop it (ork checks file scope); if the test only runs git in its own "
                         "fixture or quotes the command as data, keep it and reword how so its first backticked "
                         "span is not a git status or git diff command (#301)")

    def test_contract_accepts_the_other_criteria(self):
        for k in (KS, SB, dict(SB, proof="manual"), dict(SB, proof="test"),
                  dict(ST_GIT, how="a test runs `git log -1`"),
                  dict(ST_GIT, how="a test runs `git diff --no-index a b`"), harness.TDD_K1):
            with self.subTest(k=k):
                self.assertEqual(self.validate(k), [])

    def test_contract_with_tdd_off_accepts_the_scope_span(self):
        self.assertEqual(self.validate(ST_GIT, tdd=False), [])

    def test_contract_ctx_needs_tdd(self):
        with self.assertRaises(core.Usage):
            prompt_mod.validate_result("contract", harness.TDD_CONTRACT, {"criteria": []})

    def test_bare_prose_scope_criterion_needs_no_test_and_the_loop_lands(self):
        self.begin()
        self.scenario("red", [self.red()])
        self.finish()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertIn("redcheck ok pass: 2 new test(s) fail on the base; 2 criteria covered", self.detail("redcheck"))
        self.assertEqual(self.contract(), [harness.TDD_K1, harness.TDD_K2, dict(SB, proof="manual", scope=True)])
        self.assertIn(MARKED, self.prompts("acceptance")[0])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='cmd-not-run'"), [(0,)])

    def test_invalid_contract_is_retried_with_the_error(self):
        err = self.error(ST_GIT)
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, ST_GIT]))},
                                   {"out": harness.result(harness.TDD_CONTRACT)}])
        self.begin()
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green()])
        self.scenario("review", [harness.review("pass")])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual(self.sql("SELECT outcome, error FROM loop_units WHERE role='contract' ORDER BY seq"),
                         [("invalid", err), ("ok", None)])
        self.assertIn(err, self.prompts("contract")[1].split("## VALIDATION ERRORS (L4)", 1)[1])

    def test_invalid_contract_twice_parks(self):
        bad = {"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, ST_GIT]))}
        self.scenario("contract", [bad, bad])
        self.begin()
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "invalid-twice"))
        self.assertNotIn("red", self.roles())

    def test_tdd_off_keeps_the_test_criterion(self):
        one_case = "printf '<testsuite><testcase classname=\"t\" name=\"a\"/></testsuite>' > {junit}"
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, ST_GIT]))}])
        self.begin("loop.tdd=off", suite=one_case)
        self.finish(coverage=[{"criterion": k, "manual": "m"} for k in ("K1", "K2", "K3")])
        self.assertNotIn("red", self.roles())
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE role='contract'"), [("ok",)])
        self.assertEqual(self.contract(), [harness.TDD_K1, harness.TDD_K2, ST_GIT])

    def test_role_text_states_the_rule(self):
        text = " ".join(prompt_mod.role_text("contract").split("\n## contract\n", 1)[1].split())
        rule = text.split(" 4. ", 1)[1].split(" 5. ", 1)[0]
        self.assertIn("counts as `manual` and CONTRACT marks it `file scope`. A `cmd` criterion whose `how` has no "
                      "backticked command but names `git status` or `git diff` counts the same. In a TDD loop, a "
                      "`test` or `output` criterion whose first backticked command is `git status` or `git diff` "
                      "makes the contract invalid.", rule)


class RedcheckRetry(harness.Tdd):
    def test_gap_reaches_the_next_red_round(self):
        self.begin()
        first = self.red(tests=harness.TESTS[:1])
        del first["write"][os.path.join(self.hidden, "tests", "test_k2.py")]
        self.scenario("red", [first, self.red()])
        self.scenario("green", [{"hang": True}])
        self.drive(12)
        self.assertEqual(self.roles(), ["start", "contract", "collect", "red", "commit", "setup", "redcheck",
                                        "red", "commit", "setup", "redcheck", "green"])
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE role='red' ORDER BY seq"),
                         [("invalid",), ("ok",)])
        [(err,)] = self.sql("SELECT error FROM loop_units WHERE role='redcheck' AND outcome='failed'")
        self.assertTrue(err.startswith("exit 3; REFUSED: red fails the redcheck: "), err)
        first_prompt, second = self.prompts("red")
        self.assertNotIn("VALIDATION ERRORS", first_prompt)
        gap = second.split("## VALIDATION ERRORS (L4)", 1)[1]
        for want in ("the redcheck step u7 refused this result", "K2 has no test and its proof is not manual (T4)",
                     "hidden tests cover 0 of 2 criteria, below loop.hidden_ratio 0.3 (T2)",
                     "Return every test in tests[], those already committed included"):
            self.assertIn(want, gap)
        self.assertEqual(self.rounds(), [])
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='invalid-result'")[0][0][:15],
                         "u4 red invalid:")

    def unittest_repo(self, template):
        """A repo whose suite collects only unittest.TestCase classes, red's tests written as TestCases, with
        loop.canary_template=template; through verify to a hanging review."""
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

    def test_unittest_canary_on_a_unittest_only_suite(self):
        self.unittest_repo("unittest")
        self.assertEqual(self.roles()[-2:], ["verify", "review"])
        self.assertEqual(self.rounds(), [])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='tampered'"), [(0,)])

    def test_pytest_canary_is_not_collected_by_a_unittest_only_suite(self):
        self.unittest_repo("pytest")
        self.assertIn("green", self.roles())
        self.assertNotIn("review", self.roles())
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='tampered'")
        self.assertIn("tampered (T7): the canary tests did not report as expected", detail)


class RedCleanup(harness.Tdd):
    def test_traces_are_removed(self):
        wt = self.begin()[1]
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as f:
            f.write("ignored.log\n")
        slug = re.sub(r"[^A-Za-z0-9]", "-", wt)
        cli = f"/tmp/claude-{os.getuid()}/{slug}"
        self.addCleanup(shutil.rmtree, cli, True)
        step = self.red()
        step["write"].update({".pytest_cache/v/cache/nodeids": json.dumps([harness.I]), "ignored.log": harness.M + "\n"})
        step["sh"] = (f'printf %s {harness.I} > "$TMPDIR/scratch" && printf %s {harness.I} > "$CLAUDE_CODE_TMPDIR/out" && '
                      f'mkdir -p {cli} && printf %s {harness.I} > {cli}/x')
        self.scenario("red", [step])
        self.scenario("green", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.roles()[-4:], ["commit", "setup", "redcheck", "green"])
        tmp = os.path.join(self.hidden, ".tmp")
        for p in (os.path.join(tmp, "tmp", "scratch"), os.path.join(tmp, "cli", "out"), cli,
                  os.path.join(wt, ".pytest_cache"), os.path.join(wt, "ignored.log")):
            self.assertFalse(os.path.exists(p), p)
        self.assertEqual(self.leaks(self.prompts("green")[0]), [])

    def test_marker_in_setup_keep_fails_red(self):
        wt = self.begin()[1]
        step = self.red()
        step["write"][".venv/lib/x.txt"] = f"cached {harness.I}\n"
        self.scenario("red", [step])
        self.drive()
        self.red_fails("hidden-test markers remain after red's cleanup in 1 file(s): .venv/lib/x.txt (T2)")
        self.assertEqual(self.roles()[-2:], ["commit", "commit"])

    def test_hidden_line_in_a_visible_file_commits_nothing(self):
        wt, base = self.begin()[1:3]
        self.scenario("red", [self.red(visible=harness.VISIBLE + f"# {harness.M}\n")])
        self.drive()
        self.red_fails("red's worktree file(s) tests/test_k1.py carry hidden-test markers (T2, T11)")
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), base)
        self.assertEqual(self.leaks(harness.run("git", "-C", self.repo, "log", "--all", "-p")), [])


class Issue82CacheCleanup(harness.Tdd):
    """#82 (T7b): a red round that is collected with any outcome leaves no temp dir for the next red round."""

    WRITE = f'printf %s {harness.I} > "$TMPDIR/scratch" && printf %s {harness.I} > "$CLAUDE_CODE_TMPDIR/out"'

    def test_failed_red_temp_is_not_seen_by_the_retry(self):
        self.begin()
        first = {"sh": self.WRITE, "out": harness.result({"status": "done"})}
        second = self.red()
        second["sh"] = (f'if [ -e "$TMPDIR/scratch" ] || [ -e "$CLAUDE_CODE_TMPDIR/out" ]; then '
                        f'echo seen > {os.path.join(self.d, "seen")}; fi')
        self.scenario("red", [first, second])
        self.scenario("green", [{"hang": True}])
        self.drive(9)
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE role='red' ORDER BY seq"),
                         [("invalid",), ("ok",)])
        self.assertIn("green", self.roles())
        self.assertFalse(os.path.exists(os.path.join(self.d, "seen")))

    def test_red_temp_is_deleted_when_collected_whatever_the_outcome(self):
        self.begin()
        self.scenario("red", [{"sh": self.WRITE, "out": harness.result({"status": "done"})}, {"hang": True}])
        self.drive(5)
        [(outcome,)] = self.sql("SELECT outcome FROM loop_units WHERE role='red' AND seq=4")
        self.assertEqual(outcome, "invalid")
        self.assertTrue(os.path.isdir(self.hidden))
        self.assertFalse(os.path.exists(os.path.join(self.hidden, ".tmp", "tmp", "scratch")))
        self.assertFalse(os.path.exists(os.path.join(self.hidden, ".tmp", "cli", "out")))


class Markers(harness.Tdd):
    def test_generic_basenames_are_no_markers(self):
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as f:
            f.write(".venv/\n")
        wt = self.begin()[1]
        step = self.red()
        step["write"][os.path.join(self.hidden, "tests", "__init__.py")] = ""
        step["write"][os.path.join(self.hidden, "tests", "conftest.py")] = ""
        step["write"][".venv/lib/pkg-1.0.dist-info/RECORD"] = ("pkg/__init__.py,sha256=x,0\n"
                                                               "pkg/tests/__init__.py,sha256=x,0\n"
                                                               "pkg/tests/conftest.py,sha256=x,0\n")
        self.scenario("red", [step])
        self.scenario("green", [harness.tdd_green()])
        self.scenario("review", [harness.review("pass")])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertIn("acceptance", self.roles())
        self.assertTrue(all(u[3] == "ok" for u in self.units()), self.units())
        markers = set(json.loads(harness.read_file(os.path.join(self.state_dir, "loops", "L1", "markers.json"))))
        for m in ("__init__.py", "conftest.py", "tests/__init__.py", "tests/conftest.py"):
            self.assertNotIn(m, markers)
        self.assertIn("tests/test_k2.py", markers)
        self.assertTrue(os.path.isfile(os.path.join(wt, ".venv", "lib", "pkg-1.0.dist-info", "RECORD")))

    def test_basename_of_a_visible_file_is_no_marker(self):
        markers = redphase.loop_marker_set({"tests/hidden/test_k1.py": "", "tests/test_k2.py": ""}, [],
                                      names={"test_k1.py"})
        self.assertNotIn("test_k1.py", markers)
        self.assertIn("tests/hidden/test_k1.py", markers)
        self.assertIn("test_k2.py", markers)


class RoundCache(harness.Tdd):
    def test_every_round_cache_is_deleted_when_collected(self):
        self.begin()
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green()])
        rv = harness.review("pass")
        rv["sh"] = f'mkdir -p "$TMPDIR" && printf %s {harness.I} > "$TMPDIR/probe" && echo "-k {harness.I}"'
        self.scenario("review", [rv])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertIn("acceptance", self.roles())
        self.assertTrue(all(u[3] == "ok" for u in self.units()), self.units())
        rounds = [u[0] for u in self.units() if u[1] == "round"]
        cache = os.path.join(self.cache_root(), "L1")
        for seq in rounds:
            self.assertFalse(os.path.exists(os.path.join(cache, f"u{seq}")), f"u{seq}")


CASE256 = "<testcase classname=\"t\" name=\"%s\"%s"
SKIP256 = "><skipped/></testcase>"
BASE256 = "<testsuite>" + CASE256 % ("a", "/>") + CASE256 % ("s", SKIP256) + "</testsuite>"
TODO256 = "def test_todo():\n    from calc import sub\n    assert sub(3, 1) == 2\n"


class Issue256SkippedBaseline(harness.Tdd):
    def verify_detail(self):
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-%'")
        return detail

    def run_verify(self, after):
        suite = ("if grep -qs 'def add' src/calc.py; then printf '%s' > {junit}; else printf '%s' > {junit}; fi"
                 % (after, BASE256))
        self.begin("loop.tdd=off", suite=suite)
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        return self.verify_detail()

    def test_skipped_on_the_base_and_still_skipped_passes(self):
        detail = self.run_verify(BASE256)
        [row] = self.sql("SELECT test_ids, failing, count FROM baseline")
        self.assertEqual((json.loads(row[0]), json.loads(row[1]), row[2]), (["t.a", "t.s"], ["t.s"], 2))
        [(start,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%step start ok%'")
        self.assertIn("baseline 2 tests, 1 not passed", start)
        self.assertIn("verify-pass", detail)
        self.assertNotIn("not passed", detail)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "review"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("verified",)])
        self.assertEqual(self.rounds(), [])

    def test_passed_on_the_base_and_skipped_after_green_fails(self):
        detail = self.run_verify("<testsuite>" + CASE256 % ("a", SKIP256) + CASE256 % ("s", SKIP256) + "</testsuite>")
        self.assertIn("verify-fail", detail)
        self.assertIn("1 test(s) not passed: t.a skipped", detail)
        self.assertNotIn("t.s skipped", detail)
        self.assertEqual(self.sql("SELECT verified_head FROM loops"), [(None,)])
        self.assertIn("1 test(s) not passed: t.a skipped", self.rounds()[0])

    def test_skipped_on_the_base_and_failing_after_green_passes(self):
        detail = self.run_verify("<testsuite>" + CASE256 % ("a", "/>") + CASE256 % ("s", "><failure/></testcase>")
                                 + "</testsuite>")
        self.assertIn("verify-pass", detail)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("verified",)])

    def test_red_unskipping_a_base_skipped_test_must_make_it_pass(self):
        os.makedirs(os.path.join(self.repo, "tests"), exist_ok=True)
        with open(os.path.join(self.repo, "tests", "test_todo.py"), "w") as f:
            f.write(TODO256 + "\n\ntest_todo.skip = True\n")
        harness.run("git", "-C", self.repo, "add", "tests")
        harness.run("git", "-C", self.repo, "commit", "-qm", "todo")
        self.begin()
        step = self.red(tests=harness.TESTS + [{"id": "tests.test_todo.test_todo", "path": "tests/test_todo.py",
                                        "criterion": "K1", "hidden": False, "kind": "example"}])
        step["write"]["tests/test_todo.py"] = TODO256
        self.scenario("red", [step])
        self.scenario("green", [harness.tdd_green(), {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(11)
        [(failing,)] = self.sql("SELECT failing FROM baseline")
        self.assertEqual(json.loads(failing), ["tests.test_todo.test_todo"])
        detail = self.verify_detail()
        self.assertIn("verify-fail", detail)
        self.assertIn("1 test(s) not passed: tests.test_todo.test_todo error", detail)
        self.assertEqual(self.sql("SELECT verified_head FROM loops"), [(None,)])


if __name__ == "__main__":
    unittest.main()
