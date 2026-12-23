"""ork loop: rounds (design §4): the round wrapper, launch, collect, classify and advance."""
import calendar
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
import uuid

from . import check, core, flow, steps, tdd
from .admission import loop_budget_hit
from .config import LOOP_KEYS
from .core import Refused, Usage
from .isolation import git_config_hash, git_safe_args, round_bwrap_argv
from .phase import loop_transition
from .prompt import build_prompt, load_schema, scope_command, validate_result

LOOP_PHASE_ROLE = {"contract": "contract", "red": "red", "green": "green", "review": "review", "judge": "judge",
                   "acceptance": "acceptance", "distill": "distill"}
LOOP_WRITE_ROLES = ("red", "green")
ORK_BASH_DENY = ("Bash(ork:*)",
                 *(f"Bash({run}{path}*)" for run in ("", "python3 ", "python3 -I ")
                   for path in ("ork.py", "./ork.py", "scripts/ork.py", "./scripts/ork.py", "/*/ork.py")))
LOOP_RETRY = ("invalid", "budget-hit", "failed", "lost", "timeout")
LOOP_TS = "%Y-%m-%dT%H:%M:%SZ"
COMPACTED = ".ork-compacted"
LOOP_WRAPPER = ('ulimit -c 0; D="$1"; W="$2"; TO="$3"; T="$4"; shift 4; cd "$W" && '
                '"$TO" --kill-after=30s "$T" "$@" <"$D/prompt.txt" >"$D/out.json" 2>"$D/err.log"; r=$?; '
                'cat {cgroup}"$(cut -d: -f3 /proc/self/cgroup)/memory.peak" >"$D/peak" 2>/dev/null; '
                'echo $r >"$D/rc"')
ROUND_TOKEN_FD = 'exec 3<"$1" || { echo "ork: cannot open the agent token file" >&2; exit 125; }; shift; exec "$@"'
ROUND_TOKEN_EXEC = ('read -r CLAUDE_CODE_OAUTH_TOKEN <&3; exec 3<&-; [ -n "$CLAUDE_CODE_OAUTH_TOKEN" ] || '
                    '{ echo "ork: the agent token file is empty" >&2; exit 125; }; export CLAUDE_CODE_OAUTH_TOKEN; '
                    'exec "$@"')
LOOP_FILE_TOOLS = frozenset({"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "Glob", "Grep"})
LOOP_TRANSIENT_TICKS = 3
LOOP_RATE = re.compile(r"usage.?limit|rate.?limit|quota", re.I)
LOOP_POLICY = re.compile(r"polic|safety|refus", re.I)
LOOP_NO_SANDBOX = re.compile(r"sandbox required but unavailable|sandbox unavailable detail:"
                             r"|sandbox\.failIfUnavailable=false to allow unsandboxed execution"
                             r"|the sandbox cannot run on this machine yet", re.I)
LOOP_NO_SANDBOX_BWRAP = re.compile(r"^bwrap: .*", re.M)
LOOP_NO_SANDBOX_RESULT = re.compile(r"^[ \t]*(?:error:[ \t]*)?(?:" + LOOP_NO_SANDBOX.pattern + ")", re.I | re.M)


def loop_clock():
    """Epoch seconds for unit timestamps (design §4): ORK_CLOCK (a file holding epoch seconds, or the number
    itself), else the real time."""
    v = os.environ.get("ORK_CLOCK")
    if v:
        try:
            if os.path.isfile(v):
                with open(v) as f:
                    return int(float(f.read().strip()))
            return int(float(v))
        except ValueError:
            pass
    return int(time.time())


def loop_ts(t):
    return time.strftime(LOOP_TS, time.gmtime(t))


def loop_epoch(ts):
    return calendar.timegm(time.strptime(ts, LOOP_TS))


def loop_sess():
    return os.path.expanduser(os.environ.get("ORK_SESSIONS", "~/.local/share/orkestra-sessions"))


DEFAULT_STATE = "~/.local/state/orkestra"


def state_is_default():
    return os.path.abspath(core.STATE) == os.path.abspath(os.path.expanduser(DEFAULT_STATE))


def unit_tag():
    env = os.environ.get("ORK_UNIT_TAG")
    if env is not None:
        if env and not re.fullmatch(r"[a-z0-9]{1,12}", env):
            raise Usage("ORK_UNIT_TAG must match [a-z0-9]{1,12} (or be empty for no tag)")
        return env
    if state_is_default():
        return ""
    return hashlib.sha256(os.path.realpath(core.STATE).encode()).hexdigest()[:6]


def unit_name(rest):
    tag = unit_tag()
    return f"ork-{tag}-{rest}" if tag else f"ork-{rest}"


def path_within(path, root):
    """True when the realpath of path equals the realpath of root or lies inside it."""
    real, base = os.path.realpath(path), os.path.realpath(root)
    return real == base or real.startswith(base.rstrip(os.sep) + os.sep)


def raw_hidden_root():
    env = os.environ.get("ORK_HIDDEN")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    if not state_is_default():
        return os.path.abspath(core.STATE) + "-hidden"
    return os.path.expanduser("~/.local/share/orkestra-hidden")


def raw_cache_root():
    env = os.environ.get("ORK_AGENT_CACHE")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    if not state_is_default():
        return os.path.abspath(core.STATE) + "-cache/agent"
    return os.path.expanduser("~/.cache/orkestra/agent")


def loop_hidden_root():
    """The directory holding every loop's HIDDEN dir: ORK_HIDDEN (refused unless its realpath is under $HOME, so the
    hidden store stays inside the round sandbox's denied home, and refused when its realpath equals, lies inside or
    contains STATE, the sessions dir or the agent-cache root), else <STATE>-hidden for a non-default STATE, else
    ~/.local/share/orkestra-hidden."""
    root = raw_hidden_root()
    env = os.environ.get("ORK_HIDDEN")
    if env:
        home = os.path.realpath(os.path.expanduser("~"))
        real = os.path.realpath(root)
        if real == home or not real.startswith(home.rstrip(os.sep) + os.sep):
            raise Usage(f"ORK_HIDDEN {env!r} must be under $HOME ({home}); the hidden tests must stay inside the "
                        "sandbox's unreadable home")
        for name, other in (("STATE", core.STATE), ("the sessions dir", loop_sess()),
                            ("the agent-cache root", raw_cache_root())):
            if path_within(root, other) or path_within(other, root):
                raise Usage(f"ORK_HIDDEN {env!r} ({real}) overlaps {name} {os.path.realpath(other)}; the hidden "
                            "tests would be readable by a round or cut a round off from its own files")
    return root


def sandbox_masks():
    """Realpaths of STATE, the hidden root, the agent-cache root and the sessions dir that exist and lie outside
    $HOME, in that order without duplicates: each becomes an empty tmpfs in round and step sandboxes."""
    home = os.path.realpath(os.path.expanduser("~"))
    prefix = home.rstrip(os.sep) + os.sep
    out = []
    for root in (core.STATE, loop_hidden_root(), loop_cache_root(), loop_sess()):
        real = os.path.realpath(root)
        if real in out or not os.path.isdir(real) or real == home or real.startswith(prefix):
            continue
        out.append(real)
    return out


def loop_cache_root():
    """The directory holding L<id>/u<seq> round caches: ORK_AGENT_CACHE (refused when its realpath equals or lies
    inside STATE, the sessions dir or the hidden root), else <STATE>-cache/agent for a non-default STATE, else
    ~/.cache/orkestra/agent."""
    root = raw_cache_root()
    if os.environ.get("ORK_AGENT_CACHE"):
        for name, other in (("STATE", core.STATE), ("the sessions dir", loop_sess()),
                            ("the hidden root", raw_hidden_root())):
            if path_within(root, other):
                raise Usage(f"ORK_AGENT_CACHE {os.environ['ORK_AGENT_CACHE']!r} ({os.path.realpath(root)}) lies "
                            f"inside {name} {os.path.realpath(other)}; a round could not use its cache")
    return root


def loop_hidden(lid):
    return os.path.join(loop_hidden_root(), f"L{lid}")


def loop_round_tmp(lid, role, cache):
    return os.path.join(loop_hidden(lid), ".tmp") if role == "red" else cache


BRIDGE_SOCKET_MAX = 108
BRIDGE_SOCKET_NAME = "claude-socks-" + "0" * 16 + ".sock"
TMPDIR_MAX = BRIDGE_SOCKET_MAX - len("/" + BRIDGE_SOCKET_NAME)


def tmpdir_max():
    """The longest TMPDIR in bytes that leaves room for the agent CLI's sandbox bridge socket; ORK_TEST_TMPDIR_MAX
    (digits only) overrides it and is for tests only."""
    v = os.environ.get("ORK_TEST_TMPDIR_MAX", "")
    return int(v) if v.isascii() and v.isdigit() else TMPDIR_MAX


def round_tmp_problem(tmp):
    """None when the round's CLAUDE_CODE_TMPDIR and TMPDIR under tmp leave room for the bridge socket, else the
    refusal text for the first one that is too long."""
    limit = tmpdir_max()
    for name in ("cli", "tmp"):
        p = os.path.join(tmp, name)
        n = len(os.fsencode(p))
        if n > limit:
            return (f"round TMPDIR {p} is {n} bytes; the agent CLI's sandbox bridge socket "
                    f"<TMPDIR>/claude-socks-<16 hex>.sock must fit in {BRIDGE_SOCKET_MAX} bytes, so TMPDIR may be "
                    f"at most {limit}; shorten ORK_AGENT_CACHE, ORK_HIDDEN or ORK_STATE")
    return None


def round_store_overlap(wt, common, ro):
    """Raise Refused when the hidden root equals, lies inside or contains the worktree or the git common dir, or lies
    inside a loop.step_ro_paths entry, or when the agent-cache root equals or lies inside the worktree or the common
    dir: a round could read the hidden tests or lose its own files."""
    hidden, cache = loop_hidden_root(), loop_cache_root()
    for name, other in (("the worktree", wt), ("the git common dir", common)):
        if path_within(hidden, other) or path_within(other, hidden):
            raise Refused(f"ORK_HIDDEN root {os.path.realpath(hidden)} overlaps {name} {os.path.realpath(other)}; "
                          "the hidden tests would be readable by a round or hide its worktree")
    for r in ro:
        if path_within(hidden, r):
            raise Refused(f"ORK_HIDDEN root {os.path.realpath(hidden)} lies inside the loop.step_ro_paths entry "
                          f"{os.path.realpath(r)}; the hidden tests would be readable by a round")
    for name, other in (("the worktree", wt), ("the git common dir", common)):
        if path_within(cache, other):
            raise Refused(f"ORK_AGENT_CACHE root {os.path.realpath(cache)} lies inside {name} "
                          f"{os.path.realpath(other)}")


def loop_unit_paths(lid, seq):
    """(D, C, CACHE) of design §4 for unit u<seq> of loop L<id>."""
    return (os.path.join(os.path.abspath(core.STATE), "loops", f"L{lid}", f"u{seq}"),
            os.path.join(loop_sess(), f"L{lid}", f"u{seq}"),
            os.path.join(loop_cache_root(), f"L{lid}", f"u{seq}"))


def loop_read(d, name):
    try:
        with open(os.path.join(d, name), errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return None


def loop_profile(c):
    return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM config")}


def loop_live(prof, key):
    return prof.get(key, LOOP_KEYS[key][0])


JOB_KEYS = {"job.suite": "SUITE", "job.setup": "SETUP"}
JOB_STORED = "the job's SUITE and SETUP stored: the loop had none"
CORRUPT_CONFIG = (TypeError, ValueError, KeyError, AttributeError)


def job_values(job, level="J"):
    """The job's SUITE and SETUP as entries of a loop's frozen config (#368); an unset one is ""."""
    return {"job.suite": {"value": job["suite"] or "", "level": level},
            "job.setup": {"value": job["setup"] or "", "level": level}}


def job_stored(config):
    """Whether a loop's frozen config holds the SUITE and SETUP (a loop of an older ork has none)."""
    return all(key in config for key in JOB_KEYS)


def take_command(loop):
    """The command that gives the loop the job's SUITE and SETUP, as a hint names it (#415)."""
    return f"ork loop resume L{loop['id']} --take-job-suite" + (
        ", which also resumes the loop" if loop["state"] in ("paused", "parked") else "")


def store_job(c, loop):
    """Store the job's SUITE and SETUP in the loop's config when it has none (#368). The caller holds the state lock
    and commits."""
    config = json.loads(c.execute("SELECT config FROM loops WHERE id=?", (loop["id"],)).fetchone()[0])
    if not job_stored(config):
        config.update(job_values(core.get_job(c, loop["job"])))
        c.execute("UPDATE loops SET config=? WHERE id=?", (json.dumps(config), loop["id"]))
        core.event(c, loop["job"], f"L{loop['id']}", "loop-config", JOB_STORED)


def store_job_all(c, job):
    """store_job for every loop of the job that is not done or cancelled, before the job's values change (#415). A
    loop whose config loop_cfg cannot read stays as it is. The caller holds the state lock and commits."""
    for loop in c.execute("SELECT * FROM loops WHERE job=? AND state NOT IN ('done','cancelled') ORDER BY id",
                          (job,)).fetchall():
        try:
            loop_cfg(c, loop)
        except CORRUPT_CONFIG:
            continue
        store_job(c, loop)


def loop_pin(c, loop):
    """The loops row, with the job's SUITE and SETUP stored in its config now when it had none (#368)."""
    if job_stored(json.loads(loop["config"])):
        return loop
    with core.locked():
        store_job(c, loop)
        c.commit()
    return c.execute("SELECT * FROM loops WHERE id=?", (loop["id"],)).fetchone()


def loop_cfg(c, loop):
    """The loop's configuration frozen at start (C3), with the live keys of design §13 read now: key -> value.
    A loop without a stored SUITE and SETUP gets the job's (#368). A corrupt config column raises (Q8 parks that
    loop)."""
    config = json.loads(loop["config"])
    if not job_stored(config):
        config.update(job_values(core.get_job(c, loop["job"])))
    cfg = {k: v["value"] for k, v in config.items()}
    prof = loop_profile(c)
    cfg.update({k: prof.get(k, row[0]) for k, row in LOOP_KEYS.items() if row[2]})
    return cfg


def loop_tdd(cfg, baseline=None):
    """loop.tdd as a bool. auto: on when the start step recorded a baseline, i.e. loop.suite_junit_cmd is set
    and gave a JUnit report on the base (T1); a caller that passes no baseline gets whether the suite is set."""
    v = cfg["loop.tdd"]
    if v != "auto":
        return v == "on"
    return cfg["loop.suite_junit_cmd"] not in ("", "unset") if baseline is None else baseline


def loop_state(c, loop, cfg):
    """The loops row as the dict loop_transition takes."""
    d = dict(loop)
    phases = [r["phase"] for r in c.execute("SELECT phase FROM loop_units WHERE loop=? ORDER BY seq", (loop["id"],))]
    d["reached"] = list(dict.fromkeys(["start", "contract", *phases, loop["phase"]]))
    d["open_blockers"] = json.loads(loop["open_blockers"] or "[]")
    d["syncs"] = c.execute("SELECT COUNT(*) FROM loop_units WHERE loop=? AND kind='step' AND role='sync' AND "
                           "outcome='ok'", (loop["id"],)).fetchone()[0]
    d["tdd"] = loop_tdd(cfg, c.execute("SELECT 1 FROM baseline WHERE loop=?", (loop["id"],)).fetchone() is not None)
    return d


def loop_apply(c, loop, new, detail=None):
    """Write a loop_transition result back to the loops row, with its phase and parked events. A detail is
    appended to the parked event's text; park_reason itself stays the bare reason."""
    c.execute("UPDATE loops SET phase=?, state=?, blocked_rounds=?, judged_at_max=?, open_blockers=?, park_reason=?,"
              " updated=? WHERE id=?", (new["phase"], new["state"], new.get("blocked_rounds") or 0,
                                        new.get("judged_at_max") or 0, json.dumps(new["open_blockers"]),
                                        new.get("park_reason"), core.now(), loop["id"]))
    ref = f"L{loop['id']}"
    if new["phase"] != loop["phase"]:
        core.event(c, loop["job"], ref, "phase", f"{loop['phase']} -> {new['phase']}")
    if new["state"] == "parked":
        end_merge_wait(c, loop["id"])
        c.execute("UPDATE loops SET heavy_since=NULL WHERE id=?", (loop["id"],))
    if new["state"] == "parked" and loop["state"] != "parked":
        reason = new.get("park_reason") or ""
        core.event(c, loop["job"], ref, "parked", f"{reason}: {detail}" if detail else reason)
    flow.applied(c, loop, new, detail)


def end_merge_wait(c, lid):
    """End loop lid's merge wait (wait_since, wait_kind, backoff_s to NULL); any other wait is left as it is."""
    c.execute("UPDATE loops SET wait_since=NULL, wait_kind=NULL, backoff_s=NULL WHERE id=? AND wait_kind='merge'",
              (lid,))


def loop_park(c, lid, reason, detail):
    """Park a loop outside the phase table, needing no config: Q8's loop-error."""
    row = c.execute("SELECT job, n, state, park_reason FROM loops WHERE id=?", (lid,)).fetchone()
    job = row["job"]
    told = row["state"] == "parked" and row["park_reason"] == "loop-error"
    c.execute("UPDATE loops SET state='parked', park_reason=?, heavy_since=NULL, updated=? WHERE id=?",
              (reason, core.now(), lid))
    c.execute("DELETE FROM loop_queue WHERE job=? AND n=?", (job, row["n"]))
    end_merge_wait(c, lid)
    if reason == "loop-error":
        core.event(c, job, f"L{lid}", "loop-error", detail)
        if not told:
            last = (detail.strip().splitlines() or [""])[-1]
            flow.post.outbox_add(c, "notify", lid, {"loop": lid, "reason": reason, "at": loop_ts(loop_clock()),
                                                    "text": f"L{lid} {job} T{row['n']} parked: {reason}: {last}"})
    core.event(c, job, f"L{lid}", "parked", f"{reason}: {detail}")


def loop_systemctl(*args):
    """systemctl --user with the 10 s timeout of design §1 (TimeoutExpired is transient for Q8)."""
    p = subprocess.run([os.environ.get("ORK_SYSTEMCTL", "systemctl"), "--user", *args], capture_output=True,
                       text=True, timeout=10)
    return p.returncode, p.stdout


def loop_spawn(srun, D):
    """Popen systemd-run with stdout and stderr appended to D/systemd-run.err, so a start that never happens
    leaves its reason behind; the parent closes its descriptor at once."""
    with open(os.path.join(D, "systemd-run.err"), "a") as f:
        subprocess.Popen(srun, stdin=subprocess.DEVNULL, stdout=f, stderr=f, start_new_session=True)


def loop_waiting_job(unit):
    """The id of a start job for U.scope (or U) that systemd lists as waiting, else None; "?" when list-jobs fails,
    because then it cannot say."""
    try:
        rc, out = loop_systemctl("list-jobs", "--no-legend", "--no-pager")
    except (OSError, subprocess.SubprocessError):
        return "?"
    if rc != 0:
        return "?"
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 4 and f[1] in (f"{unit}.scope", unit) and f[2] == "start" and f[3] == "waiting":
            return f[0]
    return None


def loop_lost_error(u):
    """The error of a lost unit: today's text and the last 3 lines of the unit's systemd-run.err when it has
    any."""
    err = "no rc and the scope is gone"
    spawn = core.tail(loop_read(u["dir"], "systemd-run.err") or "", 3)
    return f"{err}\n{spawn}" if spawn else err


def loop_scope(unit):
    """(active, timed out) of a round's scope. systemd-run --scope --unit=U names it U.scope, while systemctl
    reads a bare U as U.service, so both spellings are asked and either one counts. active is None when
    systemctl cannot say (show exits non-zero)."""
    rc, out = loop_systemctl("show", "-p", "ActiveState", "-p", "Result", f"{unit}.scope", unit)
    if rc != 0:
        return None, False
    lines = set(out.split())
    active = bool(lines & {f"ActiveState={s}" for s in ("active", "activating", "deactivating", "reloading")})
    return active, "Result=timeout" in lines


def loop_json(text):
    """The CLI's result object in out.json: the whole text, else the last line or the outermost {...} that
    parses as a JSON object (output wrapped in noise); None when nothing does."""
    cands = [text, *reversed(text.splitlines())]
    i, j = text.find("{"), text.rfind("}")
    if 0 <= i < j:
        cands.append(text[i:j + 1])
    for t in cands:
        try:
            v = json.loads(t)
        except ValueError:
            continue
        if isinstance(v, dict):
            return v
    return None


def classify_round(out, err, rc):
    """Design §4's classification table, rows in order, before schema validation: (outcome, result object or
    None, detail). rc 124/137 is the wrapper's timeout; "ok" means the structured output is validated next.
    No-sandbox phrases count anywhere in stderr and terminal_reason, but in the result only at the start of a line."""
    if rc in (124, 137):
        return "timeout", None, f"timeout(1) exit {rc}"
    r = loop_json(out or "")
    d = r or {}
    term = str(d.get("terminal_reason") or "")
    if d.get("subtype") == "success" and "structured_output" in d:
        denied = loop_denials(r)[0]
        if denied:
            return "failed", r, "permission_denials: " + "; ".join(denied)
        return "ok", r, ""
    if d.get("subtype") == "error_max_budget_usd":
        return "budget-hit", r, "error_max_budget_usd"
    status = str(d.get("api_error_status"))
    if (status == "429" or re.fullmatch(r"5[0-9]{2}", status) or d.get("api_error") == "connection_failed"
            or LOOP_RATE.search(term)):
        return "provider-limit", r, f"api_error_status {d.get('api_error_status')}; {term}".strip()
    if d.get("safety_stops") or d.get("stop_reason") == "refusal" or LOOP_POLICY.search(term):
        return "policy", r, json.dumps({k: d.get(k) for k in ("safety_stops", "stop_reason", "terminal_reason")})
    m = (LOOP_NO_SANDBOX.search("\n".join([err or "", term])) or LOOP_NO_SANDBOX_BWRAP.search(err or "")
         or LOOP_NO_SANDBOX_RESULT.search(str(d.get("result") or "")))
    if m:
        return "no-sandbox", r, m.group(0).strip()
    return "failed", r, f"exit {rc}; " + ("is_error" if d.get("is_error") else "no JSON result" if r is None
                                         else "no structured_output") + (f"; {core.tail(err, 3)}" if err else "")


def loop_denials(r):
    """The CLI result's permission_denials as (file, other) lists of `<tool> <what>` lines (#89): <what> is the
    tool_input values whose key ends in `path`, else its command, else the whole tool_input. D19: only a denied
    file tool (LOOP_FILE_TOOLS) fails a round; the rest (Bash deny rules: git commit, ork.py, ...) are expected
    guard hits that loop_collect records as permission-denied events."""
    d = r if isinstance(r, dict) else {}
    file, other = [], []
    for x in d.get("permission_denials") or ():
        if not isinstance(x, dict):
            other.append(str(x))
            continue
        inp = x.get("tool_input") if isinstance(x.get("tool_input"), dict) else {}
        paths = [str(v) for k, v in inp.items() if str(k).endswith("path") and v]
        what = ", ".join(paths) or str(inp.get("command") or "") or json.dumps(inp, sort_keys=True)
        tool = x.get("tool_name") or "?"
        (file if tool in LOOP_FILE_TOOLS else other).append(f"{tool} {what}")
    return file, other


def loop_usage(r):
    """(usd, tokens) the CLI reported."""
    d = r if isinstance(r, dict) else {}
    usd = d.get("total_cost_usd")
    usage = d.get("usage") if isinstance(d.get("usage"), dict) else {}
    tokens = sum(v for k, v in usage.items() if k.endswith("_tokens") and isinstance(v, int)
                 and not isinstance(v, bool))
    return (float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) else 0.0), tokens


def file_scope(k):
    """Whether criterion k is about which files the change touches (#279, #301): its proof is cmd or manual and
    the first backticked span of its how is a git status or git diff command (git diff --no-index compares two
    files, not the change); a cmd criterion whose how has no backticked span counts too when it names git status
    or git diff in prose."""
    return k.get("proof") in ("cmd", "manual") and scope_command(k.get("how"), prose=k["proof"] == "cmd")


def scope_criteria(criteria):
    """The criteria with each file-scope one counted as manual and marked scope (#279); the others as they are."""
    return [dict(k, proof="manual", scope=True) if file_scope(k) else k for k in criteria]


def loop_contract(c, lid):
    """The structured output of the loop's last accepted contract round, or None. With TDD on (as loop_state
    reads it) each file-scope criterion comes back as manual with scope true (#279)."""
    u = c.execute("SELECT dir FROM loop_units WHERE loop=? AND role='contract' AND outcome='ok' ORDER BY seq DESC"
                  " LIMIT 1", (lid,)).fetchone()
    out = u and (loop_json(loop_read(u["dir"], "out.json") or "") or {}).get("structured_output")
    if not isinstance(out, dict) or not isinstance(out.get("criteria"), list):
        return out
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop is None:
        return out
    base = c.execute("SELECT 1 FROM baseline WHERE loop=?", (lid,)).fetchone() is not None
    return dict(out, criteria=scope_criteria(out["criteria"])) if loop_tdd(loop_cfg(c, loop), base) else out


def loop_contract_text(contract):
    if not contract:
        return ""
    lines = [f"{k['id']} [{k['proof']}{', generatable' if k['generatable'] else ''}"
             f"{', file scope' if k.get('scope') else ''}] {k['text']} (how: {k['how']})"
             for k in contract["criteria"]]
    return "\n".join(lines + [f"deps: {d['file']}: {d['change']}" for d in contract.get("deps", [])])


def loop_ctx(c, loop):
    """validate_result's ctx for this loop; test_ids are the ids of the last verify report (T9), markers the
    loop's T11 marker set."""
    contract = loop_contract(c, loop["id"]) or {}
    return {"criteria": [k["id"] for k in contract.get("criteria", [])],
            "open_blockers": [f.get("id") for f in loop["open_blockers"]], "tdd": loop["tdd"],
            "test_ids": sorted((flow.last_verify(c, loop["id"]) or {}).get("visible", {})),
            "markers": tdd.loop_markers(loop["id"]), "base_branch": core.get_job(c, loop["job"])["base"] or ""}


def loop_result_event(role, r, loop):
    """The design §3 event a valid result reports; review-block and judged update loop["open_blockers"]."""
    if r["status"] == "question":
        return "question"
    if role == "green":
        return "green-blocked" if r["status"] == "blocked" else "green-disputes" if r["disputes"] else "green-done"
    if role == "review":
        if flow.review_verdict(r) == "pass":
            return "review-pass"
        loop["open_blockers"] = [f for f in r["findings"] if f.get("blocks")]
        return "review-block"
    if role == "acceptance":
        return "acceptance-" + {"met": "met", "not met": "not-met", "cannot tell": "cannot-tell"}[r["request_met"]]
    if role == "judge":
        over = {x["finding_id"] for x in r["rulings"] if x["ruling"] == "overruled"}
        loop["open_blockers"] = [f for f in loop["open_blockers"] if f.get("id") not in over]
        return "judged"
    return {"contract": "contract-done", "red": "red-done", "distill": "distilled"}[role]


def loop_cwd(c, loop):
    """The round's working directory: the loop attempt's worktree, else the job's repo (a loop put past its
    start step without an attempt)."""
    if loop["attempt"]:
        return core.get_attempt(c, loop["attempt"])["wt"]
    repo = core.get_job(c, loop["job"])["repo"]
    if not repo:
        raise Usage(f"job {loop['job']} has no repo")
    return repo


def loop_round_cwd(c, loop):
    """The working directory a launched round runs in: the loop attempt's worktree. A loop without an attempt
    is refused, so a round never runs in the job's own checkout. The test-only environment variable
    ORK_TEST_PARENT_CWD keeps the fallback to the job's repo (loop_cwd) and is honoured only when it equals "1"."""
    if not loop["attempt"] and os.environ.get("ORK_TEST_PARENT_CWD") != "1":
        raise Refused(f"loop L{loop['id']} has no attempt worktree; a round does not run in the job's checkout")
    return loop_cwd(c, loop)


def loop_auth_token_path(cfg):
    path = cfg["loop.auth_token_file"]
    if path in ("", "unset"):
        raise Refused("loop.auth_token_file is unset; rounds need the agent token file (design §7.1)")
    path = os.path.realpath(os.path.expanduser(path))
    if not path.startswith(os.path.realpath(os.path.expanduser("~/.config")) + os.sep):
        raise Refused(f"loop.auth_token_file {path} is not under ~/.config/ (design §7.1)")
    return path


def loop_auth_token(cfg):
    with open(loop_auth_token_path(cfg)) as f:
        return f.read().strip()


def loop_round_env(cfg, C, tmp, token):
    """The round environment of design §4, and nothing else (env -i). tmp is CACHE, or HIDDEN/L<id>/.tmp for red.
    CLAUDE_CODE_OAUTH_TOKEN is not in it: loop_round_command sets it inside the sandbox from the token file."""
    state = os.path.abspath(core.STATE)
    return {"HOME": os.path.expanduser("~"),
            "PATH": ":".join(os.path.expanduser(p) for p in cfg["loop.step_path"].split(":")),
            "LANG": "C.UTF-8", "CLAUDE_CONFIG_DIR": C,
            "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_TMPDIR": os.path.join(tmp, "cli"),
            "ORK_ROUND": token, "ORK_ROUND_STATE": state, "ORK_STATE": state,
            "TMPDIR": os.path.join(tmp, "tmp"), "PIP_CACHE_DIR": os.path.join(tmp, "pip"),
            "UV_CACHE_DIR": os.path.join(tmp, "uv"), "npm_config_cache": os.path.join(tmp, "npm")}


TMP_DIRS = ("/tmp", "/var/tmp", "/dev/shm")


def tmp_denies(paths):
    """The Read deny rules for /tmp, /var/tmp and /dev/shm, minus the rule of each dir that one of paths equals or
    lies under: a round must be able to read its own worktree, git dir and cache wherever they are."""
    real = [os.path.realpath(p) for p in paths]
    rules = []
    for d in TMP_DIRS:
        root = os.path.realpath(d)
        if not any(p == root or p.startswith(root.rstrip(os.sep) + os.sep) for p in real):
            rules.append(f"Read(/{d}/**)")
    return rules


def protected_dirs(wt, globs, have):
    """Directories a protected glob names as a whole (`<dir>/**` or `<dir>/`) that exist in wt and are not
    symlinks, as `wt/<dir>` paths not already in have."""
    out = []
    for g in globs:
        g = g.strip()
        g = g[1:] if g.startswith("/") else g
        part = g[:-3] if g.endswith("/**") else g[:-1] if g.endswith("/") else ""
        if not part or any(ch in part for ch in "*?["):
            continue
        entry = f"{wt}/{part}"
        if os.path.isdir(entry) and not os.path.islink(entry) and entry not in have and entry not in out:
            out.append(entry)
    return out


def loop_settings(c, loop, cfg, role, wt, tmp, C, unit, token, weaker=None):
    """C/settings.json of design §7.1 with its role variants. tmp is the round's CACHE (red: HIDDEN/L<id>/.tmp).
    Permission rules mark an absolute path with `//`. CLAUDE_CODE_SUBPROCESS_ENV_SCRUB makes Claude Code 2.1.335
    ignore --permission-mode (default mode) and autoAllowBashIfSandboxed, so the allow rules say what a round may
    do: sandboxed Bash in every role (the deny rules still win), edits in the worktree for red and green (red: also
    its hidden dir). The PreCompact hook touches tmp/COMPACTED first (D13: inside
    the round sandbox STATE does not exist, so `loop event` fails there; loop_collect reads the marker). weaker:
    set sandbox.enableWeakerNestedSandbox (design §7.6); None takes it from the last `runner --check`."""
    lid, state, sess = loop["id"], os.path.abspath(core.STATE), loop_sess()
    own_hidden = loop_hidden(lid)
    hidden_root = os.path.dirname(own_hidden)
    common = steps.loop_common(c, loop)
    ro = [os.path.expanduser(p.strip()) for p in cfg["loop.step_ro_paths"].split(",") if p.strip()]
    round_store_overlap(wt, common, ro)
    others =[r["wt"] for r in c.execute("SELECT a.wt FROM loops l JOIN attempts a ON a.id=l.attempt WHERE l.id!=?"
                                         " AND l.state NOT IN ('done','cancelled') AND a.wt IS NOT NULL", (lid,))]
    if role == "red":
        hidden = [f"Read(/{os.path.join(hidden_root, n)}/**)" for n in sorted(os.listdir(hidden_root))
                  if n != f"L{lid}"] if os.path.isdir(hidden_root) else []
    else:
        hidden = [f"Read(/{hidden_root}/**)"]
    mem = cfg.get("memory.root", "unset")
    deny = [f"Read(/{state}/**)", *hidden, f"Read(/{sess}/**)", "Read(~/.claude/**)", "Read(~/.config/**)",
            "Read(~/.ssh/**)", "Read(~/.gnupg/**)", "Read(~/.git-credentials)", "Read(~/.netrc)",
            *([f"Read(/{os.path.expanduser(mem)}/**)"] if mem not in ("", "unset") else []),
            *(f"Read(/{w}/**)" for w in others),
            f"Edit(/{wt}/.git)", f"Write(/{wt}/.git)", f"Edit(/{wt}/.claude/**)", f"Write(/{wt}/.claude/**)",
            f"Edit(/{wt}/CLAUDE.local.md)", f"Write(/{wt}/CLAUDE.local.md)", f"Edit(/{wt}/.mcp.json)",
            f"Write(/{wt}/.mcp.json)", *ORK_BASH_DENY, "Bash(git commit:*)", "Bash(git push:*)", "Bash(git config:*)",
            "WebFetch", "WebSearch"]
    allow_read, allow_write, edit = [wt, common, tmp, C, *ro], [wt, tmp], [wt]
    deny_write = [f"{wt}/.git", f"{wt}/.claude", f"{wt}/CLAUDE.local.md", f"{wt}/.mcp.json"]
    if role == "red":
        allow_read.append(own_hidden)
        allow_write.append(own_hidden)
        edit.append(own_hidden)
    elif role == "green":
        globs = [x.strip() for x in cfg["loop.protected_globs"].split(",")]
        for g in globs:
            if g:
                deny += [f"Edit({g})", f"Write({g})"]
        deny_write = deny_write + protected_dirs(wt, globs, deny_write)
    elif role not in LOOP_WRITE_ROLES:
        deny += [f"Edit(/{wt}/**)", f"Write(/{wt}/**)"]
        allow_write, edit = [tmp], []
    deny += tmp_denies(allow_read)
    allow =["Bash", *(f"Edit(/{p}/**)" for p in edit)]
    ork_cmd = f"{shlex.quote(sys.executable)} {shlex.quote(core.ORK_SCRIPT)}"
    hook = (f"touch {shlex.quote(os.path.join(tmp, COMPACTED))}; "
            f"env ORK_STATE={shlex.quote(state)} {ork_cmd} loop event {unit} compacted --token {token}")
    home = os.path.realpath(os.path.expanduser("~"))
    outside = [] if os.path.realpath(hidden_root).startswith(home.rstrip(os.sep) + os.sep) else [hidden_root]
    sandbox = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
               "autoAllowBashIfSandboxed": True,
               "network": {"allowedDomains": [], "allowUnixSockets": [], "allowAllUnixSockets": False},
               "filesystem": {"denyRead": ["~", "/tmp", "/var/tmp", "/dev/shm", "/run/user", state, *outside],
                              "allowRead": allow_read, "allowWrite": allow_write,
                              "denyWrite": deny_write}}
    if weaker is None:
        weaker = bool((check.load() or {}).get("enableWeakerNestedSandbox"))
    if weaker:
        sandbox["enableWeakerNestedSandbox"] = True
    return {"sandbox": sandbox, "permissions": {"deny": deny, "allow": allow},
            "hooks": {"PreCompact": [{"hooks": [{"type": "command", "command": hook}]}]}}


def resolve_text(c, loop):
    """The RESOLVE section of a green prompt: the files a sync step left in conflict, while the loop's last step is
    that sync step and no green round has completed since; "" otherwise."""
    last = c.execute("SELECT * FROM loop_units WHERE loop=? AND kind='step' ORDER BY seq DESC LIMIT 1",
                     (loop["id"],)).fetchone()
    if last is None or last["role"] != "sync" or last["outcome"] != "ok":
        return ""
    out = loop_json(loop_read(last["dir"], "out.json") or "") or {}
    files = out.get("files") or []
    if out.get("event") != "sync-conflict" or not files:
        return ""
    if c.execute("SELECT 1 FROM loop_units WHERE loop=? AND role='green' AND outcome='ok' AND seq>?",
                 (loop["id"], last["seq"])).fetchone():
        return ""
    base = core.get_attempt(c, loop["attempt"])["base_sha"]
    return (f"ork merged the newest base {base} into this worktree and git left conflict markers (<<<<<<<, =======, "
            f">>>>>>>) in these files:\n{chr(10).join('- ' + f for f in files)}\n"
            "Resolve every hunk so the base's change and this task's change both survive, remove every marker, and "
            "keep the task's ACCEPT passing. Do not run git; ork commits the merge.")


def loop_prompt(c, loop, cfg, role, seq, retry):
    """build_prompt over what the tables hold so far, with {base} in CONTRACT replaced by the attempt's base
    commit (#221); a retry of an invalid result appends its validation errors (L4)."""
    task = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()
    inputs = {"loop": loop["id"], "unit": seq, "tdd": loop["tdd"], "request": task["title"],
              "hidden_dir": loop_hidden(loop["id"]),
              "brief": task["brief_text"] or "", "contract": loop_contract_text(loop_contract(c, loop["id"])),
              "findings": loop["open_blockers"], **flow.prompt_inputs(c, loop)}
    base = core.get_attempt(c, loop["attempt"])["base_sha"] if loop["attempt"] else None
    inputs["contract"] = inputs["contract"].replace("{base}", base or "{base}")
    if role == "green" and not loop["tdd"] and inputs["brief"]:
        inputs["brief"] += ("\n\nTDD IS OFF in this loop (no red round): green rule 2 does not cover the test "
                            "files this BRIEF lists under EDIT or CREATE. Add and change those test files yourself; "
                            "verify accepts them. Every other protected file stays off limits.")
    if role == "green":
        inputs["resolve"] = resolve_text(c, loop)
    text = build_prompt(role, inputs, int(cfg["loop.context_budget"]))
    if retry is not None and retry["outcome"] == "invalid":
        text += ("\n\n## VALIDATION ERRORS (L4)\nork rejected your previous result for this round. Return a "
                 f"result without these errors:\n{retry['error']}")
    return text


ROUND_AGENT_FILES = (".claude", "CLAUDE.local.md", ".mcp.json")
CLI_STUB_FILES = ("bunfig.toml", "package.json", ".npmrc", ".yarnrc", ".yarnrc.yml", ".gitmodules",
                  "package-lock.json", "yarn.lock", "pnpm-lock.yaml", ".env", ".env.local", ".env.development",
                  ".env.development.local", ".env.test", ".env.test.local", ".env.production",
                  ".env.production.local")
CLI_STUB_DIRS = (".claude/commands", ".claude/agents", ".claude/.cc-writes", "node_modules/.bin", ".claude",
                 "node_modules")


def round_claude_paths(cmd, path):
    """The agent CLI's install paths bound read-only into the round sandbox (design §7.6): the directory of the
    command resolved on the round PATH (symlinks followed), the command's own path when it is a link, and
    ~/.local/share/claude when it exists."""
    exe = cmd if os.sep in cmd else shutil.which(cmd, path=path)
    if not exe or not os.path.exists(exe):
        raise Refused(f"agent CLI {cmd} not found on the round PATH {path}")
    exe = os.path.abspath(exe)
    real = os.path.realpath(exe)
    out = [os.path.dirname(real)] + ([exe] if exe != real else [])
    share = os.path.expanduser("~/.local/share/claude")
    if os.path.isdir(share):
        out.append(share)
    return list(dict.fromkeys(out))


def loop_round_command(argv, *, c, loop, cfg, role, wt, tmp, C, env):
    """The agent command inside the wrapper, in the round sandbox of design §7.6:
    `sh -c ROUND_TOKEN_FD sh <token file> bwrap {args} -- sh -c ROUND_TOKEN_EXEC sh {argv}`."""
    token_file = loop_auth_token_path(cfg)
    if not os.access(token_file, os.R_OK):
        raise Refused(f"loop.auth_token_file {token_file} is not readable (design §7.1)")
    bw = round_bwrap_argv(role, wt, home=os.path.expanduser("~"), git_common=steps.loop_common(c, loop),
                          ro_paths=[p.strip() for p in cfg["loop.step_ro_paths"].split(",") if p.strip()],
                          claude_paths=round_claude_paths(argv[0], env["PATH"]), cache=tmp, config_dir=C,
                          hidden_dir=loop_hidden(loop["id"]) if role == "red" else None, env=env,
                          masks=sandbox_masks(), bwrap=os.environ.get("ORK_BWRAP", "bwrap"))
    return ["sh", "-c", ROUND_TOKEN_FD, "sh", token_file, *bw, "--", "sh", "-c", ROUND_TOKEN_EXEC, "sh", *argv]


def round_cli_stubs(wt):
    """Remove the CLI's stubs (CLI_STUB_FILES, CLI_STUB_DIRS) from the worktree after a write round, so no step
    commits them: a stub file only when it is empty, a regular file and not tracked, a stub dir only when
    empty."""
    tracked = set(subprocess.run(["git", *git_safe_args(), "-C", wt, "ls-files", "-z", "--", *CLI_STUB_FILES],
                                 capture_output=True).stdout.decode(errors="replace").split("\0"))
    for rel in CLI_STUB_FILES:
        p = os.path.join(wt, rel)
        if rel not in tracked and os.path.isfile(p) and not os.path.islink(p) and os.path.getsize(p) == 0:
            os.remove(p)
    for rel in CLI_STUB_DIRS:
        p = os.path.join(wt, rel)
        if os.path.isdir(p) and not os.path.islink(p):
            try:
                os.rmdir(p)
            except OSError:
                pass


def round_agent_paths(wt):
    """The agent files design §4 counts in the worktree: every file and symlink under ROUND_AGENT_FILES (an
    empty dir is no agent file). The guard below and `runner --check` both use it."""
    found = []
    for name in ROUND_AGENT_FILES:
        top = os.path.join(wt, name)
        if not os.path.lexists(top):
            continue
        if os.path.isdir(top) and not os.path.islink(top):
            for root, dirs, files in os.walk(top):
                found += [os.path.join(root, n) for n in files]
                found += [os.path.join(root, n) for n in dirs if os.path.islink(os.path.join(root, n))]
        else:
            found.append(top)
    return found


def round_agent_files(c, loop, wt):
    """Design §4, S4: refuse the round when the worktree holds .claude/, CLAUDE.local.md or .mcp.json content
    that is not in the base commit (the attempt's base, else the repo's HEAD). Compared by git blob id against
    `git ls-tree` of the base, read from the job's repo."""
    found = round_agent_paths(wt)
    if not found:
        return
    repo = core.get_job(c, loop["job"])["repo"]
    base = core.get_attempt(c, loop["attempt"])["base_sha"] if loop["attempt"] else \
        steps.step_git(repo, "rev-parse", "HEAD").strip()
    tree = {}
    for line in steps.step_git(repo, "ls-tree", "-r", "-z", base, "--", *ROUND_AGENT_FILES).split("\0"):
        if line:
            meta, path = line.split("\t", 1)
            tree[path] = meta.split()[2]
    bad = []
    for p in sorted(found):
        rel = os.path.relpath(p, wt)
        if os.path.islink(p):
            data = os.fsencode(os.readlink(p))
        else:
            with open(p, "rb") as f:
                data = f.read()
        blob = subprocess.run(["git", *git_safe_args(), "-C", repo, "hash-object", "--stdin"], input=data,
                              capture_output=True, check=True).stdout.decode().strip()
        if tree.get(rel) != blob:
            bad.append(rel)
    if bad:
        raise Refused(f"worktree {wt} has {', '.join(bad)} not in the base commit {base[:12]} (design §4); "
                      "remove it, then `ork loop resume`")


def loop_wrapper(env, d, cwd, timeout_bin, timeout_s, argv):
    """`env -i {ENV} sh -c <design §4 wrapper> sh D cwd timeout_bin timeout_s argv...`"""
    script = LOOP_WRAPPER.replace("{cgroup}", shlex.quote(os.environ.get("ORK_CGROUP_ROOT", "/sys/fs/cgroup")))
    return ["env", "-i", *(f"{k}={v}" for k, v in env.items()), "sh", "-c", script, "sh", d, cwd, timeout_bin,
            str(timeout_s), *argv]


def round_argv(cfg, role, *, model, effort, session, settings, budget_usd, schema, hidden_dir=None):
    """The agent CLI argv of one round (design §4/§7.5/§7.6): loop rounds, claim-verify rounds and `runner --check`
    probe rounds all build it here."""
    return shlex.split(cfg[f"loop.{role}.cmd"]) + [
        "-p", "--model", model, "--effort", effort, "--session-id", session,
        "--output-format", "json", "--json-schema", json.dumps(schema),
        "--settings", settings, "--setting-sources", "user", "--strict-mcp-config",
        "--disallowedTools", "WebFetch,WebSearch",
        "--permission-mode", "acceptEdits" if role in LOOP_WRITE_ROLES else "dontAsk",
        "--max-budget-usd", budget_usd] + (["--add-dir", hidden_dir] if hidden_dir is not None else [])


def loop_launch(c, loop, cfg, role, retry):
    """Start round u<seq+1> (design §4): write D/prompt.txt and C/settings.json, record the loop_units row and
    commit, then launch systemd-run detached (it only returns when the round ends; the runner never waits)."""
    lid, seq = loop["id"], (loop["seq"] or 0) + 1
    D, C, cache = loop_unit_paths(lid, seq)
    tmp = loop_round_tmp(lid, role, cache)
    problem = round_tmp_problem(tmp)
    if problem:
        raise Refused(problem)
    wt = loop_round_cwd(c, loop)
    round_agent_files(c, loop, wt)
    token, session, unit = secrets.token_hex(16), str(uuid.uuid4()), unit_name(f"L{lid}-u{seq}")
    model = cfg[f"loop.{role}.model"]
    if role == "green" and (loop["blocked_rounds"] or 0) >= int(cfg["loop.escalate_after"]):
        model = cfg["loop.escalate_model"]
    prompt = loop_prompt(c, loop, cfg, role, seq, retry)
    env = loop_round_env(cfg, C, tmp, token)
    settings = loop_settings(c, loop, cfg, role, wt, tmp, C, unit, token)
    argv = round_argv(cfg, role, model=model, effort=cfg[f"loop.{role}.effort"], session=session,
                      settings=os.path.join(C, "settings.json"), budget_usd=cfg["budget.round_usd"],
                      schema=load_schema(role), hidden_dir=loop_hidden(lid) if role == "red" else None)
    t = int(float(cfg["loop.round_timeout_min"]) * 60)
    if role == "red":
        os.makedirs(loop_hidden(lid), mode=0o700, exist_ok=True)
        shutil.rmtree(tmp, ignore_errors=True)
    for p in (D, C, *(os.path.join(tmp, x) for x in ("cli", "tmp", "pip", "uv", "npm"))):
        os.makedirs(p, exist_ok=True)
    with open(os.path.join(D, "prompt.txt"), "w") as f:
        f.write(prompt)
    with open(os.path.join(C, "settings.json"), "w") as f:
        json.dump(settings, f, indent=1)
    if loop["attempt"]:
        last = c.execute("SELECT kind, dir FROM loop_units WHERE loop=? ORDER BY seq DESC LIMIT 1",
                         (lid,)).fetchone()
        h = (last["kind"] == "round" and loop_read(last["dir"], "githash")) if last else None
        with open(os.path.join(D, "githash"), "w") as f:
            f.write(h or git_config_hash(steps.loop_common(c, loop)) + "\n")
    srun = [os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope",
            f"--slice={cfg['admission.slice']}", f"--unit={unit}", "-p", f"RuntimeMaxSec={t + 60}",
            *loop_wrapper(env, D, wt, cfg["loop.timeout_bin"], t,
                         loop_round_command(argv, c=c, loop=loop, cfg=cfg, role=role, wt=wt, tmp=tmp, C=C,
                                            env=env))]
    c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, model, session, unit, dir, token, started,"
              " retry_of, runner_build) VALUES(?,?,'round',?,?,?,?,?,?,?,?,?,?)",
              (lid, seq, role, loop["phase"], model, session, unit, D, token, loop_ts(loop_clock()),
               retry and retry["id"], core.runner_build()))
    c.execute("UPDATE loops SET seq=?, updated=? WHERE id=?", (seq, core.now(), lid))
    if retry is not None:
        core.event(c, loop["job"], f"L{lid}", "unit-retry", f"u{seq} retries u{retry['seq']} ({retry['outcome']})")
    core.event(c, loop["job"], f"L{lid}", "unit-start", f"u{seq} {role} {model} session {session}")
    c.commit()
    loop_spawn(srun, D)


def round_steps(loop, u):
    """The steps a finished round of a loop with an attempt waits for, in order, before the loop moves on:
    commit after an accepted green result (L8); commit, setup and redcheck after an accepted red result (§3,
    §6, T3); collect after every read-only round, whatever its outcome (design §3; R7, S4), and proofs after an
    accepted review's collect (R3, A1)."""
    if not loop["attempt"]:
        return ()
    if u["role"] == "green" and u["outcome"] == "ok":
        return ("commit",)
    if u["role"] == "red" and u["outcome"] == "ok":
        return ("commit", "setup", "redcheck")
    if u["role"] == "review" and u["outcome"] == "ok":
        return ("collect", "proofs")
    if u["role"] not in LOOP_WRITE_ROLES:
        return ("collect",)
    return ()


def round_step(c, loop, u):
    """The step round u still waits for: the first of its round_steps that no step unit after it passed."""
    passed = {s["role"] for s in c.execute("SELECT role, dir FROM loop_units WHERE loop=? AND kind='step' AND seq>?"
                                           " AND outcome='ok'", (u["loop"], u["seq"]))
              if (loop_json(loop_read(s["dir"], "out.json") or "") or {}).get("event") == "pass"}
    return next((k for k in round_steps(loop, u) if k not in passed), None)


def loop_after(c, lid, u, outcome, result):
    """Advance the loop with a collected round: a valid result moves it along design §3; policy and no-sandbox
    park it (S3); provider-limit waits (B1); a retryable outcome is retried once, the second parks. A round
    is held until every one of its round_steps passed."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop["state"] != "running" or round_step(c, loop, u):
        return
    ref = f"L{lid}"
    if outcome == "provider-limit":
        c.execute("UPDATE loops SET state='waiting:provider', wait_since=?, wait_kind='provider', updated=? WHERE id=?",
                  (core.now(), core.now(), lid))
        core.event(c, loop["job"], ref, "provider-wait", f"u{u['seq']}")
        return
    cfg = loop_cfg(c, loop)
    st = loop_state(c, loop, cfg)
    detail = None
    if outcome == "ok":
        result = flow.checked(u, result)
        ev = loop_result_event(u["role"], result, st)
        flow.recorded(c, loop, u, result, ev, st)
    elif outcome in ("policy", "no-sandbox"):
        ev = outcome
        core.event(c, loop["job"], ref, "policy-park" if outcome == "policy" else "no-sandbox", f"u{u['seq']}")
    else:
        chain, uid = [], u["id"]
        while uid:
            r = c.execute("SELECT outcome, retry_of FROM loop_units WHERE id=?", (uid,)).fetchone()
            chain.append(r["outcome"])
            uid = r["retry_of"]
        if chain.count(outcome) < 2:
            return
        ev = f"{outcome}-twice"
        detail = f"u{u['seq']} {u['role']}: {core.tail(u['error'] or '', 3)}"
    loop_apply(c, loop, loop_transition(st, ev, cfg), detail)


def loop_unit_gone(u, prof):
    """A unit without rc (design §4): None while it may still finish (younger than loop.launch_grace_s, or its
    scope active) or while systemctl cannot say (show failed), else (outcome, error): timeout when systemd says
    Result=timeout (then reset-failed), else lost. Before lost, a second look asks in this order for a waiting
    start job, then the scope again, then rc again, and gives None when any of them shows the unit: a job that is
    gone has made its scope active, or the unit has ended with rc."""
    if loop_clock() - loop_epoch(u["started"]) < float(loop_live(prof, "loop.launch_grace_s")):
        return None
    active, timed_out = loop_scope(u["unit"])
    if active is not False:
        return None
    if timed_out:
        for name in (f"{u['unit']}.scope", u["unit"]):
            loop_systemctl("reset-failed", name)
        return "timeout", "no rc and the scope is failed with Result=timeout"
    if (loop_waiting_job(u["unit"]) or loop_scope(u["unit"])[0] is not False
            or (loop_read(u["dir"], "rc") or "").strip()):
        return None
    return "lost", loop_lost_error(u)


def loop_collect(c, lid, prof):
    """Reconcile and collect loop L<id>'s open units (design §15): steps go to steps.step_collect_unit; a round
    with D/rc -> classify (§4), validate (L4), advance; a round without rc -> loop_unit_gone. Before the round's
    CACHE is deleted, its compaction marker (D13) sets compacted and writes a compacted event."""
    for u in c.execute("SELECT * FROM loop_units WHERE loop=? AND outcome IS NULL ORDER BY seq", (lid,)).fetchall():
        if u["kind"] == "step":
            steps.step_collect_unit(c, lid, u, prof)
            continue
        D, rc, result, usd, tokens, r = u["dir"], loop_read(u["dir"], "rc"), None, 0.0, 0, None
        if not (rc or "").strip():
            gone = loop_unit_gone(u, prof)
            if gone is None:
                continue
            outcome, err = gone
        else:
            code = int(rc) if rc.strip().lstrip("-").isdigit() else None
            outcome, r, err = classify_round(loop_read(D, "out.json"), loop_read(D, "err.log"), code)
            usd, tokens = loop_usage(r)
            if outcome == "ok":
                loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
                result = r["structured_output"]
                errs = validate_result(u["role"], result, loop_ctx(c, loop_state(c, loop, loop_cfg(c, loop))))
                if errs:
                    outcome, err = "invalid", "\n".join(errs)
                else:
                    result = tdd.leak_filter(c, loop, u, r)
        row = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        job = row["job"]
        file_denied, other_denied = loop_denials(r)
        if outcome == "failed" and file_denied:
            flow.dossier_add(c, lid, "Rounds", "ork", f"u{u['seq']} {u['role']} failed: {err}", u["id"])
        for d in other_denied:
            core.event(c, job, f"L{lid}", "permission-denied", f"u{u['seq']} {u['role']} {d}")
        if u["role"] in LOOP_WRITE_ROLES:
            wt = loop_cwd(c, row)
            if os.path.isdir(wt):
                round_cli_stubs(wt)
        cache = loop_unit_paths(lid, u["seq"])[2]
        marker = os.path.join(loop_round_tmp(lid, u["role"], cache), COMPACTED)
        if os.path.lexists(marker):
            os.remove(marker)
            if not u["compacted"]:
                c.execute("UPDATE loop_units SET compacted=1 WHERE id=?", (u["id"],))
                core.event(c, job, f"L{lid}", "compacted", f"u{u['seq']} {u['role']}")
        shutil.rmtree(cache, ignore_errors=True)
        if u["role"] == "red":
            shutil.rmtree(os.path.join(loop_hidden(lid), ".tmp"), ignore_errors=True)
        peak =(loop_read(D, "peak") or "").strip()
        c.execute("UPDATE loop_units SET outcome=?, ended=?, usd=?, tokens=?, peak_bytes=?, error=? WHERE id=?",
                  (outcome, loop_ts(loop_clock()), usd, tokens, int(peak) if peak.isdigit() else None, err or None,
                   u["id"]))
        c.execute("UPDATE loops SET usd=COALESCE(usd, 0)+?, tokens=COALESCE(tokens, 0)+?,"
                  " total_rounds=COALESCE(total_rounds, 0)+?, updated=? WHERE id=?",
                  (usd, tokens, 0 if outcome == "provider-limit" else 1, core.now(), lid))
        kind = {"lost": "unit-lost", "timeout": "timeout", "invalid": "invalid-result",
                "budget-hit": "budget-hit"}.get(outcome, "unit-end")
        core.event(c, job, f"L{lid}", kind, f"u{u['seq']} {u['role']} {outcome}" + (f": {core.tail(err, 3)}" if err else ""))
        loop_after(c, lid, c.execute("SELECT * FROM loop_units WHERE id=?", (u["id"],)).fetchone(), outcome, result)


def loop_park_due(loop, cfg):
    """The park reason a loop has reached before its next round (max-total-rounds, then loop-usd), else None."""
    return ("max-total-rounds" if (loop["total_rounds"] or 0) >= int(cfg["loop.max_total_rounds"]) else
            "loop-usd" if loop_budget_hit(loop["usd"] or 0, cfg) else None)


def loop_start_next(c, lid, prof):
    """Start the next unit of a running loop that has no open unit: the step it needs (steps.step_due), else, in
    a round phase, a retry of the last round when its outcome is retryable (new session, retry_of set), else a
    fresh round."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop["state"] != "running" or c.execute(
            "SELECT 1 FROM loop_units WHERE loop=? AND outcome IS NULL", (lid,)).fetchone():
        return
    cfg = loop_cfg(c, loop)
    due = steps.step_due(c, loop)
    if due:
        steps.step_launch(c, loop, cfg, *due)
        return
    role = LOOP_PHASE_ROLE.get(loop["phase"])
    if role is None:
        return
    park = loop_park_due(loop, cfg)
    if park:
        loop_apply(c, loop, loop_transition(loop_state(c, loop, cfg), park, cfg))
        return
    last = c.execute("SELECT * FROM loop_units WHERE loop=? AND kind='round' ORDER BY seq DESC LIMIT 1",
                     (lid,)).fetchone()
    retry = last if last and last["outcome"] in LOOP_RETRY and last["phase"] == loop["phase"] else None
    loop_launch(c, loop_state(c, loop, cfg), cfg, role, retry)
