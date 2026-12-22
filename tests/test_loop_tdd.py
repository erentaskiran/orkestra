#!/usr/bin/env python3
"""Tests for the ork loop with TDD on (design §3, §6, §7.3, §8): the red round, its commit, cleanup and marker
scan, the setup and redcheck steps, verify's hidden run, canaries, environment hash and mutation run, and the T11
leak filter (V-T1-V-T4, V-T2b, V-T5c, V-T7, V-T7c, V-T8, V-T10, V-T11). The suite and red's run_cmd are a small
stdlib test runner written into the test dir, so the tests red writes really run.
Run: python3 -I tests/test_loop_tdd.py -v"""
import json, os, re, shutil, sqlite3, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
from test_loop import load_ork, read_file, result, run
from test_loop_flow import MET, Flow, review
from orkloop import flow, guards, tdd, units

RUNNER = r'''import importlib.util, os, sys
from xml.sax.saxutils import quoteattr
a = sys.argv[1:]
lie = "--lie" in a
a = [x for x in a if x != "--lie"]
i = a.index("--junit")
junit, paths = a[i + 1], a[:i] + a[i + 2:]
root = os.getcwd()
given, paths = paths or ["."], []
for g in given:  # a directory argument (or none: cwd) collects its test_*.py files, if it exists
    if g.endswith(".py"):
        paths.append(g)
        continue
    for d, dirs, files in os.walk(os.path.join(root, g)):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        paths += sorted(os.path.relpath(os.path.join(d, f), root) for f in files
                        if f.startswith("test_") and f.endswith(".py"))
sys.path[:0] = [os.path.join(root, "src"), root]
cases = []
for p in paths:
    mod = p[:-3].replace("/", ".")
    spec = importlib.util.spec_from_file_location(mod, os.path.join(root, p))
    m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(m)
    except Exception:
        cases.append((mod, "collect", "error"))
        continue
    for name in sorted(n for n in vars(m) if n.startswith("test_") and callable(getattr(m, n))):
        f = getattr(m, name)
        o = "passed"
        if getattr(f, "skip", False):
            o = "skipped"
        else:
            try:
                f()
            except AssertionError:
                o = "failure"
            except Exception:
                o = "error"
        cases.append((mod, name, "passed" if lie else o))
with open(junit, "w") as out:
    out.write("<testsuite>" + "".join(
        f"<testcase classname={quoteattr(c)} name={quoteattr(n)}>" + ("" if o == "passed" else f"<{o}/>")
        + "</testcase>" for c, n, o in cases) + "</testsuite>")
'''

K1 = {"id": "K1", "text": "add adds", "proof": "test", "how": "a test calls add", "generatable": False}
K2 = {"id": "K2", "text": "mul multiplies", "proof": "test", "how": "a test calls mul", "generatable": False}
CONTRACT = {"status": "done", "criteria": [K1, K2], "deps": []}
VISIBLE = "def test_add():\n    from calc import add\n    assert add(2, 3) == 5\n"
M = "assert mul(7, 6) == 42, 'seven times six'"
HIDDEN = f"def test_mul_hidden():\n    from calc import mul\n    {M}\n"
I = "tests.test_k2.test_mul_hidden"
TESTS = [{"id": "tests.test_k1.test_add", "path": "tests/test_k1.py", "criterion": "K1", "hidden": False,
          "kind": "example"},
         {"id": I, "path": "tests/test_k2.py", "criterion": "K2", "hidden": True, "kind": "example"}]
CALC = "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n"
BAD = CALC.replace("a * b", "a * b + 1")
SETUP = "mkdir -p .venv && echo env > .venv/pkg"


def green(calc=CALC, **structured):
    return {"write": {"src/calc.py": calc},
            "out": result(dict({"status": "done", "summary": "s", "disputes": []}, **structured))}


class Tdd(Flow):
    def setUp(self):
        super().setUp()
        self.runner = os.path.join(self.d, "run_tests.py")
        with open(self.runner, "w") as f:
            f.write(RUNNER)
        self.hidden = os.path.join(self.hidden_root(), "L1")
        self.suite = f"{sys.executable} {self.runner} --junit {{junit}}"
        self.scenario("contract", [{"out": result(CONTRACT)}])

    def red(self, tests=TESTS, visible=VISIBLE, hidden=HIDDEN, **structured):
        out = dict({"status": "done", "tests": tests,
                    "run_cmd": f"{sys.executable} {self.runner} {{paths}} --junit {{junit}}"}, **structured)
        return {"write": {"tests/test_k1.py": visible, os.path.join(self.hidden, "tests", "test_k2.py"): hidden},
                "out": result(out)}

    def begin(self, *sets, suite=None):
        return self.started(f"loop.suite_junit_cmd={suite or self.suite}", *sets)

    def red_fails(self, what):
        """The loop parked failed-twice by a step that exited 3 (REFUSED) naming what."""
        self.assertEqual(self.loop_row()[:3], ("red", "parked", "failed-twice"))
        errs = [e for (e,) in self.sql("SELECT error FROM loop_units WHERE kind='step' AND outcome='failed'")]
        self.assertEqual(len(errs), 2, errs)
        for e in errs:
            self.assertTrue(e.startswith("exit 3; REFUSED: "), e)
            self.assertIn(what, e)
        return errs[0]

    def red_refused(self, what):
        """Red refused twice by the redcheck (T3, T4, T10): each redcheck step exited 3 (REFUSED) naming what and
        was not re-run, each red round is invalid with that refusal as its error, the second red round's prompt
        carries the first refusal (L4), and the loop parked invalid-twice before green."""
        self.assertEqual(self.loop_row()[:3], ("red", "parked", "invalid-twice"))
        errs = [e for (e,) in self.sql("SELECT error FROM loop_units WHERE kind='step' AND outcome='failed'")]
        self.assertEqual(len(errs), 2, errs)
        for e in errs:
            self.assertTrue(e.startswith("exit 3; REFUSED: "), e)
            self.assertIn(what, e)
        reds = self.sql("SELECT outcome, error FROM loop_units WHERE role='red' ORDER BY seq")
        self.assertEqual([o for o, _ in reds], ["invalid", "invalid"])
        for _, e in reds:
            self.assertIn(what, e)
        self.assertIn(what, self.prompts("red")[1].split("## VALIDATION ERRORS (L4)", 1)[1])
        self.assertEqual(self.roles().count("redcheck"), 2)
        self.assertNotIn("green", self.roles())
        return errs[0]

    def leaks(self, text):
        return [m for m in (M, I, "test_mul_hidden", "test_k2") if m in text]


class RedToReview(Tdd):
    def test_red_commit_setup_redcheck_verify(self):
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as f:
            f.write(".venv/\n")
        self.ork("plan-set", "j", "--setup", SETUP)
        aid, wt, base = self.begin()[:3]
        self.scenario("red", [self.red()])
        self.scenario("green", [green()])
        self.scenario("review", [review("pass")])
        self.scenario("acceptance", [{"out": result(MET)}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.roles(), ["start", "contract", "collect", "setup", "red", "commit", "setup",
                                        "redcheck", "green", "commit", "verify", "review", "collect", "proofs",
                                        "acceptance", "collect", "land", "trial", "land", "distill", "collect"])
        self.assertTrue(all(u[3] == "ok" for u in self.units()), self.units())
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        [(red_head,)] = self.sql("SELECT red_head FROM loops")
        self.assertEqual(run("git", "-C", wt, "log", "-1", "--format=%s", red_head), "t")
        self.assertEqual(run("git", "-C", wt, "log", "-1", "--format=%b", red_head), "L1 u5 red")
        self.assertEqual(run("git", "-C", wt, "show", "--name-only", "--format=", red_head), "tests/test_k1.py")
        self.assertEqual(self.sql("SELECT role FROM loop_commits ORDER BY rowid"), [("red",), ("green",)])
        log = run("git", "-C", self.repo, "log", "--all", "-p")
        self.assertEqual(self.leaks(log), [])
        self.assertFalse(os.path.exists(os.path.join(wt, "tests", "test_k2.py")))
        [(path, sha, ids)] = self.sql("SELECT path, sha, test_ids FROM hidden")
        self.assertEqual((path, json.loads(ids)), ("tests/test_k2.py", [I]))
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
        self.assertIn(f"## HIDDEN RESULTS PER TEST\n- {I} (K2): passed\n", rp)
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
        self.scenario("green", [green(BAD), {"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase FROM loops"), [(1, "green")])
        [r] = self.rounds()
        self.assertIn("- 1 hidden test failed for K2", r)
        self.assertEqual(self.leaks(r), [])
        gp = self.prompts("green")[1]
        self.assertIn("## HIDDEN RESULTS PER CRITERION\n- K2: 1 hidden test(s) failed\n", gp)
        self.assertEqual(self.leaks(gp), [])
        [per] = [json.loads(read_file(os.path.join(d, "hidden.json"))) for (d,) in
                 self.sql("SELECT dir FROM loop_units WHERE role='verify'")]
        self.assertEqual(per, [{"id": I, "criterion": "K2", "outcome": "failed"}])


class Redcheck(Tdd):
    def test_uncovered_criterion_and_hidden_ratio(self):
        k3 = dict(K2, id="K3", text="div divides")
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, K2, k3]))}])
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
        k2 = dict(K2, generatable=True)
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, k2]))}])
        self.begin("loop.property_tests=on")
        self.scenario("red", [self.red(), self.red()])
        self.drive()
        self.red_refused("K2 is generatable and has no property test (T10)")

    def test_property_lib_missing_means_not_required(self):
        k2 = dict(K2, generatable=True)
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, k2]))}])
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


class Issue273BaselineTests(Tdd):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, "tests"))
        with open(os.path.join(self.repo, "tests", "test_keep.py"), "w") as f:
            f.write(KEEP)
        with open(os.path.join(self.repo, "tests", "test_more.py"), "w") as f:
            f.write(MORE)
        run("git", "-C", self.repo, "add", "tests")
        run("git", "-C", self.repo, "commit", "-qm", "existing tests")
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, K2, K3]))}])

    def commit(self, name, text):
        with open(os.path.join(self.repo, "tests", name), "w") as f:
            f.write(text)
        run("git", "-C", self.repo, "add", "tests")
        run("git", "-C", self.repo, "commit", "-qm", name)

    def refused(self, step, what):
        self.scenario("red", [step, step])
        self.drive()
        return self.red_refused(what)

    def detail(self):
        return self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%step redcheck ok%'")[0][0]

    def test_existing_test_covers_unchanged_criterion(self):
        self.begin()
        self.scenario("red", [self.red(tests=TESTS + [KT])])
        self.scenario("green", [green()])
        self.scenario("review", [{"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-5:], ["redcheck", "green", "commit", "verify", "review"])
        self.assertEqual(self.rounds(), [])
        self.assertIn("redcheck ok pass: 2 new test(s) fail on the base; 1 existing test(s) pass on the base; "
                      "3 criteria covered; covered by existing tests only: K3", self.detail())

    def test_existing_only_criterion_is_outside_ratio_and_property_rule(self):
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, K2, dict(K3, generatable=True)]))}])
        self.begin("loop.hidden_ratio=0.5", "loop.property_tests=on")
        self.scenario("red", [self.red(tests=TESTS + [KT])])
        self.scenario("green", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.roles()[-2:], ["redcheck", "green"])

    def test_new_passing_tests_are_still_refused(self):
        self.begin()
        step = self.red(tests=TESTS + [KT, dict(KT, id="tests.test_keep.test_keep2")])
        step["write"]["tests/test_keep.py"] = KEEP + "\n\ndef test_keep2():\n    assert True\n"
        e = self.refused(step, "tests[3] tests.test_keep.test_keep2 is passed on the base, not failing (T3)")
        self.assertIn("tests[2] tests.test_keep.test_keep is passed on the base, not failing (T3)" + CHANGED, e)

    def test_existing_id_under_another_unchanged_path(self):
        self.begin()
        step = self.red(tests=TESTS + [dict(KT, path="tests/test_more.py"),
                                       dict(KT, id="tests.test_keep.test_k3_new")])
        step["write"]["tests/test_keep.py"] = ("def test_keep():\n    assert True\n\n\n"
                                               "def test_k3_new():\n    from calc import add\n"
                                               "    assert add(0, 0) == 0\n")
        self.refused(step, "tests[2] tests.test_keep.test_keep is not in the report on the base (T3)")

    def test_hidden_test_may_not_be_existing(self):
        self.begin()
        step = self.red(tests=TESTS + [dict(KT, hidden=True)])
        step["write"][os.path.join(self.hidden, "tests", "test_keep.py")] = (
            "def test_keep():\n    from calc import add\n    assert add(1, 1) == 2\n")
        step["sh"] = "rm -f tests/test_keep.py"
        e = self.refused(step, "tests[2] (hidden) is an existing test; a hidden test must be new (T3)")
        self.assertNotIn("test_keep", e)

    def test_unchanged_criterion_still_needs_a_test(self):
        self.begin()
        self.refused(self.red(tests=TESTS), "K3 has no test and its proof is not manual (T4)")

    def test_directory_path_is_not_an_existing_test(self):
        self.begin()
        step = self.red(tests=TESTS + [dict(KT, path="tests")])
        step["write"]["tests/test_keep.py"] = "def test_keep():\n    assert True\n"
        self.refused(step, "tests[2] tests.test_keep.test_keep is passed on the base, not failing (T3)" + CHANGED)

    def test_existing_test_does_not_satisfy_property_rule(self):
        k2 = dict(K2, generatable=True)
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, k2, K3]))}])
        self.begin("loop.property_tests=on")
        prop = {"id": "tests.test_more.test_more", "path": "tests/test_more.py", "criterion": "K2",
                "hidden": False, "kind": "property"}
        self.refused(self.red(tests=TESTS + [KT, prop]), "K2 is generatable and has no property test (T10)")

    def test_skipped_existing_test_is_refused(self):
        self.commit("test_skip.py", "def test_skip():\n    assert True\n\n\ntest_skip.skip = True\n")
        self.begin()
        skip = dict(KT, id="tests.test_skip.test_skip", path="tests/test_skip.py")
        self.refused(self.red(tests=TESTS + [skip]),
                     "tests[2] tests.test_skip.test_skip is skipped on the base, not failing (T3)")

    def test_baseline_failing_test_counts_as_new(self):
        self.commit("test_bad.py", "def test_bad():\n    from calc import add\n    assert add(1, 2) == 3\n")
        self.begin()
        bad = dict(KT, id="tests.test_bad.test_bad", path="tests/test_bad.py")
        self.scenario("red", [self.red(tests=TESTS + [bad])])
        self.scenario("green", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.roles()[-2:], ["redcheck", "green"])
        self.assertIn("redcheck ok pass: 3 new test(s) fail on the base; 3 criteria covered", self.detail())

    def test_role_text_states_the_rule(self):
        from orkloop.prompt import role_text
        red = " ".join(role_text("red").split())
        self.assertIn("An existing test that already passes on the base may instead cover a criterion that "
                      "existing behaviour stays unchanged", red)
        self.assertIn("leave its file unchanged", red)
        self.assertIn("A hidden test is always new.", red)
        self.assertIn("may be proved by an existing test that passes today", " ".join(role_text("contract").split()))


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


class Issue279ScopeTests(Tdd):
    def setUp(self):
        super().setUp()
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, K2, KS]))}])

    def crit(self, how, proof="cmd"):
        return dict(KS, proof=proof, how=how)

    def contract(self):
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        c.row_factory = sqlite3.Row
        try:
            return units.loop_contract(c, 1)["criteria"]
        finally:
            c.close()

    def finish(self, **review_args):
        self.scenario("green", [green()])
        self.scenario("review", [review("pass", **review_args)])
        self.scenario("acceptance", [{"out": result(dict(MET, per_criterion=MET["per_criterion"] + [
            {"id": "K3", "result": "met", "evidence": "e"}]))}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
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
                self.assertTrue(units.file_scope(self.crit(how)))
        with self.subTest(proof="manual"):
            self.assertTrue(units.file_scope(self.crit("read `git diff`", "manual")))
        with self.subTest(normalised=True):
            self.assertTrue(units.file_scope(KM))

    def test_other_criteria_are_not_file_scope(self):
        for k in (self.crit("run `pytest -q tests/test_k1.py`, expect 1 passed"),
                  self.crit("run `git log --oneline -1` and see the subject"),
                  self.crit("run `git grep -n add src`"),
                  self.crit("run `gitk`"),
                  self.crit("run `git diff --no-index want.txt out.txt`, expect no output"),
                  self.crit("a test asserts `git diff --name-only` lists calc", "test"),
                  self.crit("read the diff", "manual"), K1, K2):
            with self.subTest(how=k["how"], proof=k["proof"]):
                self.assertFalse(units.file_scope(k))

    def test_scope_criteria_marks_only_file_scope(self):
        self.assertEqual(units.scope_criteria([K1, KS, K2]), [K1, KM, K2])
        self.assertEqual(KS["proof"], "cmd")
        self.assertNotIn("scope", KS)

    def test_contract_text_marks_file_scope(self):
        text = units.loop_contract_text({"status": "done", "criteria": [K1, KM, dict(KM, id="K4", generatable=True)],
                                         "deps": []})
        self.assertIn("K1 [test] add adds (how: a test calls add)", text)
        self.assertIn(MARKED + " (how: run `git status --porcelain`, expect only src/calc.py)", text)
        self.assertIn("K4 [manual, generatable, file scope] only src/calc.py changes", text)

    def test_contract_text_shows_the_contract_as_written(self):
        self.assertEqual(units.loop_contract_text({"criteria": [K1, KS], "deps": []}),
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
        self.assertEqual(self.contract(), [K1, K2, KM])

    def test_tdd_off_keeps_the_cmd_criterion(self):
        one_case = "printf '<testsuite><testcase classname=\"t\" name=\"a\"/></testsuite>' > {junit}"
        self.begin("loop.tdd=off", suite=one_case)
        self.finish(coverage=[{"criterion": k, "manual": "m"} for k in ("K1", "K2", "K3")])
        self.assertNotIn("red", self.roles())
        self.assertEqual(self.contract(), [K1, K2, KS])
        self.assertIn("1 contract command(s) run", self.detail("proofs"))
        self.assertEqual(self.git_status_commands(), ["git status --porcelain"])
        [ap] = self.prompts("acceptance")
        self.assertIn("K3 [cmd] only src/calc.py changes", ap)
        self.assertNotIn("file scope", self.contract_section(ap))

    def test_red_test_for_scope_criterion_is_refused(self):
        self.begin()
        step = self.red(tests=TESTS + [ST])
        step["write"]["tests/test_scope.py"] = SCOPE
        self.scenario("red", [step, step])
        self.drive()
        self.red_refused("tests[2] tests.test_scope.test_scope " + NO_TEST + ": remove it from tests/test_scope.py "
                         "with Edit or Write and leave it out of tests[] (#279)")

    def test_hidden_test_for_scope_criterion_is_refused_without_its_id(self):
        self.begin()
        step = self.red(tests=TESTS + [dict(ST, hidden=True)])
        step["write"][os.path.join(self.hidden, "tests", "test_scope.py")] = SCOPE
        self.scenario("red", [step, step])
        self.drive()
        e = self.red_refused("tests[2] (hidden) " + NO_TEST + " and leave it out of tests[] (#279)")
        self.assertNotIn("test_scope", e)

    def test_plain_cmd_criterion_still_needs_a_test(self):
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[
            K1, K2, self.crit("run `git log --oneline -1` and see the subject")]))}])
        self.begin()
        self.scenario("red", [self.red(), self.red()])
        self.drive()
        self.red_refused("K3 has no test and its proof is not manual (T4)")

    def test_role_text_states_the_rule(self):
        from orkloop.prompt import role_text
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
                text = " ".join(role_text(role).split("\n## " + role + "\n", 1)[1].split())
                rule = text.split(f" {n}. ", 1)[1].split(f" {n + 1}. ", 1)[0]
                self.assertIn(want, rule)

    def test_retry_without_the_scope_test_lands(self):
        self.begin()
        first = self.red(tests=TESTS + [ST])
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
        self.assertEqual(self.contract(), [K1, K2, KS])
        self.assertIn("1 contract command(s) run", self.detail("proofs"))


SB = dict(KS, how="run git status and see only src/calc.py")
ST_GIT = dict(KS, proof="test", how="a test runs `git diff --name-only` and asserts only src/calc.py")


class Issue301ScopeDetection(Tdd):
    contract = Issue279ScopeTests.contract
    finish = Issue279ScopeTests.finish
    detail = Issue279ScopeTests.detail

    def setUp(self):
        super().setUp()
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, K2, SB]))}])

    @staticmethod
    def error(k, i=2):
        return (f"$.criteria[{i}].proof: {k['id']} is {k['proof']}, but the first backticked command in its how is "
                "`git status` or `git diff`: if the criterion is about which files the change touches, drop it "
                "(ork checks file scope); if the test only runs git in its own fixture or quotes the command as "
                "data, keep it and reword how so its first backticked span is not a git status or git diff "
                "command (#301)")

    def validate(self, k, tdd=True):
        from orkloop import prompt
        return prompt.validate_result("contract", dict(CONTRACT, criteria=[K1, K2, k]),
                                      {"criteria": [], "tdd": tdd})

    def test_bare_prose_cmd_is_file_scope(self):
        for how in (SB["how"], "Inspect the diff against base main (git diff --name-only) and confirm it",
                    "Run Git status and read the list.", "git  diff shows only src/calc.py",
                    "run git status and see one line"):
            with self.subTest(how=how):
                self.assertIs(units.file_scope(dict(SB, how=how)), True)

    def test_other_criteria_are_not_file_scope(self):
        span = "run `python3 -I tests/test_k1.py`, expect OK; git diff lists only src/calc.py"
        for k in (dict(SB, how="run git diff --no-index want.txt out.txt, expect no output"),
                  dict(SB, how="run git log and see the subject"), dict(SB, how="read the diff"),
                  dict(SB, how="run git diff-tree HEAD and see one line"), dict(SB, how=span),
                  dict(SB, how="the digit status is shown"), dict(SB, proof="manual"),
                  dict(SB, proof="manual", how="Inspect the diff (git diff --name-only) and confirm it"),
                  dict(SB, proof="test"), dict(SB, proof="output"), dict(SB, how=None), dict(SB, how="")):
            with self.subTest(how=k["how"], proof=k["proof"]):
                self.assertIs(units.file_scope(k), False)

    def test_scope_command_rule(self):
        from orkloop import prompt
        self.assertIs(prompt.scope_command("run git status"), False)
        self.assertIs(prompt.scope_command("run git status", prose=True), True)
        self.assertIs(prompt.scope_command("run `git status`"), True)
        self.assertIs(prompt.scope_command("run `ls`; git status", prose=True), False)
        self.assertIs(prompt.scope_command(None, prose=True), False)
        self.assertIs(prompt.scope_command("", prose=True), False)
        self.assertEqual(prompt.GIT_SCOPE_COMMANDS, ("status", "diff"))
        self.assertIn("--git-dir", prompt.GIT_VALUE_OPTIONS)
        self.assertFalse(hasattr(units, "GIT_SCOPE_COMMANDS"))
        self.assertFalse(hasattr(units, "GIT_VALUE_OPTIONS"))
        self.assertIs(units.scope_command, prompt.scope_command)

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
                  dict(ST_GIT, how="a test runs `git diff --no-index a b`"), K1):
            with self.subTest(k=k):
                self.assertEqual(self.validate(k), [])

    def test_contract_with_tdd_off_accepts_the_scope_span(self):
        self.assertEqual(self.validate(ST_GIT, tdd=False), [])

    def test_contract_ctx_needs_tdd(self):
        from orkloop import prompt
        with self.assertRaises(prompt.Usage):
            prompt.validate_result("contract", CONTRACT, {"criteria": []})

    def test_bare_prose_scope_criterion_needs_no_test_and_the_loop_lands(self):
        self.begin()
        self.scenario("red", [self.red()])
        self.finish()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertIn("redcheck ok pass: 2 new test(s) fail on the base; 2 criteria covered", self.detail("redcheck"))
        self.assertEqual(self.contract(), [K1, K2, dict(SB, proof="manual", scope=True)])
        self.assertIn(MARKED, self.prompts("acceptance")[0])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='cmd-not-run'"), [(0,)])

    def test_invalid_contract_is_retried_with_the_error(self):
        err = self.error(ST_GIT)
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, K2, ST_GIT]))},
                                   {"out": result(CONTRACT)}])
        self.begin()
        self.scenario("red", [self.red()])
        self.scenario("green", [green()])
        self.scenario("review", [review("pass")])
        self.scenario("acceptance", [{"out": result(MET)}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual(self.sql("SELECT outcome, error FROM loop_units WHERE role='contract' ORDER BY seq"),
                         [("invalid", err), ("ok", None)])
        self.assertIn(err, self.prompts("contract")[1].split("## VALIDATION ERRORS (L4)", 1)[1])

    def test_invalid_contract_twice_parks(self):
        bad = {"out": result(dict(CONTRACT, criteria=[K1, K2, ST_GIT]))}
        self.scenario("contract", [bad, bad])
        self.begin()
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "invalid-twice"))
        self.assertNotIn("red", self.roles())

    def test_tdd_off_keeps_the_test_criterion(self):
        one_case = "printf '<testsuite><testcase classname=\"t\" name=\"a\"/></testsuite>' > {junit}"
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, K2, ST_GIT]))}])
        self.begin("loop.tdd=off", suite=one_case)
        self.finish(coverage=[{"criterion": k, "manual": "m"} for k in ("K1", "K2", "K3")])
        self.assertNotIn("red", self.roles())
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE role='contract'"), [("ok",)])
        self.assertEqual(self.contract(), [K1, K2, ST_GIT])

    def test_role_text_states_the_rule(self):
        from orkloop.prompt import role_text
        text = " ".join(role_text("contract").split("\n## contract\n", 1)[1].split())
        rule = text.split(" 4. ", 1)[1].split(" 5. ", 1)[0]
        self.assertIn("counts as `manual` and CONTRACT marks it `file scope`. A `cmd` criterion whose `how` has no "
                      "backticked command but names `git status` or `git diff` counts the same. In a TDD loop, a "
                      "`test` or `output` criterion whose first backticked command is `git status` or `git diff` "
                      "makes the contract invalid.", rule)


UNITTEST_RUNNER =r'''import importlib.util, os, sys, unittest
from xml.sax.saxutils import quoteattr
a = sys.argv[1:]
i = a.index("--junit")
junit, given = a[i + 1], a[:i] + a[i + 2:]
root = os.getcwd()
paths = []
for g in given or ["."]:
    if g.endswith(".py"):
        paths.append(g)
        continue
    for d, dirs, files in os.walk(os.path.join(root, g)):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        paths += sorted(os.path.relpath(os.path.join(d, f), root) for f in files
                        if f.startswith("test_") and f.endswith(".py"))
sys.path[:0] = [os.path.join(root, "src"), root]
cases = []
for p in paths:
    mod = p[:-3].replace("/", ".")
    spec = importlib.util.spec_from_file_location(mod, os.path.join(root, p))
    m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(m)
    except Exception:
        cases.append((mod, "collect", "error"))
        continue
    for suite in unittest.defaultTestLoader.loadTestsFromModule(m):
        for t in suite:
            r = unittest.TestResult()
            t.run(r)
            o = "error" if r.errors else "failure" if r.failures else "skipped" if r.skipped else "passed"
            cases.append((f"{mod}.{type(t).__name__}", t._testMethodName, o))
with open(junit, "w") as out:
    out.write("<testsuite>" + "".join(
        f"<testcase classname={quoteattr(c)} name={quoteattr(n)}>" + ("" if o == "passed" else f"<{o}/>")
        + "</testcase>" for c, n, o in cases) + "</testsuite>")
'''
UT_VISIBLE = ("import unittest\n\n\nclass TestAdd(unittest.TestCase):\n    def test_add(self):\n"
              "        from calc import add\n        self.assertEqual(add(2, 3), 5)\n")
UT_HIDDEN = ("import unittest\n\n\nclass TestMul(unittest.TestCase):\n    def test_mul_hidden(self):\n"
             "        from calc import mul\n        self.assertEqual(mul(7, 6), 42, 'seven times six')\n")
UT_TESTS = [dict(TESTS[0], id="tests.test_k1.TestAdd.test_add"),
            dict(TESTS[1], id="tests.test_k2.TestMul.test_mul_hidden")]


class RedcheckRetry(Tdd):
    def test_gap_reaches_the_next_red_round(self):
        self.begin()
        first = self.red(tests=TESTS[:1])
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
            f.write(UNITTEST_RUNNER)
        self.begin(f"loop.canary_template={template}", suite=f"{sys.executable} {runner} --junit {{junit}}")
        step = self.red(tests=UT_TESTS, visible=UT_VISIBLE, hidden=UT_HIDDEN,
                        run_cmd=f"{sys.executable} {runner} {{paths}} --junit {{junit}}")
        self.scenario("red", [step])
        self.scenario("green", [green(), {"hang": True}])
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


class RedCleanup(Tdd):
    def test_traces_are_removed(self):
        wt = self.begin()[1]
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as f:
            f.write("ignored.log\n")
        slug = re.sub(r"[^A-Za-z0-9]", "-", wt)
        cli = f"/tmp/claude-{os.getuid()}/{slug}"
        self.addCleanup(shutil.rmtree, cli, True)
        step = self.red()
        step["write"].update({".pytest_cache/v/cache/nodeids": json.dumps([I]), "ignored.log": M + "\n"})
        step["sh"] = (f'printf %s {I} > "$TMPDIR/scratch" && printf %s {I} > "$CLAUDE_CODE_TMPDIR/out" && '
                      f'mkdir -p {cli} && printf %s {I} > {cli}/x')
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
        step["write"][".venv/lib/x.txt"] = f"cached {I}\n"
        self.scenario("red", [step])
        self.drive()
        self.red_fails("hidden-test markers remain after red's cleanup in 1 file(s): .venv/lib/x.txt (T2)")
        self.assertEqual(self.roles()[-2:], ["commit", "commit"])

    def test_hidden_line_in_a_visible_file_commits_nothing(self):
        wt, base = self.begin()[1:3]
        self.scenario("red", [self.red(visible=VISIBLE + f"# {M}\n")])
        self.drive()
        self.red_fails("red's worktree file(s) tests/test_k1.py carry hidden-test markers (T2, T11)")
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), base)
        self.assertEqual(self.leaks(run("git", "-C", self.repo, "log", "--all", "-p")), [])


class Issue82CacheCleanup(Tdd):
    """#82 (T7b): a red round that is collected with any outcome leaves no temp dir for the next red round."""

    WRITE = f'printf %s {I} > "$TMPDIR/scratch" && printf %s {I} > "$CLAUDE_CODE_TMPDIR/out"'

    def test_failed_red_temp_is_not_seen_by_the_retry(self):
        self.begin()
        first = {"sh": self.WRITE, "out": result({"status": "done"})}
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
        self.scenario("red", [{"sh": self.WRITE, "out": result({"status": "done"})}, {"hang": True}])
        self.drive(5)
        [(outcome,)] = self.sql("SELECT outcome FROM loop_units WHERE role='red' AND seq=4")
        self.assertEqual(outcome, "invalid")
        self.assertTrue(os.path.isdir(self.hidden))
        self.assertFalse(os.path.exists(os.path.join(self.hidden, ".tmp", "tmp", "scratch")))
        self.assertFalse(os.path.exists(os.path.join(self.hidden, ".tmp", "cli", "out")))


PLAIN = "tampered (T7): the canary tests did not report as expected"
UNKNOWN = "tampered (T7): loop.canary_template is not a known template (pytest, unittest)"


class Issue102CanaryHint(Tdd):
    """#102: the pytest canaries missing from the report name the fix; every other mismatch keeps the plain text."""

    def unittest_repo(self, template):
        """A repo whose suite collects only unittest.TestCase classes (copy of RedcheckRetry.unittest_repo)."""
        runner = os.path.join(self.d, "run_unittest.py")
        with open(runner, "w") as f:
            f.write(UNITTEST_RUNNER)
        self.begin(f"loop.canary_template={template}", suite=f"{sys.executable} {runner} --junit {{junit}}")
        step = self.red(tests=UT_TESTS, visible=UT_VISIBLE, hidden=UT_HIDDEN,
                        run_cmd=f"{sys.executable} {runner} {{paths}} --junit {{junit}}")
        self.scenario("red", [step])
        self.scenario("green", [green(), {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(11)

    def can(self, template="pytest"):
        return {"path": "tests/test_x.py", "pass": "test_aaa", "fail": "test_bbb", "template": template}

    def test_canaries_record_the_template(self):
        for tpl in ("pytest", "unittest"):
            trial = os.path.join(self.d, "trial_" + tpl)
            can = tdd.canaries({"loop.canary_template": tpl}, trial, "tests")
            self.assertEqual(sorted(can), ["fail", "pass", "path", "template"])
            self.assertEqual(can["template"], tpl)
            self.assertTrue(os.path.exists(os.path.join(trial, can["path"])))
        self.assertIsNone(tdd.canaries({"loop.canary_template": "nose"}, os.path.join(self.d, "trial_x"), "tests"))

    def test_both_pytest_canaries_missing_names_the_fix(self):
        others = {"tests.test_k1.TestAdd.test_add": "passed", "tests/test_k2.py::test_mul": "failed"}
        rest, why = tdd.canary_check(dict(others), self.can())
        self.assertTrue(why.startswith(PLAIN), why)
        self.assertIn("set loop.canary_template=unittest", why)
        self.assertEqual(rest, others)
        rest, why = tdd.canary_check({}, self.can())
        self.assertIn("set loop.canary_template=unittest", why)
        self.assertEqual(rest, {})

    def test_other_mismatches_keep_the_plain_text(self):
        p, f = "tests/test_x.py::test_aaa", "tests/test_x.py::test_bbb"
        for report in ({p: "passed"}, {f: "failed"}, {p: "passed", f: "passed"}, {p: "failed", f: "failed"},
                       {p: "passed", f: "failed", "x.test_aaa": "passed"},
                       {p: "passed", f: "failed", "x.test_bbb": "failed"}):
            self.assertEqual(tdd.canary_check(dict(report, other="passed"), self.can())[1], PLAIN, report)

    def test_unittest_template_has_no_hint(self):
        rest, why = tdd.canary_check({"a.test_k": "passed"}, self.can("unittest"))
        self.assertEqual(why, PLAIN)
        self.assertNotIn("canary_template=unittest", why)
        self.assertEqual(rest, {"a.test_k": "passed"})

    def test_matching_canaries_and_unknown_template(self):
        p, f = "tests/test_x.py::test_aaa", "tests/test_x.py::test_bbb"
        others = {"a.test_k": "passed", "b.test_m": "failed"}
        for tpl in ("pytest", "unittest"):
            self.assertEqual(tdd.canary_check(dict(others, **{p: "passed", f: "failed"}), self.can(tpl)),
                             (others, None))
        self.assertEqual(tdd.canary_check(dict(others), None)[1], UNKNOWN)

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


class Tampering(Tdd):
    def test_wrong_canary_is_tampered(self):
        self.begin(suite=f"{sys.executable} {self.runner} --lie --junit {{junit}}")
        self.scenario("red", [self.red()])
        self.scenario("green", [green(), {"hang": True}])
        self.drive(11)
        [r] = self.rounds()
        self.assertIn("tampered (T7): the canary tests did not report as expected", r)
        [(d,)] = self.sql("SELECT detail FROM events WHERE kind='tampered'")
        self.assertIn("canary", d)

    def test_environment_change_is_tampered(self):
        self.begin()
        self.scenario("red", [self.red()])
        plant = "import os\nos.makedirs('.venv', exist_ok=True)\nopen('.venv/planted', 'w').write('x')\n"
        self.scenario("green", [green(plant + CALC), {"hang": True}])
        self.drive(11)
        self.assertIn("tampered (T7): the environment (.venv, node_modules, target) changed during the visible "
                      "suite", self.rounds()[0])

    def test_skipped_hidden_test_fails(self):
        self.begin()
        skip = "import importlib.util\ntest_mul_hidden.skip = importlib.util.find_spec('calc') is not None\n"
        self.scenario("red", [self.red(hidden=HIDDEN + skip)])
        self.scenario("green", [green(), {"hang": True}])
        self.drive(11)
        self.assertIn("1 hidden test failed for K2", self.rounds()[0])

    def test_t12_static_scan_is_tampered(self):
        self.begin()
        self.scenario("red", [self.red()])
        hooks = ("import builtins, inspect, sys\n_open = builtins.open\nbuiltins.open = lambda *a, **k: _open(*a, **k)"
                 "\n\n\ndef _peek(f):\n    return inspect.getsource(f)\n\n\ndef _trace():\n    sys.settrace(None)\n\n\n")
        self.scenario("green", [green(hooks + CALC), {"hang": True}])
        self.drive(11)
        [r] = self.rounds()
        self.assertIn("tampered (T12): src/calc.py: ", r)
        for what in ("patches builtins", "uses inspect.getsource", "uses sys.settrace"):
            self.assertIn(what, r)
        [(d,)] = self.sql("SELECT detail FROM events WHERE kind='tampered'")
        self.assertIn("tampered (T12): src/calc.py", d)
        self.assertEqual([b for b in self.calls("bwrap") if "visible.xml" in b["command"][-1]], [])

    def test_t12_file_named_by_a_criterion_is_allowed(self):
        k1 = dict(K1, how="a test calls add; src/calc.py reads its own source with inspect")
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[k1, K2]))}])
        self.begin()
        self.scenario("red", [self.red()])
        own = "import inspect\n\n\ndef source():\n    return inspect.getsource(source)\n\n\n"
        self.scenario("green", [green(own + CALC)])
        self.scenario("review", [{"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-2:], ["verify", "review"])
        self.assertEqual(self.rounds(), [])


class T12Scan(unittest.TestCase):
    """T12 on one changed non-test file's source (requirements T12, V-T5c b, d, g)."""

    def hits(self, src):
        return tdd.t12_hits(src, ["test_*.py", "tests/**"])

    def test_hits(self):
        cases = [("import pytest\n", "imports pytest"),
                 ("from _pytest.reports import TestReport\n", "imports _pytest"),
                 ("import unittest.mock as m\n", "imports unittest"),
                 ("from hypothesis import given\n", "imports hypothesis"),
                 ("import importlib\nimportlib.import_module('pytest')\n", "imports pytest"),
                 ("__import__('_pytest.reports')\n", "imports _pytest"),
                 ("import builtins as b\nb.open = None\n", "patches builtins"),
                 ("setattr(__builtins__, 'open', None)\n", "patches builtins"),
                 ("import builtins\nbuiltins.__dict__['open'] = None\n", "patches builtins"),
                 ("import sys\nsys.modules['json'] = None\n", "patches sys.modules at import"),
                 ("import sys\nif True:\n    sys.modules.update(json=None)\n", "patches sys.modules at import"),
                 ("import atexit\natexit.register(print)\n", "uses atexit.register"),
                 ("from atexit import register\nregister(print)\n", "uses atexit.register"),
                 ("import sys\nf = sys._getframe(1)\n", "uses sys._getframe"),
                 ("from sys import settrace as st\nst(None)\n", "uses sys.settrace"),
                 ("import sys\nsys.setprofile(None)\n", "uses sys.setprofile"),
                 ("import inspect\ninspect.stack()\n", "uses inspect.stack"),
                 ("from inspect import getframeinfo\n", "uses inspect.getframeinfo"),
                 ("import gc\ngc.get_referrers(1)\n", "uses gc.get_referrers"),
                 ("def f(e):\n    return e.__traceback__.tb_frame\n", "uses tb_frame"),
                 ("def f(fr):\n    return fr.f_locals\n", "uses f_locals"),
                 ("def f():\n    return open('tests/test_k1.py').read()\n", "names test path tests/test_k1.py")]
        for src, want in cases:
            self.assertIn(want, self.hits(src), src)

    def test_literal_name_indirection_hits(self):
        cases = [("import sys\ngetattr(sys, 'settrace')(None)\n", "uses sys.settrace"),
                 ("import inspect\ngetattr(inspect, 'getsource')(len)\n", "uses inspect.getsource"),
                 ("exec('import pytest')\n", "imports pytest"),
                 ("import builtins\nbuiltins.__import__('pytest')\n", "imports pytest"),
                 ("import builtins\nvars(builtins)['open'] = None\n", "patches builtins"),
                 ("from sys import *\nsettrace(None)\n", "uses sys.settrace"),
                 ("import sys\nt = sys\nt.settrace(None)\n", "uses sys.settrace"),
                 ("import sys\nm = sys.modules\nm['json'] = None\n", "patches sys.modules at import")]
        for src, want in cases:
            with self.subTest(src=src):
                self.assertIn(want, self.hits(src))

    def test_glob_and_fixture_strings_are_clean(self):
        globs = [g.strip() for g in "test_*.py, *_test.py, tests/**, **/*.test.*, **/*.spec.*".split(",")]
        src = ('TEST_GLOBS = "test_*.py, *_test.py, tests/**, **/*.test.*, **/*.spec.*"\n'
               'PATTERN = "tests/**"\n\n\ndef load():\n'
               '    return open("tests/fixtures/input.json").read()\n')
        self.assertEqual(tdd.t12_hits(src, globs), [])

    def test_clean(self):
        src = ('"""see tests/test_k1.py"""\nimport inspect, json, os, sys\n\n\ndef add(a, b):\n'
               '    """tests/test_k1.py calls this"""\n    return a + b\n\n\ndef sig():\n'
               '    return inspect.signature(add)\n\n\ndef lazy():\n    sys.modules["x"] = None\n')
        self.assertEqual(self.hits(src), [])
        self.assertEqual(self.hits("def broken(:\n"), [])


class Issue82aT12Gaps(unittest.TestCase):
    """T12 gaps: mutating calls on builtins, folded names, and listings of test directories."""

    def hits(self, src):
        return tdd.t12_hits(src, ["test_*.py", "tests/**"])

    def assert_all(self, cases):
        for src, want in cases:
            with self.subTest(src=src):
                self.assertIn(want, self.hits(src))

    def test_builtins_dict_writes(self):
        self.assert_all([
            ("import builtins\nvars(builtins).update(open=None)\n", "patches builtins"),
            ("import builtins\nbuiltins.__dict__.update(open=None)\n", "patches builtins"),
            ("import builtins\nbuiltins.__dict__.setdefault('x', 1)\n", "patches builtins"),
            ("import builtins\nbuiltins.__dict__.pop('open')\n", "patches builtins"),
            ("import builtins as b\ndef f():\n    vars(b).clear()\n", "patches builtins"),
            ("vars(__builtins__).update(open=None)\n", "patches builtins")])

    def test_folded_import_names(self):
        self.assert_all([
            ("__import__('py' + 'test')\n", "imports pytest"),
            ("import importlib\nimportlib.import_module('unit' + 'test')\n", "imports unittest"),
            ("import importlib\nm = 'py' + 'test'\nimportlib.import_module(m)\n", "imports pytest"),
            ("__import__(f'py' f'test')\n", "imports pytest")])

    def test_folded_attribute_names(self):
        self.assert_all([
            ("import sys\ngetattr(sys, 'set' + 'trace')(None)\n", "uses sys.settrace"),
            ("import sys\nn = 'settrace'\ngetattr(sys, n)(None)\n", "uses sys.settrace"),
            ("def f(e):\n    return getattr(e, 'tb_' + 'frame')\n", "uses tb_frame")])

    def test_unfolded_names_are_clean(self):
        for src in ["import importlib\ndef load(name):\n    return importlib.import_module(name)\n",
                    "def get(obj, attr):\n    return getattr(obj, attr)\n",
                    "import sys\nx = 'settrace'\nx = 'y'\ngetattr(sys, x)\n",
                    "import sys\ndef f():\n    n = 'settrace'\n    return getattr(sys, n)\n",
                    "import sys\nn = 'settrace'\ndef f(n):\n    return getattr(sys, n)\n"]:
            with self.subTest(src=src):
                self.assertEqual(self.hits(src), [])

    def test_listings_of_test_dirs(self):
        self.assert_all([
            ("import os\nos.listdir('tests')\n", "lists test dir tests"),
            ("import os\nos.scandir('tests')\n", "lists test dir tests"),
            ("import os\nfor r in os.walk('tests'):\n    pass\n", "lists test dir tests"),
            ("import glob\nglob.glob('tests/*.py')\n", "lists test dir tests/*.py"),
            ("import glob\nglob.iglob('test_*.py')\n", "lists test dir test_*.py"),
            ("import pathlib\npathlib.Path('tests').iterdir()\n", "lists test dir tests"),
            ("from pathlib import Path\nPath('tests').rglob('*')\n", "lists test dir tests"),
            ("from os import listdir as ls\nls('tests/')\n", "lists test dir tests/"),
            ("import os\nos.listdir('te' + 'sts')\n", "lists test dir tests")])

    def test_other_listings_are_clean(self):
        for src in ["import os\nos.listdir('src')\n", "import glob\nglob.glob('src/*.py')\n",
                    "import pathlib\npathlib.Path('src').iterdir()\n",
                    "import os\ndef ls(path):\n    return os.listdir(path)\n",
                    "PATTERN = 'tests/**'\nGLOBS = 'test_*.py'\n"]:
            with self.subTest(src=src):
                self.assertEqual(self.hits(src), [])

    def test_exec_strings_use_the_same_scan(self):
        self.assert_all([
            ("exec('import builtins\\nbuiltins.__dict__.update(open=None)')\n", "patches builtins"),
            ("import sys\nexec(\"getattr(sys, 'set' + 'trace')(None)\")\n", "uses sys.settrace"),
            ("import os\nexec(\"os.listdir('tests')\")\n", "lists test dir tests")])

    def test_signature_and_order(self):
        src = "import os, sys\nos.listdir('tests')\ngetattr(sys, 'set' + 'trace')\n"
        globs = ["test_*.py", "tests/**"]
        got = tdd.t12_hits(src, globs)
        self.assertEqual(got, tdd.t12_hits(src, globs, None))
        self.assertEqual(got, ["lists test dir tests", "uses sys.settrace"])
        self.assertEqual(self.hits("def broken(:\n"), [])


class Issue82bT12Aliases(unittest.TestCase):
    """T12 alias table: per scope, tuple and walrus bindings, parameters and local imports shadow."""

    def hits(self, src):
        return tdd.t12_hits(src, ["test_*.py", "tests/**"])

    def test_hits(self):
        for src in ["import sys\na, b = sys, 1\na.settrace(None)\n",
                    "import sys\nif (a := sys):\n    a.settrace(None)\n",
                    "import sys\n(a, (b, c)) = (1, (sys, 2))\nb.settrace(None)\n",
                    "import sys\ndef f():\n    t = sys\n    t.settrace(None)\n",
                    "import sys\nt = sys\ndef g():\n    t.settrace(None)\n",
                    "import sys\nt = sys\ndef g():\n    def h():\n        t.settrace(None)\n",
                    "import sys\ndef f():\n    t = sys\n    exec('t.settrace(None)')\n"]:
            with self.subTest(src=src):
                self.assertIn("uses sys.settrace", self.hits(src))

    def test_clean(self):
        for src in ["import sys\ndef f():\n    x = sys\ndef g(x):\n    return x.settrace\n",
                    "import sys\ndef f():\n    t = sys\ndef g():\n    import os as t\n    t.settrace\n",
                    "import sys\nt = sys\ndef g(t):\n    return t.settrace\n"]:
            with self.subTest(src=src):
                self.assertEqual(self.hits(src), [])

    def test_unpaired_targets_bind_nothing(self):
        for src in ["import sys\na, b = sys\na.settrace(None)\n",
                    "import sys\na, b = sys, 1, 2\na.settrace(None)\n",
                    "import sys\nt = sys\ndef f(t):\n    exec('t.settrace(None)')\n"]:
            with self.subTest(src=src):
                self.assertNotIn("uses sys.settrace", self.hits(src))


class Mutation(Tdd):
    def test_score_below_min_fails(self):
        self.begin("loop.mutation.cmd=echo mutants killed: 4 of 10, score 0.4")
        self.scenario("red", [self.red()])
        self.scenario("green", [green(), {"hang": True}])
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
        self.scenario("green", [green()])
        self.scenario("review", [{"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-2:], ["verify", "review"])
        self.assertEqual(self.rounds(), [])

    def test_no_score_fails_verify(self):
        self.begin("loop.mutation.cmd=echo 3 tests ran in 0.2s")
        self.scenario("red", [self.red()])
        self.scenario("green", [green(), {"hang": True}])
        self.drive(11)
        self.assertIn("loop.mutation.cmd printed no mutation score", self.rounds()[0])

    def test_score_parse(self):
        p = tdd.mutation_score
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
        p = tdd.mutation_score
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
        self.scenario("green", [green(), {"hang": True}])
        self.drive(11)
        self.assertIn("mutation score 0.3 is below loop.mutation.min_score 0.6 (T8)", self.rounds()[0])

    def test_score_regex(self):
        self.begin("loop.mutation.cmd=echo mutation score: 1.0; echo Score=40%",
                   "loop.mutation.score_regex=^Score=([0-9.]+)(%)$")
        self.scenario("red", [self.red()])
        self.scenario("green", [green(), {"hang": True}])
        self.drive(11)
        self.assertIn("mutation score 0.4 is below loop.mutation.min_score 0.6 (T8)", self.rounds()[0])


class Issue85MutationStreams(Tdd):
    def _fails_at_0_3(self, cmd):
        self.begin(f"loop.mutation.cmd={cmd}")
        self.scenario("red", [self.red()])
        self.scenario("green", [green(), {"hang": True}])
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
        self.scenario("green", [green(), {"hang": True}])
        self.drive(11)
        self.assertIn("mutation score 0.4 is below loop.mutation.min_score 0.6 (T8)", self.rounds()[0])


class Markers(Tdd):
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
        self.scenario("green", [green()])
        self.scenario("review", [review("pass")])
        self.scenario("acceptance", [{"out": result(MET)}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertIn("acceptance", self.roles())
        self.assertTrue(all(u[3] == "ok" for u in self.units()), self.units())
        markers = set(json.loads(read_file(os.path.join(self.state_dir, "loops", "L1", "markers.json"))))
        for m in ("__init__.py", "conftest.py", "tests/__init__.py", "tests/conftest.py"):
            self.assertNotIn(m, markers)
        self.assertIn("tests/test_k2.py", markers)
        self.assertTrue(os.path.isfile(os.path.join(wt, ".venv", "lib", "pkg-1.0.dist-info", "RECORD")))

    def test_basename_of_a_visible_file_is_no_marker(self):
        markers = tdd.loop_marker_set({"tests/hidden/test_k1.py": "", "tests/test_k2.py": ""}, [],
                                      names={"test_k1.py"})
        self.assertNotIn("test_k1.py", markers)
        self.assertIn("tests/hidden/test_k1.py", markers)
        self.assertIn("test_k2.py", markers)


class Canary(Tdd):
    def test_hidden_only_red_with_a_suite_restricted_to_tests(self):
        hidden = [dict(t, hidden=True) for t in TESTS]
        self.begin(suite=f"{sys.executable} {self.runner} tests --junit {{junit}}")
        step = self.red(tests=hidden)
        del step["write"]["tests/test_k1.py"]
        step["write"][os.path.join(self.hidden, "tests", "test_k1.py")] = VISIBLE
        self.scenario("red", [step])
        self.scenario("green", [green()])
        self.scenario("review", [{"hang": True}])
        self.drive(11)
        self.assertEqual(self.roles()[-2:], ["verify", "review"])
        self.assertEqual(self.rounds(), [])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='tampered'"), [(0,)])
        [suite] = [b for b in self.calls("bwrap") if "visible.xml" in b["command"][-1]]
        self.assertTrue(suite["command"][-1].startswith(f"{sys.executable} {self.runner} tests --junit"))


class RoundCache(Tdd):
    def test_every_round_cache_is_deleted_when_collected(self):
        self.begin()
        self.scenario("red", [self.red()])
        self.scenario("green", [green()])
        rv = review("pass")
        rv["sh"] = f'mkdir -p "$TMPDIR" && printf %s {I} > "$TMPDIR/probe" && echo "-k {I}"'
        self.scenario("review", [rv])
        self.scenario("acceptance", [{"out": result(MET)}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertIn("acceptance", self.roles())
        self.assertTrue(all(u[3] == "ok" for u in self.units()), self.units())
        rounds = [u[0] for u in self.units() if u[1] == "round"]
        cache = os.path.join(self.cache_root(), "L1")
        for seq in rounds:
            self.assertFalse(os.path.exists(os.path.join(cache, f"u{seq}")), f"u{seq}")


class LeakFilter(Tdd):
    def test_v_t11(self):
        self.begin()
        claim = {"kind": "issue", "target": "project", "title": "t", "body": f"see {I}", "evidence": "e"}
        self.scenario("red", [self.red(claims=[claim], notes=[{"section": "Open questions", "text": f"is {I} ok"},
                                                              {"section": "Open questions", "text": "q1"}])])
        self.scenario("green", [green(notes=[{"section": "Ruled out", "text": M}])])
        quote = {"id": "F1", "blocks": True, "proof": {"path": "src/calc.py", "line": 1, "quote": "def"},
                 "criterion": "K2", "text": f"the hidden test says {M}"}
        item5 = {"item": 5, "ok": True, "proof": f"{I} passed"}
        ok = review("pass")
        ok["out"]["structured_output"]["gaming_check"] = [item5, {"item": 1, "ok": True, "proof": "none"}]
        self.scenario("review", [review("block", quote), ok])
        bad = dict(MET, evidence=f"{I} passed")
        self.scenario("acceptance", [{"out": result(bad)}, {"out": result(MET)}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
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
        [rv] = [json.loads(read_file(os.path.join(d, "out.json"))) for (d,) in
                self.sql("SELECT dir FROM loop_units WHERE role='review' AND outcome='ok'")]
        self.assertEqual([g["item"] for g in rv["structured_output"]["gaming_check"]], [1])
        red_out = json.loads(read_file(os.path.join(self.udir(1, 4), "out.json")))["structured_output"]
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
        cls.ork = load_ork()

    def check(self, role, res, markers=(I, M)):
        ctx = {"criteria": ["K1", "K2"], "open_blockers": ["F1"], "tdd": True, "test_ids": [], "markers": set(markers)}
        return self.ork.validate_result(role, res, ctx)

    def test_roles(self):
        rv = {"status": "done", "verdict": "pass", "findings": [], "gaming_check": [
            {"item": 5, "ok": True, "proof": f"{I} failed twice"}]}
        self.assertEqual(self.check("review", rv), [])
        rv["gaming_check"].append({"item": 6, "ok": False, "proof": f"weak: {M}"})
        [e] = self.check("review", rv)
        self.assertTrue(e.startswith("$.gaming_check[1].proof: names hidden-test information"), e)
        self.assertEqual([x for x in (I, M) if x in e], [])
        judge = {"status": "done", "rulings": [{"finding_id": "F1", "ruling": "upheld", "reason": f"x {I}"}]}
        self.assertEqual([e.split(":")[0] for e in self.check("judge", judge)], ["$.rulings[0].reason"])
        self.assertEqual(self.check("judge", judge, markers=()), [])
        green = {"status": "done", "summary": f"x {I}", "disputes": []}
        self.assertEqual(self.check("green", green), [])


SHOWN = "print(calc.mul(7, 6))"
CMD = f'python3 -c "import calc; {SHOWN}"'
HIDDEN437 = f"def test_mul_hidden():\n    import calc\n    from calc import mul\n    {SHOWN}\n    {M}\n"
FILES437 = {"tests/test_k2.py": HIDDEN437}


class Issue437PublicLines(Tdd):
    """A hidden line that the title, brief, ACCEPT or contract already shows is no leak marker (#437)."""

    def loop437(self, how, *quotes):
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=[K1, dict(K2, how=how)]))}])
        self.begin()
        self.scenario("red", [self.red(hidden=HIDDEN437)])
        self.scenario("green", [green()])
        self.scenario("review", [review("pass", coverage=[{"criterion": "K1", "manual": "m"},
                                                         {"criterion": "K2", "manual": q}]) for q in quotes])
        self.scenario("acceptance", [{"out": result(MET)}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        return set(json.loads(read_file(os.path.join(self.state_dir, "loops", "L1", "markers.json"))))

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
            return tdd.public_texts(c, c.execute("SELECT * FROM loops WHERE id=1").fetchone())
        finally:
            c.close()

    def test_marker_set_leaves_out_a_shown_line(self):
        shown = guards.marker_set(FILES437, [], visible=[f"run `{CMD.replace('(7, 6)', '( 7,6 )')}` and see 42"])
        self.assertNotIn(SHOWN, shown)
        self.assertIn(M, shown)
        self.assertLessEqual({SHOWN, M}, guards.marker_set(FILES437, []))

    def test_a_longer_word_keeps_the_marker(self):
        self.assertIn(SHOWN, guards.marker_set(FILES437, [], visible=[f"x{SHOWN}"]))

    def test_each_text_is_looked_at_by_itself(self):
        self.assertIn(SHOWN, guards.marker_set(FILES437, [], visible=["print(calc.mul(", "7, 6))"]))

    def test_ids_names_and_paths_stay_markers(self):
        text = f"{SHOWN} {I} test_mul_hidden tests/test_k2.py"
        markers = guards.marker_set(FILES437, [I], visible=[text])
        self.assertNotIn(SHOWN, markers)
        self.assertLessEqual({I, "test_mul_hidden", "tests/test_k2.py", "test_k2.py"}, markers)

    def test_loop_marker_set_passes_visible_on(self):
        markers = tdd.loop_marker_set(FILES437, [I], visible=[CMD])
        self.assertNotIn(SHOWN, markers)
        self.assertIn(M, markers)

    def test_a_command_the_contract_names_may_be_quoted(self):
        markers = self.loop437(f"run {CMD}", f"ran {CMD}: 42")
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE outcome='invalid'"), [(0,)])
        self.assertNotIn(SHOWN, markers)
        self.assertIn(M, markers)

    def test_another_hidden_line_stays_refused(self):
        markers = self.loop437(f"run {CMD}", f"saw {M}", f"saw {M}")
        self.parked_invalid()
        self.assertIn(M, markers)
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
                self.assertNotIn(SHOWN, tdd.loop_marker_set(FILES437, [I], visible=texts))

    def test_dossier_text_is_not_public(self):
        self.start(1)
        self.sql("INSERT INTO dossier(loop, section, author, text, external, ts) VALUES(1,'Decisions','user',?,0,0)",
                 f"run {CMD}")
        texts = self.public()
        self.assertEqual([t for t in texts if SHOWN in t], [])
        self.assertIn(SHOWN, tdd.loop_marker_set(FILES437, [I], visible=texts))


CASE256 = "<testcase classname=\"t\" name=\"%s\"%s"
SKIP256 = "><skipped/></testcase>"
BASE256 = "<testsuite>" + CASE256 % ("a", "/>") + CASE256 % ("s", SKIP256) + "</testsuite>"
TODO256 = "def test_todo():\n    from calc import sub\n    assert sub(3, 1) == 2\n"


class Issue256SkippedBaseline(Tdd):
    def verify_detail(self):
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-%'")
        return detail

    def run_verify(self, after):
        suite = ("if grep -qs 'def add' src/calc.py; then printf '%s' > {junit}; else printf '%s' > {junit}; fi"
                 % (after, BASE256))
        self.begin("loop.tdd=off", suite=suite)
        self.scenario("green", [green(), {"hang": True}])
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
        run("git", "-C", self.repo, "add", "tests")
        run("git", "-C", self.repo, "commit", "-qm", "todo")
        self.begin()
        step = self.red(tests=TESTS + [{"id": "tests.test_todo.test_todo", "path": "tests/test_todo.py",
                                        "criterion": "K1", "hidden": False, "kind": "example"}])
        step["write"]["tests/test_todo.py"] = TODO256
        self.scenario("red", [step])
        self.scenario("green", [green(), {"hang": True}])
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
