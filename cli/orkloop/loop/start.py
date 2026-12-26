"""What may start now: due units, memory measure, admission (the command ork loop start is in loop/tick)."""
import os
import sys

from . import admission, places, provider, waits
from ..round import launch
from ..state import core
from ..step import steps
from .phase import loop_transition
from .queue import refusal, refused_flag
from .store import loop_apply, loop_cfg, loop_clock, loop_epoch, loop_live, loop_state, loop_ts
from ..round.collect import loop_park_due, loop_spent
from ..round.launch import LOOP_PHASE_ROLE


def measure():
    """Admission's measurements (B2): MemAvailable GiB, PSI some avg10, free GiB on STATE's filesystem
    (ORK_DISK_FREE_GB stands in for the disk in tests)."""
    return {"mem_available_gb": mem_available_gb(), "psi": admission.read_psi(waits.proc_root()),
            "disk_gb": disk_free_gb(core.STATE)}


def mem_available_gb():
    return admission.read_meminfo(waits.proc_root())["MemAvailable"] / admission.GIB


def disk_free_gb(folder):
    disk = os.environ.get("ORK_DISK_FREE_GB")
    return float(disk) if disk else admission.free_disk_gb(folder)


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


def refused_mark(reason):
    """Write the flag with the reason of the refusal, which `ork loops` shows (queue.refusal), or remove it when reason
    is None."""
    path = refused_flag()
    try:
        if reason:
            since = (refusal() or (None,))[0] or int(loop_clock())
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(f"{since} {reason}\n")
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
    """admit()'s recent: the loop units and rechecks started less than admission.settle_s ago, each with the reserve of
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
    own = [dict(r) for r in c.execute("SELECT kind, role, started, peak_bytes FROM loop_units WHERE loop IS NULL AND role=?"
                                      " ORDER BY id", (places.RECHECK,))]
    own += [dict(r) for r in c.execute("SELECT kind, role, started, peak_bytes FROM loop_units WHERE loop IS NULL"
                                       " AND role=? AND outcome IS NULL", (places.LOOSE,))]
    return out + [{"started_s_ago": now - loop_epoch(u["started"]),
                   "reserve_gb": admission.reserve_for(u["kind"], u["role"], [r for r in own if r["peak_bytes"]], default)}
                  for u in own if now - loop_epoch(u["started"]) < settle]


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
    loop_apply(c, loop, loop_transition(loop_state(c, loop, cfg), park, cfg), loop_spent(loop, cfg))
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
    the wait. out["refused"] is the reason of a refusal. With light set (the light pass of a tick with a heavy limit) a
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
        out["refused"] = reason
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
    launch.loop_start_next(c, lid, prof)
