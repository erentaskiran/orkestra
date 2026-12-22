"""Systemctl calls and the state of a unit's scope."""
import os
import subprocess

from . import store
from ..state import core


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
    """The id of a start job for U.scope (or U) that systemd lists as waiting, else None (a failing or empty
    list-jobs means no job)."""
    try:
        rc, out = loop_systemctl("list-jobs", "--no-legend", "--no-pager")
    except (OSError, subprocess.SubprocessError):
        return None
    if rc != 0:
        return None
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 4 and f[1] in (f"{unit}.scope", unit) and f[2] == "start" and f[3] == "waiting":
            return f[0]
    return None


def loop_lost_error(u):
    """The error of a lost unit: today's text, the waiting start job when systemd lists one, and the last 3
    lines of the unit's systemd-run.err when it has any."""
    err = "no rc and the scope is gone"
    job = loop_waiting_job(u["unit"])
    if job:
        err = (f"no rc; systemd start job {job} for {u['unit']}.scope is still waiting (the user manager is not "
               "running jobs; try systemctl --user daemon-reexec)")
    spawn = core.tail(store.loop_read(u["dir"], "systemd-run.err") or "", 3)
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
