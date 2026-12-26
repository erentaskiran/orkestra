"""ork loop: places for heavy steps (#341). At most loop.max_heavy steps run a suite at the same time, over all loops.
A place is counted from what is alive (an open step without rc whose scope is active or that is younger than
loop.launch_grace_s, and a live entry of STATE/heavy), never from a lock file or a counter, so a crash blocks no place
and gives none twice. A failed or hanging `systemctl show` raises Unknown: it gives no place."""
import json
import os
import subprocess

from . import store, systemd
from ..round import dirs
from ..state import core


HEAVY = ("trial", "verify", "redcheck", "briefcheck", "wrong", "setup", "start")
RECHECK = "recheck"
LOOSE = "loose"
RANK = {"trial": 0, "verify": 2, "redcheck": 2, "briefcheck": 2, "wrong": 2, "setup": 3, "start": 4}
TURN_MIN_S = 30
BOOT_ID = "/proc/sys/kernel/random/boot_id"


class Unknown(Exception):
    """systemctl cannot say whether a scope is active (show failed or timed out)."""


def heavy(kind, cfg):
    """Whether a step of this kind runs a suite: the kinds of HEAVY, and start only when the loop's config sets
    loop.suite_junit_cmd."""
    if kind == "start":
        return cfg.get("loop.suite_junit_cmd", "unset") not in ("", "unset")
    return kind in HEAVY


def heavy_unit(c, u):
    """Whether a loop_units row is a heavy step; a start whose config cannot be read counts as heavy. A
    recheck (#432) and a trial of ork loose (#757) belong to no loop and are one too."""
    if u["loop"] is None and u["role"] in (RECHECK, LOOSE):
        return True
    if u["kind"] != "step" or u["loop"] is None:
        return False
    if u["role"] != "start":
        return u["role"] in HEAVY
    try:
        row = c.execute("SELECT config FROM loops WHERE id=?", (u["loop"],)).fetchone()
        cfg = {k: v["value"] for k, v in json.loads(row["config"]).items()}
    except (TypeError, ValueError, KeyError, AttributeError):
        return True
    return heavy("start", cfg)


def limit(prof):
    """loop.max_heavy as a number, or None for none."""
    v = store.loop_live(prof, "loop.max_heavy")
    return None if v == "none" else int(v)


def heavy_dir():
    return os.path.join(os.path.abspath(core.STATE), "heavy")


def boot():
    with open(BOOT_ID) as f:
        return f.read().strip()


def pid_start(pid):
    """Field 22 of /proc/<pid>/stat (the process's start time in ticks), counted after the last `)`; None when
    the process is gone."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            text = f.read()
        return int(text[text.rindex(")") + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def scope_active(unit):
    try:
        active, _ = systemd.loop_scope(unit)
    except (OSError, subprocess.SubprocessError):
        raise Unknown(f"systemctl --user show {unit}: no answer") from None
    if active is None:
        raise Unknown(f"systemctl --user show {unit}: no answer")
    return active


def step_alive(u, prof):
    """An open step lives when it has no rc and is younger than loop.launch_grace_s (and not from the future), or
    its scope or one of its command scopes <unit>-c<k> is active, or its start job is waiting (asked last)."""
    if (store.loop_read(u["dir"], "rc") or "").strip():
        return False
    age = store.loop_clock() - store.loop_epoch(u["started"])
    if 0 <= age < float(store.loop_live(prof, "loop.launch_grace_s")):
        return True
    names, k = [u["unit"]], 1
    while os.path.isdir(os.path.join(u["dir"], f"c{k}")):
        names.append(f"{u['unit']}-c{k}")
        k += 1
    return any(scope_active(n) for n in names) or systemd.loop_waiting_job(u["unit"]) is not None


def number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def valid(e):
    return (isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("boot", "name", "unit"))
            and e.get("state") in ("waiting", "running") and all(number(e.get(k)) for k in ("pid", "asked", "order", "until"))
            and (e.get("pid_start") is None or number(e["pid_start"]))
            and (e.get("started") is None or number(e["started"])))


def read_entries():
    """(path, entry) of every STATE/heavy/*.json in file name order; the entry is None when it cannot be read."""
    root, out = heavy_dir(), []
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else ():
        if not name.endswith(".json"):
            continue
        path = os.path.join(root, name)
        try:
            with open(path) as f:
                e = json.load(f)
        except (OSError, ValueError):
            e = None
        out.append((path, e if valid(e) else None))
    return out


def entry_alive(e, prof):
    """An entry lives while its process lives and now is at most until, the end of the wait or of --run-max: a stopped
    process (Ctrl-Z) keeps no place. A running one also lives while it is younger than loop.launch_grace_s or its
    scope is active. Another boot: dead."""
    if e["boot"] != boot():
        return False
    now = store.loop_clock()
    start = pid_start(e["pid"])
    alive = start is not None and start == e["pid_start"] and now <= e["until"]
    if alive or e["state"] == "waiting":
        return alive
    if e["started"] is not None and 0 <= now - e["started"] < float(store.loop_live(prof, "loop.launch_grace_s")):
        return True
    return scope_active(e["unit"])


def turn_path():
    return os.path.join(heavy_dir(), "turn")


def give_turn(c):
    """Write the turn (the next place goes to a waiting loop) when some loop waits for a place."""
    if not c.execute("SELECT 1 FROM loops WHERE heavy_since IS NOT NULL").fetchone():
        return
    os.makedirs(heavy_dir(), exist_ok=True)
    tmp = turn_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"boot": boot(), "time": store.loop_clock()}, f)
    os.replace(tmp, turn_path())


def end_turn():
    try:
        os.remove(turn_path())
    except FileNotFoundError:
        pass


def turn_runs(prof):
    """The turn runs while its boot matches and 0 <= now - time < max(30, 3 * loop.tick_s)."""
    try:
        with open(turn_path()) as f:
            t = json.load(f)
        age = store.loop_clock() - t["time"]
        same = t["boot"] == boot()
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return same and 0 <= age < max(TURN_MIN_S, 3 * float(store.loop_live(prof, "loop.tick_s")))


def prune(c, prof):
    """Decide for every entry first (Unknown leaves them all), then remove the dead and the unreadable ones. For a
    dead running entry of this boot also give the turn and run systemctl reset-failed on its scope, whose result
    and time-out are ignored."""
    dead = [(path, e) for path, e in read_entries() if e is None or not entry_alive(e, prof)]
    for path, _ in dead:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
    died = [e for _, e in dead if e is not None and e["state"] == "running" and e["boot"] == boot()]
    if not died:
        return
    give_turn(c)
    for e in died:
        try:
            systemd.loop_systemctl("reset-failed", f"{e['unit']}.scope")
        except (OSError, subprocess.SubprocessError):
            pass


def taken(c, prof):
    """The holders of a place as text: `L<id> u<seq> <kind>` for a live heavy step (R in place of L<id> for a recheck),
    `ork heavy <name> (<unit>)` for a live running entry."""
    held = [f"{dirs.owner(u['loop'])} u{u['seq']} {u['role']}" for u in c.execute(
        "SELECT * FROM loop_units WHERE kind='step' AND outcome IS NULL ORDER BY id").fetchall()
        if heavy_unit(c, u) and step_alive(u, prof)]
    running = sorted((e for _, e in read_entries() if e is not None and e["state"] == "running"),
                     key=lambda e: e["order"])
    return held + [f"ork heavy {e['name']} ({e['unit']})" for e in running if entry_alive(e, prof)]


def waiting(prof):
    """The live waiting entries as dicts, by order."""
    live = [e for _, e in read_entries() if e is not None and e["state"] == "waiting" and entry_alive(e, prof)]
    return sorted(live, key=lambda e: e["order"])


def holder(c, prof):
    """Why a loop cannot start a heavy step now, or None: the first holder when every place is taken, else, when no
    turn runs, the first waiting entry."""
    held, n = taken(c, prof), limit(prof)
    if held and n is not None and len(held) >= n:
        return held[0]
    if not turn_runs(prof):
        entries = waiting(prof)
        if entries:
            return f"ork heavy {entries[0]['name']} waiting"
    return None
