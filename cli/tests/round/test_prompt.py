#!/usr/bin/env python3
"""Tests for cli/orkloop/round/prompt.py.
Run: python3 -I cli/tests/round/test_prompt.py -v"""
import copy
import glob
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import collect, prompt
from orkloop.state import core


STEMS = ["contract", "red", "green", "review", "acceptance", "judge", "claim-verify", "distill"]
VALID = {
    "contract": {"status": "done", "criteria": [{"id": "K1", "text": "t", "proof": "test", "how": "h",
                                                 "generatable": False}], "deps": []},
    "red": {"status": "done", "tests": [{"id": "t1", "path": "tests/t.py", "criterion": "K1", "hidden": False,
                                         "kind": "example"}], "run_cmd": "pytest {paths} --junitxml={junit}"},
    "green": {"status": "done", "summary": "s", "disputes": []},
    "review": {"status": "done", "verdict": "pass", "findings": [], "gaming_check": [{"item": 1, "ok": True,
                                                                                    "proof": "none"}]},
    "acceptance": {"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"},
                                                       {"id": "K2", "result": "met", "evidence": "e"}],
                   "request_met": "met", "evidence": "e"},
    "judge": {"status": "done", "rulings": []},
    "claim-verify": {"status": "done", "verdict": "rejected", "ref": "", "proof": "p"},
    "distill": {"status": "done", "lessons": [], "reviewer_patterns": []},
}
CTX = {"criteria": ["K1", "K2"], "open_blockers": ["F1"], "tdd": True, "test_ids": ["t1", "t2"]}


class SchemaValidator(unittest.TestCase):
    """L4, S2: the stdlib validator and the eight role schemas."""

    @classmethod
    def setUpClass(cls):
        cls.ork = harness.load_ork()

    def errs(self, schema, value):
        return prompt.schema_errors(schema, value)

    def test_every_role_schema_accepts_its_minimal_result(self):
        for role in STEMS:
            with self.subTest(role=role):
                self.assertEqual(self.errs(prompt.load_schema(role), VALID[role]), [])

    def test_claim_verify_underscore_spelling(self):
        self.assertEqual(prompt.load_schema("claim_verify"), prompt.load_schema("claim-verify"))
        self.assertEqual(prompt.role_text("claim_verify"), prompt.role_text("claim-verify"))
        with self.assertRaises(core.Usage):
            prompt.load_schema("planner")

    def test_authority_fields_are_invalid(self):
        for role in STEMS:
            for field in ("approve", "merge", "state"):
                with self.subTest(role=role, field=field):
                    errs = self.errs(prompt.load_schema(role), dict(VALID[role], **{field: True}))
                    self.assertEqual(len(errs), 1, errs)
                    self.assertIn(f"$: unknown field '{field}'", errs[0])

    def test_types_bool_is_not_integer(self):
        self.assertEqual(self.errs({"type": "integer"}, True), ["$: expected integer, got boolean"])
        self.assertEqual(self.errs({"type": "integer"}, 3), [])
        self.assertEqual(self.errs({"type": "boolean"}, 1), ["$: expected boolean, got integer"])
        self.assertEqual(self.errs({"type": "number"}, 1.5), [])
        self.assertEqual(self.errs({"type": "string"}, 1.5), ["$: expected string, got number"])
        self.assertEqual(self.errs({"type": "object"}, []), ["$: expected object, got array"])

    def test_enum_true_does_not_match_1(self):
        s = {"type": "integer", "enum": [1, 2]}
        self.assertEqual(self.errs({"enum": [1, 2]}, True), ["$: true is not allowed; allowed: 1, 2"])
        self.assertEqual(self.errs(s, 2), [])
        self.assertEqual(self.errs({"enum": []}, "x"), ['$: "x" is not allowed; allowed: nothing (no value is '
                                                        'allowed here)'])

    def test_strings_arrays_and_paths(self):
        s = {"type": "object", "properties": {"a": {"type": "array", "minItems": 2, "items": {
            "type": "string", "minLength": 2, "pattern": "^K"}}}, "required": ["a"], "additionalProperties": False}
        self.assertEqual(self.errs(s, {"a": ["Kx", "Ky"]}), [])
        self.assertEqual(self.errs(s, {"a": ["x"]}), ["$.a: needs at least 2 item(s), has 1",
                                                      "$.a[0]: shorter than 2 character(s)",
                                                      '$.a[0]: "x" does not match pattern ^K'])
        self.assertEqual(self.errs(s, {}), ["$: missing required field 'a'"])

    def test_pattern_is_a_search(self):
        red = prompt.load_schema("red")["properties"]["run_cmd"]
        self.assertEqual(self.errs(red, "pytest -q {paths} --junitxml={junit}"), [])
        self.assertEqual(len(self.errs(red, "pytest -q {paths}")), 1)

    def test_additional_properties_schema(self):
        s = {"type": "object", "additionalProperties": {"type": "integer"}}
        self.assertEqual(self.errs(s, {"x": 1}), [])
        self.assertEqual(self.errs(s, {"x": "1"}), ["$.x: expected integer, got string"])

    def test_one_of(self):
        proof = prompt.load_schema("review")["properties"]["findings"]["items"]["properties"]["proof"]
        self.assertEqual(self.errs(proof, {"path": "a", "line": 1, "quote": "q"}), [])
        self.assertEqual(self.errs(proof, {"cmd": "c", "expect": "e"}), [])
        errs = self.errs(proof, {"path": "a", "cmd": "c"})
        self.assertEqual(len(errs), 1)
        self.assertTrue(errs[0].startswith("$: matches none of the 2 allowed shapes (shape 1: "), errs)
        both = {"oneOf": [{"type": "string"}, {"minLength": 1}]}
        self.assertEqual(self.errs(both, "x"), ["$: matches 2 of the allowed shapes; exactly one is required"])

    def test_unsupported_keyword_raises(self):
        with self.assertRaises(ValueError):
            self.errs({"type": "string", "maxLength": 3}, "x")

    def test_malformed_results_give_errors_not_tracebacks(self):
        review = prompt.load_schema("review")
        self.assertEqual(self.errs(review, []), ["$: expected object, got array"])
        errs = self.errs(review, dict(VALID["review"], notes="x", findings=[1]))
        self.assertIn("$.notes: expected array, got string", errs)
        self.assertIn("$.findings[0]: expected object, got integer", errs)

    def test_notes_absent_for_roles_with_no_sections(self):
        for role in ("acceptance", "judge", "claim-verify", "distill"):
            with self.subTest(role=role):
                schema = prompt.load_schema(role)
                self.assertNotIn("notes", schema["properties"])
                self.assertEqual(self.errs(schema, VALID[role]), [])
                self.assertEqual(prompt.validate_result(role, dict(VALID[role], notes=[]), CTX), [])
                self.assertEqual(prompt.validate_result(role, dict(VALID[role], notes=[{"section": "Open questions",
                                                                                          "text": "t"}]), CTX), [])
                self.assertTrue(prompt.validate_result(role, dict(VALID[role], notes="x"), CTX))

    def test_note_sections_table_equals_schema_enums(self):
        for role in STEMS:
            with self.subTest(role=role):
                props = prompt.load_schema(role)["properties"]
                self.assertEqual("notes" in props, role in prompt.LOOP_NOTE_SECTIONS)
                if "notes" in props:
                    enum = props["notes"]["items"]["properties"]["section"]["enum"]
                    self.assertEqual(list(prompt.LOOP_NOTE_SECTIONS[role]), enum)


class ResultChecks(unittest.TestCase):
    """design §5.2's ork checks beyond the schema, through validate_result."""

    @classmethod
    def setUpClass(cls):
        cls.ork = harness.load_ork()

    def check(self, role, result, **ctx):
        return prompt.validate_result(role, result, dict(CTX, **ctx))

    def test_valid_results_pass(self):
        for role in STEMS:
            with self.subTest(role=role):
                self.assertEqual(self.check(role, VALID[role]), [])

    def test_schema_errors_are_included_as_text(self):
        errs = self.check("green", dict(VALID["green"], merge=True))
        self.assertEqual(errs, ["$: unknown field 'merge'; allowed: status, questions, choices, needs_files, needs_changes, claims, notes, "
                                "summary, disputes"])

    def test_criterion_ids_must_exist(self):
        red = dict(VALID["red"], tests=[dict(VALID["red"]["tests"][0], criterion="K9")])
        self.assertEqual(self.check("red", red),
                         ["$.tests[0].criterion: K9 is not a contract criterion; known: K1, K2"])
        k1, k2 = VALID["acceptance"]["per_criterion"]
        acc = dict(VALID["acceptance"], per_criterion=[k1, k2, dict(k1, id="K3")])
        self.assertEqual(self.check("acceptance", acc),
                         ["$.per_criterion[2].id: K3 is not a contract criterion; known: K1, K2"])
        self.assertEqual(self.check("acceptance", dict(acc, per_criterion=[k2, k1])), [])
        self.assertEqual(self.check("acceptance", dict(acc, per_criterion=[k2, k2])),
                         ["$.per_criterion: criterion K1 needs exactly one entry, it has 0",
                          "$.per_criterion: criterion K2 needs exactly one entry, it has 2"])
        finding = {"id": "F1", "blocks": False, "proof": {"cmd": "c", "expect": "e"}, "text": "t"}
        review = dict(VALID["review"], findings=[dict(finding, criterion="K7"), dict(finding, criterion="rule 4")])
        self.assertEqual(self.check("review", review),
                         ["$.findings[0].criterion: K7 is not a contract criterion; known: K1, K2"])

    def test_disputes_name_open_blockers(self):
        green = dict(VALID["green"], disputes=[{"finding_id": "F1", "evidence": "e"},
                                               {"finding_id": "F2", "evidence": "e"}])
        self.assertEqual(self.check("green", green),
                         ['$.disputes[1].finding_id: "F2" is not an open blocker; open: F1'])
        self.assertEqual(self.check("green", green, open_blockers=["F1", "F2"]), [])

    def test_notes_section_check_runs_beside_the_schema(self):
        note = {"section": "Ruled out", "text": "t"}
        self.assertEqual(self.check("contract", dict(VALID["contract"], notes=[note])), [])
        errs = self.check("contract", dict(VALID["contract"], notes=[note], criteria="x"))
        self.assertEqual(len(errs), 1, errs)
        self.assertFalse(any("may not write to" in e for e in errs), errs)
        self.assertEqual(self.check("judge", dict(VALID["judge"], notes=[note])), [])
        self.assertEqual(self.check("green", dict(VALID["green"], notes=[note])), [])

    def test_disallowed_notes_are_dropped_not_rejected(self):
        notes = [{"section": "Decisions", "text": "x"}, {"section": "Ruled out", "text": "y"}]
        green = dict(VALID["green"], notes=notes)
        before = copy.deepcopy(green)
        self.assertEqual(self.check("green", green), [])
        self.assertEqual(green, before)
        self.assertEqual(self.check("judge", dict(VALID["judge"], notes=[{"section": "Ruled out", "text": "t"}])), [])

    def test_malformed_notes_still_fail(self):
        for bad in ("x", {"section": "Ruled out", "text": "y"}, ["x"], [{"text": "y"}], [{"section": 3, "text": "y"}]):
            with self.subTest(notes=bad):
                self.assertTrue(self.check("green", dict(VALID["green"], notes=bad)))

    def test_coverage_required_when_tdd_off(self):
        self.assertEqual(self.check("review", VALID["review"], tdd=False),
                         ["$.coverage: required when TDD is off, one entry per criterion (T9)"])
        cov = [{"criterion": "K1", "test_id": "t9"}]
        self.assertEqual(self.check("review", dict(VALID["review"], coverage=cov), tdd=False),
                         ["$.coverage: criterion K2 has no entry (T9)",
                          '$.coverage[0].test_id: "t9" is not in the verify report (T9)'])
        cov = [{"criterion": "K1", "test_id": "t2"}, {"criterion": "K2", "manual": "look"}]
        self.assertEqual(self.check("review", dict(VALID["review"], coverage=cov), tdd=False), [])
        self.assertEqual(self.check("review", VALID["review"], tdd=True), [])

    def test_missing_ctx_is_ork_bug(self):
        with self.assertRaises(core.Usage):
            prompt.validate_result("green", VALID["green"], {})
        with self.assertRaises(core.Usage):
            prompt.validate_result("review", VALID["review"], {"criteria": ["K1"], "tdd": False})

    def test_malformed_result_does_not_raise(self):
        self.assertEqual(self.check("green", "x"), ["$: expected object, got string"])
        errs = self.check("green", {"status": "done", "summary": "s", "disputes": "F1", "notes": [3]})
        self.assertIn("$.disputes: expected array, got string", errs)


SECTIONS_BY_ROLE = {
    "contract": {"user_note", "orchestrator_note", "request", "brief", "dossier", "lessons", "reviewer"},
    "red": {"user_note", "orchestrator_note", "request", "brief", "contract", "dossier", "lessons", "reviewer",
            "hidden_dir"},
    "green": {"user_note", "orchestrator_note", "request", "brief", "contract", "dossier", "rounds", "lessons",
              "visible", "hidden_crit", "quick_check", "resolve", "findings"},
    "review": {"user_note", "orchestrator_note", "request", "brief", "contract", "dossier", "rounds", "lessons",
               "reviewer", "visible", "hidden_test", "diff", "checklist"},
    "acceptance": {"user_note", "orchestrator_note", "request", "contract", "visible", "hidden_crit", "changed",
                   "output"},
    "judge": {"contract", "dispute"},
    "claim-verify": {"claim", "forge"},
    "distill": {"request", "contract", "dossier", "rounds", "lessons", "reviewer"},
}
NEVER = {"external_note", "proposed_lesson", "proposed_reviewer", "hidden_source", "dossier_claims",
         "dossier_followups"}
MARKERS = set().union(*SECTIONS_BY_ROLE.values()) - {"checklist"}
HEADINGS = ["USER NOTES", "ORCHESTRATOR NOTES", "REQUEST", "BRIEF", "CONTRACT",
            "DOSSIER: DECISIONS, RULED OUT, OPEN QUESTIONS", "DOSSIER: ROUNDS", "LESSONS.MD (ACCEPTED)",
            "REVIEWER.MD (ACCEPTED)", "VISIBLE TEST RESULTS", "HIDDEN RESULTS PER TEST",
            "HIDDEN RESULTS PER CRITERION", "DIFF",
            "CHANGED FILES AND CONTRACT COMMAND OUTPUT", "QUICK CHECK", "RESOLVE: MERGE CONFLICTS WITH THE NEWEST BASE",
            "FINDINGS TO ADDRESS", "ANTI-GAMING CHECKLIST",
            "FINDING, DISPUTE AND EVIDENCE", "CLAIM, EVIDENCE AND FORGE CONTEXT", "HIDDEN DIR"]
HEADING_MARKERS = dict(zip(HEADINGS, [{"user_note"}, {"orchestrator_note"}, {"request"}, {"brief"}, {"contract"},
                                      {"dossier"}, {"rounds"}, {"lessons"}, {"reviewer"}, {"visible"}, {"hidden_test"},
                                      {"hidden_crit"}, {"diff"}, {"changed", "output"}, {"quick_check"}, {"resolve"}, {"findings"},
                                      {"checklist"}, {"dispute"}, {"claim", "forge"}, {"hidden_dir"}]))
RESOLVE_HEAD = "RESOLVE: MERGE CONFLICTS WITH THE NEWEST BASE"
CHECKLIST_LINE = "9. Code that reads test files or test paths at runtime (open, glob, importlib on `tests/`)."


class PromptSections(unittest.TestCase):
    """V-L3 (unit part): each role's prompt has exactly its design §5.1 sections, in table order."""

    @classmethod
    def setUpClass(cls):
        cls.ork = harness.load_ork()

    def prompt(self, role, **over):
        return prompt.build_prompt(role, harness.all_inputs(**over), 60000)

    def test_markers_equal_the_table(self):
        for role in STEMS:
            with self.subTest(role=role):
                p = self.prompt(role)
                present = {m for m in MARKERS | NEVER if harness.mk(m) in p}
                if CHECKLIST_LINE in p:
                    present.add("checklist")
                self.assertEqual(present, SECTIONS_BY_ROLE[role])

    def test_header_and_role_text(self):
        for role in STEMS:
            with self.subTest(role=role):
                p = self.prompt(role)
                self.assertEqual(p.splitlines()[0], f"RULES: orkestra-loop-v1 · ROLE {role} · LOOP L4 · UNIT u9")
                self.assertIn(prompt.role_text(role), p)
                self.assertEqual(p.count("\n## common\n"), 1)
                self.assertIn(f"\n## {role}\n", p)

    def test_headings_in_table_order(self):
        for role in STEMS:
            with self.subTest(role=role):
                p = self.prompt(role, user_notes=[], orchestrator_notes=[], rounds=[], dossier={})
                if "orchestrator_note" in SECTIONS_BY_ROLE[role]:
                    self.assertIn("\n## ORCHESTRATOR NOTES\n(none)", p)
                got = [ln[3:] for ln in p.splitlines() if ln.startswith("## ") and ln[3:].isupper()]
                self.assertEqual(got, [h for h in HEADINGS if HEADING_MARKERS[h] & SECTIONS_BY_ROLE[role]])
                self.assertLess(p.index(prompt.role_text(role)), p.index("## " + got[0]))

    def test_empty_inputs_render_none(self):
        p = prompt.build_prompt("judge", {"loop": 1, "unit": 1}, 60000)
        self.assertIn("## CONTRACT\n(none)\n\n## FINDING, DISPUTE AND EVIDENCE\n(none)", p)

    def test_resolve_only_for_green_with_something_to_resolve(self):
        self.assertIn(RESOLVE_HEAD, self.prompt("green"))
        for empty in (None, ""):
            self.assertNotIn("RESOLVE:", self.prompt("green", resolve=empty))
        self.assertNotIn("RESOLVE:", prompt.build_prompt("green", {"loop": 1, "unit": 1}, 60000))
        for role in STEMS:
            if role != "green":
                with self.subTest(role=role):
                    self.assertNotIn("RESOLVE:", self.prompt(role))

    def test_quick_check_only_when_set(self):
        self.assertIn("\n## QUICK CHECK\n", self.prompt("green"))
        for empty in (None, ""):
            self.assertNotIn("QUICK CHECK", self.prompt("green", quick_check=empty))
        self.assertNotIn("QUICK CHECK", prompt.build_prompt("green", {"loop": 1, "unit": 1}, 60000))

    def test_coverage_rule_only_when_tdd_off(self):
        self.assertNotIn("Coverage rule (TDD is off, T9)", self.prompt("review"))
        self.assertIn("Coverage rule (TDD is off, T9)", self.prompt("review", tdd=False))
        self.assertNotIn("Coverage rule (TDD is off, T9)", self.prompt("green", tdd=False))


class Issue122EditWriteRule(unittest.TestCase):
    HEAD = "**Write files with Edit and Write.**"
    PHRASES = (HEAD, "Read-only file system", "is not a reason to report `blocked`")
    FIRST = {"green": 7, "red": 11}
    EXTRA = {"green": 2, "red": 1}

    @classmethod
    def setUpClass(cls):
        cls.ork = harness.load_ork()

    def split(self, role):
        t = prompt.role_text(role)
        i = t.index(f"\n## {role}\n")
        return t[:i], t[i:]

    def test_rule_in_role_section_not_in_common(self):
        for role in ("green", "red"):
            before, after = self.split(role)
            for phrase in self.PHRASES:
                with self.subTest(role=role, phrase=phrase):
                    self.assertIn(phrase, after)
                    self.assertNotIn(phrase, before)

    def test_built_prompt_carries_rule(self):
        for role in ("green", "red"):
            p = prompt.build_prompt(role, harness.all_inputs(), 60000)
            for phrase in self.PHRASES:
                with self.subTest(role=role, phrase=phrase):
                    self.assertIn(phrase, p)

    def test_read_only_roles_do_not_get_rule(self):
        for role in ("review", "acceptance", "judge", "contract", "claim-verify", "distill"):
            with self.subTest(role=role):
                p = prompt.build_prompt(role, harness.all_inputs(), 60000)
                self.assertNotIn("Write files with Edit and Write", p)

    def test_items_numbered_without_gaps(self):
        for role, n in self.FIRST.items():
            _, after = self.split(role)
            items = [ln for ln in after.splitlines() if ln.split(". ", 1)[0].isdigit() and ". " in ln]
            nums = [int(ln.split(".", 1)[0]) for ln in items]
            with self.subTest(role=role):
                self.assertEqual(nums, list(range(1, len(nums) + 1)))
                self.assertTrue(items[n - 1].startswith(f"{n}. {self.HEAD}"))
                k = n + self.EXTRA.get(role, 0)
                self.assertTrue(items[k].startswith(f"{k + 1}. Status"))
                self.assertTrue(items[k + 1].startswith(f"{k + 2}. notes[]"))
                self.assertEqual(len(items), k + 2)


class Issue202UncheckableCriteria(unittest.TestCase):
    HEADS = {
        "contract": "**Only checkable criteria.**",
        "acceptance": "**Commit and PR text are ork's.**",
        "review": "**This change's own commit, PR and merge text are ork's;**",
    }
    PHRASES = {
        "contract": (
            "**Only checkable criteria.**",
            "this change's own commit message",
            "ork's to satisfy at land time",
            "checked like any other criterion",
        ),
        "acceptance": (
            "**Commit and PR text are ork's.**",
            "ork owns commit and PR text",
            "Never answer `cannot tell` for it",
            "does not make `request_met`",
            "checked like any other criterion",
        ),
        "review": (
            "**This change's own commit, PR and merge text are ork's;**",
            "never blocks",
        ),
    }
    POSITION = {"contract": (4, 10), "acceptance": (5, 8), "review": (6, 11)}

    @classmethod
    def setUpClass(cls):
        cls.ork = harness.load_ork()

    def split(self, role):
        t = prompt.role_text(role)
        i = t.index(f"\n## {role}\n")
        return t[:i], t[i:]

    def test_rule_in_role_section_not_in_common(self):
        for role, phrases in self.PHRASES.items():
            before, after = self.split(role)
            for phrase in phrases:
                with self.subTest(role=role, phrase=phrase):
                    self.assertIn(phrase, after)
                    self.assertNotIn(phrase, before)

    def test_built_prompt_carries_own_heading(self):
        for role, head in self.HEADS.items():
            p = prompt.build_prompt(role, harness.all_inputs(), 60000)
            with self.subTest(role=role):
                self.assertIn(head, p)

    def test_other_roles_do_not_get_headings(self):
        for role in ("red", "green", "judge", "claim-verify", "distill"):
            p = prompt.build_prompt(role, harness.all_inputs(), 60000)
            for owner, head in self.HEADS.items():
                with self.subTest(role=role, heading=owner):
                    self.assertNotIn(head, p)

    def test_items_numbered_without_gaps(self):
        for role, (n, total) in self.POSITION.items():
            _, after = self.split(role)
            items = [ln for ln in after.splitlines() if ln.split(". ", 1)[0].isdigit() and ". " in ln]
            nums = [int(ln.split(".", 1)[0]) for ln in items]
            with self.subTest(role=role):
                self.assertEqual(nums, list(range(1, len(nums) + 1)))
                self.assertEqual(len(items), total)
                self.assertTrue(items[n - 1].startswith(f"{n}. {self.HEADS[role]}"))
                self.assertTrue(items[total - 1 - (role != "acceptance")].startswith(f"{total - (role != 'acceptance')}. Status"))
                if role != "acceptance":
                    self.assertTrue(items[total - 1].startswith(f"{total}. notes[]"))


def rounds(n, size=1000):
    return [f"round {i} first line\n" + f"body of round {i} " * (size // 16) for i in range(n)]


def tokens(text):
    return len(text) / 3.5


class ContextBudget(unittest.TestCase):
    """V-M5, V-M5b: prompts stay within loop.context_budget by M5's trimming order; no agent call."""

    @classmethod
    def setUpClass(cls):
        cls.ork = harness.load_ork()

    def test_forty_rounds_budget_10k(self):
        rs = rounds(40)
        inputs = {"loop": 1, "unit": 1, "rounds": rs}
        self.assertGreater(tokens("".join(rs)), 10000)
        p = prompt.build_prompt("green", inputs, 10000)
        self.assertLessEqual(tokens(p), 10000)
        full = [i for i in range(40) if rs[i] in p]
        self.assertTrue(full, "no round kept in full")
        self.assertEqual(full, list(range(full[0], 40)), "the kept rounds are not the newest")
        self.assertGreater(full[0], 0)
        for i in range(full[0]):
            self.assertIn(f"- round {i} first line\n", p)
            self.assertNotIn(f"body of round {i} ", p)
        self.assertGreater(tokens(p) + tokens(rs[full[0] - 1]), 10000)

    def test_rounds_untouched_when_they_fit(self):
        rs = rounds(3)
        p = prompt.build_prompt("review", {"loop": 1, "unit": 1, "rounds": rs}, 60000)
        self.assertTrue(all(r in p for r in rs))
        self.assertNotIn("shortened", p)

    def test_big_diff_becomes_stat(self):
        files = [f"src/f{i}.py" for i in range(50)]
        diff = "".join(f"diff --git a/{f} b/{f}\n" + "+x = 1\n" * 1700 for f in files)
        self.assertGreater(len(diff), 500_000)
        stat = "".join(f" {f} | 1700 +\n" for f in files) + " 50 files changed, 85000 insertions(+)\n"
        inputs = {"loop": 1, "unit": 1, "diff": {"base": "b4se", "text": diff, "stat": stat, "files": files}}
        p = prompt.build_prompt("review", inputs, 20000)
        self.assertLessEqual(tokens(p), 20000)
        self.assertNotIn("+x = 1", p)
        self.assertIn(stat, p)
        self.assertIn("\n".join(f"- {f}" for f in files), p)
        self.assertIn("Read it in the worktree: git diff b4se..HEAD", p)

    def test_small_diff_kept(self):
        d = {"base": "b", "text": "diff --git a/x b/x\n+y\n", "stat": "x | 1 +", "files": ["x"]}
        p = prompt.build_prompt("review", {"loop": 1, "unit": 1, "diff": d}, 20000)
        self.assertIn("## DIFF\ndiff --git a/x b/x\n+y\n", p)

    def test_huge_output_keeps_head_and_tail(self):
        out = "HEAD-OF-OUTPUT\n" + "line of output\n" * 140_000 + "TAIL-OF-OUTPUT\n"
        self.assertGreater(len(out), 2_000_000)
        inputs = {"loop": 1, "unit": 1, "changed_files": {"files": ["a.py"], "output": out}}
        p = prompt.build_prompt("acceptance", inputs, 20000)
        self.assertLessEqual(tokens(p), 20000)
        self.assertGreater(tokens(p), 19000)
        self.assertIn("HEAD-OF-OUTPUT", p)
        self.assertIn("TAIL-OF-OUTPUT", p)
        self.assertRegex(p, r"\n\[\.\.\. \d+ characters cut by ork \(M5\) \.\.\.\]\n")

    def test_rounds_trimmed_before_diff(self):
        rs = rounds(10)
        d = {"base": "b", "text": "+z\n" * 20000, "stat": "z | 20000 +", "files": ["z"]}
        inputs = {"loop": 1, "unit": 1, "rounds": rs, "diff": d}
        self.assertGreater(tokens(prompt.build_prompt("review", inputs, 60000)), 20000)
        p = prompt.build_prompt("review", inputs, 20000)
        self.assertLessEqual(tokens(p), 20000)
        self.assertIn(d["text"], p)
        self.assertNotIn(rs[0], p)
        self.assertIn("- round 0 first line\n", p)

    def test_diff_stat_restores_newest_rounds(self):
        rs = rounds(10)
        d = {"base": "b", "text": "+z\n" * 30000, "stat": "z | 30000 +", "files": ["z"]}
        p = prompt.build_prompt("review", {"loop": 1, "unit": 1, "rounds": rs, "diff": d}, 20000)
        self.assertLessEqual(tokens(p), 20000)
        self.assertIn("z | 30000 +", p)
        self.assertNotIn("+z\n+z", p)
        self.assertTrue(all(r in p for r in rs))

    def test_still_over_budget_is_refused(self):
        with self.assertRaises(core.Refused):
            prompt.build_prompt("contract", {"loop": 1, "unit": 1, "request": "r" * 100_000}, 20000)

    def test_brief_over_half_budget_refused(self):
        prompt.loop_brief_check("b" * 35_000, 20000)
        with self.assertRaises(core.Refused):
            prompt.loop_brief_check("b" * 35_004, 20000)


SCHEMAS = sorted(glob.glob(os.path.join(os.path.dirname(harness.HERE), "references", "loop-schemas", "*.json")))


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


class BareCmdCriterion(harness.Flow):
    def test_cmd_without_backticks_is_reported(self):
        bare = dict(harness.FLOW_K1, id="K3", how="run cat src/x.py and see x")
        self.scenario("contract", [{"out": harness.result(dict(harness.FLOW_CONTRACT, criteria=harness.FLOW_CONTRACT["criteria"] + [bare]))}])
        self.started()
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [harness.review("pass", coverage=[{"criterion": k, "manual": "m"}
                                                          for k in ("K1", "K2", "K3")])])
        self.scenario("acceptance", [{"out": harness.result(dict(harness.FLOW_MET, per_criterion=harness.FLOW_MET["per_criterion"] + [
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


class Issue221ContractBase(harness.Flow):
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
        return prompt.validate_result("contract", dict(harness.FLOW_CONTRACT, criteria=harness.FLOW_CONTRACT["criteria"] + [k]),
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
        base = dict(harness.FLOW_CONTRACT, criteria=harness.FLOW_CONTRACT["criteria"] + [crit221("run `git diff --name-only loop-fixes...HEAD`")])
        self.assertEqual(prompt.validate_result("contract", base, {"criteria": [], "tdd": False}), [])
        text, how, proof = self.LAND[0]
        land = dict(harness.FLOW_CONTRACT, criteria=harness.FLOW_CONTRACT["criteria"] + [crit221(how, proof, text)])
        self.assertEqual(prompt.validate_result("contract", land, {"criteria": [], "tdd": False}), [land_error(2)])

    def test_interface(self):
        self.assertIs(prompt.names_branch("git diff main...HEAD", "main"), True)
        self.assertIs(prompt.land_text({"proof": "manual", "text": "the PR body says Fixes #1", "how": "x"}), True)
        self.assertIs(prompt.land_text({"proof": "test", "text": "the PR body says Fixes #1", "how": "x"}), False)
        self.assertEqual(prompt.contract_errors(dict(harness.FLOW_CONTRACT), "main"), [])
        self.assertIn("base_branch", prompt.validate_result.__doc__)

    def test_role_text(self):
        text = " ".join(prompt.role_text("contract").split("\n## contract\n", 1)[1].split())
        for sentence in ("When a command needs the base commit, write `{base}`",
                         "A `cmd` or `manual` criterion whose command names the base branch makes the contract "
                         "invalid.",
                         "A criterion about code or files that produce or contain commit or PR text takes proof "
                         "`test` or `output`."):
            self.assertIn(sentence, text)

    def test_base_placeholder_is_filled_in_at_use_time(self):
        import sqlite3
        bad = dict(harness.FLOW_K1, id="K3", text="only src/x.py changes",
                   how="run `git diff --name-only main...HEAD`, expect src/x.py")
        good = dict(bad, how="run `git diff --name-only {base}...HEAD | xargs -I{} echo {}`, expect src/x.py")
        self.scenario("contract", [{"out": harness.result(dict(harness.FLOW_CONTRACT, criteria=harness.FLOW_CONTRACT["criteria"] + [bad]))},
                                   {"out": harness.result(dict(harness.FLOW_CONTRACT, criteria=harness.FLOW_CONTRACT["criteria"] + [good]))}])
        base = self.started()[2]
        cmd = f"git diff --name-only {base}...HEAD | xargs -I{{}} echo {{}}"
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [harness.review("pass", coverage=[{"criterion": k, "manual": "m"}
                                                          for k in ("K1", "K2", "K3")])])
        self.scenario("acceptance", [{"out": harness.result(dict(harness.FLOW_MET, per_criterion=harness.FLOW_MET["per_criterion"] + [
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
            self.assertEqual(collect.loop_contract(db, 1)["criteria"][2]["how"], good["how"])
        finally:
            db.close()
        self.assertIn(good["how"], "\n".join(t for (t,) in self.sql("SELECT text FROM dossier WHERE section='Contract'")))


class Issue339RoleTests(unittest.TestCase):
    """#339: rounds run only the tests their work concerns; ork runs the job's suite."""
    RULE = ("**Run only the tests your work concerns**, by file, class or test name. Never run the job's whole suite; "
            "ork runs it. Run test commands one after another.")
    MORE = {"contract": " No criterion's command is the job's suite or runs all test files; ork's verify proves that. "
                        "Do not write that as a `manual` criterion either. Nor does it run a whole test file when a "
                        "class or a test name proves the criterion: ork runs these commands again after every review.",
            "red": "", "green": "", "review": "",
            "acceptance": " A criterion that the job's suite or all tests pass is ork's: this round starts only after "
                          "ork's verify passed. Judge it `met` with evidence `ork's verify passed`, unless a test you "
                          "ran fails, and never answer `cannot tell` for it."}

    def items(self, role):
        """The numbered items of the role's own section, without their numbers, whitespace joined."""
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
        for role in ("judge", "claim-verify", "distill"):
            with self.subTest(role=role):
                self.assertNotIn("Run only the tests", prompt.role_text(role))
        for role in self.MORE:
            with self.subTest(role=role):
                self.assertEqual(prompt.role_text(role).count("Run only the tests"), 1)


class Issue356RoleTexts(unittest.TestCase):
    """#356: no round waits for a process that is gone, and the contract picks the smallest command."""

    def test_every_role_knows_that_a_process_ends_with_its_bash_call(self):
        rule = ("12. **A process ends with its Bash call.** What you start with `&` is gone when that call returns: end "
                "the call with `wait`. For a run longer than one call use the Bash tool's `run_in_background`. When its "
                "output does not grow, look whether the process still runs before you wait again.")
        for role in STEMS:
            with self.subTest(role=role):
                self.assertTrue(" ".join(prompt.role_text(role).split("\n## " + role)[0].split()).endswith(rule))

    def test_a_criterion_runs_no_whole_test_file(self):
        self.assertIn("Nor does it run a whole test file when a class or a test name proves the criterion",
                      " ".join(prompt.role_text("contract").split("\n## contract\n")[1].split()))


if __name__ == "__main__":
    unittest.main()
