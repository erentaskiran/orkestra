"""The limits of one loop as rows, and what the stop of a parked loop wants, as data (ork snapshot). It reads only."""
import json
import math
import os
import posixpath
import shlex

from . import allow, control, store, systemd
from .admission import loop_usd_limit
from .phase import MOST_CHALLENGES
from ..guards.guards import match_globs
from ..round import collect, inputs
from ..sandbox.isolation import worktree_pointer_ok
from ..state import briefs, core
from ..state.config import LOOP_KEYS
from ..step import steps


TOTAL, BLOCKED, SYNCS, USD = "loop.max_total_rounds", "loop.max_rounds", "loop.max_syncs", "budget.loop_usd"
ROUND_USD = "budget.round_usd"
LIMIT_PARKS = ("max-rounds", "max-total-rounds", "loop-usd", "max-challenges", "timeout-twice", "budget-hit-twice")
RAN_AFTER_WORK = ("verify", "land", "sync")


def frozen(text):
    """The frozen config of a loop as key -> value, None when it cannot be read."""
    try:
        cfg = {key: entry["value"] for key, entry in json.loads(text).items()}
        for key in (TOTAL, BLOCKED, SYNCS):
            int(cfg.get(key, LOOP_KEYS[key][0]))
        loop_usd_limit(cfg)
        float(cfg.get(ROUND_USD, LOOP_KEYS[ROUND_USD][0]))
    except (*store.CORRUPT_CONFIG, RecursionError):
        return None
    return cfg


def plain(value):
    return int(value) if float(value).is_integer() else value


def ran(units, role):
    return sum(u["role"] == role and u["outcome"] == "ok" for u in units)


def rows(loop, cfg, units, total, blocked, usd):
    """The limits of a loop: {limit, unit, used, allowed}; allowed is None for a limit that is off."""
    def row(limit, unit, used, allowed):
        return {"limit": limit, "unit": unit, "used": used, "allowed": None if allowed is None else plain(allowed)}

    whole = {key: int(cfg.get(key, LOOP_KEYS[key][0])) for key in (TOTAL, BLOCKED, SYNCS)}
    out = [row(TOTAL, "rounds", total, whole[TOTAL]), row(BLOCKED, "rounds", blocked, whole[BLOCKED]),
           row(SYNCS, "syncs", ran(units, "sync"), whole[SYNCS]), row(USD, "usd", usd, loop_usd_limit(cfg))]
    if loop["issue"] is not None:
        out.append(row("challenges", "rounds", ran(units, "challenge"), MOST_CHALLENGES))
    return out


def wanted(limit, unit, wants, answer="allow", claimed=False):
    return {"limit": limit, "unit": unit, "wants": wants, "claimed": claimed, "answer": answer}


def reached(limits, cfg):
    """A row for each limit of rounds and money that is used up."""
    out = []
    for row in limits:
        limit, used, allowed = row["limit"], row["used"], row["allowed"]
        if limit not in (TOTAL, BLOCKED, USD) or allowed is None or used < allowed:
            continue
        if limit != USD:
            out.append(wanted(limit, row["unit"], used + 1))
            continue
        step = float(cfg.get(ROUND_USD, LOOP_KEYS[ROUND_USD][0]))
        value = math.floor((used + step) * 1e6) / 1e6
        if value > used and value > allowed:
            out.append(wanted(limit, row["unit"], plain(value)))
        else:
            out.append(wanted(limit, row["unit"], None, "unknown"))
    return out


def result_of(unit):
    """The structured result of a round, {} when it is gone or unreadable."""
    try:
        said = (collect.loop_json(store.loop_read(unit["dir"], "out.json") or "") or {}).get("structured_output")
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return {}
    return said if isinstance(said, dict) else {}


def needed(result):
    """needs_files of a result, None when the result does not have the list."""
    paths = result.get("needs_files")
    return [p for p in paths if isinstance(p, str) and p] if isinstance(paths, list) else None


def refused_by(unit):
    """The files that a verify step refused."""
    try:
        report = collect.loop_json(store.loop_read(unit["dir"], inputs.VERIFY_FILE) or "") or {}
        paths = report.get("refused")
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return []
    return [p for p in paths if isinstance(p, str) and p] if isinstance(paths, list) else []


def last_refused(units, before):
    verify = next((u for u in reversed(units) if u["role"] == "verify" and u["kind"] == "step"
                   and u["outcome"] == "ok" and u["seq"] < before), None)
    return refused_by(verify) if verify else []


def claims_of(unit, units):
    """(path, claimed, named change) for each file that the result of round unit names."""
    seen = {posixpath.normpath(p) for p in last_refused(units, unit["seq"])}
    result = result_of(unit)
    listed = result.get("needs_changes")
    named = {}
    for entry in listed if isinstance(listed, list) else ():
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            named.setdefault(posixpath.normpath(entry["path"]), entry)
    return [(p, posixpath.normpath(p) not in seen, named.get(posixpath.normpath(p))) for p in needed(result) or ()]


def blocked_files(units):
    """(path, claimed, named change) for the files of a max-rounds stop: of the verify step or blocked green round that ran last,
    looking past judge rounds and the steps that only follow a round."""
    last = next((u for u in reversed(units) if u["outcome"] == "ok" and (
        u["role"] != "judge" if u["kind"] == "round" else u["role"] in RAN_AFTER_WORK)), None)
    if last is None:
        return []
    if last["kind"] == "step":
        return [(p, False, None) for p in refused_by(last)] if last["role"] == "verify" else []
    if last["role"] == "green" and result_of(last).get("status") == "blocked":
        return claims_of(last, units)
    return []


def file_answer(c, loop, path):
    """(the path, answer) for one file: what `ork loop resume --allow-file` and verify say about it now."""
    try:
        if loop["attempt"]:
            at = c.execute("SELECT wt FROM attempts WHERE id=?", (loop["attempt"],)).fetchone()
            job = c.execute("SELECT repo FROM jobs WHERE id=?", (loop["job"],)).fetchone()
            common = steps.step_git(job["repo"], "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
            if not os.path.isdir(at["wt"]) or not worktree_pointer_ok(at["wt"], common):
                return path, "unknown"
        try:
            name = control.checked_files(c, loop, [path])[0]
        except core.Refused:
            return path, "never"
        if name in allow.files(c, loop["id"]):
            return name, "already"
        task = c.execute("SELECT brief, brief_text FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()
        text = task["brief_text"]
        if not text and task["brief"]:
            with open(task["brief"]) as f:
                text = f.read()
        cfg = store.loop_cfg(c, loop)
        if not briefs.in_scope(name, briefs.brief_paths(text or "")):
            return name, "allow"
        tdd = store.loop_tdd(cfg, c.execute("SELECT 1 FROM baseline WHERE loop=?", (loop["id"],)).fetchone() is not None)
        tests = [g.strip() for g in cfg["loop.test_globs"].split(",") if g.strip()]
        return name, "allow" if tdd and match_globs(name, tests) else "already"
    except (core.Failed, core.Usage, OSError, TypeError, ValueError, KeyError):
        return path, "unknown"


def work_file(c, loop, path):
    """The bytes of path in the worktree of loop, None when it cannot be read."""
    at = c.execute("SELECT wt FROM attempts WHERE id=?", (loop["attempt"],)).fetchone() if loop["attempt"] else None
    return allow.read_work(at["wt"], path) if at and at["wt"] else None


def shown_change(c, loop, path, entry):
    """The change of a row: entry when it fits the work of the loop and the snapshot hides nothing in it, else None."""
    from . import snapshot
    change = None if entry is None else allow.change_in(work_file(c, loop, path), entry)
    if change is None:
        return None
    prof = {k: str(v) for k, v in store.loop_profile(c).items() if v is not None}
    return change if snapshot.hide(change, snapshot.secrets(prof)) == change else None


def file_rows(c, loop, files):
    out, seen = [], set()
    for path, claimed, entry in files:
        if posixpath.normpath(path) in seen:
            continue
        seen.add(posixpath.normpath(path))
        name, answer = file_answer(c, loop, path)
        out.append({**wanted("files", "file", name, answer, claimed), "change": shown_change(c, loop, name, entry),
                    "change_command": None})
    return out


def change_command(loop, cfg, units, row):
    """The one shell line that allows the change of row and nothing else, None when there is none to print."""
    if row["change"] is None or row["answer"] not in ("allow", "already") or not {TOTAL, BLOCKED} <= set(cfg):
        return None
    words = ["ork", "loop", "resume", f"L{loop['id']}"]
    if loop["park_reason"] == "max-rounds" and (loop["phase"] == "green" or any(u["phase"] == "green" for u in units)):
        words += ["--phase", "green"]
    words += ["--since", str(store.since(loop["updated"], [u["ended"] for u in units]))]
    path = row["wants"]
    words += [f"--allow-change={path}"] if path.startswith("-") else ["--allow-change", path]
    return shlex.join(words)


def memory_hit(unit):
    """True when the failed unit, or the command that made a step fail, was killed at its own memory limit, False
    when a process was killed for memory in another way, None without such a kill."""
    found = [systemd.memory_hit(unit["dir"])]
    if unit["kind"] == "step":
        try:
            names = os.listdir(unit["dir"])
        except OSError:
            names = []
        commands = [int(n[1:]) for n in names if n[:1] == "c" and n[1:].isdigit()]
        if commands:
            d = os.path.join(unit["dir"], f"c{max(commands)}")
            if (store.loop_read(d, "rc") or "").strip() != "0":
                found.append(systemd.memory_hit(d))
    return True if True in found else False if False in found else None


def last_with(units, outcome):
    return next((u for u in reversed(units) if u["outcome"] == outcome), None)


def judged(c, loop, cfg, units, limits):
    """(about, wants) of the stop of parked loop."""
    reason = loop["park_reason"]
    if reason == "question":
        asked = next((u for u in reversed(units) if u["kind"] == "round"), None)
        paths = needed(result_of(asked)) if asked else None
        if paths is None:
            return "unknown", []
        if not paths:
            return "other", []
        files = file_rows(c, loop, claims_of(asked, units))
        if not any(row["answer"] in ("allow", "never") for row in files):
            return "unknown", files
        return "limit", files + reached(limits, cfg)
    if reason == "failed-twice":
        failed = last_with(units, "failed")
        hit = memory_hit(failed) if failed else None
        if hit is None:
            return "other", []
        if not hit:
            return "unknown", []
        return "limit", [wanted(systemd.MEMORY_KEY, "bytes", None, "unknown")] + reached(limits, cfg)
    if reason not in LIMIT_PARKS:
        return "other", []
    out = reached(limits, cfg)
    if reason == "max-rounds":
        out = file_rows(c, loop, blocked_files(units)) + out
    elif reason == "max-challenges":
        out.append(wanted("challenges", "rounds", ran(units, "challenge") + 1))
    elif reason == "timeout-twice":
        late = last_with(units, "timeout")
        if late is None:
            return "unknown", []
        key = "loop.round_timeout_min" if late["kind"] == "round" else "loop.step_timeout_min"
        out.append(wanted(key, "minutes", None, "unknown"))
    elif reason == "budget-hit-twice":
        out.append(wanted(ROUND_USD, "usd", None, "never"))
    return "limit", out


def command(loop, cfg, units, wants):
    """The one shell line that allows every row with answer allow, None when there is none to print."""
    answers = {row["answer"] for row in wants}
    if "allow" not in answers or answers & {"never", "unknown"} or not {TOTAL, BLOCKED} <= set(cfg):
        return None
    words = ["ork", "loop", "resume", f"L{loop['id']}"]
    if loop["park_reason"] == "max-rounds":
        if loop["phase"] != "green" and not any(u["phase"] == "green" for u in units):
            return None
        words += ["--phase", "green"]
    for row in wants:
        if row["answer"] != "allow":
            continue
        if row["limit"] == "files":
            path = row["wants"]
            words += [f"--allow-file={path}"] if path.startswith("-") else ["--allow-file", path]
        elif row["limit"] == USD:
            words += ["--set", f"{USD}={row['wants']}"]
    return shlex.join(words)


def stop_data(c, loop, cfg, units, limits):
    """The keys about, wants and command of the stop of parked loop; cfg and limits are None when its config cannot
    be read."""
    if cfg is None:
        other = loop["park_reason"] not in (*LIMIT_PARKS, "question", "failed-twice")
        return {"about": "other" if other else "unknown", "wants": [], "command": None}
    about, wants = judged(c, loop, cfg, units, limits)
    for row in wants:
        if row["limit"] == "files":
            row["change_command"] = change_command(loop, cfg, units, row)
    return {"about": about, "wants": wants, "command": command(loop, cfg, units, wants)}
