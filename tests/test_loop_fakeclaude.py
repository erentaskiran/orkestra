#!/usr/bin/env python3
"""Tests for tests/bin/fake_claude.py fidelity to claude 2.1.335 (issue #98a): an empty `enum` in --json-schema is
rejected, and under CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1 the permission mode is forced to default so scripted
sh/write steps need an allow rule and are reported in permission_denials otherwise.
Run: python3 -I tests/test_loop_fakeclaude.py -v"""
import json, os, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_loop import PROMPT, Sim, all_inputs, claude_argv, load_ork

SCRUB = {"CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"}
FORCED = "Permission mode forced to default"
ENUM_SCHEMAS = [
    {"enum": []},
    {"type": "object", "properties": {"a": {"enum": []}}},
    {"type": "object", "properties": {"notes": {"type": "array", "items": {"type": "object", "properties": {
        "section": {"type": "string", "enum": []}}}}}},
    {"anyOf": [{"type": "string"}, {"enum": []}]},
]


class Issue98FakeClaudeStrict(Sim):
    def setUp(self):
        super().setUp()
        self.settings = os.path.join(self.d, "settings.json")
        self.allow([])
        self.wt = os.path.join(self.d, "wt")
        os.makedirs(self.wt)

    def allow(self, allow, deny=()):
        with open(self.settings, "w") as f:
            json.dump({"permissions": {"allow": list(allow), "deny": list(deny)}}, f)

    def claude(self, scrub=True, role="green", argv=None, ambient=False):
        cfg = self.state("claude.json")
        cfg["scrub"] = scrub
        self.put("claude.json", cfg)
        saved = self.env
        self.env = dict(saved, **SCRUB) if ambient else {k: v for k, v in saved.items() if k not in SCRUB}
        try:
            return self.sh(self.bin("claude"), *(argv or claude_argv(self.settings)), cwd=self.wt,
                           stdin=PROMPT.format(role=role))
        finally:
            self.env = saved

    def denials(self, p):
        return json.loads(p.stdout).get("permission_denials", [])

    def test_empty_enum_is_rejected(self):
        for schema in ENUM_SCHEMAS:
            with self.subTest(schema=schema):
                self.scenario("green", [{"write": {"made.txt": "x"}, "sh": "touch made-sh.txt"}] * 4)
                p = self.claude(scrub=False, argv=claude_argv(self.settings, schema=json.dumps(schema)))
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertEqual(p.stdout, "")
                self.assertIn("Error: --json-schema is not a valid JSON Schema", p.stderr)
                self.assertIn("must NOT have fewer than 1 items", p.stderr)
                self.assertFalse(os.path.exists(os.path.join(self.wt, "made.txt")))
                self.assertFalse(os.path.exists(os.path.join(self.wt, "made-sh.txt")))
        self.assertEqual([c["role"] for c in self.calls("claude")], ["green"] * len(ENUM_SCHEMAS))
        self.assertEqual([c["call"] for c in self.calls("claude")], list(range(len(ENUM_SCHEMAS))))

    def test_nonempty_enum_is_accepted(self):
        p = self.claude(scrub=False, argv=claude_argv(self.settings, schema='{"enum": ["a"]}'))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["type"], "result")

    def test_scrub_forces_default_mode_message(self):
        for mode in ("acceptEdits", "bypassPermissions"):
            argv = claude_argv(self.settings)
            argv[argv.index("acceptEdits")] = mode
            p = self.claude(argv=argv)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn(FORCED, p.stderr)

    def test_sh_denied_without_bash_rule(self):
        target = os.path.join(self.d, "touched")
        self.scenario("green", [{"sh": f"touch {target}"}])
        p = self.claude()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(FORCED, p.stderr)
        self.assertFalse(os.path.exists(target))
        self.assertIn({"tool_name": "Bash", "tool_input": {"command": f"touch {target}"}}, self.denials(p))

    def test_sh_runs_with_bash_rule(self):
        target = os.path.join(self.d, "touched")
        self.allow(["Bash"])
        self.scenario("green", [{"sh": f"touch {target}"}])
        p = self.claude()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(os.path.exists(target))
        self.assertEqual([x for x in self.denials(p) if x["tool_name"] == "Bash"], [])

    def test_write_needs_covering_allow_rule(self):
        outside = os.path.join(self.d, "outside.txt")
        self.allow(["Bash", "Edit(/" + self.wt + "/**)"])
        self.scenario("green", [{"write": {"in/a.txt": "text", outside: "no"}}])
        p = self.claude()
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(os.path.join(self.wt, "in", "a.txt")) as f:
            self.assertEqual(f.read(), "text")
        self.assertFalse(os.path.exists(outside))
        self.assertEqual(self.denials(p), [{"tool_name": "Write", "tool_input": {"file_path": outside}}])

    def test_write_rule_is_also_covered_by_write_tool_rule(self):
        self.allow(["Write(/" + self.wt + "/**)"])
        self.scenario("green", [{"write": {"a.txt": "t"}}])
        p = self.claude()
        self.assertTrue(os.path.exists(os.path.join(self.wt, "a.txt")))
        self.assertEqual(self.denials(p), [])

    def test_absolute_deny_wins_over_allow(self):
        self.allow(["Edit(/" + self.wt + "/**)"], ["Edit(/" + self.wt + "/sub/**)"])
        self.scenario("green", [{"write": {"sub/x": "no", "ok": "yes"}}])
        p = self.claude()
        target = os.path.join(self.wt, "sub", "x")
        self.assertFalse(os.path.exists(target))
        self.assertTrue(os.path.exists(os.path.join(self.wt, "ok")))
        self.assertEqual(self.denials(p), [{"tool_name": "Write", "tool_input": {"file_path": target}}])

    def test_relative_deny_globs_are_ignored(self):
        self.allow(["Edit(/" + self.wt + "/**)"], ["Edit(pyproject.toml)", "Edit(tests/**)"])
        self.scenario("green", [{"write": {"pyproject.toml": "p", "tests/t.py": "t"}}])
        p = self.claude()
        for name in ("pyproject.toml", "tests/t.py"):
            self.assertTrue(os.path.exists(os.path.join(self.wt, name)), name)
        self.assertEqual(self.denials(p), [])

    def test_bypass_performs_denied_steps(self):
        outside = os.path.join(self.d, "outside.txt")
        target = os.path.join(self.d, "touched")
        self.scenario("green", [{"write": {outside: "x"}, "sh": f"touch {target}", "bypass": True}])
        p = self.claude()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.exists(target))
        self.assertEqual(self.denials(p), [])

    def test_denials_extend_a_scripted_list(self):
        old = {"tool_name": "Read", "tool_input": {"file_path": "/x"}}
        target = os.path.join(self.d, "touched")
        self.scenario("green", [{"sh": f"touch {target}",
                                 "out": {"type": "result", "permission_denials": [old]}}])
        p = self.claude()
        self.assertEqual(self.denials(p), [old, {"tool_name": "Bash", "tool_input": {"command": f"touch {target}"}}])

    def test_text_out_is_not_turned_into_json(self):
        target = os.path.join(self.d, "touched")
        self.scenario("green", [{"sh": f"touch {target}", "out": "plain text"}])
        p = self.claude()
        self.assertEqual(p.stdout, "plain text")
        self.assertFalse(os.path.exists(target))

    def test_ambient_scrub_env_is_never_read(self):
        outside = os.path.join(self.d, "outside.txt")
        target = os.path.join(self.d, "touched")
        self.scenario("green", [{"write": {outside: "x"}, "sh": f"touch {target}"}])
        p = self.claude(scrub=False, ambient=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(FORCED, p.stderr)
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.exists(target))
        self.assertNotIn("permission_denials", json.loads(p.stdout))

    def test_scrub_config_applies_without_ambient_env(self):
        target = os.path.join(self.d, "touched")
        self.scenario("green", [{"sh": f"touch {target}"}])
        p = self.claude(scrub=True, ambient=False)
        self.assertIn(FORCED, p.stderr)
        self.assertFalse(os.path.exists(target))

    def test_without_scrub_nothing_is_checked(self):
        outside = os.path.join(self.d, "outside.txt")
        target = os.path.join(self.d, "touched")
        self.scenario("green", [{"write": {outside: "x"}, "sh": f"touch {target}"}])
        p = self.claude(scrub=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(FORCED, p.stderr)
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.exists(target))
        self.assertEqual(json.loads(p.stdout), {
            "type": "result", "subtype": "success", "is_error": False, "structured_output": {},
            "total_cost_usd": 0.0, "usage": {"input_tokens": 0, "output_tokens": 0}, "session_id": "s-1"})


class Issue124FakeClaudeRole(Sim):
    """#124 part 2: the fake takes the role from ork's `· ROLE <role> ·` header first and from a `^ROLE:` line only
    when the prompt has no header, so a brief that starts with `ROLE: implement` no longer decides the role."""

    BRIEF = "ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: none\nACCEPT: true\n"
    BRIEF_ROLES = ["contract", "red", "green", "review"]

    @classmethod
    def setUpClass(cls):
        cls.ork = load_ork()

    def setUp(self):
        super().setUp()
        self.settings = os.path.join(self.d, "settings.json")
        with open(self.settings, "w") as f:
            f.write("{}")

    def script(self, *roles):
        for role in roles:
            self.scenario(role, [{"out": f"played {role} 0"}, {"out": f"played {role} 1"}])

    def play(self, prompt):
        p = self.sh(self.bin("claude"), *claude_argv(self.settings), stdin=prompt)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def built(self, role):
        text = self.ork.build_prompt(role, all_inputs(brief=self.BRIEF), 60000)
        self.assertIn("\n## BRIEF\nROLE: implement\n", text)
        return text

    def test_header_wins_over_a_brief_role_line(self):
        self.script("implement", *self.BRIEF_ROLES)
        for role in self.BRIEF_ROLES:
            with self.subTest(role=role):
                self.assertEqual(self.play(self.built(role)), f"played {role} 0")
        calls = self.calls("claude")
        self.assertEqual([c["role"] for c in calls], self.BRIEF_ROLES)
        self.assertEqual([c["call"] for c in calls], [0] * len(self.BRIEF_ROLES))

    def test_call_counter_follows_the_header_role(self):
        self.script("implement", "review")
        self.assertEqual([self.play(self.built("review")) for _ in range(2)], ["played review 0", "played review 1"])
        self.assertEqual([(c["role"], c["call"]) for c in self.calls("claude")], [("review", 0), ("review", 1)])

    def test_role_line_is_used_when_there_is_no_header(self):
        self.script("judge", "distill", "implement")
        self.assertEqual(self.play("ROLE: judge\nTASK: x\n"), "played judge 0")
        self.assertEqual(self.play(PROMPT.format(role="distill")), "played distill 0")
        self.assertEqual([c["role"] for c in self.calls("claude")], ["judge", "distill"])

    def test_header_without_role_line(self):
        self.script("claim-verify", "acceptance")
        self.assertEqual(self.play("RULES: orkestra-loop-v1 · ROLE claim-verify · LOOP L2 · UNIT u3\n\nno role line\n"),
                         "played claim-verify 0")
        self.assertEqual(self.play(self.ork.build_prompt("acceptance", all_inputs(), 60000)), "played acceptance 0")
        self.assertEqual([c["role"] for c in self.calls("claude")], ["claim-verify", "acceptance"])

    def test_no_header_and_no_role_line_gives_no_role(self):
        self.script("implement", "green")
        out = json.loads(self.play("just a prompt\nrole: green\n"))
        self.assertEqual(out["structured_output"], {})
        self.assertEqual([c["role"] for c in self.calls("claude")], [None])

    def test_header_after_other_lines_still_wins(self):
        self.script("implement", "probe-green")
        text = "!`true`\n\nRULES: orkestra-loop-v1 · ROLE probe-green · PROBE t1\n\nROLE: implement\n"
        self.assertEqual(self.play(text), "played probe-green 0")
        self.assertEqual([c["role"] for c in self.calls("claude")], ["probe-green"])


if __name__ == "__main__":
    unittest.main()
