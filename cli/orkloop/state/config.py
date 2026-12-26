"""ork loop: configuration (design §13): the loop config keys, their levels and the effective values."""
import json
import re

from . import core, schema
from .core import Refused, Usage


def args_loop_config(ls):
    y = ls.add_parser("config", help="every loop config key with its effective value and level")
    y.add_argument("job"); y.add_argument("n", type=int)
    y.add_argument("--set", action="append", metavar="K=V", help="start-level value (repeatable)")
    y.add_argument("--json", action="store_true"); y.set_defaults(f=cmd_loop_config)


LOOP_ROLES = ("contract", "red", "green", "review", "acceptance", "judge", "claim_verify", "distill", "brief",
              "challenge")
LOOP_ROLE_PARENT = {"green": "implementer", "contract": "reviewer", "red": "reviewer", "review": "reviewer",
                    "claim_verify": "reviewer", "brief": "reviewer", "challenge": "reviewer"}
PROTECTED_GLOBS = ("**/conftest.py, pytest.ini, tox.ini, noxfile.py, setup.cfg, setup.py, pyproject.toml, "
                   "requirements*.txt, *.lock, uv.lock, poetry.lock, package.json, package-lock.json, "
                   "pnpm-lock.yaml, jest.config.*, vitest.config.*, Makefile, Cargo.toml, Cargo.lock, build.rs, "
                   ".cargo/**, **/sitecustomize.py, **/usercustomize.py, **/*.pth, **/pytest.py, **/_pytest/**, "
                   "**/unittest/**, CLAUDE.md, CLAUDE.local.md, AGENTS.md, .claude/**, .mcp.json, .github/**, "
                   ".gitea/**, ruff.toml, **/ruff.toml, .ruff.toml, .flake8, .pylintrc, pylintrc, mypy.ini, "
                   ".mypy.ini, pyrightconfig.json, ty.toml, .coveragerc, .pre-commit-config.yaml, lefthook.yml, "
                   ".githooks/**, tsconfig*.json, .eslintrc*, eslint.config.*, biome.json, .golangci.*")


def _loop_keys():
    """key -> (default, levels, live, help). Levels: P profile (config-set), J job (plan-set --loop),
    T task (task-set --loop), S start (--set). Every value is a string; users coerce at use."""
    k = {
        "loop.parallel": ("none", "P", True, "max loop units at once, or none (admission still applies)"),
        "loop.max_heavy": ("1", "P", True, "max steps running a suite at once over all loops, or none"),
        "loop.loose_check": ("off", "P", True, "on | off: after a merge the runner tries which changed pieces no "
                             "test holds (ork loose)"),
        "loop.loose_max_pieces": ("50", "P", True, "most pieces that ork loose tries per loop"),
        "loop.loose_max_min": ("60", "P", True, "most minutes of test runs of ork loose per loop"),
        "loop.tick_s": ("10", "P", True, "seconds between runner ticks"),
        "loop.launch_grace_s": ("15", "P", True, "seconds before a unit without rc and scope counts as lost"),
        "loop.auth_token_file": ("unset", "P", True, "agent token file under ~/.config/ (required)"),
        "loop.implementer.model": ("sonnet", "PJTS", False, "model for green (default: the model of the task)"),
        "loop.implementer.effort": ("high", "PJTS", False, "effort for green"),
        "loop.reviewer.model": ("opus", "PJTS", False, "model for contract, red, review, claim_verify, brief, challenge"),
        "loop.reviewer.effort": ("high", "PJTS", False, "effort for contract, red, review, claim_verify, brief, challenge"),
    }
    for role in LOOP_ROLES:
        parent = LOOP_ROLE_PARENT.get(role)
        for f in ("model", "effort"):
            default = k[f"loop.{parent}.{f}"][0] if parent else ("opus" if f == "model" else "high")
            why = f"unset: loop.{parent}.{f}" if parent else f"default {default}"
            k[f"loop.{role}.{f}"] = (default, "PJTS", False, f"{f} for {role} rounds ({why})")
    for role in LOOP_ROLES:
        k[f"loop.{role}.cmd"] = ("claude", "PJ", False, f"agent CLI for {role} rounds; ork adds the design §4 argv")
    k.update({
        "loop.escalate_after": ("2", "PJTS", False, "blocked rounds before green uses escalate_model"),
        "loop.escalate_model": ("opus", "PJTS", False, "green model once escalate_after is reached"),
        "loop.max_rounds": ("3", "PJTS", False, "blocked rounds before judge or park"),
        "loop.max_syncs": ("2", "PJTS", False, "base syncs after a land conflict before the loop parks"),
        "loop.max_total_rounds": ("12", "PJTS", False, "agent rounds before the loop parks"),
        "loop.round_timeout_min": ("120", "PJTS", False, "minutes per agent round"),
        "loop.step_timeout_min": ("60", "PJTS", False, "minutes per step"),
        "loop.unit_memory_max": ("25%", "PJTS", False,
                                 "MemoryMax of each round, step and step command: a share of the machine's memory "
                                 "(25%), a size (8G, 900M) or none"),
        "loop.provider_wait_max_h": ("6", "PJT", False, "hours of provider limits before parking"),
        "loop.merge_wait_max_h": ("24", "PJT", False, "hours waiting on a merge before parking"),
        "loop.ci.expect": ("unset", "PJTS", False,
                           "names of the checks that must appear on the PR, joined with ';'"),
        "loop.ci.missing_min": ("60", "PJTS", False,
                                "minutes a check of loop.ci.expect may be missing before the loop parks"),
        "loop.timeout_bin": ("/usr/bin/timeout", "P", False, "absolute path of timeout(1)"),
        "loop.tdd": ("auto", "PJTS", False, "auto | on | off: red before green"),
        "loop.suite_junit_cmd": ("unset", "PJ", False, "suite command writing JUnit to {junit}"),
        "loop.quick_check": ("unset", "PJ", False,
                             "a fast check such as a linter, run by green rounds and first in verify, for at most 10 "
                             "minutes, without network; {base} is the attempt's base commit; exit 0 passes, 1 is a "
                             "finding, anything else means that the check is broken and fails the step"),
        "loop.canary_template": ("pytest", "PJ", False, "canary test template"),
        "loop.setup_keep": (".venv/, node_modules/, target/", "PJ", False, "kept by the cleanup after red"),
        "loop.hidden_ratio": ("0.3", "PJTS", False, "minimum share of hidden tests"),
        "loop.property_tests": ("auto", "PJTS", False, "auto | on | off"),
        "loop.property_lib": ("hypothesis", "PJTS", False, "property-testing library"),
        "loop.test_globs": ("test_*.py, *_test.py, tests/**, **/tests/**, **/*.test.*, **/*.spec.*", "PJ", False,
                            "paths that are tests"),
        "loop.protected_globs": (PROTECTED_GLOBS, "PJ", False, "paths green may not change"),
        "loop.step_ro_paths": ("~/.local/bin, ~/.local/share/uv/python, ~/.cargo/bin, ~/.rustup/toolchains, "
                               "~/.nvm/versions, ~/.pyenv/versions", "P", False,
                               "read-only paths in the step sandbox"),
        "loop.step_path": ("~/.local/bin:/usr/local/bin:/usr/bin:/bin", "P", False, "PATH of rounds and steps"),
        "loop.mutation.cmd": ("unset", "PJT", False, "mutation testing command"),
        "loop.mutation.min_score": ("0.6", "PJT", False, "minimum mutation score"),
        "loop.mutation.score_regex": ("unset", "PJT", False,
                                      "regex for the tool's score line (multiline; group 1 the score, a non-empty "
                                      "group 2 marks a percentage); its last match on stdout, else stderr, is the "
                                      "score; unset: the built-in score and killed/total lines"),
        "loop.acceptance": ("on", "PJTS", False, "on | off: acceptance round after review pass"),
        "loop.merge_by": ("ork", "PJT", False,
                          "ork | person: who merges the pull request of a loop; with person ork leaves it open once it is "
                          "ready and only watches for the merge or the close"),
        "loop.merge_method": ("merge", "PJ", False, "merge | squash: how the land step merges a GitHub PR"),
        "loop.trial_suite": ("always", "PJ", False,
                             "always | moved | ci: always runs the suite in every trial merge; moved leaves it out "
                             "before the push of a new head to a GitHub PR, and there the checks named in "
                             "loop.ci.expect must run the suite on the PR's merge commit (what actions/checkout takes "
                             "by default); ci does as moved, and verify leaves the suite to the PR's checks too, until "
                             "they stay red without a log and the loop syncs; every name in loop.ci.expect counts as "
                             "proof, so that list must hold the checks that run the whole suite"),
        "loop.context_budget": ("60000", "PJTS", False, "prompt size budget"),
        "loop.claim_budget": ("5", "PJ", False, "claims per loop"),
        "loop.claim_depth": ("2", "PJ", False, "max depth of loops started from claims"),
        "loop.auto_approve": ("none", "P", True, "claim auto-approval rule"),
        "loop.max_auto_tasks_per_day": ("5", "P", True, "auto-approved tasks per day"),
        "loop.self_repo": ("unset", "P", False, "orkestra's own repo"),
        "loop.self_job": ("unset", "P", False, "job that takes claims against orkestra"),
        "memory.root": ("unset", "P", False, "memory store root"),
        "memory.project.<repo>": ("unset", "P", False, "memory project of a repo (key pattern)"),
        "memory.max_lines": ("200", "P", False, "max lines per memory file"),
        "memory.sync_cmd": ("unset", "P", False, "command run after a memory write"),
        "memory.auto_accept": ("off", "P", False, "on | off: accept distilled lessons without review"),
        "budget.daily_usd": ("unset", "P", True, "daily USD limit"),
        "budget.daily_tokens": ("unset", "P", True, "daily token limit"),
        "budget.loop_usd": ("20", "PJTS", False, "USD per loop before it parks (unset: no cap)"),
        "budget.round_usd": ("5", "PJTS", False, "USD per round (--max-budget-usd)"),
        "admission.min_mem_gb": ("6", "P", True, "min MemAvailable to start a unit"),
        "admission.max_psi": ("10", "P", True, "max memory pressure to start a unit"),
        "admission.settle_s": ("30", "P", True, "seconds a new unit settles before the next start"),
        "admission.reserve_gb": ("1.5", "P", True, "reserve for a unit without a recorded peak"),
        "admission.max_starts_per_tick": ("1", "P", True, "unit starts per tick"),
        "admission.min_disk_gb": ("20", "P", True, "min free disk to start a unit"),
        "admission.slice": ("ork.slice", "P", True, "systemd slice of rounds and step commands"),
        "admission.slice_max": ("60%", "P", True, "slice MemoryMax, share of MemTotal"),
        "admission.cpu_weight": ("20", "P", True, "slice CPUWeight, a whole number from 1 to 10000"),
        "admission.cpus": ("unset", "P", True,
                           "slice CPU cap in cores (above 0, below 10000, at most 2 decimals); none removes it, "
                           "unset leaves it as it is"),
        "notify.cmd": ("unset", "P", True, "notification command"),
        "notify.wait_hours": ("2", "P", True, "hours of waiting before one notification"),
    })
    return k


LOOP_KEYS = _loop_keys()
GATE_KEYS = ("loop.tdd", "loop.hidden_ratio", "loop.property_tests", "loop.property_lib", "loop.acceptance",
             "loop.mutation.cmd", "loop.mutation.min_score", "loop.mutation.score_regex", "loop.suite_junit_cmd",
             "loop.canary_template", "loop.test_globs", "loop.protected_globs", "loop.review.cmd",
             "loop.acceptance.cmd", "loop.judge.cmd")


def loop_key(key):
    """The LOOP_KEYS row of a key (memory.project.<repo> matches its pattern), or None."""
    if "<" in key:
        return None
    if key.startswith("memory.project.") and len(key) > len("memory.project."):
        return LOOP_KEYS["memory.project.<repo>"]
    return LOOP_KEYS.get(key)


def _weight_ok(value):
    return re.fullmatch(r"[0-9]{1,5}", value) is not None and 1 <= int(value) <= 10000


def _cpus_ok(value):
    return value in ("unset", "none") or (
        re.fullmatch(r"[0-9]{1,4}(\.[0-9]{1,2})?", value) is not None and float(value) > 0)


def _count_ok(value):
    return re.fullmatch(r"[0-9]{1,4}", value) is not None and 1 <= int(value) <= 9999


def _heavy_ok(value):
    return value == "none" or _count_ok(value)


def _memory_ok(value):
    return value == "none" or re.fullmatch(r"([1-9][0-9]?|100)%|[1-9][0-9]{0,5}[MG]", value) is not None


def _between(low, high):
    """The check of a number from low to high; nan and inf are no such number."""
    def ok(value):
        try:
            return low <= float(value) <= high
        except ValueError:
            return False
    return ok


def _whole_ok(value):
    return re.fullmatch(r"[0-9]{1,9}", value) is not None


def _or(check, *words):
    """check, which also takes each of words."""
    return lambda value: value in words or check(value)


def _slice_ok(value):
    return value == "unset" or re.fullmatch(r"([1-9][0-9]?(\.[0-9]+)?|100)%|[1-9][0-9]{6,15}", value) is not None


def _trial_suite_ok(value):
    return value in ("always", "moved", "ci")


def _on_off_ok(value):
    return value in ("on", "off")


def _merge_by_ok(value):
    return value in ("ork", "person")


def expected_checks(cfg):
    """The check names of loop.ci.expect in cfg (key -> value): split at ";", stripped, without empty names and
    repeats; unset, empty or no key: []."""
    names = (name.strip() for name in cfg.get("loop.ci.expect", "").split(";"))
    return list(dict.fromkeys(x for x in names if x not in ("", "unset")))


def not_posted(name):
    """The pending entry of an expected check that is not on the PR."""
    return f"{name} (expected, not posted)"


MINUTES = ("a number of minutes, at least 1 second (1/60) and at most 525600 (a year)", _between(1 / 60, 525600))
HOURS = ("a number of hours from 0 to 8760 (a year)", _between(0, 8760))
WHOLE = ("a whole number from 0 to 999999999", _whole_ok)
NUMBER = ("a number from 0 to 1000000000000", _between(0, 1e12))
UNSET = ("unset or a number from 0 to 1000000000000", _or(NUMBER[1], "unset"))
SHARE = ("a number from 0 to 1", _between(0, 1))
VALUE_CHECKS = {
    "loop.parallel": ("none or a whole number from 0 to 999999999", _or(_whole_ok, "none")),
    "loop.tick_s": ("a number of seconds from 0.01 to 86400 (a day)", _between(0.01, 86400)),
    "loop.launch_grace_s": NUMBER,
    "loop.escalate_after": WHOLE,
    "loop.max_rounds": WHOLE,
    "loop.max_syncs": WHOLE,
    "loop.max_total_rounds": WHOLE,
    "loop.hidden_ratio": SHARE,
    "loop.mutation.min_score": SHARE,
    "loop.context_budget": WHOLE,
    "loop.claim_budget": WHOLE,
    "loop.claim_depth": WHOLE,
    "loop.max_auto_tasks_per_day": WHOLE,
    "memory.max_lines": WHOLE,
    "budget.daily_usd": UNSET,
    "budget.daily_tokens": UNSET,
    "budget.loop_usd": ("unset, none or a number from 0 to 1000000000000", _or(NUMBER[1], "unset", "none")),
    "budget.round_usd": NUMBER,
    "admission.min_mem_gb": UNSET,
    "admission.max_psi": UNSET,
    "admission.min_disk_gb": UNSET,
    "admission.settle_s": NUMBER,
    "admission.reserve_gb": NUMBER,
    "admission.max_starts_per_tick": WHOLE,
    "admission.slice_max": ("unset, a share from 1% to 100% or a number of bytes", _slice_ok),
    "limit.collapse_lines": WHOLE,
    "limit.fix_lines": WHOLE,
    "watchdog.stale_minutes": WHOLE,
    "loop.round_timeout_min": MINUTES,
    "loop.step_timeout_min": MINUTES,
    "loop.provider_wait_max_h": HOURS,
    "loop.merge_wait_max_h": HOURS,
    "notify.wait_hours": HOURS,
    "loop.ci.missing_min": ("a whole number from 1 to 9999", _count_ok),
    "loop.loose_check": ("on or off", _on_off_ok),
    "loop.loose_max_pieces": WHOLE,
    "loop.loose_max_min": MINUTES,
    "loop.max_heavy": ("none or a whole number from 1 to 9999", _heavy_ok),
    "loop.unit_memory_max": ("none, a share from 1% to 100% or a size such as 8G or 900M", _memory_ok),
    "loop.trial_suite": ("always, moved or ci", _trial_suite_ok),
    "loop.merge_by": ("ork or person", _merge_by_ok),
    "admission.cpu_weight": ("a whole number from 1 to 10000", _weight_ok),
    "admission.cpus": ("unset, none or a number of cores above 0 and below 10000 with at most 2 decimals", _cpus_ok),
}


def check_value(key, value):
    """Usage (exit 2) when a key with a check in VALUE_CHECKS gets a value it does not accept."""
    check = VALUE_CHECKS.get(key)
    if check and not check[1](value):
        raise Usage(f"{key} must be {check[0]}, got {value!r}")


def loop_sets(pairs, level):
    """Parse repeated k=v (--loop, --set) for one level: unknown key -> Usage (exit 2), a key §13 does
    not allow at this level -> Refused (exit 3). Nothing is written before every pair passes."""
    out = {}
    for pair in pairs or ():
        key, eq, value = pair.partition("=")
        if not eq:
            raise Usage(f"expected key=value, got {pair!r}")
        row = loop_key(key)
        if row is None:
            raise Usage(f"unknown key {key}; known: {', '.join(LOOP_KEYS)}")
        if level not in row[1]:
            raise Refused(f"{key} cannot be set at level {level}; its levels are {row[1]}")
        check_value(key, value)
        out[key] = value
    return out


def loop_config(c, job, n, start=None):
    """Effective loop configuration: key -> (value, level), later level winning (P < J < T < S).
    start holds the S values, already checked by loop_sets. When no level sets loop.implementer.model,
    the first word of the model of the task is used, at level T, unless it is empty or the default. A
    role's model or effort set at no level takes its parent's (value, level), see LOOP_ROLE_PARENT."""
    prof = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM config")}
    j = c.execute("SELECT loop_config FROM jobs WHERE id=?", (job,)).fetchone()
    t = c.execute("SELECT loop_config, model FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
    layers = (("P", prof), ("J", json.loads((j and j["loop_config"]) or "{}")),
              ("T", json.loads((t and t["loop_config"]) or "{}")), ("S", start or {}))
    keys = [k for k in LOOP_KEYS if "<" not in k]
    keys += sorted(k for k in prof if k.startswith("memory.project.") and loop_key(k))
    out = {}
    for key in keys:
        out[key] = (loop_key(key)[0], "default")
        for level, layer in layers:
            if key in layer and (level in "PS" or level in loop_key(key)[1]):
                out[key] = (layer[key], level)
    value, level = out["loop.implementer.model"]
    words = ((t and t["model"]) or "").split()
    if level == "default" and words and words[0] != value:
        out["loop.implementer.model"] = (words[0], "T")
    for role, parent in LOOP_ROLE_PARENT.items():
        for f in ("model", "effort"):
            if out[f"loop.{role}.{f}"][1] == "default":
                out[f"loop.{role}.{f}"] = out[f"loop.{parent}.{f}"]
    return out


def cmd_loop_config(a):
    start = loop_sets(a.set, "S")
    c = schema.db()
    core.get_job(c, a.job)
    if not c.execute("SELECT 1 FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone():
        raise Usage(f"no task T{a.n} in {a.job}")
    cfg = loop_config(c, a.job, a.n, start)
    if a.json:
        print(json.dumps({k: {"value": v, "level": lv} for k, (v, lv) in cfg.items()}, indent=1))
        return
    for k, (v, lv) in cfg.items():
        print(f"{k} = {v}  ({lv})")
