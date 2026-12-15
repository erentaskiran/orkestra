#!/usr/bin/env python3
"""Tests for references/loop-schemas/*.json as the claude CLI takes them (`--json-schema` rejects an empty `enum`)
and for a `cmd` criterion whose `how` has no backticked command (D10: it is not run, and the proofs step says so).
Run: python3 -I tests/test_loop_schemas.py -v"""
import glob, json, os, re, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_loop import result
from test_loop_flow import CONTRACT, K1, MET, Flow, green, review

SCHEMAS = sorted(glob.glob(os.path.join(os.path.dirname(HERE), "references", "loop-schemas", "*.json")))


def empty_enums(node, path="$"):
    """JSONPaths of every `enum` with no values in a schema, at any depth."""
    if isinstance(node, dict):
        if node.get("enum") == []:
            yield path
        for k, v in node.items():
            yield from empty_enums(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from empty_enums(v, f"{path}[{i}]")


class NoEmptyEnum(unittest.TestCase):
    def test_schemas_found(self):
        self.assertIn("acceptance.json", [os.path.basename(p) for p in SCHEMAS])

    def test_no_schema_has_an_empty_enum(self):
        for path in SCHEMAS:
            with self.subTest(schema=os.path.basename(path)):
                with open(path) as f:
                    self.assertEqual(list(empty_enums(json.load(f))), [])

    def test_guard_sees_a_nested_empty_enum(self):
        schema = {"properties": {"notes": {"items": {"properties": {"section": {"enum": []}}}}}}
        self.assertEqual(list(empty_enums(schema)), ["$.properties.notes.items.properties.section"])


class BareCmdCriterion(Flow):
    def test_cmd_without_backticks_is_reported(self):
        bare = dict(K1, id="K3", how="run cat src/x.py and see x")
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=CONTRACT["criteria"] + [bare]))}])
        self.started()
        self.scenario("green", [green(1)])
        self.scenario("review", [review("pass", coverage=[{"criterion": k, "manual": "m"}
                                                          for k in ("K1", "K2", "K3")])])
        self.scenario("acceptance", [{"out": result(dict(MET, per_criterion=MET["per_criterion"] + [
            {"id": "K3", "result": "met", "evidence": "e"}]))}])
        self.scenario("distill", [{"hang": True}])
        self.drive(13)
        self.assertIn("acceptance", self.roles())
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='cmd-not-run'"),
                         [("L1", "u9 K3: proof cmd but `how` has no backticked command; not run, counts as "
                                 "manual (D10)")])
        self.assertEqual([b["command"][-1] for b in self.calls("bwrap") if "src/x.py" in b["command"][-1]],
                         ["cat src/x.py"])


def crit221(how, proof="cmd", text="x is set"):
    return {"id": "K3", "text": text, "proof": proof, "how": how, "generatable": False}


def base_error(i, branch, span):
    return (f"$.criteria[{i}].how: K3 names the base branch {branch} in `{span}`, which in the round's worktree "
            "can be a stale local branch: if the criterion only checks which files the change touches, drop it "
            "(ork checks file scope); otherwise write {base} instead (ork replaces it with the base commit) (#221)")


def land_error(i):
    return (f"$.criteria[{i}]: K3 is about commit or PR text, which ork writes at land time and no round can "
            "check (contract rule 4): drop it; a criterion about code that writes such text is proved by a test "
            "(#221)")


class Issue221ContractBase(Flow):
    SPANS = ("git diff --name-only loop-fixes...HEAD", "git diff origin/loop-fixes", "git diff HEAD...loop-fixes",
             "git merge-base loop-fixes HEAD", "git show loop-fixes:src/x.py", "git diff loop-fixes^",
             "git -C . diff --stat refs/heads/loop-fixes", "cd . && git diff refs/remotes/origin/loop-fixes",
             "/usr/bin/git rev-parse loop-fixes@{upstream}", "git log HEAD..origin/loop-fixes",
             "git diff --exit-code $(git merge-base HEAD loop-fixes) -- src",
             "sh -c 'git diff --name-only origin/loop-fixes | sort'")
    LAND = (("the PR body says Fixes #1", "read the PR body", "manual"),
            ("no credit lines", "run `git log -1 --format=%B`, expect no credit trailer in the commit message",
             "cmd"),
            ("the PR/commit text says Fixes #190", "read it", "manual"),
            ("the pull request title starts with #1", "look", "manual"),
            ("land_body ends the PR body with Fixes #<n>",
             "run `python3 -I tests/test_ork.py Issue286FixesLine`, expect OK", "cmd"))

    def errs(self, k, branch="loop-fixes", **ctx):
        from orkloop import prompt
        return prompt.validate_result("contract", dict(CONTRACT, criteria=CONTRACT["criteria"] + [k]),
                                      dict({"criteria": [], "tdd": False, "base_branch": branch}, **ctx))

    def test_base_branch_named(self):
        for span in self.SPANS:
            for proof in ("cmd", "manual"):
                with self.subTest(span=span, proof=proof):
                    self.assertEqual(self.errs(crit221(f"run `{span}`, expect src/x.py", proof)),
                                     [base_error(2, "loop-fixes", span)])
        with self.subTest("second span"):
            how = "run `cat src/x.py`, then `git diff main...HEAD`"
            self.assertEqual(self.errs(crit221(how), "main"), [base_error(2, "main", "git diff main...HEAD")])

    def test_valid_commands(self):
        for how, proof, branch in (
                ("run `git diff --name-only {base}...HEAD`", "cmd", "loop-fixes"),
                ("run `git show {base}:src/x.py`", "manual", "loop-fixes"),
                ("run `python3 -I tests/test_main.py`", "cmd", "main"),
                ("run `grep -n main src/x.py`", "cmd", "main"),
                ("run `git grep -n 'def main' src`", "cmd", "main"),
                ("run `git diff --name-only -- main`", "cmd", "main"),
                ("run `git diff main.py`", "cmd", "main"),
                ("run `git grep -n main scripts`", "cmd", "main"),
                ("run `git ls-files | grep main`", "cmd", "main"),
                ("run `git diff main HEAD`", "cmd", "main"),
                ("run `git diff loop-fixes-old`", "cmd", "loop-fixes"),
                ("run git diff main...HEAD", "cmd", "main"),
                ("a test runs `git diff main...HEAD` in its fixture", "test", "main"),
                ("`git diff main...HEAD`", "output", "main"),
                ("run `git diff main...HEAD`", "cmd", "")):
            with self.subTest(how=how, proof=proof, branch=branch):
                self.assertEqual(self.errs(crit221(how, proof), branch), [])

    def test_names_branch_never_raises(self):
        from orkloop import prompt
        for span in ("git diff main HEAD", "git diff 'main", "sh -c 'sh -c \"git diff main\"'", "git diff main\x0bHEAD",
                     "git diff main HEAD", "", " ", "\x0b", "'", "git", "git -C", "$(", "))((", ";", "git diff ;"):
            with self.subTest(span=span):
                self.assertIsInstance(prompt.names_branch(span, "main"), bool)
                self.assertIs(prompt.names_branch(span, ""), False)
        self.assertIs(prompt.names_branch("git diff main...HEAD", "main"), True)
        self.assertIs(prompt.names_branch("sh -c 'sh -c \"git diff main\"'", "main"), False)

    def test_commit_or_pr_text(self):
        for text, how, proof in self.LAND:
            with self.subTest(text=text, proof=proof):
                self.assertEqual(self.errs(crit221(how, proof, text)), [land_error(2)])
        for text, how, proof in (
                ("the code that writes the PR body adds Fixes #<n>", "a test calls the PR body builder", "test"),
                ("land prints the PR title", "the output names the PR title", "output"),
                ("x is set", "read src/x.py", "manual"),
                ("land opens the PR", "read cmd_land: it calls `gh pr create --body body`", "manual"),
                ("the commit step stages src/x.py", "run `git show --stat HEAD`", "cmd")):
            with self.subTest(text=text, proof=proof):
                self.assertEqual(self.errs(crit221(how, proof, text)), [])

    def test_both_rules(self):
        k = crit221("run `git log loop-fixes..HEAD` and read the commit message", "manual", "no credit lines")
        self.assertEqual(self.errs(k), [base_error(2, "loop-fixes", "git log loop-fixes..HEAD"), land_error(2)])

    def test_without_base_branch(self):
        from orkloop import prompt
        base = dict(CONTRACT, criteria=CONTRACT["criteria"] + [crit221("run `git diff --name-only loop-fixes...HEAD`")])
        self.assertEqual(prompt.validate_result("contract", base, {"criteria": [], "tdd": False}), [])
        text, how, proof = self.LAND[0]
        land = dict(CONTRACT, criteria=CONTRACT["criteria"] + [crit221(how, proof, text)])
        self.assertEqual(prompt.validate_result("contract", land, {"criteria": [], "tdd": False}), [land_error(2)])

    def test_interface(self):
        from orkloop import prompt
        self.assertIs(prompt.names_branch("git diff main...HEAD", "main"), True)
        self.assertIs(prompt.land_text({"proof": "manual", "text": "the PR body says Fixes #1", "how": "x"}), True)
        self.assertIs(prompt.land_text({"proof": "test", "text": "the PR body says Fixes #1", "how": "x"}), False)
        self.assertEqual(prompt.contract_errors(dict(CONTRACT), "main"), [])
        self.assertIn("base_branch", prompt.validate_result.__doc__)

    def test_role_text(self):
        from orkloop import prompt
        text = " ".join(prompt.role_text("contract").split("\n## contract\n", 1)[1].split())
        for sentence in ("When a command needs the base commit, write `{base}`",
                         "A `cmd` or `manual` criterion whose command names the base branch makes the contract "
                         "invalid.",
                         "A criterion about code or files that produce or contain commit or PR text takes proof "
                         "`test` or `output`."):
            self.assertIn(sentence, text)

    def test_base_placeholder_is_filled_in_at_use_time(self):
        import sqlite3
        from orkloop import units
        bad = dict(K1, id="K3", text="only src/x.py changes",
                   how="run `git diff --name-only main...HEAD`, expect src/x.py")
        good = dict(bad, how="run `git diff --name-only {base}...HEAD | xargs -I{} echo {}`, expect src/x.py")
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=CONTRACT["criteria"] + [bad]))},
                                   {"out": result(dict(CONTRACT, criteria=CONTRACT["criteria"] + [good]))}])
        base = self.started()[2]
        cmd = f"git diff --name-only {base}...HEAD | xargs -I{{}} echo {{}}"
        self.scenario("green", [green(1)])
        self.scenario("review", [review("pass", coverage=[{"criterion": k, "manual": "m"}
                                                          for k in ("K1", "K2", "K3")])])
        self.scenario("acceptance", [{"out": result(dict(MET, per_criterion=MET["per_criterion"] + [
            {"id": "K3", "result": "met", "evidence": "e"}]))}])
        self.scenario("distill", [{"hang": True}])
        self.drive(13)
        self.assertEqual(self.sql("SELECT outcome, error FROM loop_units WHERE role='contract' ORDER BY seq"),
                         [("invalid", base_error(2, "main", "git diff --name-only main...HEAD")), ("ok", None)])
        self.assertIn(base_error(2, "main", "git diff --name-only main...HEAD"),
                      self.prompts("contract")[1].split("## VALIDATION ERRORS (L4)", 1)[1])
        self.assertIn("acceptance", self.roles())
        commands = [b["command"][-1] for b in self.calls("bwrap")]
        self.assertIn(cmd, commands)
        self.assertFalse([x for x in commands if "{base}" in x])
        section = lambda p: p.split("## CONTRACT", 1)[1].split("\n## ", 1)[0]
        acceptance, review_prompt = self.prompts("acceptance")[0], self.prompts("review")[0]
        self.assertIn(f"(how: run `{cmd}`, expect src/x.py)", acceptance)
        self.assertIn(f"K3 $ {cmd}", acceptance)
        self.assertNotIn("{base}", section(acceptance))
        self.assertNotIn("{base}", section(review_prompt))
        self.assertIn(f"`{cmd}`", review_prompt)
        db = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        db.row_factory = sqlite3.Row
        try:
            self.assertEqual(units.loop_contract(db, 1)["criteria"][2]["how"], good["how"])
        finally:
            db.close()
        self.assertIn(good["how"], "\n".join(t for (t,) in self.sql("SELECT text FROM dossier WHERE section='Contract'")))


class Issue339RoleTests(unittest.TestCase):
    """#339: rounds run only the tests their work concerns; ork runs the job's suite."""
    RULE = ("**Run only the tests your work concerns**, by file, class or test name. Never run the job's whole suite; "
            "ork runs it. Run test commands one after another.")
    MORE = {"contract": " No criterion's command is the job's suite or runs all test files; ork's verify proves that. "
                        "Do not write that as a `manual` criterion either.",
            "red": "", "green": "", "review": "",
            "acceptance": " A criterion that the job's suite or all tests pass is ork's: this round starts only after "
                          "ork's verify passed. Judge it `met` with evidence `ork's verify passed`, unless a test you "
                          "ran fails, and never answer `cannot tell` for it."}

    def items(self, role):
        """The numbered items of the role's own section, without their numbers, whitespace joined."""
        from orkloop import prompt
        text = prompt.role_text(role)
        section = text[text.index(f"\n## {role}\n"):]
        return [" ".join(x.split()) for x in re.split(r"\n\d+\. ", section)[1:]]

    def test_rule_stands_before_status_word_for_word(self):
        for role, more in self.MORE.items():
            with self.subTest(role=role):
                items = self.items(role)
                [status] = [i for i, x in enumerate(items) if x.startswith("Status:")]
                self.assertEqual(items[status - 1], self.RULE + more)

    def test_no_other_section_has_the_rule(self):
        from orkloop import prompt
        for role in ("judge", "claim-verify", "distill"):
            with self.subTest(role=role):
                self.assertNotIn("Run only the tests", prompt.role_text(role))
        for role in self.MORE:
            with self.subTest(role=role):
                self.assertEqual(prompt.role_text(role).count("Run only the tests"), 1)


if __name__ == "__main__":
    unittest.main()
