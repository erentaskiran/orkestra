"""ork loop: the runner tick (design §15) and the `ork loop start|runner|show` commands."""
import json
import os
import re
import sqlite3
import subprocess
import sys

from . import core
from .config import loop_config, loop_sets
from .core import Refused, Usage
from .phase import loop_transition
from .units import (LOOP_TRANSIENT_TICKS, loop_collect, loop_live, loop_park, loop_profile, loop_read, loop_sess,
                    loop_start_next)

def loop_guard(c, lid, fn, *args):
    """Run fn(c, lid, *args) for one loop under locked() and commit (Q8). A transient error (database locked or
    busy, a systemctl call timing out) skips the loop this tick, and parks it with loop-error only after
    LOOP_TRANSIENT_TICKS ticks in a row (counted in a file, since the database may be the thing that is locked);
    any other error parks it at once. Either way the runner and the other loops go on."""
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
    except Exception as e:  # Q8: one loop's error parks that loop, never the runner
        c.rollback()
        err = e
    with core.locked():
        loop_park(c, lid, "loop-error", f"{type(err).__name__}: {err}")
        c.commit()
    print(f"L{lid}: parked loop-error: {type(err).__name__}: {err}", file=sys.stderr)


def loop_tick():
    """One runner tick of design §15, rounds only: reconcile and collect every open round, then start the next
    round of each running loop while loop.parallel allows (admission, budget and steps come later)."""
    c = core.db()
    try:
        prof = loop_profile(c)
        for (lid,) in c.execute("SELECT DISTINCT loop FROM loop_units WHERE kind='round' AND outcome IS NULL"
                                " ORDER BY loop").fetchall():
            loop_guard(c, lid, loop_collect, prof)
        cap = loop_live(prof, "loop.parallel")
        cap = None if cap == "none" else int(cap)
        for (lid,) in c.execute("SELECT id FROM loops WHERE state='running' ORDER BY id").fetchall():
            if cap is not None and c.execute("SELECT COUNT(*) FROM loop_units WHERE outcome IS NULL").fetchone()[0] >= cap:
                break
            loop_guard(c, lid, loop_start_next, prof)
    finally:
        c.close()


def loop_id(text):
    m = re.fullmatch(r"L?([0-9]+)", text)
    if not m:
        raise Usage(f"expected a loop id like L3, got {text!r}")
    return int(m.group(1))


def cmd_loop_start(a):
    start = loop_sets(a.set, "S")
    with core.locked():
        c = core.db()
        core.get_job(c, a.job)
        if not c.execute("SELECT 1 FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone():
            raise Usage(f"no task T{a.n} in {a.job}")
        live = c.execute("SELECT id FROM loops WHERE job=? AND n=? AND state NOT IN ('done', 'cancelled')",
                         (a.job, a.n)).fetchone()
        if live:
            raise Refused(f"{a.job} T{a.n} already has a live loop L{live['id']}")
        cfg = loop_config(c, a.job, a.n, start)
        # no start step yet (attempt-new + baseline): the loop goes from start to contract at once
        st = loop_transition({"phase": "start", "state": "running", "reached": ["start"]}, "started",
                             {k: v for k, (v, _) in cfg.items()})
        lid = c.execute("INSERT INTO loops(job, n, phase, state, seq, blocked_rounds, total_rounds, usd, tokens, depth,"
                        " config, open_blockers, judged_at_max, created, updated) VALUES(?,?,?,?,0,0,0,0,0,0,?,'[]',0,?,?)",
                        (a.job, a.n, st["phase"], st["state"],
                         json.dumps({k: {"value": v, "level": lv} for k, (v, lv) in cfg.items()}), core.now(),
                         core.now())).lastrowid
        core.event(c, a.job, f"L{lid}", "loop-started", f"T{a.n}")
        core.event(c, a.job, f"L{lid}", "phase", f"start -> {st['phase']}")
        c.commit()
    print(f"L{lid}")


def cmd_loop_runner(a):
    loop_tick()


def cmd_loop_show(a):
    c = core.db()
    lid = loop_id(a.loop)
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if not loop:
        raise Usage(f"no loop L{lid}")
    units = [{"seq": u["seq"], "kind": u["kind"], "role": u["role"], "model": u["model"], "session": u["session"],
              "config_dir": os.path.join(loop_sess(), f"L{lid}", f"u{u['seq']}") if u["kind"] == "round" else None,
              "outcome": u["outcome"], "usd": u["usd"], "tokens": u["tokens"], "peak_bytes": u["peak_bytes"],
              "started": u["started"], "ended": u["ended"], "compacted": u["compacted"] or 0}
             for u in c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq", (lid,))]
    try:
        config = json.loads(loop["config"])
    except (TypeError, ValueError):
        config = loop["config"]
    out = {"id": lid, "job": loop["job"], "n": loop["n"], "phase": loop["phase"], "state": loop["state"],
           "park_reason": loop["park_reason"], "total_rounds": loop["total_rounds"] or 0,
           "blocked_rounds": loop["blocked_rounds"] or 0, "usd": loop["usd"] or 0.0, "tokens": loop["tokens"] or 0,
           "started": loop["created"], "updated": loop["updated"], "config": config, "units": units}
    if a.json:
        print(json.dumps(out, indent=1))
        return
    park = f" ({out['park_reason']})" if out["park_reason"] else ""
    print(f"L{lid} {out['job']} T{out['n']}  {out['phase']}/{out['state']}{park}  rounds {out['total_rounds']} "
          f"(blocked {out['blocked_rounds']})  ${out['usd']:.2f}  {out['tokens']} tokens  started {out['started']}")
    for u in units:
        print(f"  u{u['seq']} {u['kind']} {u['role']} {u['model']} {u['outcome'] or 'running'}  session "
              f"{u['session']}  {u['started']} -> {u['ended'] or '-'}\n      config dir {u['config_dir']}")
