"""ork loop: the runner tick (design §15), the runner service (Q2) and the `ork loop start|runner|show` commands."""
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import time

from . import admission, backup, check, claimflow, core, post, provider, steps
from .config import loop_sets
from .core import Refused
from .phase import loop_transition
from .queue import (LIVE_STATES, budget_today, deps_waiting, dossier_path, draining, frozen, get_loop, loop_begin,
                    entry_gate, loop_create,
                    loop_promote, loop_summary, queued_loops, refused_flag, spend_day)
from .units import (JOB_KEYS, LOOP_PHASE_ROLE, LOOP_TRANSIENT_TICKS, job_stored, job_values, loop_apply, loop_cfg,
                    loop_clock, loop_collect,
                    loop_epoch, loop_live, loop_park, loop_park_due, loop_profile, loop_read, loop_sess, loop_start_next,
                    loop_cache_root, loop_hidden_root, loop_state, loop_systemctl, loop_ts, loop_waiting_job,
                    take_command)
from . import alive, places, resume

RUNNER_UNIT = "ork-loop-runner.service"
MERGE_BACKOFF_MAX = 60
NOTIFY_UNIT = "ork-notify@.service"
SHOW_TIME = "%Y-%m-%d %H:%M"

def loop_guard(c, lid, fn, *args):
    """Run fn(c, lid, *args) for one loop under locked() and commit (Q8). A transient error (database locked or
    busy, a systemctl call timing out) skips the loop this tick, and parks it with loop-error only after
    LOOP_TRANSIENT_TICKS ticks in a row (counted in a file, since the database may be the thing that is locked);
    any other error parks it at once. Either way the runner and the other loops go on. Only confirmed damage of
    ork.db raises core.Damaged (check.stop_if_damaged)."""
    mark = os.path.join(core.STATE, "loops", f"L{lid}", "transient")
    try:
        with core.locked():
            fn(c, lid, *args)
            c.commit()
        if os.path.exists(mark):
            os.remove(mark)
        return
    except (sqlite3.OperationalError, subprocess.TimeoutExpired) as e:
        c.rollback()
        err = e
        if isinstance(e, subprocess.TimeoutExpired) or re.search(r"locked|busy", str(e)):
            n = int(loop_read(os.path.dirname(mark), "transient") or 0) + 1
            os.makedirs(os.path.dirname(mark), exist_ok=True)
            with open(mark, "w") as f:
                f.write(str(n))
            if n <= LOOP_TRANSIENT_TICKS:
                print(f"L{lid}: {e} (transient {n}/{LOOP_TRANSIENT_TICKS}, retried next tick)", file=sys.stderr)
                return
    except Exception as e:
        check.stop_if_damaged(e)
        c.rollback()
        err = e
    try:
        with core.locked():
            loop_park(c, lid, "loop-error", f"{type(err).__name__}: {err}")
            c.commit()
    except Exception as e:
        check.stop_if_damaged(e)
        c.rollback()
        print(f"L{lid}: {type(err).__name__}: {err}; parking it failed too ({type(e).__name__}: {e}), "
              f"retried next tick", file=sys.stderr)
        return
    print(f"L{lid}: parked loop-error: {type(err).__name__}: {err}", file=sys.stderr)


def loop_collect_paused(c, lid, prof):
    """Collect a paused loop's finished unit so its result still advances the loop (Q6: the running unit
    finishes). units.loop_after advances only a running loop, so the loop runs for this one transaction; the
    phase machine keeps a paused loop paused (phase.loop_transition), and it is paused again unless the
    unit parked it or finished it. A wait the unit started (provider-limit) keeps its wait_since and
    wait_kind; the pause holds until `ork loop resume`."""
    c.execute("UPDATE loops SET state='running' WHERE id=?", (lid,))
    loop_collect(c, lid, prof)
    marks = ",".join("?" * len(LIVE_STATES))
    c.execute(f"UPDATE loops SET state='paused' WHERE id=? AND state IN ({marks})", (lid, *LIVE_STATES))


def post_guard(c, fn, prof):
    """Run a post-step pass (post.post_collect, post.post_start) under locked(); an error is reported and the
    tick goes on (Q8: never the runner, except for a damaged ork.db)."""
    try:
        with core.locked():
            fn(c, prof)
            c.commit()
    except Exception as e:
        check.stop_if_damaged(e)
        c.rollback()
        print(f"post: {type(e).__name__}: {e}", file=sys.stderr)


def tick_guard(c, what, fn, *args, default=None):
    """Run a runner-wide pass fn(c, *args) under locked() and commit, returning its value; an error is reported,
    the pass gives default and the tick goes on (Q8: never the runner, except for a damaged ork.db)."""
    try:
        with core.locked():
            v = fn(c, *args)
            c.commit()
            return v
    except core.Damaged:
        raise
    except Exception as e:
        check.stop_if_damaged(e)
        c.rollback()
        print(f"{what}: {type(e).__name__}: {e}", file=sys.stderr)
        return default


def notify(c, lid, reason, text):
    """An outbox notify row (D9, O3); a post step sends it."""
    post.outbox_add(c, "notify", lid, {"loop": lid, "reason": reason, "text": text})


def charging(collect):
    """collect(c, lid, prof) followed, in the same transaction, by the day's spend for the rounds it collected
    (B1): the usage each one reported, or budget.round_usd for a lost or timed-out round without a report."""
    def run(c, lid, prof):
        open_ = [r["id"] for r in c.execute("SELECT id FROM loop_units WHERE loop=? AND kind='round'"
                                            " AND outcome IS NULL", (lid,))]
        collect(c, lid, prof)
        for i in open_:
            u = c.execute("SELECT * FROM loop_units WHERE id=?", (i,)).fetchone()
            if u["outcome"] is None:
                continue
            usage = None if u["outcome"] in ("lost", "timeout") and not u["usd"] and not u["tokens"] else \
                {"usd": u["usd"], "tokens": u["tokens"]}
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
            usd, tokens = admission.charge(usage, frozen(loop) or {})
            c.execute("INSERT INTO spend(day, usd, tokens) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET"
                      " usd=COALESCE(usd, 0)+excluded.usd, tokens=COALESCE(tokens, 0)+excluded.tokens",
                      (spend_day(loop_clock()), usd, tokens))
    return run


def proc_root():
    return os.environ.get("ORK_PROC_ROOT", "/proc")


def slice_ensure(c, prof):
    """Design §15, B3: give admission.slice its MemoryMax and MemoryHigh when it has no MemoryMax, and keep its
    CPUWeight and optional CPU cap at admission.cpu_weight and admission.cpus. Nothing is set when `show` fails;
    a failed set-property does not hold back the other, and one error names every failed call."""
    name = loop_live(prof, "admission.slice")
    args = ["show", "-p", "MemoryMax", "-p", "CPUWeight", "-p", "CPUQuotaPerSecUSec", name]
    rc, out = loop_systemctl(*args)
    if rc:
        raise RuntimeError(f"systemctl --user {' '.join(args)} exit {rc}")
    shown = {}
    for line in out.splitlines():
        key, eq, value = line.partition("=")
        if eq:
            shown[key.strip()] = value.strip()
    calls = []
    if shown.get("MemoryMax", "") in ("", "infinity"):
        calls.append(admission.slice_limits(admission.read_meminfo(proc_root())["MemTotal"], prof))
    cpu = admission.slice_cpu(shown, prof)
    if cpu:
        calls.append(["set-property", name, *cpu])
    failed = []
    for call in calls:
        rc, _ = loop_systemctl(*call)
        if rc:
            failed.append(f"systemctl --user {' '.join(call)} exit {rc}")
    if failed:
        raise RuntimeError("; ".join(failed))


def wait_long(c, loop, kind, since, prof):
    """Q7, O3: a wait longer than notify.wait_hours notifies once (marked by its wait-long event)."""
    hours = float(loop_live(prof, "notify.wait_hours"))
    if loop_clock() - since <= hours * 3600:
        return
    ref, mark = f"L{loop['id']}", f"{kind} wait since {loop_ts(since)}"
    if c.execute("SELECT 1 FROM events WHERE ref=? AND kind='wait-long' AND detail=?", (ref, mark)).fetchone():
        return
    core.event(c, loop["job"], ref, "wait-long", mark)
    notify(c, loop["id"], "wait-long", f"{ref} {kind} wait over {hours:g} h (since {loop_ts(since)})")


def merge_expired(c, loop):
    """S1: past loop.merge_wait_max_h since the loop's wait_since the loop parks merge-wait-max (which ends the
    merge wait) and this returns True. The limit counts without the time in which the runner made no tick
    (alive.waited)."""
    cfg = loop_cfg(c, loop)
    if alive.waited(c, loop_epoch(loop["wait_since"])) <= float(cfg["loop.merge_wait_max_h"]) * 3600:
        return False
    loop_apply(c, loop, loop_transition(loop_state(c, loop, cfg), "merge-wait-max", cfg))
    return True


def merge_wait(c, loop, prof):
    """S1, Q7: waiting:merge. The merge wait starts at the first trial-due verdict of a land step, or else at the
    end of the land step that first reported merge-pending (wait_kind merge, backoff loop.tick_s), and runs on over
    the trial steps; any other verdict of a land step, every park and every resume end it. Past
    loop.merge_wait_max_h it parks; otherwise the loop runs again, so its land step is due (steps.step_due), once
    the backoff after the last land or trial step has passed, the next backoff doubled up to MERGE_BACKOFF_MAX."""
    lid, now = loop["id"], loop_clock()
    last = c.execute("SELECT ended FROM loop_units WHERE loop=? AND kind='step' AND role IN ('land', 'trial') AND"
                     " ended IS NOT NULL ORDER BY seq DESC LIMIT 1", (lid,)).fetchone()
    ended = loop_epoch(last["ended"]) if last else now
    if loop["wait_kind"] != "merge":
        tick = int(float(loop_live(prof, "loop.tick_s")))
        c.execute("UPDATE loops SET wait_since=?, wait_kind='merge', backoff_s=? WHERE id=?",
                  (loop_ts(ended), tick, lid))
        core.event(c, loop["job"], f"L{lid}", "merge-wait", f"land step re-run after {tick} s")
        loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if merge_expired(c, loop):
        return
    wait_long(c, loop, "merge", loop_epoch(loop["wait_since"]), prof)
    if now >= ended + loop["backoff_s"]:
        c.execute("UPDATE loops SET state='running', backoff_s=?, updated=? WHERE id=?",
                  (min(loop["backoff_s"] * 2, MERGE_BACKOFF_MAX), core.now(), lid))


def loop_wait(c, lid, prof):
    """Design §15 waits for one loop. waiting:provider: parked past loop.provider_wait_max_h, else back to
    running (its next round starts through admission) once the backoff of 1, 2, 4 ... 60 min after its last
    provider-limit round has passed (B1, Q7). waiting:admission: the wait-long notification. waiting:merge:
    merge_wait. A running loop in phase land with a merge wait and no open unit (the trial step is due, or one
    just ended) is parked by merge_expired past the limit, else gets the wait-long notification."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    now = loop_clock()
    if loop["state"] == "waiting:merge":
        merge_wait(c, loop, prof)
        return
    if loop["state"] == "running":
        if loop["phase"] == "land" and loop["wait_kind"] == "merge" and not merge_expired(c, loop):
            wait_long(c, loop, "merge", loop_epoch(loop["wait_since"]), prof)
        return
    if loop["state"] == "waiting:admission":
        try:
            since = loop_epoch(loop["wait_since"])
        except (TypeError, ValueError):
            since = now
            c.execute("UPDATE loops SET wait_since=? WHERE id=?", (loop_ts(now), lid))
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        merging = loop["wait_kind"] == "merge"
        if merging and merge_expired(c, loop):
            return
        wait_long(c, loop, "merge" if merging else "admission", since, prof)
        return
    if loop["state"] == "waiting:provider":
        provider_wait(c, loop, prof)


def provider_wait(c, loop, prof):
    """waiting:provider. A reset time in the future holds the loop until then (a provider-hold event, no cap, no
    backoff). Otherwise parked past loop.provider_wait_max_h, counted from the first provider-limit round that
    began at or after the reset and without the time in which the runner made no tick (alive.waited), else back to
    running once the backoff of 1, 2, 4 ... 60 min has passed."""
    lid, now = loop["id"], loop_clock()
    rounds, reset = provider.streak(c, lid)
    if reset is not None and reset > now:
        provider.hold_event(c, loop, reset)
        return
    if not rounds:
        if reset is not None:
            c.execute("UPDATE loops SET state='running', wait_since=NULL, wait_kind=NULL, backoff_s=0, updated=?"
                      " WHERE id=?", (core.now(), lid))
        return
    first, last = rounds[0][1], rounds[-1][1]
    cfg = loop_cfg(c, loop)
    if alive.waited(c, first) > float(cfg["loop.provider_wait_max_h"]) * 3600:
        loop_apply(c, loop, loop_transition(loop_state(c, loop, cfg), "provider-wait-max", cfg))
        return
    wait_long(c, loop, "provider", first, prof)
    backoff = min(60 * 2 ** (len(rounds) - 1), 3600)
    if now >= last + backoff:
        c.execute("UPDATE loops SET state='running', wait_since=NULL, wait_kind=NULL, backoff_s=?, updated=?"
                  " WHERE id=?", (backoff, core.now(), lid))
    else:
        c.execute("UPDATE loops SET backoff_s=? WHERE id=?", (backoff, lid))


def provider_waiting(c):
    """B1: a started loop is in a provider wait, from its provider-limit round until a later round of it ends
    otherwise (a retry in flight still counts)."""
    marks = ",".join("?" * len(LIVE_STATES))
    return c.execute(f"SELECT 1 FROM loops l WHERE l.state IN ({marks}) AND (SELECT u.outcome FROM loop_units u"
                     " WHERE u.loop=l.id AND u.kind='round' AND u.outcome IS NOT NULL ORDER BY u.seq DESC LIMIT 1)"
                     "='provider-limit'", LIVE_STATES).fetchone() is not None


def budget_check(c):
    """B1: True when a daily budget is hit today; the first time each day writes budget-stop and notifies."""
    b = budget_today(c)
    if not b["hit"]:
        return False
    if not c.execute("SELECT 1 FROM events WHERE kind='budget-stop' AND detail LIKE ?", (b["day"] + ":%",)).fetchone():
        text = f"{b['day']}: ${b['usd']:.2f}, {b['tokens']} tokens; no new loop starts today"
        core.event(c, None, "loops", "budget-stop", text)
        notify(c, None, "budget-stop", text)
    return True


def measure():
    """Admission's measurements (B2): MemAvailable GiB, PSI some avg10, free GiB on STATE's filesystem
    (ORK_DISK_FREE_GB stands in for the disk in tests)."""
    mem = admission.read_meminfo(proc_root())["MemAvailable"] / admission.GIB
    disk = os.environ.get("ORK_DISK_FREE_GB")
    return {"mem_available_gb": mem, "psi": admission.read_psi(proc_root()),
            "disk_gb": float(disk) if disk else admission.free_disk_gb(core.STATE)}


def measure_streak(c, error):
    """Q5: a measurement failure is recorded once per streak as a runner-wide admission-wait event (ref "loops");
    STATE/loops/admission-measure-failed holds the streak, a working measurement ends it (error None)."""
    mark = os.path.join(core.STATE, "loops", "admission-measure-failed")
    if error is None:
        if os.path.exists(mark):
            os.remove(mark)
    elif not os.path.exists(mark):
        core.event(c, None, "loops", "admission-wait", error)
        os.makedirs(os.path.dirname(mark), exist_ok=True)
        open(mark, "w").close()


def refused_mark(refused):
    """Write or remove the flag `ork loops` shows queued loops as waiting:admission (queue.refused_flag)."""
    path = refused_flag()
    try:
        if refused:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()
        elif os.path.exists(path):
            os.remove(path)
    except OSError as e:
        print(f"admission: {type(e).__name__}: {e}", file=sys.stderr)


def unit_due(c, loop):
    """(kind, role) of the unit loop_start_next would start for this loop now, or None (nothing due, or a unit
    of the loop still open)."""
    if c.execute("SELECT 1 FROM loop_units WHERE loop=? AND outcome IS NULL", (loop["id"],)).fetchone():
        return None
    due = steps.step_due(c, loop)
    if due:
        return "step", due[0]
    role = LOOP_PHASE_ROLE.get(loop["phase"])
    return ("round", role) if role else None


def recent_units(c, prof):
    """admit()'s recent: the loop units started less than admission.settle_s ago, each with the reserve of
    design §7.4 (the last peak of its kind and role in its repo, else admission.reserve_gb)."""
    now, settle = loop_clock(), float(loop_live(prof, "admission.settle_s"))
    default, out, history = float(loop_live(prof, "admission.reserve_gb")), [], {}
    for u in c.execute("SELECT u.kind, u.role, u.started, j.repo FROM loop_units u"
                       " LEFT JOIN claims cl ON u.loop IS NULL AND u.role='claim_verify' AND cl.id=u.seq"
                       " JOIN loops l ON l.id=COALESCE(u.loop, cl.loop)"
                       " JOIN jobs j ON j.id=l.job WHERE u.started >= ?",
                       (loop_ts(now - settle),)).fetchall():
        ago = now - loop_epoch(u["started"])
        if ago >= settle:
            continue
        if u["repo"] not in history:
            history[u["repo"]] = [dict(r) for r in c.execute(
                "SELECT u.kind, u.role, u.peak_bytes FROM loop_units u"
                " LEFT JOIN claims cl ON u.loop IS NULL AND u.role='claim_verify' AND cl.id=u.seq"
                " JOIN loops l ON l.id=COALESCE(u.loop, cl.loop) JOIN jobs j"
                " ON j.id=l.job WHERE j.repo IS ? AND u.peak_bytes > 0 ORDER BY u.id", (u["repo"],))]
        out.append({"started_s_ago": ago,
                    "reserve_gb": admission.reserve_for(u["kind"], u["role"], history[u["repo"]], default)})
    return out


def admit_unit(c, prof, meas, starts):
    """admit() for the next unit to start this tick: (ok, reason). A failed measurement is a refusal (Q5)."""
    if "error" in meas:
        return False, meas["error"]
    return admission.admit(**meas, recent=recent_units(c, prof), cfg=prof, starts_this_tick=starts)


def loop_park_check(c, lid):
    """#80: park a running or admission-waiting loop whose next unit is a round and that has reached
    loop.max_total_rounds or budget.loop_usd, clearing its wait. True when it parked the loop."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if not loop or loop["state"] not in ("running", "waiting:admission"):
        return False
    due = unit_due(c, loop)
    if not due or due[0] != "round":
        return False
    cfg = loop_cfg(c, loop)
    park = loop_park_due(loop, cfg)
    if not park:
        return False
    loop_apply(c, loop, loop_transition(loop_state(c, loop, cfg), park, cfg))
    c.execute("UPDATE loops SET wait_since=NULL, wait_kind=NULL WHERE id=?", (lid,))
    return True


def park_candidates(c):
    """Ids, in id order, of the running or admission-waiting loops that loop_park_check would park. Writes
    nothing."""
    out = []
    for loop in c.execute("SELECT * FROM loops WHERE state IN ('running', 'waiting:admission') ORDER BY id"
                          ).fetchall():
        due = unit_due(c, loop)
        if due and due[0] == "round" and loop_park_due(loop, loop_cfg(c, loop)):
            out.append(loop["id"])
    return out


def loop_admitted_start(c, lid, prof, meas, starts, out, light=False):
    """Q5, B2: the next unit of a running or admission-waiting loop starts only when admitted. A refusal puts
    the loop in waiting:admission (one admission-wait event when it starts waiting); an admitted start clears
    the wait. out["refused"] is set on a refusal. With light set (the light pass of a tick with a heavy limit) a
    step that runs a suite is left to the heavy pass; a config that cannot be read raises."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop["state"] not in ("running", "waiting:admission"):
        return
    due = unit_due(c, loop)
    if not due:
        return
    if light and due[0] == "step" and places.heavy(due[1], loop_cfg(c, loop)):
        return
    if due[0] == "round" and (loop_park_check(c, lid) or provider.held(c, loop, loop_clock())):
        return
    ok, reason = admit_unit(c, prof, meas, starts)
    if not ok:
        out["refused"] = True
        if loop["state"] != "waiting:admission":
            if loop["wait_kind"] == "merge":
                c.execute("UPDATE loops SET state='waiting:admission', updated=? WHERE id=?", (core.now(), lid))
            else:
                c.execute("UPDATE loops SET state='waiting:admission', wait_since=?, wait_kind='admission',"
                          " updated=? WHERE id=?", (loop_ts(loop_clock()), core.now(), lid))
            core.event(c, loop["job"], f"L{lid}", "admission-wait", reason)
        return
    if loop["state"] == "waiting:admission":
        if loop["wait_kind"] == "merge":
            c.execute("UPDATE loops SET state='running', updated=? WHERE id=?", (core.now(), lid))
        else:
            c.execute("UPDATE loops SET state='running', wait_since=NULL, wait_kind=NULL, updated=? WHERE id=?",
                      (core.now(), lid))
    loop_start_next(c, lid, prof)


NO_ANSWER = "systemctl, which gives no answer"
WAITING_STATES = ("queued", "running", "waiting:admission")


def light_open(c):
    """The open units that count toward loop.parallel when places are limited: every open unit of a loop and every
    claim round, except the steps that run a suite. A loop with a broken config does not raise here."""
    return sum(not places.heavy_unit(c, u) for u in c.execute(
        "SELECT * FROM loop_units WHERE outcome IS NULL AND (loop IS NOT NULL OR role=?)",
        (claimflow.ROLE,)).fetchall())


def heavy_due(c, stop_new, cap):
    """(candidates, held): the candidates are (loop id, step kind, queued) for the loops that want a place now, the
    started loops whose due step runs a suite by rank and id, then, unless draining or stop_new, the queued loops
    in queue order that have met their dependencies and whose start runs a suite; held is the ids of those
    queued loops while the open light units fill loop.parallel. A loop that raises here is left out, so that the
    light pass parks it alone."""
    started, queued, held = [], [], []
    for loop in c.execute("SELECT * FROM loops WHERE state IN ('running', 'waiting:admission') ORDER BY id"
                          ).fetchall():
        try:
            due = unit_due(c, loop)
            if due and due[0] == "step" and places.heavy(due[1], loop_cfg(c, loop)):
                started.append((places.RANK[due[1]], loop["id"], due[1]))
        except Exception:
            continue
    if not (draining() or stop_new):
        filled = cap is not None and light_open(c) >= cap
        for lid in queued_loops(c):
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
            try:
                if deps_waiting(c, loop["job"], loop["n"]) or not places.heavy("start", loop_cfg(c, loop)):
                    continue
            except Exception:
                continue
            (held if filled else queued).append(lid)
    cands = [(lid, kind, False) for _, lid, kind in sorted(started)] + [(lid, "start", True) for lid in queued]
    return cands, held


def heavy_start(c, lid, prof, meas, starts, out, queued, res):
    """The heavy pass for one candidate, in one locked guard call: prune the entries, look for a place, then admission,
    promotion of a queued loop and the start, then end the turn. res gets "holder" when no place is free and
    "unknown" when systemctl gives no answer; out["refused"] is set on an admission refusal."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if queued:
        if loop["state"] != "queued" or deps_waiting(c, loop["job"], loop["n"]) \
                or not places.heavy("start", loop_cfg(c, loop)):
            return
    else:
        due = unit_due(c, loop) if loop["state"] in ("running", "waiting:admission") else None
        if not due or due[0] != "step" or not places.heavy(due[1], loop_cfg(c, loop)):
            return
    try:
        places.prune(c, prof)
        why = places.holder(c, prof)
    except places.Unknown:
        res["unknown"] = True
        return
    if why:
        res["holder"] = why
        return
    before = loop["seq"] or 0
    if queued:
        ok, _ = admit_unit(c, prof, meas, starts)
        if not ok:
            out["refused"] = True
            return
        loop_promote(c, lid)
        loop_start_next(c, lid, prof)
    else:
        loop_admitted_start(c, lid, prof, meas, starts, out)
    if (c.execute("SELECT seq FROM loops WHERE id=?", (lid,)).fetchone()[0] or 0) != before:
        places.end_turn()


def heavy_waits(c, prof, cands, held, why):
    """One transaction after the heavy pass: clear heavy_since on every loop that is neither candidate nor held; when
    why is set (the pass ended for want of a place or by Unknown) every candidate without an open unit waits: its
    heavy_since is set with one heavy-wait event, or else the wait-long notice is checked. A loop in
    waiting:admission goes back to running and keeps the fields of a merge wait only."""
    keep = {lid for lid, _, _ in cands} | set(held)
    for (lid,) in c.execute("SELECT id FROM loops WHERE heavy_since IS NOT NULL").fetchall():
        if lid not in keep:
            c.execute("UPDATE loops SET heavy_since=NULL WHERE id=?", (lid,))
    for lid, kind, _ in cands if why else ():
        loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        if loop["state"] not in WAITING_STATES or c.execute(
                "SELECT 1 FROM loop_units WHERE loop=? AND outcome IS NULL", (lid,)).fetchone():
            continue
        if loop["state"] == "waiting:admission":
            keeps = "" if loop["wait_kind"] == "merge" else ", wait_since=NULL, wait_kind=NULL"
            c.execute(f"UPDATE loops SET state='running'{keeps}, updated=? WHERE id=?", (core.now(), lid))
        if loop["heavy_since"] is None:
            c.execute("UPDATE loops SET heavy_since=? WHERE id=?", (loop_ts(loop_clock()), lid))
            core.event(c, loop["job"], f"L{lid}", "heavy-wait", f"{kind}: waits for {why}")
        else:
            wait_long(c, loop, "heavy", loop_epoch(loop["heavy_since"]), prof)


def cap_holder(c, prof):
    """The holder that keeps the remaining candidates waiting after the start cap ended the heavy pass, or None
    while a place is free."""
    try:
        return places.holder(c, prof)
    except places.Unknown:
        return NO_ANSWER


def heavy_pass(c, prof, meas, starts, max_starts, cands, held, out):
    """Design of #341: each candidate once, nearest to the merge first, while the start cap allows. No place or no
    answer from systemctl ends the pass, and so does an admission refusal. Returns the starts of the pass."""
    why, done = None, 0
    for lid, kind, queued in cands:
        if starts + done >= max_starts:
            why = tick_guard(c, "places", cap_holder, prof)
            break
        before = c.execute("SELECT seq FROM loops WHERE id=?", (lid,)).fetchone()[0] or 0
        res = {}
        loop_guard(c, lid, heavy_start, prof, meas, starts + done, out, queued, res)
        done += (c.execute("SELECT seq FROM loops WHERE id=?", (lid,)).fetchone()[0] or 0) != before
        if res.get("unknown"):
            print("places: systemctl gives no answer; no heavy step starts this tick", file=sys.stderr)
            why = NO_ANSWER
            break
        if res.get("holder"):
            why = res["holder"]
            break
        if out.get("refused"):
            break
    tick_guard(c, "places", heavy_waits, prof, cands, held, why)
    return done


def clear_heavy(c):
    c.execute("UPDATE loops SET heavy_since=NULL WHERE heavy_since IS NOT NULL")


def light_queued(c, lid, prof, meas, starts, out):
    """The light pass for one queued loop (a tick with a heavy limit), in one locked guard call: a start that runs a
    suite is left to the heavy pass; a config that cannot be read raises."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if not loop or loop["state"] != "queued" or places.heavy("start", loop_cfg(c, loop)):
        return
    ok, _ = admit_unit(c, prof, meas, starts)
    if not ok:
        out["refused"] = True
        return
    loop_promote(c, lid)
    loop_start_next(c, lid, prof)


GATE_PAUSED = "renders and syncs paused until ork loop runner --check passes"


def gate_closed():
    """Evaluate the runner gate once: None when it is open, else (the stderr line, a mark naming the closed state)."""
    try:
        if check.gate():
            return None
        recorded = check.load()
        if recorded is None:
            return ("runner: no `ork loop runner --check` recorded; run it first; no unit starts this tick",
                    "no check recorded")
        failed = recorded.get("failed") or []
        return ("runner: the last `ork loop runner --check` did not pass"
                + (f" ({'; '.join(failed)})" if failed else "") + "; no unit starts this tick",
                f"check {recorded.get('ts')}")
    except Exception as e:
        return f"check: {type(e).__name__}: {e}; no unit starts this tick", "check error"


def gate_notice(c, mark):
    """One runner-gate-closed event and notify row per mark (a post step sends the row on a later tick)."""
    if c.execute("SELECT 1 FROM events WHERE kind='runner-gate-closed' AND detail=?", (mark,)).fetchone():
        return
    core.event(c, None, "runner", "runner-gate-closed", mark)
    post.outbox_add(c, "notify", None, {"reason": f"runner-gate-closed: {GATE_PAUSED}"})


def start_jobs_tell(c, text):
    """The start-jobs-waiting event and its notify row; True, so tick_guard can tell that both were written."""
    core.event(c, None, "runner", "start-jobs-waiting", text)
    post.outbox_add(c, "notify", None, {"reason": text})
    return True


def notify_now(c, text):
    """Start notify.cmd for text from the calling process and do not wait for it: for a notification whose post step
    may never start."""
    cmd = post.profile_cfg(c)["notify.cmd"].strip()
    if cmd in ("", "unset"):
        return
    try:
        subprocess.Popen(["sh", "-c", cmd], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=dict(os.environ, ORK_NOTIFY_REASON=text))
    except OSError as e:
        print(f"notify: {type(e).__name__}: {e}", file=sys.stderr)


def start_jobs_notice(c, prof):
    """Name every open unit older than loop.launch_grace_s that has not started (no D/out.json) and whose start job
    waits, on stderr each tick. The user is told once: STATE/loops/start-jobs-waiting stays while there are such
    units, and the state lock is taken only to write the event and the notify row. The runner also starts
    notify.cmd itself, because the post step that sends the row may not start either."""
    grace = float(loop_live(prof, "loop.launch_grace_s"))
    waiting = []
    for u in c.execute("SELECT unit, dir, started FROM loop_units WHERE outcome IS NULL ORDER BY id").fetchall():
        if loop_clock() - loop_epoch(u["started"]) < grace or os.path.exists(os.path.join(u["dir"], "out.json")):
            continue
        job = loop_waiting_job(u["unit"])
        if job:
            waiting.append(f"{u['unit']} (job {job})")
    mark = os.path.join(core.STATE, "loops", "start-jobs-waiting")
    text = (f"start-jobs-waiting: systemd has not started {', '.join(waiting)}; the loop waits. If it stays so, "
            "try systemctl --user daemon-reexec")
    if waiting:
        print(f"runner: {text}", file=sys.stderr)
    try:
        if not waiting:
            if os.path.exists(mark):
                os.remove(mark)
        elif not os.path.exists(mark) and tick_guard(c, "start-jobs", start_jobs_tell, text):
            os.makedirs(os.path.dirname(mark), exist_ok=True)
            open(mark, "w").close()
            notify_now(c, text)
    except OSError as e:
        print(f"start-jobs: {type(e).__name__}: {e}", file=sys.stderr)


def loop_tick():
    """One runner tick of design §15: first record when the tick began, and the pause before it when the runner
    made no tick for too long (alive.tick), before the backup copy; then make the day's verified backup copy of
    ork.db when it is missing, before the runner gate is looked at (backup.daily_copy); reconcile and collect every
    open unit (rounds and steps, and the post step) and record their spend; keep the slice limits set; the waits
    (wait-long notifications, provider backoff and its park); the daily budget; start a post step when an outbox
    row is due (Q5: exempt from admission, max_starts_per_tick and loop.parallel), after the notice of waiting
    start jobs (start_jobs_notice); then, while loop.parallel and
    admission.max_starts_per_tick allow and admission (§7.4) passes, the next unit of each started loop, then
    claim-verify rounds (I2), then queued loops by queue priority, unless a drain is on (queued loops only), a
    daily budget is hit or a loop waits on a provider (B1). With the gate open and neither of those two, the
    parked loops that are due resume by themselves (resume.run, #119). Over-limit round loops are parked before
    admission and before the start caps are applied. A started loop's first unit is its start step.
    Claim-verify rounds are collected after the loops' units, and held claims of ended loops released (I4),
    before the post step starts."""
    c = core.db()
    try:
        prof = loop_profile(c)
        alive.tick(c, prof)
        tick_guard(c, "backup", backup.daily_copy)
        for r in c.execute("SELECT DISTINCT u.loop, l.state FROM loop_units u JOIN loops l ON l.id=u.loop"
                           " WHERE u.outcome IS NULL ORDER BY u.loop").fetchall():
            loop_guard(c, r[0], charging(post.collect_recording(
                loop_collect_paused if r[1] == "paused" else loop_collect)), prof)
        post_guard(c, post.post_collect, prof)
        tick_guard(c, "claims", claimflow.verify_collect, prof)
        tick_guard(c, "claims", claimflow.release)
        tick_guard(c, "slice", slice_ensure, prof)
        for (lid,) in c.execute("SELECT id FROM loops WHERE state IN ('waiting:provider', 'waiting:admission',"
                                " 'waiting:merge') OR (state='running' AND phase='land' AND wait_kind='merge'"
                                " AND NOT EXISTS (SELECT 1 FROM loop_units WHERE loop=loops.id AND"
                                " outcome IS NULL)) ORDER BY id").fetchall():
            loop_guard(c, lid, loop_wait, prof)
        stop_new = tick_guard(c, "budget", budget_check, default=True) or provider_waiting(c)
        start_jobs_notice(c, prof)
        closed = gate_closed()
        post_guard(c, lambda c, prof: post.post_start(c, prof, closed=closed is not None), prof)
        if closed is not None:
            line, mark = closed
            tick_guard(c, "gate-notice", gate_notice, mark)
            print(line, file=sys.stderr)
            return
        for lid in [] if stop_new else resume.due(c):
            tick_guard(c, "resume", resume.run, lid)
        for lid in tick_guard(c, "park", park_candidates, default=[]):
            loop_guard(c, lid, loop_park_check)
        cap = loop_live(prof, "loop.parallel")
        cap = None if cap == "none" else int(cap)
        max_starts = int(float(loop_live(prof, "admission.max_starts_per_tick")))
        try:
            meas = measure()
            tick_guard(c, "admission", measure_streak, None)
        except Exception as e:
            print(f"admission: {type(e).__name__}: {e}", file=sys.stderr)
            meas = {"error": f"measurement failed: {type(e).__name__}: {e}"}
            tick_guard(c, "admission", measure_streak, meas["error"])
        starts = 0
        heavy_limit = places.limit(prof)

        def full():
            if starts >= max_starts:
                return True
            if cap is None:
                return False
            if heavy_limit is not None:
                return light_open(c) >= cap
            return c.execute("SELECT COUNT(*) FROM loop_units WHERE outcome IS NULL AND (loop IS NOT NULL OR role=?)",
                             (claimflow.ROLE,)).fetchone()[0] >= cap

        def seq(lid):
            return c.execute("SELECT seq FROM loops WHERE id=?", (lid,)).fetchone()[0] or 0
        out, skip = {}, set()
        if heavy_limit is None:
            tick_guard(c, "places", clear_heavy)
        else:
            plan = tick_guard(c, "places", heavy_due, stop_new, cap, default=None)
            if plan is not None:
                skip = {lid for lid, _, _ in plan[0]} | set(plan[1])
                starts += heavy_pass(c, prof, meas, starts, max_starts, *plan, out)
        light = heavy_limit is not None
        for (lid,) in c.execute("SELECT id FROM loops WHERE state IN ('running', 'waiting:admission') ORDER BY id"
                                ).fetchall():
            if out.get("refused") and light:
                break
            if full():
                break
            if lid in skip:
                continue
            before = seq(lid)
            loop_guard(c, lid, loop_admitted_start, prof, meas, starts, out, light)
            starts += seq(lid) != before
            if out.get("refused"):
                break
        for cid in [] if stop_new or out.get("refused") else tick_guard(c, "claims", claimflow.verify_due,
                                                                       default=[]):
            if full():
                break
            ok, _ = tick_guard(c, "admission", admit_unit, prof, meas, starts, default=(False, None))
            if not ok:
                out["refused"] = True
                break
            starts += bool(tick_guard(c, "claims", claimflow.verify_start, cid, prof, default=False))
        for lid in [] if draining() or stop_new or out.get("refused") else queued_loops(c):
            if full():
                break
            if lid in skip:
                continue
            blocked = c.execute("SELECT job, n FROM loops WHERE id=?", (lid,)).fetchone()
            if blocked and deps_waiting(c, blocked["job"], blocked["n"]):
                continue
            before = seq(lid)
            if light:
                loop_guard(c, lid, light_queued, prof, meas, starts, out)
                starts += seq(lid) != before
                if out.get("refused"):
                    break
                continue
            ok, _ = tick_guard(c, "admission", admit_unit, prof, meas, starts, default=(False, None))
            if not ok:
                out["refused"] = True
                break
            loop_guard(c, lid, loop_promote)
            loop_guard(c, lid, loop_start_next, prof)
            starts += seq(lid) != before
        refused_mark(bool(out.get("refused")))
    finally:
        c.close()


def trial_leftovers(c):
    """B4: remove what killed steps and `ork land` runs left under STATE/trial/, but never L<id>, alone or with one
    lower case letter after it (the named trials of a step), while loop L<id> has an open unit (units outlive the
    runner) nor p<pid>-* while process pid lives. A removed worktree's git registration is pruned by the next trial
    in that repo. Returns the names removed."""
    root = os.path.join(os.path.abspath(core.STATE), "trial")
    gone = []
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else ():
        m = re.fullmatch(r"L([0-9]+)[a-z]?", name)
        if m and c.execute("SELECT 1 FROM loop_units WHERE loop=? AND outcome IS NULL", (int(m.group(1)),)).fetchone():
            continue
        m = re.match(r"p([0-9]+)-", name)
        if m:
            try:
                os.kill(int(m.group(1)), 0)
                continue
            except ProcessLookupError:
                pass
            except PermissionError:
                continue
        shutil.rmtree(os.path.join(root, name), ignore_errors=True)
        gone.append(name)
    return gone


def cmd_loop_start(a):
    """Q1: start a loop now, ahead of every queued loop (its start step comes before any queued loop's)."""
    start = loop_sets(a.set, "S")
    with core.locked():
        c = core.db()
        waiting = deps_waiting(c, a.job, a.n)
        if waiting:
            raise Refused(f"{a.job} T{a.n} comes after {', '.join(f'T{d}' for d in waiting)}, not merged yet")
        entry_gate(c, a.job, a.n, start)
        lid, _ = loop_create(c, a.job, a.n, start, "running")
        loop_begin(c, lid)
        c.commit()
    print(f"L{lid}")


def sd_notify(state):
    """systemd's notify protocol: one datagram to $NOTIFY_SOCKET (a leading @ is an abstract socket)."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.connect(addr)
        s.sendall(state.encode())


def runner_units():
    """Q2: the runner's systemd user service (Type=notify, watchdog, outside the admission slice) and the
    OnFailure= template that runs notify.cmd."""
    def unit(v):
        return v.replace("%", "%%")

    def cmdline(v):
        return unit(v).replace("$", "$$")
    me = f"{shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(core.ORK_SCRIPT))}"
    loop_hidden_root()
    loop_cache_root()
    env ="".join(f"Environment={k}={unit(shlex.quote(os.environ[k]))}\n"
                  for k in ("ORK_STATE", "ORK_WORKTREES", "ORK_BRIEFS", "ORK_SESSIONS", "ORK_HIDDEN",
                            "ORK_AGENT_CACHE", "ORK_UNIT_TAG") if k in os.environ)
    path = unit(shlex.quote(os.environ.get("PATH", os.defpath)))
    xdg = unit(shlex.quote(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")))
    c = core.db()
    try:
        row = c.execute("SELECT value FROM config WHERE key='notify.cmd'").fetchone()
    finally:
        c.close()
    cmd = row["value"].strip() if row and row["value"].strip() not in ("", "unset") else None
    run = (f"/bin/sh -c {cmdline(shlex.quote(cmd))}" if cmd else
           "/bin/sh -c 'echo \"ork: $$ORK_NOTIFY_REASON (notify.cmd is unset)\" >&2'")
    print(f"# ~/.config/systemd/user/{RUNNER_UNIT}\n[Unit]\nDescription=ork loop runner\n"
          f"OnFailure=ork-notify@%n.service\n\n[Service]\nType=notify\nNotifyAccess=main\n"
          f"ExecStart={cmdline(me)} loop runner\nWatchdogSec=300\nRestart=on-failure\nRestartSec=30\n"
          f"RestartPreventExitStatus={core.DAMAGED_EXIT}\n"
          f"Environment=PATH={path}\nEnvironment=XDG_RUNTIME_DIR={xdg}\n{env}\n"
          f"[Install]\nWantedBy=default.target\n\n"
          f"# ~/.config/systemd/user/{NOTIFY_UNIT}\n[Unit]\nDescription=ork notify: %i failed\n\n"
          f"[Service]\nType=oneshot\nEnvironment=PATH={path}\nEnvironment=XDG_RUNTIME_DIR={xdg}\n"
          f"Environment=\"ORK_NOTIFY_REASON=runner failure: %i\"\n{env}ExecStart={run}\n\n"
          f"# then: systemctl --user daemon-reload && systemctl --user enable --now {RUNNER_UNIT}")


def cmd_loop_runner(a):
    """--units prints the service files; --check runs the probes of design §7.5; --once runs one tick; otherwise
    run forever as the systemd service:
    a tick every loop.tick_s (live), READY=1 after the first, WATCHDOG=1 after each.
    The service and --once refuse to start on a damaged ork.db (check.refuse_damaged) and stop when they find the
    damage while they run (check.stop_if_damaged); both end with core.DAMAGED_EXIT."""
    if a.units:
        runner_units()
        return
    if a.check:
        check.cmd_runner_check(a)
        return
    check.refuse_damaged()
    try:
        run_ticks(a.once)
    except sqlite3.DatabaseError as e:
        check.stop_if_damaged(e)
        raise


def run_ticks(once):
    """One tick with once, else the service's start and then its ticks."""
    if once:
        loop_tick()
        return
    with core.locked():
        c = core.db()
        gone = trial_leftovers(c)
        core.event(c, None, "runner", "runner-start", f"build {core.runner_build()}; pid {os.getpid()}"
                   +(f"; trial leftovers removed: {', '.join(gone)}" if gone else ""))
        c.commit()
        c.close()
    ready = False
    while True:
        loop_tick()
        if not ready:
            sd_notify("READY=1")
            ready = True
        sd_notify("WATCHDOG=1")
        c = core.db()
        try:
            tick_s = float(loop_live(loop_profile(c), "loop.tick_s"))
        finally:
            c.close()
        time.sleep(tick_s)


def job_lines(c, loop, config):
    """The suite and setup lines of `ork loop show` (#368): the values the loop has and, while it is not done or
    cancelled, the job's where they differ."""
    job, lines = job_values(core.get_job(c, loop["job"])), []
    for key, name in JOB_KEYS.items():
        line = f"  {name.lower()} "
        if not job_stored(config):
            lines.append(line + "not stored, read from the job")
            continue
        value, new = config[key]["value"], job[key]["value"]
        line += repr(value) if value else "-"
        if new != value and loop["state"] not in ("done", "cancelled"):
            line += f"  (the job has {new!r}: {take_command(loop)})"
        lines.append(line)
    return lines


def cmd_loop_show(a):
    c = core.db()
    loop = get_loop(c, a.loop)
    lid = loop["id"]
    units = [{"seq": u["seq"], "kind": u["kind"], "role": u["role"], "model": u["model"], "session": u["session"],
              "config_dir": os.path.join(loop_sess(), f"L{lid}", f"u{u['seq']}") if u["kind"] == "round" else None,
              "outcome": u["outcome"], "usd": u["usd"], "tokens": u["tokens"], "peak_bytes": u["peak_bytes"],
              "started": u["started"], "ended": u["ended"], "compacted": u["compacted"] or 0,
              "runner_build": u["runner_build"]}
             for u in c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq", (lid,))]
    claim_rounds, tries = [], {}
    for u in c.execute("SELECT u.* FROM loop_units u JOIN claims cl ON cl.id=u.seq WHERE u.loop IS NULL AND"
                       " u.role='claim_verify' AND cl.loop=? ORDER BY u.id", (lid,)):
        tries[u["seq"]] = tries.get(u["seq"], 0) + 1
        claim_rounds.append({"claim": u["seq"], "try": tries[u["seq"]], "model": u["model"], "session": u["session"],
                             "config_dir": os.path.join(loop_sess(), f"L{lid}", f"claim{u['seq']}-{tries[u['seq']]}"),
                             "outcome": u["outcome"], "usd": u["usd"], "tokens": u["tokens"],
                             "peak_bytes": u["peak_bytes"], "started": u["started"], "ended": u["ended"],
                             "compacted": u["compacted"] or 0})
    claims = [{k: r[k] for k in ("id", "kind", "target", "title", "body", "evidence", "state", "verdict", "ref",
                                 "task_n", "ts")} for r in c.execute("SELECT * FROM claims WHERE loop=? ORDER BY id",
                                                                     (lid,))]
    out = dict(loop_summary(c, loop), units=units, claim_rounds=claim_rounds, dossier_path=dossier_path(c, loop),
               claims=claims, config=frozen(loop, levels=True) or {})
    if a.json:
        print(json.dumps(out, indent=1))
        return
    park = f" ({loop['park_reason']})" if loop["park_reason"] else ""
    flags = f"  [{' '.join(out['flags'])}]" if out["flags"] else ""
    print(f"L{lid} {out['job']} T{out['n']}  {out['phase']}/{out['state']}{park}  rounds {out['total_rounds']} "
          f"(blocked {out['blocked_rounds']})  ${out['usd']:.2f}  {out['tokens']} tokens  started {out['started']}  "
          f"updated {loop['updated']}{flags}\n  dossier {out['dossier_path']}")
    for line in job_lines(c, loop, out["config"]):
        print(line)
    def local(ts):
        return time.strftime(SHOW_TIME, time.localtime(loop_epoch(ts))) if ts else "-"
    if loop["heavy_since"]:
        print(f"  waits for a place since {local(loop['heavy_since'])}")
    for u in units:
        head = f"  u{u['seq']} {u['kind']} {u['role']}"
        if u["kind"] == "round":
            head += f" {u['model']}"
        head += f" {u['outcome'] or 'running'}"
        if u["kind"] == "round":
            head += f"  session {u['session']}"
        print(f"{head}  {local(u['started'])} -> {local(u['ended'])}  build {u['runner_build'] or '-'}")
        if u["kind"] == "round":
            print(f"      config dir {u['config_dir']}")
    for r in claim_rounds:
        print(f"  claim{r['claim']}-{r['try']} claim_verify {r['model']} {r['outcome'] or 'running'}  session "
              f"{r['session']}  {local(r['started'])} -> {local(r['ended'])}\n      config dir {r['config_dir']}")
