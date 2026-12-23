"""ork heavy (#343): the suite of a person or an agent session waits in the queue of the loops' heavy steps.

It writes the entries of STATE/heavy that places reads: waiting, then running. Commands go in the order they came and
before the loops' steps; after each one a waiting loop has the next turn (places.give_turn). The command runs as a
scope in admission.slice with loop.unit_memory_max. When ork itself is killed, the scope keeps the place until it
ends, at most --run-max and a minute, and places.prune takes the entry away."""
import argparse
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time

from . import places, store, systemd
from ..round import dirs
from ..state import core, schema


POLL_S = 5
STOP_S = 5
NO_PLACE, TOO_LONG = 75, 124
INSIDE = "ORK_HEAVY"
SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


def minutes(text):
    n = int(text)
    if n < 0:
        raise ValueError(text)
    return n


def args_heavy(s):
    a = s.add_parser("heavy", help="run a test suite or another heavy command as soon as a place of loop.max_heavy is"
                     " free, in one queue with the suites of the loops; exits with the command's code")
    a.add_argument("--wait-max", type=minutes, default=60, metavar="MIN",
                   help=f"no place after so long: exit {NO_PLACE}, the command did not run (default 60)")
    a.add_argument("--run-max", type=minutes, default=120, metavar="MIN",
                   help=f"end a command that runs longer: exit {TOO_LONG} (default 120)")
    a.add_argument("argv", nargs=argparse.REMAINDER, metavar="-- command",
                   help="the command and its arguments; a shell line needs sh -c '...'")
    a.set_defaults(f=cmd_heavy)


def save(e):
    """Write the entry; the caller holds the state lock."""
    os.makedirs(places.heavy_dir(), exist_ok=True)
    with open(os.path.join(places.heavy_dir(), f"{e['pid']}-{e['order']}.json"), "w") as f:
        json.dump(e, f)


def join(name, wait_s):
    """A waiting entry of this process behind all others."""
    pid, now = os.getpid(), store.loop_clock()
    with core.locked():
        order = 1 + max((e["order"] for _, e in places.read_entries() if e), default=0)
        e = {"boot": places.boot(), "pid": pid, "pid_start": places.pid_start(pid), "name": name, "state": "waiting",
             "unit": dirs.unit_name(f"heavy-{pid}-{order}"), "asked": now, "order": order, "until": now + wait_s,
             "started": None}
        save(e)
    return e


def in_the_way(c, prof, e):
    """What keeps the waiting entry from a place now, or None."""
    n = places.limit(prof)
    if n is None:
        return None
    held = places.taken(c, prof)
    if len(held) >= n:
        return ", ".join(held)
    ahead = [w["name"] for w in places.waiting(prof) if w["order"] < e["order"]]
    if ahead:
        return f"ork heavy {ahead[0]}, which came first"
    return "a loop, which has the next turn" if places.turn_runs(prof) else None


def take(e, run_s):
    """Take a place for the entry: (None, profile), or what is in the way and the profile."""
    with core.locked(), contextlib.closing(schema.db()) as c:
        prof = store.loop_profile(c)
        try:
            places.prune(c, prof)
            why = in_the_way(c, prof, e)
        except places.Unknown:
            why = "systemctl, which gives no answer"
        if why is None:
            now = store.loop_clock()
            e.update(state="running", started=now, until=now + run_s + 60)
            save(e)
        return why, prof


def wait(e, run_s):
    """Wait for a place and take it: the profile, or None when the time to wait is over."""
    said = None
    while True:
        why, prof = take(e, run_s)
        if why is None:
            return prof
        left = e["until"] - store.loop_clock()
        if left <= 0:
            print(f"ork heavy: no place in time, the command did not run; the wait was for {why}", file=sys.stderr)
            return None
        if why != said:
            print(f"ork heavy: waits for {why}", file=sys.stderr, flush=True)
            said = why
        time.sleep(min(POLL_S, left))


def run(e, prof, argv, run_s):
    """Run the command in its scope: its exit code, 128 and the signal, or TOO_LONG. Without a description systemd
    would show the command's arguments and write them to the journal."""
    srun = [os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope", "--quiet", "--collect",
            f"--slice={store.loop_live(prof, 'admission.slice')}", f"--unit={e['unit']}",
            f"--description=ork heavy {e['name']}", "-p", f"RuntimeMaxSec={run_s + 60}", "-p", f"TimeoutStopSec={STOP_S}",
            *systemd.memory_args(prof), "--", *argv]
    p = subprocess.Popen(srun, env={**os.environ, INSIDE: os.path.realpath(core.STATE)})
    try:
        rc = p.wait(timeout=run_s)
    except subprocess.TimeoutExpired:
        print(f"ork heavy: ended after {run_s // 60} min (--run-max)", file=sys.stderr)
        rc = TOO_LONG
    finally:
        end(e, p)
    return rc if rc >= 0 else 128 - rc


def end(e, p):
    """End what the command left running. p is systemd-run until the scope is there, so it is ended too: it would start
    the command after the stop."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        systemd.loop_systemctl("stop", f"{e['unit']}.scope")
    if p.poll() is None:
        p.kill()
        p.wait()


def leave(e):
    """Take the entry away and give a waiting loop its turn. An entry whose scope does not end stays: places.prune does
    the same once the scope is gone."""
    ran = e["state"] == "running"
    with core.locked(), contextlib.closing(schema.db()) as c:
        with contextlib.suppress(FileNotFoundError, places.Unknown):
            if not ran or not places.scope_active(e["unit"]):
                os.remove(os.path.join(places.heavy_dir(), f"{e['pid']}-{e['order']}.json"))
                if ran:
                    places.give_turn(c)


def stopped(number, _frame):
    """The first signal ends the command and gives the place back; later ones do not disturb that."""
    for s in SIGNALS:
        signal.signal(s, signal.SIG_IGN)
    raise SystemExit(128 + number)


def cmd_heavy(a):
    """Inside another `ork heavy` on the same state the command runs at once: it would wait for its own place."""
    argv = a.argv[1:] if a.argv[:1] == ["--"] else a.argv
    if not argv or not shutil.which(argv[0]):
        raise core.Usage(f"no such command: {argv[0]}" if argv else "a command is missing: ork heavy -- <command>")
    if os.environ.get(INSIDE) == os.path.realpath(core.STATE):
        os.execvp(argv[0], argv)
    for s in SIGNALS:
        if signal.getsignal(s) is not signal.SIG_IGN:
            signal.signal(s, stopped)
    run_s = a.run_max * 60
    e = join(os.path.basename(argv[0]), a.wait_max * 60)
    try:
        prof = wait(e, run_s)
        code = NO_PLACE if prof is None else run(e, prof, argv, run_s)
    finally:
        leave(e)
    raise SystemExit(code)
