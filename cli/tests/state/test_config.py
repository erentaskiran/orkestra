#!/usr/bin/env python3
"""Tests for cli/orkloop/state/config.py.
Run: python3 -I cli/tests/state/test_config.py -v"""
import os
import re
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.state import config, core


ROLES = ["contract", "red", "green", "review", "acceptance", "judge", "claim_verify", "distill", "brief", "challenge"]
PARENT = {"green": "implementer", "contract": "reviewer", "red": "reviewer", "review": "reviewer",
          "claim_verify": "reviewer", "brief": "reviewer", "challenge": "reviewer"}
PROTECTED = ("**/conftest.py, pytest.ini, tox.ini, noxfile.py, setup.cfg, setup.py, pyproject.toml, "
             "requirements*.txt, *.lock, uv.lock, poetry.lock, package.json, package-lock.json, pnpm-lock.yaml, "
             "jest.config.*, vitest.config.*, Makefile, Cargo.toml, Cargo.lock, build.rs, .cargo/**, "
             "**/sitecustomize.py, **/usercustomize.py, **/*.pth, **/pytest.py, **/_pytest/**, **/unittest/**, "
             "CLAUDE.md, CLAUDE.local.md, AGENTS.md, .claude/**, .mcp.json, .github/**, .gitea/**, "
             "ruff.toml, **/ruff.toml, .ruff.toml, .flake8, .pylintrc, pylintrc, mypy.ini, .mypy.ini, "
             "pyrightconfig.json, ty.toml, .coveragerc, .pre-commit-config.yaml, lefthook.yml, .githooks/**, "
             "tsconfig*.json, .eslintrc*, eslint.config.*, biome.json, .golangci.*")
TABLE = [
    ("loop.parallel", "none", "P", True), ("loop.max_heavy", "1", "P", True),
    ("loop.loose_check", "off", "P", True), ("loop.loose_max_pieces", "50", "P", True),
    ("loop.loose_max_min", "60", "P", True), ("loop.tick_s", "10", "P", True),
    ("loop.launch_grace_s", "15", "P", True), ("loop.auth_token_file", "unset", "P", True),
    ("loop.implementer.model", "sonnet", "PJTS", False), ("loop.implementer.effort", "high", "PJTS", False),
    ("loop.reviewer.model", "opus", "PJTS", False), ("loop.reviewer.effort", "high", "PJTS", False),
] + [(f"loop.{r}.{f}", {"implementer": {"model": "sonnet"}}.get(PARENT.get(r), {}).get(f, "opus" if f == "model"
                                                                                       else "high"), "PJTS", False)
     for r in ROLES for f in ("model", "effort")] + [(f"loop.{r}.cmd", "claude", "PJ", False) for r in ROLES] + [
    ("loop.escalate_after", "2", "PJTS", False), ("loop.escalate_model", "opus", "PJTS", False),
    ("loop.max_rounds", "3", "PJTS", False), ("loop.max_syncs", "2", "PJTS", False),
    ("loop.max_total_rounds", "12", "PJTS", False),
    ("loop.round_timeout_min", "120", "PJTS", False), ("loop.step_timeout_min", "60", "PJTS", False),
    ("loop.unit_memory_max", "25%", "PJTS", False),
    ("loop.provider_wait_max_h", "6", "PJT", False), ("loop.merge_wait_max_h", "24", "PJT", False),
    ("loop.ci.expect", "unset", "PJTS", False), ("loop.ci.missing_min", "60", "PJTS", False),
    ("loop.timeout_bin", "/usr/bin/timeout", "P", False), ("loop.tdd", "auto", "PJTS", False),
    ("loop.suite_junit_cmd", "unset", "PJ", False), ("loop.quick_check", "unset", "PJ", False),
    ("loop.canary_template", "pytest", "PJ", False),
    ("loop.setup_keep", ".venv/, node_modules/, target/", "PJ", False), ("loop.hidden_ratio", "0.3", "PJTS", False),
    ("loop.property_tests", "auto", "PJTS", False), ("loop.property_lib", "hypothesis", "PJTS", False),
    ("loop.test_globs", "test_*.py, *_test.py, tests/**, **/tests/**, **/*.test.*, **/*.spec.*", "PJ", False),
    ("loop.protected_globs", PROTECTED, "PJ", False),
    ("loop.step_ro_paths", "~/.local/bin, ~/.local/share/uv/python, ~/.cargo/bin, ~/.rustup/toolchains, "
                           "~/.nvm/versions, ~/.pyenv/versions", "P", False),
    ("loop.step_path", "~/.local/bin:/usr/local/bin:/usr/bin:/bin", "P", False),
    ("loop.mutation.cmd", "unset", "PJT", False), ("loop.mutation.min_score", "0.6", "PJT", False),
    ("loop.mutation.score_regex", "unset", "PJT", False),
    ("loop.acceptance", "on", "PJTS", False), ("loop.merge_method", "merge", "PJ", False),
    ("loop.merge_by", "ork", "PJT", False),
    ("loop.trial_suite", "always", "PJ", False),
    ("loop.context_budget", "60000", "PJTS", False),
    ("loop.claim_budget", "5", "PJ", False), ("loop.claim_depth", "2", "PJ", False),
    ("loop.auto_approve", "none", "P", True), ("loop.max_auto_tasks_per_day", "5", "P", True),
    ("loop.self_repo", "unset", "P", False), ("loop.self_job", "unset", "P", False),
    ("memory.root", "unset", "P", False), ("memory.project.<repo>", "unset", "P", False),
    ("memory.max_lines", "200", "P", False), ("memory.sync_cmd", "unset", "P", False),
    ("memory.auto_accept", "off", "P", False),
    ("budget.daily_usd", "unset", "P", True), ("budget.daily_tokens", "unset", "P", True),
    ("budget.loop_usd", "20", "PJTS", False), ("budget.round_usd", "5", "PJTS", False),
    ("admission.min_mem_gb", "6", "P", True), ("admission.max_psi", "10", "P", True),
    ("admission.settle_s", "30", "P", True), ("admission.reserve_gb", "1.5", "P", True),
    ("admission.max_starts_per_tick", "1", "P", True), ("admission.min_disk_gb", "20", "P", True),
    ("admission.slice", "ork.slice", "P", True), ("admission.slice_max", "60%", "P", True),
    ("admission.cpu_weight", "20", "P", True), ("admission.cpus", "unset", "P", True),
    ("notify.cmd", "unset", "P", True), ("notify.wait_hours", "2", "P", True),
]
CHECKED = {"admission.cpu_weight": "30", "admission.cpus": "4", "loop.max_heavy": "2", "loop.ci.missing_min": "7",
           "loop.trial_suite": "moved", "loop.unit_memory_max": "8G", "loop.round_timeout_min": "30",
           "loop.step_timeout_min": "30", "loop.provider_wait_max_h": "3", "loop.merge_wait_max_h": "3",
           "notify.wait_hours": "3", "admission.slice_max": "50%", "loop.merge_by": "person",
           "loop.loose_check": "on"}
CHECKED.update((k, "1") for k, d, _, _ in TABLE if k not in CHECKED and (
    re.fullmatch(r"[0-9.]+", d) or k in ("loop.parallel", "budget.daily_usd", "budget.daily_tokens")))
SETTERS = {"J": lambda k, v: ("plan-set", "j", "--loop", f"{k}={v}"),
           "T": lambda k, v: ("task-set", "j", "1", "--loop", f"{k}={v}"),
           "S": lambda k, v: ("loop", "config", "j", "1", "--set", f"{k}={v}")}


class ConfigLevels(harness.LoopJob):
    """V-C1: table-driven over every row of design §13."""

    def test_keys_match_design(self):
        self.assertEqual({k: v[:3] for k, v in config.LOOP_KEYS.items()},
                         {k: (d, lv, live) for k, d, lv, live in TABLE})

    def test_levels(self):
        keys = [r for r in TABLE if "<" not in r[0]]
        self.assertEqual(self.cfg(), {k: {"value": d, "level": "default"} for k, d, _, _ in keys})
        for k, _, levels, _ in keys:
            for lv in "JTS":
                if lv not in levels:
                    with self.subTest(key=k, level=lv):
                        self.assertIn("cannot be set at level", self.ork(*SETTERS[lv](k, "x"), code=3))
        self.assertEqual(self.cfg(), {k: {"value": d, "level": "default"} for k, d, _, _ in keys})
        def want(stage):
            out = {}
            for k, _, levels, _ in keys:
                top = [lv for lv in "PJTS"[:"PJTS".index(stage) + 1] if lv in levels][-1]
                out[k] = {"value": CHECKED.get(k, f"{top}:{k}"), "level": top}
            return out
        self.orks(*[["config-set", k, CHECKED.get(k, f"P:{k}")] for k, _, _, _ in keys])
        self.assertEqual(self.cfg(), want("P"))
        def pairs(level):
            return [f"{k}={CHECKED.get(k, f'{level}:{k}')}" for k, _, lv, _ in keys if level in lv]
        self.ork("plan-set", "j", *[a for p in pairs("J") for a in ("--loop", p)])
        self.assertEqual(self.cfg(), want("J"))
        self.ork("task-set", "j", "1", *[a for p in pairs("T") for a in ("--loop", p)])
        self.assertEqual(self.cfg(), want("T"))
        start = pairs("S")
        self.assertEqual(self.cfg(*start), want("S"))
        out = self.ork("loop", "config", "j", "1", "--set", "loop.tdd=off")
        self.assertIn("loop.tdd = off  (S)\n", out)
        self.assertIn("notify.cmd = P:notify.cmd  (P)\n", out)

    def test_job_level_before_task_level(self):
        self.ork("plan-set", "j", "--loop", "loop.max_rounds=4")
        self.assertEqual(self.cfg()["loop.max_rounds"], {"value": "4", "level": "J"})
        self.ork("task-set", "j", "1", "--loop", "loop.max_rounds=5")
        self.assertEqual(self.cfg()["loop.max_rounds"], {"value": "5", "level": "T"})
        self.assertEqual(self.cfg("loop.max_rounds=6")["loop.max_rounds"], {"value": "6", "level": "S"})

    def test_role_inherits_unless_set(self):
        self.ork("task-set", "j", "1", "--loop", "loop.implementer.model=m1", "--loop", "loop.reviewer.effort=max")
        got = self.cfg()
        self.assertEqual(got["loop.green.model"], {"value": "m1", "level": "T"})
        for r in ("contract", "red", "review", "claim_verify"):
            self.assertEqual(got[f"loop.{r}.effort"], {"value": "max", "level": "T"})
            self.assertEqual(got[f"loop.{r}.model"], {"value": "opus", "level": "default"})
        self.assertEqual(got["loop.judge.effort"], {"value": "high", "level": "default"})
        self.ork("plan-set", "j", "--loop", "loop.green.model=m2")
        self.assertEqual(self.cfg()["loop.green.model"], {"value": "m2", "level": "J"})

    def test_memory_project_pattern(self):
        self.ork("config-set", "memory.project.repo", "proj")
        self.assertEqual(self.cfg()["memory.project.repo"], {"value": "proj", "level": "P"})
        self.ork("plan-set", "j", "--loop", "memory.project.repo=x", code=3)
        self.ork("config-set", "memory.project.<repo>", "x", code=2)


class ConfigErrors(harness.LoopJob):
    """V-C2 and the --loop/--set parser."""

    def test_v_c2(self):
        out = self.ork("config-set", "loop.nonsense", "1", code=2)
        self.assertIn("unknown key loop.nonsense", out)
        self.assertIn("loop.max_rounds", out)
        self.assertIn("model.review", out)
        self.ork("task-set", "j", "1", "--loop", "budget.daily_usd=1", code=3)
        self.assertEqual(self.ork("task-set", "j", "1", "--loop", "loop.tdd=off"), "j T1 loop.tdd = off\n")
        self.assertEqual(self.sql("SELECT state FROM tasks WHERE job='j' AND n=1"), [("queued",)])
        self.assertEqual(self.cfg()["loop.tdd"], {"value": "off", "level": "T"})

    def test_usage_errors(self):
        self.assertIn("needs a state", self.ork("task-set", "j", "1", code=2))
        self.ork("plan-set", "j", "--loop", "loop.tdd", code=2)
        self.ork("plan-set", "j", "--loop", "loop.tdd=off", "--loop", "loop.bogus=1", code=2)
        self.assertEqual(self.cfg()["loop.tdd"]["level"], "default")
        self.ork("loop", "config", "j", "1", "--set", "loop.bogus=1", code=2)
        self.ork("loop", "config", "j", "1", "--set", "loop.parallel=2", code=3)
        self.ork("loop", "config", "j", "2", code=2)
        self.ork("loop", "config", "nojob", "1", code=2)

    def test_values_keep_equals_and_survive_task_add(self):
        cmd = "pytest -q --junitxml={junit} -o a=b"
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd={cmd}")
        self.ork("task-set", "j", "1", "--loop", "loop.tdd=on")
        self.ork("task-add", "j", "1", "--title", "t2", "--accept", "true")
        got = self.cfg()
        self.assertEqual(got["loop.suite_junit_cmd"], {"value": cmd, "level": "J"})
        self.assertEqual(got["loop.tdd"], {"value": "on", "level": "T"})

    def test_existing_task_set_unchanged(self):
        self.assertEqual(self.ork("task-set", "j", "1", "cancelled", "--note", "n"), "j T1 cancelled\n")
        self.assertEqual(self.ork("task-set", "j", "1", "queued", "--loop", "loop.tdd=on"),
                         "j T1 queued\nj T1 loop.tdd = on\n")


class Issue400TaskModel(harness.Rounds):
    """A loop runs green on the model of its task when no level sets loop.implementer.model."""

    KEYS = ("loop.implementer.model", "loop.green.model")

    def add(self, *model):
        self.ork("task-add", "j", "1", "--title", "t", "--accept", "true", *[a for m in model for a in ("--model", m)])

    def assert_models(self, value, level, cfg=None):
        cfg = cfg or self.cfg()
        for k in self.KEYS:
            self.assertEqual(cfg[k], {"value": value, "level": level}, k)

    def test_task_model_is_the_default(self):
        self.add("opus (concurrency)")
        got = self.cfg()
        self.assert_models("opus", "T", got)
        for r in ("reviewer", "contract", "red", "review", "claim_verify"):
            self.assertEqual(got[f"loop.{r}.model"], {"value": "opus", "level": "default"}, r)

    def test_no_other_key_changes(self):
        base = self.cfg()
        self.add("haiku")
        got = self.cfg()
        self.assert_models("haiku", "T", got)
        self.assertEqual({k: v for k, v in got.items() if k not in self.KEYS},
                         {k: v for k, v in base.items() if k not in self.KEYS})

    def test_green_round_runs_on_task_model(self):
        self.add("opus (concurrency)")
        self.start(1, "green")
        self.scenario("green", [{"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        [call] = self.until(lambda: self.calls("claude"), "the green round's claude call")
        argv = call["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "opus")

    def test_set_value_wins_at_every_level(self):
        self.add("opus (concurrency)")
        key = "loop.implementer.model"
        self.ork("config-set", key, "m-p")
        self.assert_models("m-p", "P")
        self.ork(*SETTERS["J"](key, "m-j"))
        self.assert_models("m-j", "J")
        self.ork(*SETTERS["T"](key, "m-t"))
        self.assert_models("m-t", "T")
        self.assert_models("m-s", "S", self.cfg(f"{key}=m-s"))

    def test_set_value_equal_to_the_default_wins(self):
        self.ork("config-set", "loop.implementer.model", "sonnet")
        self.add("opus")
        self.assert_models("sonnet", "P")

    def test_green_model_of_the_profile_wins_for_green(self):
        self.add("opus (concurrency)")
        self.ork("config-set", "loop.green.model", "m-green")
        got = self.cfg()
        self.assertEqual(got["loop.green.model"], {"value": "m-green", "level": "P"})
        self.assertEqual(got["loop.implementer.model"], {"value": "opus", "level": "T"})

    def test_default_model_stays_at_level_default(self):
        self.assert_models("sonnet", "default")
        self.add("sonnet (cheap)")
        self.assert_models("sonnet", "default")

    def test_empty_model_or_no_task(self):
        for model in (None, "", "   "):
            with self.subTest(model=model):
                self.sql("UPDATE tasks SET model=? WHERE job='j' AND n=1", model)
                self.assert_models("sonnet", "default")
        harness.load_ork()
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        got = config.loop_config(c, "j", 99)
        for k in self.KEYS:
            self.assertEqual(got[k], ("sonnet", "default"), k)


class Issue322TimeLimits(harness.LoopJob):
    """#322: every way to set a time limit refuses a value that the runner cannot use."""

    MINUTES = ("loop.round_timeout_min", "loop.step_timeout_min")
    HOURS = ("loop.provider_wait_max_h", "loop.merge_wait_max_h", "notify.wait_hours")

    def test_values(self):
        for keys, good, bad in ((self.MINUTES, ("0.0167", "1", "120", "525600"), ("0", "0.001", "0.0166", "525601")),
                                (self.HOURS, ("0", "0.5", "24", "8760"), ("-0.1", "8761"))):
            for key in keys:
                for value in (*good, config.LOOP_KEYS[key][0]):
                    config.check_value(key, value)
                for value in (*bad, "-5", "1e308", "inf", "nan", "abc", "", "none"):
                    message = f"^{key} must be a number.*, got '{value}'$"
                    with self.subTest(key=key, value=value), self.assertRaisesRegex(core.Usage, message):
                        config.check_value(key, value)

    def test_every_setter_refuses(self):
        before = self.cfg()
        for setter in (("config-set", "loop.step_timeout_min", "{}"),
                       ("plan-set", "j", "--loop", "loop.step_timeout_min={}"),
                       ("task-set", "j", "1", "--loop", "loop.step_timeout_min={}"),
                       ("loop", "config", "j", "1", "--set", "loop.step_timeout_min={}"),
                       ("loop", "start", "j", "1", "--set", "loop.step_timeout_min={}"),
                       ("loop", "enqueue", "j", "1", "--set", "loop.step_timeout_min={}")):
            for value in ("0.001", "1e308"):
                with self.subTest(setter=setter, value=value):
                    self.assertIn("at least 1 second", self.ork(*setter[:-1], setter[-1].format(value), code=2))
        self.assertEqual(self.cfg(), before)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loops"), [(0,)])


class NumericKeys(harness.LoopJob):
    """Every key that the runner reads as a number refuses a value that is none."""

    WHOLE = ("loop.escalate_after", "loop.max_rounds", "loop.max_syncs", "loop.max_total_rounds", "loop.context_budget",
             "loop.claim_budget", "loop.claim_depth", "loop.max_auto_tasks_per_day", "memory.max_lines",
             "admission.max_starts_per_tick")
    WORDS = {"loop.parallel": ("none",), "budget.daily_usd": ("unset",), "budget.daily_tokens": ("unset",),
             "budget.loop_usd": ("unset", "none"), "admission.min_mem_gb": ("unset",), "admission.max_psi": ("unset",),
             "admission.min_disk_gb": ("unset",), "admission.slice_max": ("unset", "60%", "10737418240")}
    LIMITS = ("limit.collapse_lines", "limit.fix_lines", "watchdog.stale_minutes")

    def refuses(self, key, *values):
        for value in values:
            with self.subTest(key=key, value=value), self.assertRaisesRegex(core.Usage, f"^{key} must be .*, got '{value}'$"):
                config.check_value(key, value)

    def test_a_key_with_a_number_as_its_default_takes_only_numbers(self):
        for key, (default, _, _, _) in config.LOOP_KEYS.items():
            if re.fullmatch(r"[0-9.]+", default) or key in self.WORDS:
                for value in (default, *self.WORDS.get(key, ())):
                    config.check_value(key, value)
                self.refuses(key, "abc", "", "-5", "nan", "inf", "1e308")

    def test_the_kinds(self):
        for key in self.WHOLE:
            config.check_value(key, "0")
            config.check_value(key, "999999999")
            self.refuses(key, "2.5", "none", "unset")
        for key in ("loop.hidden_ratio", "loop.mutation.min_score"):
            config.check_value(key, "1")
            self.refuses(key, "1.1", "60%")
        for key, good, bad in (("loop.tick_s", "0.05", "0"), ("loop.parallel", "0", "unset"),
                               ("budget.daily_usd", "0.2", "none"), ("admission.settle_s", "0", "unset"),
                               ("admission.slice_max", "100%", "8G"), ("admission.slice_max", "12.5%", "0%")):
            config.check_value(key, good)
            self.refuses(key, bad)

    def test_every_setter_refuses(self):
        before = self.cfg()
        for setter in (("config-set", "loop.max_rounds", "abc"),
                       ("plan-set", "j", "--loop", "loop.max_rounds=abc"),
                       ("task-set", "j", "1", "--loop", "loop.max_rounds=abc"),
                       ("loop", "config", "j", "1", "--set", "loop.max_rounds=abc"),
                       ("loop", "start", "j", "1", "--set", "loop.max_rounds=abc"),
                       ("loop", "enqueue", "j", "1", "--set", "loop.max_rounds=abc")):
            with self.subTest(setter=setter):
                out = self.ork(*setter, code=2)
                self.assertIn("loop.max_rounds must be", out)
                self.assertIn("got 'abc'", out)
        self.assertEqual(self.cfg(), before)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loops"), [(0,)])

    def test_a_stored_value_still_loads(self):
        self.sql("INSERT INTO config VALUES('loop.max_rounds', 'abc', 'old')")
        self.assertEqual(self.cfg()["loop.max_rounds"], {"value": "abc", "level": "P"})
        self.assertIn("must be a whole number", self.ork("config-set", "loop.max_rounds", "abd", code=2))
        self.assertEqual(self.cfg()["loop.max_rounds"], {"value": "abc", "level": "P"})

    def test_the_limits_of_the_profile(self):
        for key in self.LIMITS:
            self.assertIn(f"{key} must be", self.ork("config-set", key, "abc", code=2))
            self.refuses(key, "abc", "", "2.5", "nan", "inf")
            for value in ("0", "40"):
                config.check_value(key, value)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM config"), [(0,)])
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        for key in self.LIMITS:
            self.sql("INSERT INTO config VALUES(?, 'abc', 'old')", key)
            self.assertEqual(core.limit(c, key), core.LIMIT_DEFAULTS[key])


if __name__ == "__main__":
    unittest.main()
