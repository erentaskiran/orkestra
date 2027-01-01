"""The runner service and its systemd user units (ork loop runner)."""
import contextlib
import os
import re
import shlex
import socket
import sqlite3
import sys
import time

from . import backup, tick
from ..sandbox import check
from ..state import core, integrity, schema
from .store import loop_live, loop_profile
from .tick import trial_leftovers
from ..round import dirs


def args_loop_runner(ls):
    y = ls.add_parser("runner", help="the loop runner (a systemd user service): collect, classify and advance"
                      " rounds, start the next and queued loops; runs until stopped")
    y.add_argument("--once", action="store_true", help="run one tick and exit")
    y.add_argument("--units", action="store_true", help="print the systemd user units (runner and ork-notify@)")
    y.add_argument("--check", action="store_true", help="run the sandbox probes of design §7.5, one line each;"
                   " exit 1 (and no unit starts) when one fails")
    y.set_defaults(f=cmd_loop_runner)


def unit_file(rest):
    """The name of a service: ork-<rest> for the default state directory, whatever ORK_UNIT_TAG says, because it is
    installed under this name; else with the tag of the instance (#224), as its rounds and steps have it."""
    return f"ork-{rest}" if dirs.state_is_default() else dirs.unit_name(rest)


def runner_unit():
    return unit_file("loop-runner.service")


def old_unit():
    """ork-loop-runner.service while it is installed for this instance, whose own name has a tag (#224), else None."""
    old = "ork-loop-runner.service"
    try:
        with open(os.path.expanduser(f"~/.config/systemd/user/{old}")) as f:
            states = re.findall(r"(?m)^Environment=ORK_STATE=(.+)$", f.read())
        found = [os.path.realpath(shlex.split(s.replace("%%", "%"))[0]) for s in states]
    except (OSError, ValueError, IndexError):
        return None
    return old if runner_unit() != old and os.path.realpath(core.STATE) in found else None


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


UNIT_VARIABLES = ("ORK_STATE", "ORK_WORKTREES", "ORK_BRIEFS", "ORK_SESSIONS", "ORK_HIDDEN", "ORK_AGENT_CACHE",
                  "ORK_UNIT_TAG")
NOTIFY_REASON = "ORK_NOTIFY_REASON=runner failure: %i"


def notify_unit():
    return f"{unit_file('notify@')}.service"


def unit_texts():
    """{file name: text} of the runner's systemd user service (Q2: Type=notify, watchdog, outside the admission slice)
    and of the OnFailure= template that runs notify.cmd."""
    def unit(v):
        return v.replace("%", "%%")

    def cmdline(v):
        return unit(v).replace("$", "$$")
    me = f"{shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(core.ORK_SCRIPT))}"
    dirs.loop_hidden_root()
    dirs.loop_cache_root()
    env = "".join(f"Environment={k}={unit(shlex.quote(os.environ[k]))}\n"
                  for k in UNIT_VARIABLES if k in os.environ)
    path = unit(shlex.quote(os.environ.get("PATH", os.defpath)))
    xdg = unit(shlex.quote(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")))
    c = schema.db()
    try:
        row = c.execute("SELECT value FROM config WHERE key='notify.cmd'").fetchone()
    finally:
        c.close()
    cmd = row["value"].strip() if row and row["value"].strip() not in ("", "unset") else None
    run = (f"/bin/sh -c {cmdline(shlex.quote(cmd))}" if cmd else
           "/bin/sh -c 'echo \"ork: $$ORK_NOTIFY_REASON (notify.cmd is unset)\" >&2'")
    runner, notify = runner_unit(), unit_file("notify@")
    return {runner: f"[Unit]\nDescription=ork loop runner\n"
                    f"OnFailure={notify}%n.service\n\n[Service]\nType=notify\nNotifyAccess=main\n"
                    f"ExecStart={cmdline(me)} loop runner\nWatchdogSec=300\nRestart=on-failure\nRestartSec=30\n"
                    f"RestartPreventExitStatus={core.DAMAGED_EXIT}\n"
                    f"Environment=PATH={path}\nEnvironment=XDG_RUNTIME_DIR={xdg}\n{env}\n"
                    f"[Install]\nWantedBy=default.target\n",
            f"{notify}.service": f"[Unit]\nDescription=ork notify: %i failed\n\n"
                    f"[Service]\nType=oneshot\nEnvironment=PATH={path}\nEnvironment=XDG_RUNTIME_DIR={xdg}\n"
                    f"Environment=\"{NOTIFY_REASON}\"\n{env}ExecStart={run}\n"}


def runner_units():
    """Print the units of unit_texts, each under a line with its path, and the command that starts them."""
    texts, runner, old = unit_texts(), runner_unit(), old_unit()
    for name, text in texts.items():
        print(f"# ~/.config/systemd/user/{name}\n{text}")
    leave = f"systemctl --user disable --now {old} && rm ~/.config/systemd/user/{old} && " if old else ""
    print(f"# then: {leave}systemctl --user daemon-reload && systemctl --user enable --now {runner}")


def cmd_loop_runner(a):
    """--units prints the service files; --check runs the probes of design §7.5; --once runs one tick; otherwise
    run forever as the systemd service:
    a tick every loop.tick_s (live), READY=1 after the first, WATCHDOG=1 after each.
    The service and --once refuse to start on a damaged ork.db (integrity.refuse_damaged) and stop when they find the
    damage while they run (integrity.stop_if_damaged); both end with core.DAMAGED_EXIT. On a daily copy that was put
    back, both drain the queue and pause its live loops before the first tick (backup.hold_restored)."""
    if a.units:
        runner_units()
        return
    if a.check:
        check.cmd_runner_check(a)
        return
    integrity.refuse_damaged()
    try:
        backup.hold_restored()
        run_ticks(a.once)
    except KeyboardInterrupt:
        print("runner stopped; a round or step that runs goes on, and ork loop runner starts the runner again", file=sys.stderr)
        sys.exit(130)
    except sqlite3.DatabaseError as e:
        integrity.stop_if_damaged(e)
        raise


def run_ticks(once):
    """One tick with once, else the service's start and then its ticks. Between the ticks the service keeps one
    connection to ork.db open: the last one that closes makes SQLite delete ork.db-wal and ork.db-shm, and the next one
    makes them anew, which costs the disk about 30 KiB each time. Nothing reads through it, so it holds no transaction."""
    if once:
        tick.loop_tick()
        return
    with core.locked():
        c = schema.db()
        gone = trial_leftovers(c)
        core.event(c, None, "runner", "runner-start", f"build {core.runner_build()}; pid {os.getpid()}"
                   + (f"; trial leftovers removed: {', '.join(gone)}" if gone else ""))
        c.commit()
        c.close()
    ready = False
    with contextlib.closing(schema.db()):
        while True:
            tick.loop_tick()
            if not ready:
                sd_notify("READY=1")
                ready = True
            sd_notify("WATCHDOG=1")
            with contextlib.closing(schema.db()) as c:
                tick_s = float(loop_live(loop_profile(c), "loop.tick_s"))
            time.sleep(tick_s)
