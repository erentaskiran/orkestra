"""ork loop: the runner tick (design §15), the runner service (Q2) and the `ork loop start|runner|show` commands."""
import json
import os
import re
import shlex
import socket
import sqlite3
import subprocess
import sys
import time

from . import core, post
from .config import loop_sets
from .queue import (LIVE_STATES, dossier_path, draining, frozen, get_loop, loop_begin, loop_create, loop_promote,
                    loop_summary, queued_loops)
from .units import (LOOP_TRANSIENT_TICKS, loop_collect, loop_live, loop_park, loop_profile, loop_read, loop_sess,
                    loop_start_next)

RUNNER_UNIT = "ork-loop-runner.service"
NOTIFY_UNIT = "ork-notify@.service"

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
    try:
        with core.locked():
            loop_park(c, lid, "loop-error", f"{type(err).__name__}: {err}")
            c.commit()
    except Exception as e:  # the park itself failed (the database still locked): next tick tries again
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
    tick goes on (Q8: never the runner)."""
    try:
        with core.locked():
            fn(c, prof)
            c.commit()
    except Exception as e:
        c.rollback()
        print(f"post: {type(e).__name__}: {e}", file=sys.stderr)


def loop_tick():
    """One runner tick of design §15: reconcile and collect every open unit (rounds and steps, and the post
    step), start a post step when an outbox row is due (Q5: exempt from loop.parallel), then, while
    loop.parallel allows, start the next unit of each running loop, then start queued loops by queue priority
    unless a drain is on; a started loop's first unit is its start step (admission and budget come later)."""
    c = core.db()
    try:
        prof = loop_profile(c)
        for r in c.execute("SELECT DISTINCT u.loop, l.state FROM loop_units u JOIN loops l ON l.id=u.loop"
                           " WHERE u.outcome IS NULL ORDER BY u.loop").fetchall():
            loop_guard(c, r[0], post.collect_recording(loop_collect_paused if r[1] == "paused" else loop_collect),
                       prof)
        post_guard(c, post.post_collect, prof)
        post_guard(c, post.post_start, prof)
        cap = loop_live(prof, "loop.parallel")
        cap = None if cap == "none" else int(cap)

        def full():  # post steps belong to no loop and do not count (Q5)
            return cap is not None and c.execute("SELECT COUNT(*) FROM loop_units WHERE outcome IS NULL"
                                                 " AND loop IS NOT NULL").fetchone()[0] >= cap
        for (lid,) in c.execute("SELECT id FROM loops WHERE state='running' ORDER BY id").fetchall():
            if full():
                break
            loop_guard(c, lid, loop_start_next, prof)
        for lid in [] if draining() else queued_loops(c):
            if full():
                break
            loop_guard(c, lid, loop_promote)  # its own commit: a failed first start must not undo the promotion
            loop_guard(c, lid, loop_start_next, prof)
    finally:
        c.close()


def cmd_loop_start(a):
    """Q1: start a loop now, ahead of every queued loop (its start step comes before any queued loop's)."""
    start = loop_sets(a.set, "S")
    with core.locked():
        c = core.db()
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
    def unit(v):  # systemd expands % specifiers in every line
        return v.replace("%", "%%")

    def cmdline(v):  # and $ variables in ExecStart= only
        return unit(v).replace("$", "$$")
    me = f"{shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(core.ORK_SCRIPT))}"
    env = "".join(f"Environment={k}={unit(shlex.quote(os.environ[k]))}\n"
                  for k in ("ORK_STATE", "ORK_WORKTREES", "ORK_BRIEFS", "ORK_SESSIONS") if k in os.environ)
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
          f"Environment=PATH={path}\nEnvironment=XDG_RUNTIME_DIR={xdg}\n{env}\n"
          f"[Install]\nWantedBy=default.target\n\n"
          f"# ~/.config/systemd/user/{NOTIFY_UNIT}\n[Unit]\nDescription=ork notify: %i failed\n\n"
          f"[Service]\nType=oneshot\nEnvironment=PATH={path}\nEnvironment=XDG_RUNTIME_DIR={xdg}\n"
          f"Environment=\"ORK_NOTIFY_REASON=runner failure: %i\"\n{env}ExecStart={run}\n\n"
          f"# then: systemctl --user daemon-reload && systemctl --user enable --now {RUNNER_UNIT}")


def cmd_loop_runner(a):
    """--units prints the service files; --once runs one tick; otherwise run forever as the systemd service:
    a tick every loop.tick_s (live), READY=1 after the first, WATCHDOG=1 after each."""
    if a.units:
        runner_units()
        return
    if a.once:
        loop_tick()
        return
    with core.locked():
        c = core.db()
        core.event(c, None, "runner", "runner-start", f"pid {os.getpid()}")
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


def cmd_loop_show(a):
    c = core.db()
    loop = get_loop(c, a.loop)
    lid = loop["id"]
    units = [{"seq": u["seq"], "kind": u["kind"], "role": u["role"], "model": u["model"], "session": u["session"],
              "config_dir": os.path.join(loop_sess(), f"L{lid}", f"u{u['seq']}") if u["kind"] == "round" else None,
              "outcome": u["outcome"], "usd": u["usd"], "tokens": u["tokens"], "peak_bytes": u["peak_bytes"],
              "started": u["started"], "ended": u["ended"], "compacted": u["compacted"] or 0}
             for u in c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq", (lid,))]
    claims = [{k: r[k] for k in ("id", "kind", "target", "title", "body", "evidence", "state", "verdict", "ref",
                                 "task_n", "ts")} for r in c.execute("SELECT * FROM claims WHERE loop=? ORDER BY id",
                                                                     (lid,))]
    out = dict(loop_summary(c, loop), units=units, dossier_path=dossier_path(c, loop), claims=claims,
               config=frozen(loop, levels=True) or {})
    if a.json:
        print(json.dumps(out, indent=1))
        return
    park = f" ({loop['park_reason']})" if loop["park_reason"] else ""
    print(f"L{lid} {out['job']} T{out['n']}  {out['phase']}/{out['state']}{park}  rounds {out['total_rounds']} "
          f"(blocked {out['blocked_rounds']})  ${out['usd']:.2f}  {out['tokens']} tokens  started {out['started']}  "
          f"updated {loop['updated']}\n  dossier {out['dossier_path']}")
    for u in units:
        print(f"  u{u['seq']} {u['kind']} {u['role']} {u['model']} {u['outcome'] or 'running'}  session "
              f"{u['session']}  {u['started']} -> {u['ended'] or '-'}\n      config dir {u['config_dir']}")
