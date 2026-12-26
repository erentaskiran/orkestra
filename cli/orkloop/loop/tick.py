"""One runner tick and its guards (ork loop start).

ork loop: the runner tick (design §15), the runner service (Q2) and the `ork loop start|runner|show` commands."""
import contextlib
import os
import re
import shutil
import sqlite3
import subprocess
import sys

from . import alive, backup, heavy, issue_end, loose, places, post, postfolders, queue, recheck, resume, start as start_mod, store, takeback, waits
from . import answer as answer, comment as comment, issue_watch as issue_watch
from ..claims import claimflow
from ..round import launch
from ..sandbox import check
from ..step import start as trial_step
from ..state import briefs, core, integrity, schema
from .control import LIVE_STATES
from .listing import park_why
from .queue import deps_waiting, entry_gate, loop_begin, loop_create, loop_promote, queued_loops, start_waits
from .store import loop_clock, loop_epoch, loop_live, loop_profile, loop_read
from .systemd import loop_waiting_job
from ..round.collect import loop_collect
from ..state.config import loop_sets
from ..state.core import Refused


def args_loop_start(ls):
    y = ls.add_parser("start", help="start a loop on a task now; prints L<id> (exit 3 if the task has a live loop)")
    y.add_argument("job"); y.add_argument("n", type=int)
    y.add_argument("--set", action="append", metavar="K=V", help="start-level value (repeatable)")
    y.set_defaults(f=cmd_loop_start)


def loop_guard(c, lid, fn, *args):
    """Run fn(c, lid, *args) for one loop under locked() and commit (Q8). A transient error (database locked or
    busy, a systemctl call timing out) skips the loop this tick, and parks it with loop-error only after
    LOOP_TRANSIENT_TICKS ticks in a row (counted in a file, since the database may be the thing that is locked);
    any other error parks it at once. Either way the runner and the other loops go on. Only confirmed damage of
    ork.db raises core.Damaged (integrity.stop_if_damaged)."""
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
        integrity.stop_if_damaged(e)
        c.rollback()
        err = e
    try:
        with core.locked():
            store.loop_park(c, lid, "loop-error", f"{type(err).__name__}: {err}")
            c.commit()
    except Exception as e:
        integrity.stop_if_damaged(e)
        c.rollback()
        print(f"L{lid}: {type(err).__name__}: {err}; parking it failed too ({type(e).__name__}: {e}), "
              f"retried next tick", file=sys.stderr)
        return
    print(f"L{lid}: parked loop-error: {type(err).__name__}: {err}", file=sys.stderr)


def loop_collect_paused(c, lid, prof):
    """Collect a paused loop's finished unit so its result still advances the loop (Q6: the running unit
    finishes). collect.loop_after advances only a running loop, so the loop runs for this one transaction; the
    phase machine keeps a paused loop paused (phase.loop_transition), and it is paused again unless the
    unit parked it or finished it. A wait the unit started (provider-limit) keeps its wait_since and
    wait_kind; the pause holds until `ork loop resume`."""
    c.execute("UPDATE loops SET state='running' WHERE id=?", (lid,))
    loop_collect(c, lid, prof)
    marks = ",".join("?" * len(LIVE_STATES))
    c.execute(f"UPDATE loops SET state='paused' WHERE id=? AND state IN ({marks})", (lid, *LIVE_STATES))


def loop_collect_current(c, lid, prof):
    """loop_collect by the loop's state as it is now, under the lock: a pause or a resume may have come since the tick
    began."""
    paused = c.execute("SELECT state FROM loops WHERE id=?", (lid,)).fetchone()[0] == "paused"
    (loop_collect_paused if paused else loop_collect)(c, lid, prof)


def post_guard(c, fn, prof):
    """Run a post-step pass (post.post_collect, post.post_start) under locked(); an error is reported and the
    tick goes on (Q8: never the runner, except for a damaged ork.db)."""
    try:
        with core.locked():
            fn(c, prof)
            c.commit()
    except Exception as e:
        integrity.stop_if_damaged(e)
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
        integrity.stop_if_damaged(e)
        c.rollback()
        print(f"{what}: {type(e).__name__}: {e}", file=sys.stderr)
        return default


def notify(c, lid, reason, text):
    """An outbox notify row (D9, O3); a post step sends it."""
    post.outbox_add(c, "notify", lid, {"loop": lid, "reason": reason, "text": text})


ADMISSION_ERROR = (False, "the admission check failed; the runner journal has the error")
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
    """One runner-gate-closed event and notify row per mark (a post step sends the row on a later tick). The row names the
    probes that failed: behind a closed gate no loop runs, so none can say that, for example, the agent token is gone."""
    if c.execute("SELECT 1 FROM events WHERE kind='runner-gate-closed' AND detail=?", (mark,)).fetchone():
        return
    core.event(c, None, "runner", "runner-gate-closed", mark)
    failed = (check.load() or {}).get("failed") or []
    said = "" if check.no_verdict(failed) else "it failed: "
    why = "" if failed in ([], [check.UNFINISHED]) else f"; {said}{', '.join(failed)}"
    post.outbox_add(c, "notify", None, {"reason": f"runner-gate-closed: {GATE_PAUSED}{why}"})


def brief_notice(c, lid):
    """Tell the user once per brief that only a brief-check keeps queued loop L<lid> from its start (queue.start_waits,
    #426). Run under loop_guard, before start_waits is asked again without one: a loop whose task cannot be read parks
    here and the tick goes on."""
    loop = c.execute("SELECT l.job, l.n, t.accept, t.brief_text FROM loops l JOIN tasks t ON t.job=l.job AND t.n=l.n"
                     " WHERE l.id=? AND l.state='queued'", (lid,)).fetchone()
    if not loop or start_waits(c, loop["job"], loop["n"]) != "brief-check":
        return
    text = (f"L{lid} {loop['job']} T{loop['n']} does not start: its brief or ACCEPT "
            f"({briefs.brief_key(loop['brief_text'], loop['accept'])}) has no passing brief-check: run ork "
            f"brief-check {loop['job']} {loop['n']}")
    if not c.execute("SELECT 1 FROM events WHERE kind='brief-unchecked' AND detail=?", (text,)).fetchone():
        core.event(c, loop["job"], f"L{lid}", "brief-unchecked", text)
        notify(c, lid, "brief-unchecked", text)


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


def refused(c, prof, reason):
    """Keep the reason of the tick's refusal, or None, for `ork loops`. When only queued loops wait and that takes longer
    than notify.wait_hours, tell the user once; a started loop in waiting:admission does it itself (waits.loop_wait).
    The state lock is taken only then."""
    start_mod.refused_mark(reason)
    since = (queue.refusal() or (None,))[0]
    if since is None or loop_clock() - since <= float(loop_live(prof, "notify.wait_hours")) * 3600:
        return
    if not c.execute("SELECT 1 FROM loops WHERE state='waiting:admission'").fetchone():
        tick_guard(c, "admission", waits.wait_long, None, "admission", since, prof)


TOLD = {}


def tell(c, since):
    """Say on stderr, for a runner in a terminal, what happened to a loop after event since that a person must know. A
    loop-error is said where it happens (loop_guard). A step writes its event between two ticks, so the next tick of this
    process goes on where this one ended (TOLD)."""
    TOLD["since"] = since
    for r in c.execute("SELECT rowid, ref, kind, detail FROM events WHERE kind IN ('parked', 'checkout-busy') AND detail NOT LIKE 'loop-error%'"
                       " AND rowid>? ORDER BY rowid", (since,)).fetchall():
        print(f"{r['ref']} {r['kind']}: {park_why(r['detail'])}; ork loop show {r['ref']} says more", file=sys.stderr)
        TOLD["since"] = r["rowid"]


def loop_tick():
    """One runner tick of design §15: first record when the tick began, and the pause before it when the runner
    made no tick for too long (alive.tick), before the backup copy; then make the day's verified backup copy of
    ork.db when it is missing, before the runner gate is looked at (backup.daily_copy); reconcile and collect every
    open unit (rounds and steps, and the post step) and record their spend; remove
    the folders of post steps that ended long ago (postfolders); keep the slice limits set; the waits
    (wait-long notifications, provider backoff and its park); the daily budget; an outbox row for each merge that ork
    left on GitHub and has to take back (takeback.due) and for the claim of each ended loop of ork issue (issue_end.due); start a post step when an outbox
    row is due (Q5: exempt from admission, max_starts_per_tick and loop.parallel), after the notice of waiting
    start jobs (start_jobs_notice); then, while loop.parallel and
    admission.max_starts_per_tick allow and admission (§7.4) passes, the next unit of each started loop, then
    claim-verify rounds (I2), then queued loops by queue priority, unless a drain is on (queued loops only), a
    daily budget is hit or a loop waits on a provider (B1). While the drain of a restored ork.db is on
    (queue.restored), no claim-verify round starts and no outbox row of the copy is handed over. With the gate open and neither of those two, the
    parked loops that are due resume by themselves (resume.run, #119), and a unit is tried when only the sign that systemd
    works is missing (resume.probe). Over-limit round loops are parked before
    admission and before the start caps are applied. A started loop's first unit is its start step.
    Claim-verify rounds are collected after the loops' units, and held claims of ended loops released (I4),
    before the post step starts. The last starts are a check of a built promise (recheck.start, #432) and, after it, the trial of a
    merged loop (loose.tick_end, #757), which also ends here when something waits."""
    c = schema.db()
    since = TOLD.get("since", c.execute("SELECT MAX(rowid) FROM events").fetchone()[0] or 0)
    try:
        prof = loop_profile(c)
        alive.tick(c, prof)
        tick_guard(c, "backup", backup.daily_copy)
        for r in c.execute("SELECT DISTINCT u.loop FROM loop_units u JOIN loops l ON l.id=u.loop"
                           " WHERE u.outcome IS NULL ORDER BY u.loop").fetchall():
            loop_guard(c, r[0], waits.charging(post.collect_recording(loop_collect_current)), prof)
        post_guard(c, post.post_collect, prof)
        postfolders.prune(c)
        recheck.collect(c, prof)
        loose.collect(c, prof)
        tick_guard(c, "claims", claimflow.verify_collect, prof)
        tick_guard(c, "claims", claimflow.release)
        for lid in queued_loops(c):
            loop_guard(c, lid, brief_notice)
        tick_guard(c, "slice", waits.slice_ensure, prof)
        for (lid,) in c.execute("SELECT id FROM loops WHERE state IN ('waiting:provider', 'waiting:admission',"
                                " 'waiting:merge') OR (state='running' AND phase='land' AND wait_kind='merge'"
                                " AND NOT EXISTS (SELECT 1 FROM loop_units WHERE loop=loops.id AND"
                                " outcome IS NULL)) ORDER BY id").fetchall():
            loop_guard(c, lid, waits.loop_wait, prof)
        stop_new = tick_guard(c, "budget", waits.budget_check, default=True) or waits.provider_waiting(c)
        start_jobs_notice(c, prof)
        if takeback.due(c):
            tick_guard(c, "takeback", takeback.add_rows)
        if issue_end.due(c):
            tick_guard(c, "issue-free", issue_end.add_rows)
        closed = gate_closed()
        restored = queue.restored()
        post_guard(c, lambda c, prof: post.post_start(c, prof, closed is not None, restored), prof)
        if closed is not None:
            line, mark = closed
            tick_guard(c, "gate-notice", gate_notice, mark)
            print(line, file=sys.stderr)
            loose.guard(c, loose.give_way, prof, None)
            return
        for lid in [] if stop_new else resume.due(c):
            tick_guard(c, "resume", resume.run, lid)
        if not stop_new and c.execute("SELECT 1 FROM loops WHERE state='parked'").fetchone():
            post_guard(c, resume.probe, prof)
        for lid in tick_guard(c, "park", start_mod.park_candidates, default=[]):
            loop_guard(c, lid, start_mod.loop_park_check)
        cap = loop_live(prof, "loop.parallel")
        cap = None if cap == "none" else int(cap)
        max_starts = int(float(loop_live(prof, "admission.max_starts_per_tick")))
        try:
            meas = start_mod.measure()
            tick_guard(c, "admission", start_mod.measure_streak, None)
        except Exception as e:
            print(f"admission: {type(e).__name__}: {e}", file=sys.stderr)
            meas = {"error": f"measurement failed: {type(e).__name__}: {e}"}
            tick_guard(c, "admission", start_mod.measure_streak, meas["error"])
        starts = 0
        heavy_limit = places.limit(prof)

        def full():
            if starts >= max_starts:
                return True
            if cap is None:
                return False
            if heavy_limit is not None:
                return heavy.light_open(c) >= cap
            return c.execute("SELECT COUNT(*) FROM loop_units WHERE outcome IS NULL AND (loop IS NOT NULL OR role=?)",
                             (claimflow.ROLE,)).fetchone()[0] >= cap

        def seq(lid):
            return c.execute("SELECT seq FROM loops WHERE id=?", (lid,)).fetchone()[0] or 0
        out, skip = {}, set()
        if heavy_limit is None:
            tick_guard(c, "places", heavy.clear_heavy)
        else:
            plan = tick_guard(c, "places", heavy.heavy_due, stop_new, cap, default=None)
            if plan is not None:
                skip = {lid for lid, _, _ in plan[0]} | set(plan[1])
                starts += heavy.heavy_pass(c, prof, meas, starts, max_starts, *plan, out)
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
            loop_guard(c, lid, start_mod.loop_admitted_start, prof, meas, starts, out, light)
            starts += seq(lid) != before
            if out.get("refused"):
                break
        for cid in [] if stop_new or restored is not None or out.get("refused") else tick_guard(
                c, "claims", claimflow.verify_due, default=[]):
            if full():
                break
            ok, reason = tick_guard(c, "admission", start_mod.admit_unit, prof, meas, starts, default=ADMISSION_ERROR)
            if not ok:
                out["refused"] = reason
                break
            starts += bool(tick_guard(c, "claims", claimflow.verify_start, cid, prof, default=False))
        for lid in [] if queue.holding() or stop_new or out.get("refused") else queued_loops(c):
            if full():
                break
            if lid in skip:
                continue
            blocked = c.execute("SELECT job, n FROM loops WHERE id=?", (lid,)).fetchone()
            if blocked and start_waits(c, blocked["job"], blocked["n"]):
                continue
            before = seq(lid)
            if light:
                loop_guard(c, lid, heavy.light_queued, prof, meas, starts, out)
                starts += seq(lid) != before
                if out.get("refused"):
                    break
                continue
            ok, reason = tick_guard(c, "admission", start_mod.admit_unit, prof, meas, starts, default=ADMISSION_ERROR)
            if not ok:
                out["refused"] = reason
                break
            loop_guard(c, lid, loop_promote)
            loop_guard(c, lid, launch.loop_start_next, prof)
            starts += seq(lid) != before
        if starts < max_starts and not out.get("refused"):
            checking = recheck.open_unit(c)
            recheck.start(c, prof, meas, starts)
            starts += not checking and recheck.open_unit(c) is not None
        loose.tick_end(c, prof, meas, starts, out.get("refused"))
        refused(c, prof, out.get("refused"))
    finally:
        with contextlib.suppress(sqlite3.Error):
            tell(c, since)
        c.close()


def trial_leftovers(c):
    """B4: remove what killed steps and `ork land` runs left under STATE/trial/, but never L<id>, alone or with one
    lower case letter after it (the named trials of a step), while loop L<id> has an open unit (units outlive the
    runner), nor Rp while a recheck unit is open, nor p<pid>-* while process pid lives. It leaves git alone. A removed
    worktree's git registration is pruned by a later prune in that repo, unless git still holds it locked: that lock is
    removed for L<id>, L<id> with a letter and Rp by the next trial of the same name (step.start.drop_trial), and for
    p<pid>-* by a later in_fresh_worktree in that repo, once process pid no longer lives. Returns the names of those
    that are no longer on the disk."""
    root = os.path.join(os.path.abspath(core.STATE), "trial")
    names, gone = [], []
    with contextlib.suppress(OSError):
        names = sorted(os.listdir(root))
    for name in names:
        m = re.fullmatch(r"L([0-9]+)[a-z]?", name)
        if m and c.execute("SELECT 1 FROM loop_units WHERE loop=? AND outcome IS NULL", (int(m.group(1)),)).fetchone():
            continue
        if name == "Rp" and recheck.open_unit(c):
            continue
        m = re.match(r"p([0-9]+)-", name)
        if m and core.process_lives(int(m.group(1))):
            continue
        path = os.path.join(root, name)
        trial_step._unlock_folders(path)
        with contextlib.suppress(RecursionError):
            shutil.rmtree(path, ignore_errors=True)
        try:
            os.lstat(path)
        except FileNotFoundError:
            gone.append(name)
        except OSError:
            continue
    return gone


def cmd_loop_start(a):
    """Q1: start a loop now, ahead of every queued loop (its start step comes before any queued loop's)."""
    start = loop_sets(a.set, "S")
    with core.locked():
        c = schema.db()
        waiting = deps_waiting(c, a.job, a.n)
        if waiting:
            raise Refused(f"{a.job} T{a.n} comes after {', '.join(f'T{d}' for d in waiting)}, not merged yet")
        entry_gate(c, a.job, a.n, start)
        lid, _ = loop_create(c, a.job, a.n, start, "running")
        loop_begin(c, lid)
        c.commit()
        job = core.get_job(c, a.job)
    print(f"L{lid}", flush=True)
    queue.tell_busy(job)


LOOP_TRANSIENT_TICKS = 3
