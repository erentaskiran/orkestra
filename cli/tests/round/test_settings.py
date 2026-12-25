#!/usr/bin/env python3
"""Tests for cli/orkloop/round/settings.py.
Run: python3 -I cli/tests/round/test_settings.py -v"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.guards import guards
from orkloop.round import settings as settings_mod
from orkloop.sandbox import probe
from orkloop.step import verify


STUBS_SH = ("mkdir -p .claude/commands .claude/agents .claude/.cc-writes node_modules/.bin && : > package.json && "
            ": > .env && : > .gitmodules && : > .npmrc && printf 'K=1\\n' > .env.local")


class LiveCompat(harness.SettingsOf):
    def test_every_role_allows_bash_and_keeps_the_token_scrub(self):
        hidden = self.hidden_root()
        for n, role in enumerate(("contract", "red", "green", "review", "acceptance", "judge", "distill"), start=1):
            with self.subTest(role=role):
                if n > 1:
                    self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
                lid = self.start(n, role, *(["--set", "loop.tdd=on"] if role == "red" else []))
                self.tick()
                self.wait_rc(lid, 1)
                env, _ = self.wrapper_env(self.calls("systemd_run")[-1])
                self.assertEqual(env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"], "1")
                perms = self.settings_of(lid)["permissions"]
                self.assertIn("Bash", perms["allow"])
                for rule in ("Bash(git commit:*)", "Bash(git push:*)", "Bash(git config:*)", *settings_mod.ORK_BASH_DENY):
                    self.assertIn(rule, perms["deny"])
                if role not in ("red", "green"):
                    self.assertLessEqual({f"Edit(/{self.repo}/**)", f"Write(/{self.repo}/**)"}, set(perms["deny"]))
                edits = sorted(r for r in perms["allow"] if r.startswith("Edit("))
                cache = f"Edit(/{self.cache_root()}/L{lid}/u1/**)"
                want = {"red": [f"Edit(/{self.repo}/**)", f"Edit(/{hidden}/L{lid}/**)",
                                f"Edit(/{hidden}/L{lid}/.tmp/**)"],
                        "green": [f"Edit(/{self.repo}/**)", cache]}.get(role, [cache])
                self.assertEqual(edits, sorted(want))
                self.ork("loop", "cancel", f"L{lid}")

    def test_tmp_probe_needs_no_pytest(self):
        self.assertNotIn("pytest", probe.ENV_PROBE)
        self.assertNotIn("pytest-tmp-path", probe.ROUND_PROBES)
        self.assertEqual(set(probe.ORK_PROBES) & set(probe.ROUND_PROBES), set())
        mods = set()
        for ln in probe.ENV_PROBE.splitlines():
            ln = ln.strip()
            if ln.startswith("import "):
                mods |= {m.strip().split(" ")[0].split(".")[0] for m in ln[7:].split(",")}
            elif ln.startswith("from "):
                mods.add(ln.split()[1].split(".")[0])
        self.assertTrue(mods)
        self.assertLessEqual(mods, set(sys.stdlib_module_names))
        tmp = os.path.join(self.d, "probe-tmp")
        os.makedirs(tmp)
        wt = os.path.join(self.d, "probe-wt")
        os.makedirs(wt)
        with open(os.path.join(wt, ".git"), "w") as f:
            f.write("gitdir: /nowhere\n")
        out = os.path.join(tmp, "witness")
        script = os.path.join(tmp, "ork-probe.py")
        with open(script, "w") as f:
            f.write(probe.env_probe_script("n0nce", out, wt))
        p = subprocess.run([sys.executable, "-I", script], capture_output=True, text=True,
                           env={"PATH": "/usr/bin:/bin", "TMPDIR": tmp, "SECRET_VALUE": "tok-123"})
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(out) as f:
            text = f.read()
        lines = text.splitlines()
        self.assertEqual([ln.split(" ")[0] for ln in lines], ["NONCE", "ENV", "MKTEMP", "PYTMP"] + ["WRITE"] * 4)
        self.assertEqual(lines[0], "NONCE n0nce")
        self.assertEqual(lines[2:4], ["MKTEMP ok", "PYTMP ok"])
        names = lines[1].split(" ")[1:]
        self.assertEqual(names, sorted(names))
        self.assertIn("SECRET_VALUE", names)
        self.assertNotIn("tok-123", text)

    def test_check_passes_over_cli_stubs(self):
        self.sealed()
        self.scenario("probe-green", [{"sh": harness.RUN_PROBE + " && " + STUBS_SH, "out": harness.result(harness.report(), usd=0.01)}])
        out = self.check(0)
        self.assertEqual(self.lines(out).get("round green"), "ok", out)

    def test_check_fails_on_an_agent_file_beside_stubs(self):
        out = self.variant("red", {"sh": harness.RUN_PROBE + " && " + STUBS_SH + " && printf x > .claude/agents/a.md", "out": harness.result(harness.report())},
                           ["round red"])
        self.assertIn(".claude/agents/a.md written in the worktree", out)

    def test_write_round_stubs_removed_and_guard_passes(self):
        with open(os.path.join(self.repo, ".npmrc"), "w"):
            pass
        harness.run("git", "-C", self.repo, "add", ".npmrc")
        harness.run("git", "-C", self.repo, "commit", "-qm", "npmrc")
        lid = self.start(1, "green")
        self.scenario("green", [{"sh": STUBS_SH}])
        self.tick()
        self.round(lid, 1)
        for rel in ("package.json", ".env", ".gitmodules", ".claude", "node_modules"):
            self.assertFalse(os.path.lexists(os.path.join(self.repo, rel)), rel)
        for rel in (".npmrc", ".env.local"):
            self.assertTrue(os.path.exists(os.path.join(self.repo, rel)), rel)
        self.wait_rc(lid, 2)
        self.assertEqual(self.loop_row(lid)[1], "running")


class Issue527OwnTemporaryFiles(harness.CheckRounds):
    """#527: a read-only round may write to its own cache with the Write tool; a write to the worktree fails it."""

    def test_a_write_to_the_cache_keeps_the_result_and_one_to_the_worktree_does_not(self):
        cfg = self.state("claude.json")
        cfg["scrub"] = True
        self.put("claude.json", cfg)
        outside = os.path.join(self.repo, "src", "probe.py")
        own = os.path.join(self.cache_root(), "L1", "u2", "tmp", "probe.py")
        out = harness.result(harness.FLOW_CONTRACT)
        self.scenario("contract", [{"write": {outside: "x"}, "out": out}, {"write": {own: "x"}, "out": out}])
        self.start()
        self.tick()
        self.round(1, 1)
        self.round(1, 2)
        self.assertEqual(self.sql("SELECT outcome, error FROM loop_units WHERE role='contract' ORDER BY seq"),
                         [("failed", f"permission_denials: Write {outside}"), ("ok", None)])
        self.assertFalse(os.path.exists(outside))


class Issue238ProtectedConfig(harness.Flow):
    """Issue #238: the default protected globs cover gate configs, the two glob keys are job-level only, and a
    green round's sandbox also denies writes to the protected directories that exist."""

    settings_of = harness.SettingsOf.settings_of
    KEYS = ("loop.protected_globs", "loop.test_globs")
    GATE = ["ruff.toml", "pkg/ruff.toml", ".ruff.toml", ".flake8", ".pylintrc", "pylintrc", "mypy.ini", ".mypy.ini",
            "lefthook.yml", "pyrightconfig.json", "ty.toml", ".coveragerc", ".pre-commit-config.yaml",
            ".githooks/pre-commit", "tsconfig.json", "web/tsconfig.build.json", ".eslintrc", ".eslintrc.json",
            "eslint.config.mjs", "biome.json", ".golangci.yml"]

    def put_file(self, rel):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("x\n")

    def deny_write(self, n, role):
        if n > 1:
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
        lid = self.start(n, role, *(["--set", "loop.tdd=on"] if role == "red" else []))
        self.tick()
        self.wait_rc(lid, 1)
        settings = self.settings_of(lid)
        self.ork("loop", "cancel", f"L{lid}")
        return settings["sandbox"]["filesystem"]["denyWrite"]

    def effective(self, key):
        return self.cfg()[key]

    def fixed(self):
        return [os.path.join(self.repo, p) for p in (".git", ".claude", "CLAUDE.local.md", ".mcp.json")]

    def test_glob_keys_are_job_level_only(self):
        for key in self.KEYS:
            with self.subTest(key=key):
                out = self.ork("task-set", "j", "1", "--loop", f"{key}=src/**", code=3)
                self.assertIn(f"{key} cannot be set at level T", out)
                self.assertEqual(self.effective(key)["level"], "default")
                self.ork("plan-set", "j", "--loop", f"{key}=docs/**")
                self.assertEqual(self.effective(key), {"value": "docs/**", "level": "J"})

    def test_a_stored_task_value_no_longer_narrows(self):
        self.sql("UPDATE tasks SET loop_config=? WHERE job='j' AND n=1",
                 json.dumps({"loop.protected_globs": "src/**", "loop.test_globs": "src/**",
                             "loop.max_rounds": "5"}))
        for key in self.KEYS:
            self.assertEqual(self.effective(key)["level"], "default")
        self.assertEqual(self.effective("loop.max_rounds"), {"value": "5", "level": "T"})
        self.ork("plan-set", "j", "--loop", "loop.protected_globs=docs/**")
        self.assertEqual(self.effective("loop.protected_globs"), {"value": "docs/**", "level": "J"})

    def test_default_protects_gate_configs(self):
        globs = verify._globs(self.effective("loop.protected_globs")["value"])
        self.assertEqual(guards.changed_protected(self.GATE, globs), self.GATE)
        self.assertEqual(guards.changed_protected(["src/app.py", "docs/ruff.md", "githooks/x", "tsconfig"], globs), [])

    def test_green_denies_writes_to_protected_dirs_present(self):
        for rel in (".github/workflows/t.yml", ".githooks/pre-commit", "ruff.toml", "docs/a.md", "web/b.md"):
            self.put_file(rel)
        os.symlink("web", os.path.join(self.repo, "lnk"))
        fixed, repo = self.fixed(), self.repo
        self.assertEqual(self.deny_write(1, "green"), fixed + [f"{repo}/.github", f"{repo}/.githooks"])
        self.assertEqual(self.deny_write(2, "red"), fixed)
        self.assertEqual(self.deny_write(3, "review"), fixed)
        self.ork("plan-set", "j", "--loop", "loop.protected_globs=docs/**, /web/, lnk/**, .gitea/**, ruff.toml, "
                                            "**/conftest.py, src/*/**")
        self.assertEqual(self.deny_write(4, "green"), fixed + [f"{repo}/docs", f"{repo}/web"])

    def test_green_changing_a_gate_config_fails_verify(self):
        self.started()
        self.scenario("green", [{"write": {"src/x.py": "x\n", "ruff.toml": "r\n", ".githooks/pre-commit": "h\n",
                                           "web/tsconfig.json": "{}\n"},
                                 "out": harness.result({"status": "done", "summary": "s", "disputes": []})},
                                {"hang": True}])
        self.drive(7)
        rounds = self.rounds()
        self.assertEqual(len(rounds), 1, self.roles())
        text = rounds[0]
        self.assertIn("(T5): ", text)
        line = next(x for x in text.splitlines() if "(T5): " in x)
        for name in ("ruff.toml", ".githooks/pre-commit", "web/tsconfig.json"):
            self.assertIn(name, line)
        self.assertNotIn("src/x.py", line)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])


class Issue190DenyRule(harness.DenyRules):
    def test_deny_list_names_ork_invocations_only(self):
        lid = self.start(1, "green")
        self.tick()
        self.wait_rc(lid, 1)
        deny = self.settings_of(lid)["permissions"]["deny"]
        self.assertNotIn("Bash(*ork.py*)", deny)
        for rule in settings_mod.ORK_BASH_DENY:
            self.assertIn(rule, deny)
        for cmd in ("python3 scripts/ork.py loops", "python3 -I scripts/ork.py loop show L1",
                    "./scripts/ork.py loops", "/abs/path/scripts/ork.py loops", "python3 ork.py loops",
                    "python3 cli/ork.py loops", "python3 -I ./cli/ork.py loops",
                    "python3 skills/orkestra/scripts/ork.py loops",
                    "ork loops"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.denied(cmd))
        for cmd in ("python3 -I tests/test_ork.py", "python3 -I tests/test_ork.py NoComments",
                    "python3 foo_ork.py", "git log --oneline"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.denied(cmd))


class Issue190ReadSource(unittest.TestCase):
    """#190: a round may read, search and diff the ork source; only the commands that start ork are denied."""

    denied = harness.DenyRules.denied

    def test_reading_the_source_is_not_denied(self):
        for cmd in ("sed -n 1,75p scripts/ork.py", 'grep -n "def cmd_land" -A20 scripts/ork.py',
                    "git diff HEAD~1 HEAD -- scripts/ork.py cli/orkloop/spec.py", "git show HEAD:scripts/ork.py",
                    "wc -l scripts/ork.py tests/test_ork.py", "python3 tools/check_comments.py scripts/ork.py",
                    "python3 -I tests/test_ork.py NoComments", "grep -n def ork tests/test_ork.py"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.denied(cmd))

    def test_starting_ork_is_denied(self):
        paths = ("ork.py", "./ork.py", "cli/ork.py", "./cli/ork.py", "scripts/ork.py", "./scripts/ork.py", "/abs/path/scripts/ork.py")
        starts = [f"{run}{path} claim list" for run in ("", "python3 ", "python3 -I ") for path in paths]
        for cmd in ("ork loops", *starts):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.denied(cmd))


if __name__ == "__main__":
    unittest.main()
