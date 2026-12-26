"""The loop queue: create, entry gate, enqueue, pause.

ork loop: the loop queue and lifecycle (Q1, Q6, Q9, O1): enqueue, pause, resume, cancel, drain, `ork loops`,
and the loop summary that `ork loops --json` and `ork loop show --json` share (design §12)."""
import json
import os
import re
import sys

from . import control, store, systemd
from ..attempt import tree
from ..attempt.prepare import path_problems
from ..guards import proof
from ..state import briefs, core, schema
from ..round.prompt import loop_brief_check
from ..state.config import GATE_KEYS, loop_config, loop_sets
from ..state.core import Refused, Usage
from ..step import proofrun, steps


def args_loop_enqueue(ls):
    y = ls.add_parser("enqueue", help="queue a loop on a task (started by the runner by --prio, then queue order);"
                      " prints L<id> (exit 3 if the task has a live loop)")
    y.add_argument("job"); y.add_argument("n", type=int)
    y.add_argument("--prio", type=int, default=0, help="higher starts first (default 0)")
    y.add_argument("--set", action="append", metavar="K=V", help="start-level value (repeatable)")
    y.set_defaults(f=cmd_loop_enqueue)


def args_loop_pause(ls):
    y = ls.add_parser("pause", help="start no new unit of a loop; its running unit finishes (--now: it is ended)")
    y.add_argument("loop", nargs="?", help="L<id>")
    y.add_argument("--all", action="store_true", help="every running or waiting loop, and start no queued loop (until"
                   " ork loop resume --all)")
    y.add_argument("--now", action="store_true", help="end the running unit at once, unless it pushes, merges or"
                   " changes the loop's git state")
    y.set_defaults(f=cmd_loop_pause)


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


def pause_all_flag():
    return os.path.join(core.STATE, "loops", "pause-all")


def held_all():
    """{since, now} while `ork loop pause --all` holds, else None."""
    try:
        with open(pause_all_flag(), errors="replace") as f:
            since, _, form = f.read().strip().partition(" ")
    except FileNotFoundError:
        return None
    return {"since": int(since) if since.isdecimal() and len(since) <= 18 else None, "now": form == "now"}


def holding():
    """Whether a drain or `pause --all` keeps queued and parked loops from going on by themselves."""
    return draining() or held_all() is not None


def hold_all(now):
    had = held_all()
    since = had["since"] if had and had["since"] is not None else int(store.loop_clock())
    path = pause_all_flag()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f"{path}.new", "w") as f:
        f.write(f"{since} {'now' if now or had and had['now'] else 'finish'}")
    os.replace(f"{path}.new", path)


def restored():
    """The newest outbox id of a daily copy that was put back as ork.db, while the drain that backup.hold_restored
    turned on lasts; else None."""
    try:
        with open(drain_flag()) as f:
            m = re.search(r" restored ([0-9]+)$", f.read())
    except OSError:
        return None
    return int(m.group(1)) if m else None


def refused_flag():
    """STATE/loops/admission-refused: present while the last tick's admission refused a start (Q5); the runner
    writes it on a refusal and removes it on a tick without one."""
    return os.path.join(core.STATE, "loops", "admission-refused")


def refusal():
    """(since, reason) of the refusal the last tick ended with, as refused_flag() holds it: the epoch of the first
    refused tick in a row (None when it cannot be read) and the limit with the measured value. None without one."""
    try:
        with open(refused_flag(), errors="replace") as f:
            since, _, reason = f.read().strip().partition(" ")
    except OSError:
        return None
    return int(since) if since.isdecimal() and len(since) <= 18 else None, reason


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
    config = dict({k: {"value": v, "level": lv} for k, (v, lv) in cfg.items()}, **store.job_values(jrow))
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
    if loop and loop["state"] == "queued" and held_all() is None:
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


def start_waits(c, job, n):
    """What keeps the queued loop of task <job> T<n> from its start: "deps" (deps_waiting), "brief-check" when the brief
    or ACCEPT changed since its last passing brief-check (#426), else None. A task approved from a claim never had a
    brief-check and needs none."""
    if deps_waiting(c, job, n):
        return "deps"
    task = c.execute("SELECT accept, brief_text FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
    if not task or not task["brief_text"] or core.check_passed(
            c, job, n, "brief", briefs.brief_key(task["brief_text"], task["accept"])):
        return None
    had = c.execute("SELECT 1 FROM checks WHERE job=? AND n=? AND kind='brief' AND ok=1", (job, n)).fetchone()
    return "brief-check" if had else None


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
    """What keeps task <job> T<n> from entering the loop queue or starting: a brief without a scope path, with a
    file that is not the stored text, over half of loop.context_budget or without a passing brief-check, a brief,
    ACCEPT, SUITE, SETUP or gate setting that is not what the last passing brief-check saw, covers that the brief or
    the promises do not match, a proof not seen failing on the base, nothing to verify, and a program that verify
    would not find on its PATH: verify runs neither ACCEPT nor SUITE with loop.suite_junit_cmd, and leaves the
    SUITE to the PR's checks when they run it (proofrun.checks_run_suite). Empty when the task enters, and when the job
    or task is missing (loop_create then raises Usage)."""
    jrow = c.execute("SELECT suite, setup, landing FROM jobs WHERE id=?", (job,)).fetchone()
    task = c.execute("SELECT accept, brief, brief_text FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
    if not jrow or not task:
        return []
    cfg = loop_config(c, job, n, start)
    problems = []
    text = task["brief_text"]
    if text:
        if not briefs.brief_paths(text):
            problems.append("the brief has no EDIT: or CREATE: path")
        problems += briefs.file_problems(job, n, task["brief"], text)
        budget = cfg["loop.context_budget"][0]
        try:
            loop_brief_check(text, int(budget))
        except ValueError:
            problems.append(f"loop.context_budget is not an integer: {budget}")
        except Refused as e:
            problems.append(str(e))
        digest = briefs.brief_key(text, task["accept"])
        if not core.check_passed(c, job, n, "brief", digest):
            problems.append(f"the brief and ACCEPT ({digest}) has no passing brief-check: run ork brief-check "
                            f"{job} {n}")
        else:
            problems += seen_problems(c, job, n, digest, gate_values(jrow, cfg), start or {})
    problems += proof.problems(c, job, n, text) + proof.unseen(c, job, n)
    if cfg["loop.suite_junit_cmd"][0] in ("", "unset"):
        if not (task["accept"] or "").strip() and not (jrow["suite"] or "").strip():
            problems.append("nothing to verify: the task has no ACCEPT and the job no SUITE")
        values = {key: value for key, (value, _) in cfg.items()}
        suite = None if proofrun.checks_run_suite(values, jrow["landing"], task["accept"]) else jrow["suite"]
        problems += path_problems({"ACCEPT": task["accept"], "SUITE": suite}, cfg["loop.step_path"][0])
    return problems


def entry_gate(c, job, n, start):
    """Refuse, with every problem in one message, a task that entry_problems finds unfit to enter."""
    problems = entry_problems(c, job, n, start)
    if problems:
        raise Refused(f"{job} T{n} cannot enter the loop:\n- " + "\n- ".join(problems))


def tell_busy(job):
    """Say on stderr when a local merge would have to wait for the user's checkout as it is now (tree.not_ready). No
    refusal: the user may work there while the loop runs."""
    busy = tree.not_ready(job) if job["landing"] == "local" and job["repo"] else ""
    if busy:
        print(f"note: ork merges into this checkout at the end, and waits while {busy}", file=sys.stderr)


def cmd_loop_enqueue(a):
    start = loop_sets(a.set, "S")
    with core.locked():
        c = schema.db()
        entry_gate(c, a.job, a.n, start)
        lid, _ = loop_create(c, a.job, a.n, start, "queued")
        c.execute("INSERT INTO loop_queue(job, n, prio, ts) VALUES(?,?,?,?)", (a.job, a.n, a.prio, core.now()))
        core.event(c, a.job, f"L{lid}", "loop-enqueued", f"T{a.n} prio {a.prio}")
        c.commit()
        job = core.get_job(c, a.job)
    print(f"L{lid}", flush=True)
    tell_busy(job)


def pause_one(c, loop, by_all):
    c.execute("UPDATE loops SET state='paused', heavy_since=NULL, held_all=?, updated=? WHERE id=?",
              ("1" if by_all else None, core.now(), loop["id"]))
    core.event(c, loop["job"], f"L{loop['id']}", "paused", f"was {loop['state']}")


def open_unit(c, lid):
    return c.execute("SELECT * FROM loop_units WHERE loop=? AND outcome IS NULL AND unit IS NOT NULL ORDER BY seq DESC",
                     (lid,)).fetchone()


def fate(c, u, now):
    """What becomes of the open unit u (or None) of a paused loop; "cut" is marked on the unit before systemd is asked,
    so that the tick knows an ended unit whatever moment this command stops at."""
    if u is None:
        return "none"
    if u["ending"] == "gone":
        return "gone"
    if (store.loop_read(u["dir"], "rc") or "").strip():
        return "done"
    if not now or not steps.may_cut(u["kind"], u["role"]):
        return "finishes"
    c.execute("UPDATE loop_units SET ending='asked' WHERE id=?", (u["id"],))
    return "cut"


def end_unit(u):
    """Ask systemd to end unit u, outside of the state lock; True when none of its processes is left."""
    gone, refused = systemd.loop_end(u["unit"], u["dir"], u["started"])
    if gone or refused:
        with core.locked():
            c = schema.db()
            c.execute("UPDATE loop_units SET ending=? WHERE id=? AND outcome IS NULL",
                      ("gone" if gone else None, u["id"]))
            c.commit()
    return gone


def pause_line(lid, u, what, now):
    ref = f"L{lid} paused"
    if what == "none":
        return f"{ref}; no unit runs"
    name = f"u{u['seq']} ({u['role']})"
    if what == "cut" and not end_unit(u):
        return f"{ref}; {name} could not be stopped and still runs; give ork loop pause L{lid} --now again"
    if what in ("cut", "gone"):
        return f"{ref}; ended {name}; what it changed and did not hand over stays in the worktree"
    if what == "done":
        return f"{ref}; {name} is done already and finishes: the runner collects its result"
    return f"{ref}; {name}{' must not be cut and' if now else ''} finishes"


def cmd_loop_pause(a):
    """Q6: no new unit of the loop starts; its running unit finishes and is collected (tick.loop_tick), or with --now is
    ended. --all does so for every loop and holds the queue until `ork loop resume --all`."""
    if bool(a.loop) == a.all:
        raise Usage("ork loop pause needs a loop id or --all, not both")
    with core.locked():
        c = schema.db()
        if a.all:
            hold_all(a.now)
            loops = c.execute("SELECT * FROM loops WHERE state NOT IN ('done', 'cancelled') ORDER BY id").fetchall()
            loops = [x for x in loops if x["state"] in control.LIVE_STATES
                     or a.now and x["state"] == "paused" and open_unit(c, x["id"])]
        else:
            loops = [get_loop(c, a.loop)]
            if loops[0]["state"] not in (*control.LIVE_STATES, *(("paused",) if a.now else ())):
                raise Refused(f"L{loops[0]['id']} is {loops[0]['state']}; only a running or waiting loop can be paused")
        found = []
        for loop in loops:
            if loop["state"] != "paused":
                pause_one(c, loop, a.all)
            u = open_unit(c, loop["id"])
            found.append((loop["id"], u, fate(c, u, a.now)))
        c.commit()
    for lid, u, what in found:
        print(pause_line(lid, u, what, a.now) if a.all or a.now else f"L{lid} paused", flush=True)
