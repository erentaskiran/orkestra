"""ork loop: the loop queue and lifecycle (Q1, Q6, Q9, O1): enqueue, pause, resume, cancel, drain, `ork loops`,
and the loop summary that `ork loops --json` and `ork loop show --json` share (design §12)."""
import json
import os
import re
import time

from . import admission, core, proof
from .config import GATE_KEYS, LOOP_KEYS, loop_config, loop_sets
from .core import Refused, Usage
from .dossier import memory_paths
from .phase import LOOP_PHASES, loop_transition
from .prompt import loop_brief_check
from .units import (JOB_KEYS, JOB_STORED, LOOP_PHASE_ROLE, end_merge_wait, job_stored, job_values, loop_apply,
                    loop_cfg, loop_clock, loop_epoch, loop_profile, loop_state, loop_systemctl, loop_tdd,
                    state_is_default)

BOUND = ("brief_paths", "brief_key", "check_passed")
ORK = {}
LIVE_STATES = ("running", "waiting:admission", "waiting:budget", "waiting:provider", "waiting:merge")
MEMORY_DEFAULT_ROOT = "~/.local/share/orkestra/memory"
VERIFY_AHEAD = (*LOOP_PHASES[:LOOP_PHASES.index("verify") + 1], "judge")


def loop_id(text):
    m = re.fullmatch(r"L?([0-9]+)", text)
    if not m:
        raise Usage(f"expected a loop id like L3, got {text!r}")
    return int(m.group(1))


def get_loop(c, text):
    lid = loop_id(text)
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if not loop:
        raise Usage(f"no loop L{lid}")
    return loop


def frozen(loop, levels=False):
    """The loop's frozen config as key -> value (levels: key -> {value, level}); None when the column is corrupt
    (a loop the runner parked with loop-error must still list)."""
    try:
        cfg = json.loads(loop["config"])
        return cfg if levels else {k: v["value"] for k, v in cfg.items()}
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def drain_flag():
    return os.path.join(core.STATE, "loops", "drain")


def draining():
    return os.path.exists(drain_flag())


def refused_flag():
    """STATE/loops/admission-refused: present while the last tick's admission refused a start (Q5); the runner
    writes it on a refusal and removes it on a tick without one."""
    return os.path.join(core.STATE, "loops", "admission-refused")


def loop_create(c, job, n, start, state):
    """Q1: a loops row for task <job> T<n> with its configuration and the job's SUITE and SETUP (#368) frozen now
    (C3; start holds the S values); exit 3 while the task has a live loop (Q9: parked counts as live). Returns
    (id, config)."""
    jrow = core.get_job(c, job)
    if not c.execute("SELECT 1 FROM tasks WHERE job=? AND n=?", (job, n)).fetchone():
        raise Usage(f"no task T{n} in {job}")
    live = c.execute("SELECT id FROM loops WHERE job=? AND n=? AND state NOT IN ('done', 'cancelled')",
                     (job, n)).fetchone()
    if live:
        raise Refused(f"{job} T{n} already has a live loop L{live['id']}")
    cfg = loop_config(c, job, n, start)
    config = dict({k: {"value": v, "level": lv} for k, (v, lv) in cfg.items()}, **job_values(jrow))
    lid = c.execute("INSERT INTO loops(job, n, phase, state, seq, blocked_rounds, total_rounds, usd, tokens, depth,"
                    " config, open_blockers, judged_at_max, created, updated) VALUES(?,?,'start',?,0,0,0,0,0,0,?,'[]',0,"
                    "?,?)", (job, n, state, json.dumps(config), core.now(), core.now())).lastrowid
    return lid, cfg


def loop_begin(c, lid):
    """Start a loop in phase start (from the queue, or `ork loop start`): it runs, and the runner's next start
    pass launches its start step (attempt-new + baseline, steps.step_due), whose verdict moves it on."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    c.execute("UPDATE loops SET state='running', updated=? WHERE id=?", (core.now(), lid))
    c.execute("DELETE FROM loop_queue WHERE job=? AND n=?", (loop["job"], loop["n"]))
    core.event(c, loop["job"], f"L{lid}", "loop-started", f"T{loop['n']}")


def loop_promote(c, lid):
    """The tick's start of a queued loop (design §15: new loops by queue priority)."""
    loop = c.execute("SELECT state FROM loops WHERE id=?", (lid,)).fetchone()
    if loop and loop["state"] == "queued":
        loop_begin(c, lid)


def queued_loops(c):
    """Queued loops in start order: higher prio first, then the order they were enqueued."""
    return [r["id"] for r in c.execute("SELECT l.id FROM loops l JOIN loop_queue q ON q.job=l.job AND q.n=l.n"
                                       " WHERE l.state='queued' ORDER BY q.prio DESC, l.id")]


def deps_waiting(c, job, n):
    """The --after tasks of task <job> T<n> that are not merged yet (core.task_merged); empty when there are
    none."""
    row = c.execute("SELECT after FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
    deps = [int(x) for x in (row["after"] or "").split(",") if x] if row else []
    return [d for d in deps if not core.task_merged(c, job, d)]


def bind(**helpers):
    if set(helpers) != set(BOUND):
        raise TypeError(f"queue.bind() needs exactly {', '.join(BOUND)}")
    ORK.update(helpers)


def gate_values(jrow, cfg):
    """What a brief-check saw beside the brief and ACCEPT: the job's SUITE and SETUP and the effective value of
    every GATE_KEYS setting of cfg (loop_config)."""
    values = {"SUITE": (jrow["suite"] or "").strip(), "SETUP": (jrow["setup"] or "").strip()}
    values.update((key, cfg[key][0]) for key in GATE_KEYS)
    return values


def record_seen(c, job, n, digest, values):
    """The brief-seen row of a passed brief-check: key the brief_key, detail the gate_values. No event."""
    c.execute("INSERT INTO checks VALUES(?,?,'brief-seen',?,1,?,?)",
              (job, n, digest, json.dumps(values), core.now()))


def seen_problems(c, job, n, digest, values, start):
    """What differs from the newest brief-seen row of task <job> T<n>: at most one problem line. start holds the
    --set values, which brief-check does not see."""
    row = c.execute("SELECT key, detail FROM checks WHERE job=? AND n=? AND kind='brief-seen'"
                    " ORDER BY rowid DESC LIMIT 1", (job, n)).fetchone()
    if not row:
        return [f"the last passing brief-check did not record SUITE, SETUP and the gate settings: run ork "
                f"brief-check {job} {n}"]
    seen = json.loads(row["detail"])
    changed = [name for name, value in values.items() if seen.get(name) != value]
    names = (["the brief or ACCEPT"] if row["key"] != digest else []) + changed
    if not names:
        return []
    line = f"changed since the last passing brief-check: {', '.join(names)}; run ork brief-check {job} {n}"
    given = ", ".join(name for name in changed if name in start)
    if given:
        line += (f" (brief-check does not see --set: leave out {given} or set it with ork task-set {job} {n} "
                 "--loop first)")
    return [line]


def entry_problems(c, job, n, start):
    """What keeps task <job> T<n> from entering the loop queue or starting: a brief without a scope path, over
    half of loop.context_budget or without a passing brief-check, a brief, ACCEPT, SUITE, SETUP or gate setting
    that is not what the last passing brief-check saw, covers that the brief or the promises do not match, a proof
    not seen failing on the base, and nothing to verify. Empty when the task enters, and when the job or task is
    missing (loop_create then raises Usage)."""
    jrow = c.execute("SELECT suite, setup FROM jobs WHERE id=?", (job,)).fetchone()
    task = c.execute("SELECT accept, brief_text FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
    if not jrow or not task:
        return []
    cfg = loop_config(c, job, n, start)
    problems = []
    text = task["brief_text"]
    if text:
        if not ORK["brief_paths"](text):
            problems.append("the brief has no EDIT: or CREATE: path")
        budget = cfg["loop.context_budget"][0]
        try:
            loop_brief_check(text, int(budget))
        except ValueError:
            problems.append(f"loop.context_budget is not an integer: {budget}")
        except Refused as e:
            problems.append(str(e))
        digest = ORK["brief_key"](text, task["accept"])
        if not ORK["check_passed"](c, job, n, "brief", digest):
            problems.append(f"the brief and ACCEPT ({digest}) has no passing brief-check: run ork brief-check "
                            f"{job} {n}")
        else:
            problems += seen_problems(c, job, n, digest, gate_values(jrow, cfg), start or {})
    problems += proof.problems(c, job, n, text) + proof.unseen(c, job, n)
    if (cfg["loop.suite_junit_cmd"][0] in ("", "unset") and not (task["accept"] or "").strip()
            and not (jrow["suite"] or "").strip()):
        problems.append("nothing to verify: the task has no ACCEPT and the job no SUITE")
    return problems


def entry_gate(c, job, n, start):
    """Refuse, with every problem in one message, a task that entry_problems finds unfit to enter."""
    problems = entry_problems(c, job, n, start)
    if problems:
        raise Refused(f"{job} T{n} cannot enter the loop:\n- " + "\n- ".join(problems))


def cmd_loop_enqueue(a):
    start = loop_sets(a.set, "S")
    with core.locked():
        c = core.db()
        entry_gate(c, a.job, a.n, start)
        lid, _ = loop_create(c, a.job, a.n, start, "queued")
        c.execute("INSERT INTO loop_queue(job, n, prio, ts) VALUES(?,?,?,?)", (a.job, a.n, a.prio, core.now()))
        core.event(c, a.job, f"L{lid}", "loop-enqueued", f"T{a.n} prio {a.prio}")
        c.commit()
    print(f"L{lid}")


def cmd_loop_pause(a):
    """Q6: no new unit of the loop starts; its running unit finishes and is collected (runner.loop_tick)."""
    with core.locked():
        c = core.db()
        loop = get_loop(c, a.loop)
        if loop["state"] not in LIVE_STATES:
            raise Refused(f"L{loop['id']} is {loop['state']}; only a running or waiting loop can be paused")
        c.execute("UPDATE loops SET state='paused', heavy_since=NULL, updated=? WHERE id=?",
                  (core.now(), loop["id"]))
        core.event(c, loop["job"], f"L{loop['id']}", "paused", f"was {loop['state']}")
        c.commit()
    print(f"L{loop['id']} paused")


RESUME_SET_KEYS = ("loop.round_timeout_min", "loop.step_timeout_min", "loop.ci.expect", "loop.ci.missing_min")
TAKEN = "has the job's SUITE and SETUP"


def resume_sets(pairs):
    """The --set pairs of `ork loop resume`, all checked before any is used: unknown key, a time limit that is
    not a number above 0 or under 1 second, a bad loop.ci.missing_min or a key given more than once -> Usage, a
    known key that is neither a time limit nor a loop.ci key -> Refused."""
    sets = loop_sets(pairs, "S")
    for key, value in sets.items():
        if key not in RESUME_SET_KEYS:
            raise Refused(f"{key} cannot be set by resume; only {', '.join(RESUME_SET_KEYS[:-1])} and "
                          f"{RESUME_SET_KEYS[-1]}")
        if key.startswith("loop.ci."):
            continue
        try:
            number = float(value)
        except ValueError:
            number = 0.0
        if not 0 < number < float("inf"):
            raise Usage(f"{key} needs a number above 0, got {value!r}")
        if key.endswith("_timeout_min") and number * 60 < 1:
            raise Usage(f"{key} needs at least 1 second (1/60 minute), got {value!r}")
    keys = [pair.partition("=")[0] for pair in pairs or ()]
    for key in keys:
        if keys.count(key) > 1:
            raise Usage(f"{key} is given more than once; set each key once")
    return sets


def apply_sets(config, sets):
    """Write the checked time limits and loop.ci values into a loop's frozen config at level resume; returns
    'key old -> new'. The old value of a key the loop was created without is its default."""
    changed = []
    for key, value in sets.items():
        changed.append(f"{key} {config[key]['value'] if key in config else LOOP_KEYS[key][0]} -> {value}")
        config[key] = {"value": value, "level": "resume"}
    return changed


def take_job(c, loop, config):
    """Put the job's current SUITE and SETUP into config, the loop's frozen config that the caller writes back
    (#368); returns the texts for the event, none when nothing changes. For a task with a brief a change is refused
    unless the last passing brief-check saw these values. A change drops the loop's passed trial (merge_probe). A
    loop without stored values reads the job already, so it only stores them."""
    job, n = loop["job"], loop["n"]
    values = job_values(core.get_job(c, job), "resume")
    if not job_stored(config):
        config.update(values)
        return [JOB_STORED]
    changed = [key for key in JOB_KEYS if config[key]["value"] != values[key]["value"]]
    if not changed:
        return []
    if c.execute("SELECT brief_text FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()["brief_text"]:
        row = c.execute("SELECT detail FROM checks WHERE job=? AND n=? AND kind='brief-seen' ORDER BY rowid DESC"
                        " LIMIT 1", (job, n)).fetchone()
        seen = json.loads(row["detail"]) if row else {}
        unseen = [name for key, name in JOB_KEYS.items() if seen.get(name) != values[key]["value"].strip()]
        if unseen:
            raise Refused(f"L{loop['id']} cannot take the job's SUITE and SETUP: the last passing brief-check did not "
                          f"see this {' and '.join(unseen)}; run ork brief-check {job} {n}")
    texts = [f"{JOB_KEYS[key]} {config[key]['value']!r} -> {values[key]['value']!r}" for key in changed]
    config.update(values)
    c.execute("UPDATE loops SET merge_probe=NULL WHERE id=?", (loop["id"],))
    return texts


def reopen_attempt(c, lid, move):
    """A loop resumed into a phase that verify still follows takes its pr_open attempt back to live, as the sync
    step does, so that verify can be recorded. move is ork.py's attempt move (FLOW rules)."""
    loop = c.execute("SELECT phase, attempt FROM loops WHERE id=?", (lid,)).fetchone()
    if loop["phase"] not in VERIFY_AHEAD or not loop["attempt"]:
        return
    at = core.get_attempt(c, loop["attempt"])
    if at["state"] == "pr_open":
        move(c, at, "live", f"L{lid} resumed in {loop['phase']}")


def cmd_loop_resume(a):
    """Q6: a paused loop runs again from the next tick. Q9: a parked loop re-enters the phase it parked in (or
    --phase, a phase it reached), with max_rounds and max_total_rounds raised by --add-rounds (default: enough
    for one more round), and may move its attempt (reopen_attempt; a.move is ork.py's attempt move). --set and
    --take-job-suite (take_job, #368) also work on a running or waiting loop, and --take-job-suite alone on a
    queued one: they change its config and leave its state."""
    if a.add_rounds is not None and a.add_rounds < 1:
        raise Usage("--add-rounds must be 1 or more")
    sets = resume_sets(a.set)
    with core.locked():
        c = core.db()
        loop = get_loop(c, a.loop)
        lid, ref = loop["id"], f"L{loop['id']}"
        queued = a.take_job_suite and loop["state"] == "queued"
        if queued and (sets or a.phase or a.add_rounds is not None):
            raise Refused(f"{ref} is queued; --take-job-suite works on it only without another option")
        if queued or (sets or a.take_job_suite) and loop["state"] in LIVE_STATES:
            if a.phase or a.add_rounds is not None:
                raise Refused(f"{ref} is {loop['state']}; " + (
                    "--take-job-suite changes its SUITE and SETUP" if a.take_job_suite else
                    "--set alone changes its time limits and loop.ci keys") + ", not --phase or --add-rounds")
            config = json.loads(loop["config"])
            changed = apply_sets(config, sets) + (take_job(c, loop, config) if a.take_job_suite else [])
            if changed:
                c.execute("UPDATE loops SET config=? WHERE id=?", (json.dumps(config), lid))
                core.event(c, loop["job"], ref, "loop-config", "; ".join(changed))
                c.commit()
            for key, value in sets.items():
                print(f"{ref} {key} = {value}")
            if a.take_job_suite:
                print(f"{ref} {TAKEN}")
            return
        if loop["state"] not in ("paused", "parked"):
            raise Refused(f"{ref} is {loop['state']}; only a paused or parked loop can be resumed")
        if loop["state"] == "paused" and a.phase:
            raise Refused(f"{ref} is paused, not parked: --phase applies to a parked loop")
        config, raised = json.loads(loop["config"]), []
        raised += apply_sets(config, sets)
        if a.take_job_suite:
            raised += take_job(c, loop, config)
        if raised:
            c.execute("UPDATE loops SET config=? WHERE id=?", (json.dumps(config), lid))
        if loop["state"] == "parked" or a.add_rounds is not None:
            for key, used in (("loop.max_rounds", "blocked_rounds"), ("loop.max_total_rounds", "total_rounds")):
                old = int(config[key]["value"])
                new = old + a.add_rounds if a.add_rounds is not None else max(old, (loop[used] or 0) + 1)
                if new != old:
                    config[key] = {"value": str(new), "level": "resume"}
                    raised.append(f"{key} {old} -> {new}")
            c.execute("UPDATE loops SET config=? WHERE id=?", (json.dumps(config), lid))
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        end_merge_wait(c, lid)
        if loop["state"] == "paused":
            c.execute("UPDATE loops SET state='running', updated=? WHERE id=?", (core.now(), lid))
        else:
            cfg = loop_cfg(c, loop)
            loop_apply(c, loop, loop_transition(loop_state(c, loop, cfg), f"resume:{a.phase}" if a.phase
                                                else "resume", cfg))
            reopen_attempt(c, lid, a.move)
        core.event(c, loop["job"], ref, "resumed", "; ".join([f"in {a.phase or loop['phase']}", *raised]))
        c.commit()
    for key, value in sets.items():
        print(f"{ref} {key} = {value}")
    if a.take_job_suite:
        print(f"{ref} {TAKEN}")
    print(f"{ref} resumed")


def cmd_loop_cancel(a):
    """Q6: the loop is cancelled and its attempt kept (design §14) in one commit, so no tick retries the unit
    that is stopped next; the worktree and dossier stay. a.move is ork.py's attempt move (FLOW rules)."""
    with core.locked():
        c = core.db()
        loop = get_loop(c, a.loop)
        lid, ref = loop["id"], f"L{loop['id']}"
        if loop["state"] in ("done", "cancelled"):
            raise Refused(f"{ref} is {loop['state']}")
        c.execute("UPDATE loops SET state='cancelled', heavy_since=NULL, updated=? WHERE id=?", (core.now(), lid))
        c.execute("DELETE FROM loop_queue WHERE job=? AND n=?", (loop["job"], loop["n"]))
        detail = f"was {loop['phase']}/{loop['state']}"
        if loop["attempt"]:
            at = core.get_attempt(c, loop["attempt"])
            try:
                a.move(c, at, "kept", f"loop {ref} cancelled")
                detail += f"; attempt {at['id']} kept"
            except Refused as e:
                detail += f"; attempt {at['id']} stays {at['state']} ({e})"
        units = [u["unit"] for u in c.execute("SELECT unit FROM loop_units WHERE loop=? AND outcome IS NULL"
                                              " AND unit IS NOT NULL", (lid,))]
        core.event(c, loop["job"], ref, "cancelled", detail)
        c.commit()
    for unit in units:
        loop_systemctl("stop", f"{unit}.scope", unit)
    print(f"{ref} cancelled" + (f"; stopped {', '.join(units)}" if units else ""))


def cmd_loop_drain(a):
    """Q6: no queued loop starts; running loops go on to done or parked. The drain holds until
    `ork loop drain --off` (D7): the runner never lifts it."""
    if a.off:
        with core.locked():
            c = core.db()
            if not draining():
                print("not draining")
                return
            os.remove(drain_flag())
            q = len(queued_loops(c))
            core.event(c, None, "loops", "drained", f"off: {q} queued start again")
            c.commit()
        print(f"drain off: {q} queued start again")
        return
    with core.locked():
        c = core.db()
        os.makedirs(os.path.dirname(drain_flag()), exist_ok=True)
        with open(drain_flag(), "w") as f:
            f.write(core.now())
        q = len(queued_loops(c))
        marks = ",".join("?" * len(LIVE_STATES))
        r = c.execute(f"SELECT COUNT(*) FROM loops WHERE state IN ({marks})", LIVE_STATES).fetchone()[0]
        core.event(c, None, "loops", "drained", f"{q} queued stay queued; {r} running go on")
        c.commit()
    print(f"draining: {q} queued stay queued, {r} running go on")


def unmanaged_claude(c):
    """O1: `claude` processes outside the admission slice (ORK_PROC_ROOT stands in for /proc in tests)."""
    proc = os.environ.get("ORK_PROC_ROOT", "/proc")
    row = c.execute("SELECT value FROM config WHERE key='admission.slice'").fetchone()
    slice_ = row["value"] if row else "ork.slice"
    n = 0
    for pid in os.listdir(proc) if os.path.isdir(proc) else ():
        if not pid.isdigit():
            continue
        try:
            with open(os.path.join(proc, pid, "comm")) as f:
                comm = f.read().strip()
            with open(os.path.join(proc, pid, "cgroup")) as f:
                cgroup = f.read()
        except OSError:
            continue
        if comm == "claude" and f"/{slice_}/" not in cgroup:
            n += 1
    return n


def spend_day(t):
    """The spend table's day (design §2): the local date of epoch t."""
    return time.strftime("%Y-%m-%d", time.localtime(t))


def budget_today(c):
    """admission.budget_state of today's spend row against the live budget.daily_* keys (B1)."""
    today = spend_day(loop_clock())
    rows = [dict(r) for r in c.execute("SELECT day, usd, tokens FROM spend WHERE day=?", (today,))]
    return dict(admission.budget_state(rows, today, loop_profile(c)), day=today)


def loop_summary(c, loop):
    """One loop of `ork loops --json` (design §12); `ork loop show --json` adds to it."""
    lid = loop["id"]
    cfg = frozen(loop)
    ev = c.execute("SELECT ts, kind FROM events WHERE ref=? ORDER BY rowid DESC LIMIT 1", (f"L{lid}",)).fetchone()
    end = time.mktime(time.strptime(loop["updated"], "%Y-%m-%d %H:%M")) if loop["state"] in ("done", "cancelled") \
        else time.time()
    baseline = c.execute("SELECT 1 FROM baseline WHERE loop=?", (lid,)).fetchone() is not None
    flags = [] if cfg is None else (["mutation:off"] if cfg["loop.mutation.cmd"] in ("", "unset") else []) + \
        ([] if loop_tdd(cfg, baseline) else ["tdd:off"])
    if loop["state"] == "waiting:admission":
        flags.append("waiting:admission")
    if loop["state"] == "queued" and deps_waiting(c, loop["job"], loop["n"]):
        flags.append("waiting:deps")
    if loop["state"] == "queued" and budget_today(c)["hit"]:
        flags.append("budget-stop")
    if loop["state"] == "queued" and os.path.exists(refused_flag()):
        flags.append("waiting:admission")
    if loop["heavy_since"]:
        flags.append(f"heavy-wait {max(0, loop_clock() - loop_epoch(loop['heavy_since'])) // 60} min")
    return {"id": lid, "job": loop["job"], "n": loop["n"], "phase": loop["phase"], "state": loop["state"],
            "total_rounds": loop["total_rounds"] or 0, "blocked_rounds": loop["blocked_rounds"] or 0,
            "models": {r: cfg[f"loop.{r}.model"] for r in sorted(set(LOOP_PHASE_ROLE.values()))} if cfg else {},
            "started": loop["created"],
            "elapsed_s": max(0.0, end - time.mktime(time.strptime(loop["created"], "%Y-%m-%d %H:%M"))),
            "usd": loop["usd"] or 0.0, "tokens": loop["tokens"] or 0, "flags": flags,
            "last_event": {"ts": ev["ts"], "kind": ev["kind"]}}


def project_name(c, job):
    """The memory project of a job (M1): its repo's directory name, else the job id."""
    repo = core.get_job(c, job)["repo"]
    return (os.path.basename(os.path.normpath(repo)) if repo else job), repo


def project_paths(cfg, name, repo):
    """M1: dossier.memory_paths of project name with cfg's memory.root and memory.project.<repo name or path>."""
    mapping = {name: v for k, v in cfg.items() if k.startswith("memory.project.") and v not in ("", "unset")
               and k[len("memory.project."):] in (name, repo)}
    root = cfg.get("memory.root", "unset")
    return memory_paths(name, memory_root=None if root in ("", "unset") else root, mapping=mapping,
                        default_root=MEMORY_DEFAULT_ROOT if state_is_default()
                        else os.path.join(os.path.abspath(core.STATE), "memory"))


ARCHIVED = "dossier archived to "


def dossier_path(c, loop, done=None):
    """M1, M2: <project memory dir>/ork/tasks/<job> T<n> <title>.md, and under ork/archive/ as
    <job> T<n> L<id> <title>.md once the loop's phase is done (done=False gives the tasks/ path regardless). A loop
    that already has a "distilled" event keeps the path that event names."""
    paths = project_paths(frozen(loop) or {}, *project_name(c, loop["job"]))
    title = c.execute("SELECT title FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()["title"]
    done = loop["phase"] == "done" if done is None else done
    if not done:
        return os.path.join(paths["tasks_dir"], f"{loop['job']} T{loop['n']} {title}.md".replace("/", "-"))
    row = c.execute("SELECT detail FROM events WHERE kind='distilled' AND ref=? ORDER BY rowid LIMIT 1",
                    (f"L{loop['id']}",)).fetchone()
    if row and row["detail"].startswith(ARCHIVED):
        return row["detail"][len(ARCHIVED):]
    return os.path.join(paths["archive"], f"{loop['job']} T{loop['n']} L{loop['id']} {title}.md".replace("/", "-"))


def cmd_loops(a):
    c = core.db()
    loops = [loop_summary(c, r) for r in c.execute("SELECT * FROM loops ORDER BY id")]
    out = {"unmanaged_claude": unmanaged_claude(c), "loops": loops}
    if a.json:
        print(json.dumps(out, indent=1))
        return
    for x in loops:
        flags = f"  [{' '.join(x['flags'])}]" if x["flags"] else ""
        print(f"L{x['id']} {x['job']} T{x['n']}  {x['phase']}/{x['state']}  rounds {x['total_rounds']} "
              f"(blocked {x['blocked_rounds']})  {x['models'].get('green')}/{x['models'].get('review')}  "
              f"{int(x['elapsed_s'] // 60)} min  ${x['usd']:.2f}  {x['tokens']} tokens  last "
              f"{x['last_event']['kind']} {x['last_event']['ts']}{flags}")
    if not loops:
        print("no loops")
    print(f"unmanaged claude processes: {out['unmanaged_claude']}")
