"""ork loose (#757): prints or makes the trial of a merged loop, and starts, ends and collects the runner's trial.

The runner has one trial at a time, a loop_units row without a loop (role loose). A trial gives way to every loop and
`ork heavy` that waits."""
import argparse
import contextlib
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys

from . import byhand, places, queue, recheck, start as start_mod, store, systemd
from .admission import step_peak
from ..round import collect as collect_mod
from ..state import core, integrity, schema
from ..step import loose as trial, start as trial_step, steps


UNIT_LIMIT_MIN = 525600
RUN_S = 7 * 24 * 3600
MOST_TRIES = 3


def args_loose(s):
    a = s.add_parser("loose", help="which changed pieces of a merged loop no test holds, as one JSON object; --run"
                     " tries them now")
    a.add_argument("loop", help="L<id>")
    a.add_argument("--run", action="store_true", help="try the pieces now, in a place of loop.max_heavy")
    a.add_argument("--work", nargs=2, help=argparse.SUPPRESS)
    a.set_defaults(f=cmd_loose)


def the_loop(c, name):
    m = re.fullmatch(r"L([0-9]+)", name)
    loop = m and c.execute("SELECT * FROM loops WHERE id=?", (int(m.group(1)),)).fetchone()
    if not loop:
        raise core.Usage(f"no loop {name}")
    return loop


def cmd_loose(a):
    with contextlib.closing(schema.db()) as c:
        loop = the_loop(c, a.loop)
        if a.work:
            D, unit = a.work
            state = trial.trial(c, loop, unit, D, "run")
            trial.write_json(os.path.join(D, trial.RESULT), trial.public(loop["id"], state))
            return
        if not a.run:
            print(json.dumps(trial.public(loop["id"], trial.read(c, loop))))
            return
        if trial.merged_detail(c, loop) is None:
            raise core.Refused(f"L{loop['id']} is not merged")
        job = core.get_job(c, loop["job"])
        prof = store.loop_profile(c)
    by_hand(loop, job, prof)


def by_hand(loop, job, prof):
    """Wait for a place as ork heavy does, run the trial in a scope of its own and print its result."""
    for s in byhand.SIGNALS:
        if signal.getsignal(s) is not signal.SIG_IGN:
            signal.signal(s, byhand.stopped)
    D = os.path.join(os.path.abspath(core.STATE), "loops", "loose", f"run-{os.getpid()}")
    e = byhand.join("loose", 3600)
    try:
        if byhand.wait(e, RUN_S) is None:
            raise SystemExit(byhand.NO_PLACE)
        os.makedirs(D, exist_ok=True)
        srun = [os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope", "--quiet", "--collect",
                f"--slice={steps.STEP_SLICE}", f"--unit={e['unit']}", f"--description=ork loose L{loop['id']}",
                *systemd.memory_args(prof), "--", sys.executable, core.ORK_SCRIPT, "loose", f"L{loop['id']}",
                "--work", D, e["unit"]]
        p = subprocess.Popen(srun, stdin=subprocess.DEVNULL, stdout=2)
        try:
            rc = p.wait()
        finally:
            byhand.end(e, p)
            stop_commands(e["unit"], D)
            sweep(job["repo"], D)
        found = store.loop_read(D, trial.RESULT)
        if rc or not found:
            raise core.Failed(f"the trial of L{loop['id']} failed (exit {rc})")
        print(found)
    finally:
        byhand.leave(e)
        shutil.rmtree(D, ignore_errors=True)


def stop_commands(unit, D):
    """Stop the last command scope of a trial, the only one that can still run."""
    k = 0
    while os.path.isdir(os.path.join(D, f"c{k + 1}")):
        k += 1
    if k:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            systemd.loop_systemctl("stop", f"{unit}-c{k}.scope")


def sweep(repo, D, wait=True):
    """Remove the worktrees that the ended trial process of D left, but none of a later process with its number.
    Without wait a held repo lock raises BlockingIOError."""
    pid, _, began = (store.loop_read(D, trial.PID) or "").strip().partition(" ")
    if not pid.isdigit() or str(places.pid_start(pid)) not in ("None", began):
        return
    root = os.path.join(os.path.abspath(core.STATE), "trial")
    for path in glob.glob(os.path.join(glob.escape(root), f"p{pid}-*")):
        with core.locked(repo, wait):
            trial_step.drop_trial(repo, os.path.join(path, "wt"))
        shutil.rmtree(path, ignore_errors=True)


def guard(c, fn, *args):
    """A failure of the runner's part changes no loop and does not stop the tick."""
    try:
        fn(c, *args)
    except core.Damaged:
        raise
    except Exception as e:
        integrity.stop_if_damaged(e)
        c.rollback()
        print(f"loose: {type(e).__name__}: {e}", file=sys.stderr)


def open_unit(c):
    return c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND role=? AND outcome IS NULL",
                     (places.LOOSE,)).fetchone()


def tries_path(lid):
    return os.path.join(trial.folder(), f"L{lid}.tries")


def tries(lid):
    return int((store.loop_read(trial.folder(), f"L{lid}.tries") or "").strip() or 0)


def set_tries(lid, n):
    trial.write_json(tries_path(lid), n)


def results(lid):
    state = trial.load(lid)
    return sum(p["result"] is not None for p in (state and state["pieces"]) or ())


def item_of(u):
    return collect_mod.loop_json(store.loop_read(u["dir"], trial.ITEM) or "") or {}


def swept(c, u):
    """Remove the worktrees of an ended trial unit; False when a landing or another command holds the repo lock."""
    if not os.path.exists(os.path.join(u["dir"], trial.PID)):
        return True
    job = c.execute("SELECT j.repo FROM loops l JOIN jobs j ON j.id=l.job WHERE l.id=?",
                    (item_of(u).get("loop"),)).fetchone()
    if job:
        try:
            sweep(job["repo"], u["dir"], wait=False)
        except BlockingIOError:
            return False
        except (core.Failed, OSError) as e:
            print(f"loose: worktrees left: {e}", file=sys.stderr)
    with contextlib.suppress(OSError):
        os.remove(os.path.join(u["dir"], trial.PID))
    return True


def tidy(c):
    """Clean up after the ended trial units and keep only the row of the last one. A tick never waits for a repo lock,
    which a landing can hold for long: a unit whose worktree has to stay for now keeps its row until a later tick."""
    ended = c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND role=? AND outcome IS NOT NULL ORDER BY id DESC",
                      (places.LOOSE,)).fetchall()
    old = [u for n, u in enumerate(ended) if swept(c, u) and n]
    if not old:
        return
    with core.locked():
        for u in old:
            shutil.rmtree(u["dir"], ignore_errors=True)
            c.execute("DELETE FROM loop_units WHERE id=?", (u["id"],))
        c.commit()


def close(c, u, outcome, error):
    """Store the end of a trial unit, then clean up after it."""
    with core.locked():
        c.execute("UPDATE loop_units SET outcome=?, ended=?, peak_bytes=?, error=? WHERE id=?",
                  (outcome, store.loop_ts(store.loop_clock()), step_peak(u["dir"]) or None, error, u["id"]))
        c.commit()
    tidy(c)


def collect_unit(c, prof):
    u = open_unit(c)
    if u is None:
        return
    rc = (store.loop_read(u["dir"], "rc") or "").strip()
    outcome, error = steps.unit_outcome(u["dir"], rc, True) if rc else \
        collect_mod.loop_unit_gone(u, prof) or (None, None)
    if outcome is None:
        return
    item = item_of(u)
    if item and results(item["loop"]) > item["results"]:
        set_tries(item["loop"], 0)
    if outcome != "ok":
        print(f"loose: L{item.get('loop')}: {outcome}: {error}", file=sys.stderr)
    close(c, u, outcome, error)


def collect(c, prof):
    guard(c, tidy)
    guard(c, collect_unit, prof)


def wanted(c, prof, refused):
    """Whether a loop or an ork heavy waits for what a trial uses."""
    return bool(refused or places.waiting(prof) or c.execute(
        "SELECT 1 FROM loops WHERE heavy_since IS NOT NULL OR state='waiting:admission'").fetchone())


def give_way(c, prof, refused):
    """End the runner's trial when something waits or the setting is off. It does not count as a try."""
    u = open_unit(c)
    if u is None or (store.loop_live(prof, "loop.loose_check") == "on" and not wanted(c, prof, refused)):
        return
    if (store.loop_read(u["dir"], "rc") or "").strip():
        return
    if not systemd.loop_stop(u["unit"], u["dir"]):
        return
    stop_commands(u["unit"], u["dir"])
    item = item_of(u)
    if item:
        set_tries(item["loop"], item["tries"])
    close(c, u, "stopped", "gave way")


def due(c):
    """The newest merged loop whose trial the runner has to make or go on with, or None."""
    for loop in c.execute("SELECT * FROM loops WHERE attempt IN (SELECT ref FROM events WHERE kind='merged')"
                          " ORDER BY id DESC").fetchall():
        state = trial.read(c, loop)
        if state and (state["done"] or state["gone"]
                      or state["by"] == "run" and places.pid_start(state["pid"]) == state["pid_start"]):
            continue
        if tries(loop["id"]) < MOST_TRIES:
            return loop
    return None


def start_unit(c, prof, meas, starts, lid):
    """Start the trial of loop L<lid>, or nothing. Run under core.locked()."""
    if open_unit(c) or wanted(c, prof, None):
        return
    try:
        if places.holder(c, prof) or not start_mod.admit_unit(c, prof, meas, starts)[0]:
            return
    except places.Unknown:
        return
    before = tries(lid)
    set_tries(lid, before + 1)
    cfg = store.loop_cfg(c, c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone())
    seq = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM loop_units WHERE loop IS NULL AND role=?",
                    (places.LOOSE,)).fetchone()[0]

    def record(D, unit):
        trial.write_json(os.path.join(D, trial.ITEM), {"loop": lid, "tries": before, "results": results(lid)})
        recheck.loose_row(c, seq, places.LOOSE, unit, D)
    steps.unit_launch(dict(cfg, **{"loop.step_timeout_min": str(UNIT_LIMIT_MIN)}), None, seq, places.LOOSE, record,
                      owner=places.LOOSE)


def start(c, prof, meas, starts):
    if store.loop_live(prof, "loop.loose_check") != "on" or open_unit(c) or queue.draining() or wanted(c, prof, None):
        return
    loop = due(c)
    if loop is None:
        return
    with core.locked():
        start_unit(c, prof, meas, starts, loop["id"])
        c.commit()


def tick_end(c, prof, meas, starts, refused):
    """The last thing of a tick: the trial gives way, or the next one starts."""
    guard(c, give_way, prof, refused)
    if not refused:
        guard(c, start, prof, meas, starts)
