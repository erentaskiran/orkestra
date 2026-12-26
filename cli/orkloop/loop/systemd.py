"""Systemctl calls and the state of a unit's scope."""
import contextlib
import glob
import os
import re
import subprocess
import time

from . import store
from ..state import core
from ..state.config import LOOP_KEYS


MEMORY_KEY = "loop.unit_memory_max"
STOP_TRIES = 20
MEMORY_RAISE = f"raise {MEMORY_KEY} (ork loop resume L<id> --set {MEMORY_KEY}=<size>)"


def loop_systemctl(*args, limit=10):
    """systemctl --user with the 10 s timeout of design §1 (TimeoutExpired is transient for Q8), or limit seconds."""
    p = subprocess.run([os.environ.get("ORK_SYSTEMCTL", "systemctl"), "--user", *args], capture_output=True,
                       text=True, errors="replace", timeout=limit)
    return p.returncode, p.stdout


def loop_spawn(srun, D):
    """Popen systemd-run with stdout and stderr appended to D/systemd-run.err, so a start that never happens
    leaves its reason behind; the parent closes its descriptor at once."""
    with open(os.path.join(D, "systemd-run.err"), "a") as f:
        subprocess.Popen(srun, stdin=subprocess.DEVNULL, stdout=f, stderr=f, start_new_session=True)


def loop_stop(unit, D):
    """Stop U.scope; whether systemd knew it. A start that is under way reaches systemd some milliseconds after its row is
    in ork.db (#483), so a unit without rc is asked for again for about 2 s."""
    for n in range(STOP_TRIES):
        if n:
            time.sleep(0.1)
        if loop_systemctl("stop", f"{unit}.scope")[0] == 0:
            return True
        if store.loop_read(D, "rc"):
            break
    return False


def loop_end(unit, D, started):
    """End U.scope and the command scopes of a step, by SIGKILL when a stop takes longer than one systemctl call waits.
    (True when none of them is left, True when systemd refused to stop a unit that still runs)."""
    scopes = [unit, *(f"{unit}-{os.path.basename(d)}" for d in sorted(glob.glob(os.path.join(glob.escape(D), "c[0-9]*"))))]
    known, hung = False, False
    try:
        known = loop_stop(unit, D)
        for name in scopes[1:]:
            loop_systemctl("stop", f"{name}.scope")
    except (OSError, subprocess.SubprocessError):
        hung = True
        for name in scopes:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                loop_systemctl("kill", "--signal=SIGKILL", f"{name}.scope")
    try:
        for n in range(STOP_TRIES):
            if n:
                time.sleep(0.1)
            if all(loop_scope(name)[0] is False for name in scopes):
                break
        else:
            return False, not (known or hung)
        if known or hung or store.loop_read(D, "rc"):
            return True, False
        grace = float(LOOP_KEYS["loop.launch_grace_s"][0])
        return store.loop_clock() - store.loop_epoch(started) >= grace and not loop_waiting_job(unit), False
    except (OSError, subprocess.SubprocessError):
        return False, False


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


def memory_args(cfg):
    """The systemd-run properties of loop.unit_memory_max (#455); a loop frozen before the key has its default. No
    swap, so a unit is stopped and does not thrash. OOMPolicy=continue: only the process the kernel picked ends, and
    an agent sees its command killed and goes on; scopes know the property from systemd 253 on."""
    value = cfg.get(MEMORY_KEY, LOOP_KEYS[MEMORY_KEY][0])
    if value == "none":
        return []
    try:
        rc, out = loop_systemctl("--version")
    except (OSError, subprocess.SubprocessError):
        rc, out = 1, ""
    found = re.match(r"systemd (\d+)", out) if rc == 0 else None
    policy = ["-p", "OOMPolicy=continue"] if found and int(found.group(1)) >= 253 else []
    return ["-p", f"MemoryMax={value}", "-p", "MemorySwapMax=0", *policy]


def memory_record(D):
    """(memory.max, memory.events as key -> value) of D/memory; the first is "oom-kill" after memory_gone."""
    limit, *rest = (store.loop_read(D, "memory") or "").split() or [""]
    return limit, dict(zip(rest[::2], rest[1::2]))


def memory_hit(D):
    """True when the kernel killed a process of D's unit at the unit's own limit, False when it killed one in another
    way or ork cannot tell, None without a kill for memory."""
    limit, seen = memory_record(D)
    if limit != "oom-kill" and seen.get("oom_kill", "0") == "0":
        return None
    return limit.isdigit() and seen.get("oom", "0") != "0"


def memory_kill(D):
    """What D/memory (memory.max, then memory.events) says about processes the kernel killed for memory, or None.
    `oom` counts only the unit's own limit; a kill without it came from the slice or the machine."""
    limit, seen = memory_record(D)
    if limit == "oom-kill":
        return ("out of memory: systemd ended the whole unit (Result=oom-kill), at its own limit or because the slice "
                f"(admission.slice_max) or the machine was full; {MEMORY_RAISE}")
    if seen.get("oom_kill", "0") == "0":
        return None
    text = f"out of memory: the kernel killed {seen['oom_kill']} process(es) of this unit"
    if seen.get("oom", "0") == "0" or not limit.isdigit():
        return f"{text}, not at its own limit: the slice (admission.slice_max) or the machine was full"
    return f"{text} at its limit of {int(limit) / 2 ** 30:.1f} GB; {MEMORY_RAISE}"


def memory_kills(D):
    """memory_kill of a unit and of each command c<k> of a step, as a list of lines."""
    found = [("", memory_kill(D))] + [(f"{os.path.basename(d)}: ", memory_kill(d))
                                      for d in sorted(glob.glob(os.path.join(glob.escape(D), "c[0-9]*")))]
    return [name + text for name, text in found if text]


def memory_gone(unit, D):
    """systemd before 253 ends a whole scope when the kernel kills one process of it, so the wrapper writes nothing:
    note that in D/memory for memory_kill."""
    rc, out = loop_systemctl("show", "-p", "Result", f"{unit}.scope")
    if rc == 0 and "Result=oom-kill" in out.split():
        with open(os.path.join(D, "memory"), "w") as f:
            f.write("oom-kill\n")
        loop_systemctl("reset-failed", f"{unit}.scope")


def memory_outcome(D, outcome, err):
    """(outcome, error) of a collected unit with memory_kill in the error when it did not end well. A lost unit has
    failed then, and exit 137 is the kernel's kill and not timeout(1)."""
    text = memory_kill(D) if outcome != "ok" else None
    if text is None:
        return outcome, err
    if err == "timeout(1) exit 137":
        outcome, err = "failed", "exit 137"
    return "failed" if outcome == "lost" else outcome, f"{err}\n{text}"
