"""Which heavy step gets the next place."""
import sys

from . import places, queue, start, tick, waits
from ..claims import claimflow
from ..round import launch
from ..state import core
from .queue import loop_promote, queued_loops, start_waits
from .store import loop_cfg, loop_clock, loop_epoch, loop_ts


NO_ANSWER = "systemctl, which gives no answer"
WAITING_STATES = ("queued", "running", "waiting:admission")


def light_open(c):
    """The open units that count toward loop.parallel when places are limited: every open unit of a loop and every
    claim round, except the steps that run a suite. A loop with a broken config does not raise here."""
    return sum(not places.heavy_unit(c, u) for u in c.execute(
        "SELECT * FROM loop_units WHERE outcome IS NULL AND (loop IS NOT NULL OR role=?)",
        (claimflow.ROLE,)).fetchall())


def heavy_due(c, stop_new, cap):
    """(candidates, held): the candidates are (loop id, step kind, queued) for the loops that want a place now, the
    started loops whose due step runs a suite by rank and id, then, unless draining or stop_new, the queued loops
    in queue order that nothing keeps from their start (queue.start_waits) and whose start runs a suite; held is the
    ids of those queued loops while the open light units fill loop.parallel. A loop that raises here is left out, so
    that the light pass parks it alone."""
    started, queued, held = [], [], []
    for loop in c.execute("SELECT * FROM loops WHERE state IN ('running', 'waiting:admission') ORDER BY id"
                          ).fetchall():
        try:
            due = start.unit_due(c, loop)
            if due and due[0] == "step" and places.heavy(due[1], loop_cfg(c, loop)):
                started.append((places.RANK[due[1]], loop["id"], due[1]))
        except Exception:
            continue
    if not (queue.holding() or stop_new):
        filled = cap is not None and light_open(c) >= cap
        for lid in queued_loops(c):
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
            try:
                if start_waits(c, loop["job"], loop["n"]) or not places.heavy("start", loop_cfg(c, loop)):
                    continue
            except Exception:
                continue
            (held if filled else queued).append(lid)
    cands = [(lid, kind, False) for _, lid, kind in sorted(started)] + [(lid, "start", True) for lid in queued]
    return cands, held


def next_to_merge(c, loop):
    """The id of the loop whose merge would make a trial of loop's open PR useless now, else None (#344): another
    running loop with an open PR on the same repository and base whose trial runs, or has passed and its land step has
    not ended. Read from the units each time, so a park, a pause, a cancel, a lost trial or a land step that did not
    merge ends the wait. A trial before the PR is open waits for nobody: with loop.trial_suite=ci it takes seconds."""
    mine = c.execute("SELECT j.repo, j.base FROM jobs j JOIN attempts a ON a.job=j.id WHERE a.id=? AND a.state='pr_open'",
                     (loop["attempt"],)).fetchone()
    for (lid,) in c.execute("SELECT l.id FROM loops l JOIN jobs j ON j.id=l.job JOIN attempts a ON a.id=l.attempt"
                            " WHERE l.id!=? AND l.state='running' AND l.phase='land' AND a.state='pr_open'"
                            " AND j.repo=? AND j.base=? ORDER BY l.id", (loop["id"], *mine)).fetchall() if mine else ():
        last = [tuple(u) for u in c.execute("SELECT role, outcome FROM loop_units WHERE loop=? AND outcome IS NOT"
                                            " 'ended' ORDER BY seq DESC LIMIT 2", (lid,))]
        if last[:1] in ([("trial", None)], [("trial", "ok")]) or last == [("land", None), ("trial", "ok")]:
            return lid
    return None


def heavy_start(c, lid, prof, meas, starts, out, queued, res):
    """The heavy pass for one candidate, in one locked guard call: prune the entries, look for a place, then admission,
    promotion of a queued loop and the start, then end the turn. res gets "holder" when no place is free and
    "unknown" when systemctl gives no answer; out["refused"] is set on an admission refusal. A trial that another
    merge is about to make useless (next_to_merge) does not start, and the pass goes on with the next candidate."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if queued:
        if loop["state"] != "queued" or start_waits(c, loop["job"], loop["n"]) \
                or not places.heavy("start", loop_cfg(c, loop)):
            return
    else:
        due = start.unit_due(c, loop) if loop["state"] in ("running", "waiting:admission") else None
        if not due or due[0] != "step" or not places.heavy(due[1], loop_cfg(c, loop)):
            return
        ahead = next_to_merge(c, loop) if due[1] == "trial" else None
        if ahead:
            if loop["heavy_since"] is None:
                c.execute("UPDATE loops SET heavy_since=? WHERE id=?", (loop_ts(loop_clock()), lid))
                core.event(c, loop["job"], f"L{lid}", "heavy-wait", f"trial: waits for the merge of L{ahead}")
            return
    try:
        places.prune(c, prof)
        why = places.holder(c, prof)
    except places.Unknown:
        res["unknown"] = True
        return
    if why:
        res["holder"] = why
        return
    before = loop["seq"] or 0
    if queued:
        ok, reason = start.admit_unit(c, prof, meas, starts)
        if not ok:
            out["refused"] = reason
            return
        loop_promote(c, lid)
        launch.loop_start_next(c, lid, prof)
    else:
        start.loop_admitted_start(c, lid, prof, meas, starts, out)
    if (c.execute("SELECT seq FROM loops WHERE id=?", (lid,)).fetchone()[0] or 0) != before:
        places.end_turn()


def heavy_waits(c, prof, cands, held, why):
    """One transaction after the heavy pass: clear heavy_since on every loop that is neither candidate nor held; when
    why is set (the pass ended for want of a place or by Unknown) every candidate without an open unit waits: its
    heavy_since is set with one heavy-wait event, or else the wait-long notice is checked. A loop in
    waiting:admission goes back to running and keeps the fields of a merge wait only."""
    keep = {lid for lid, _, _ in cands} | set(held)
    for (lid,) in c.execute("SELECT id FROM loops WHERE heavy_since IS NOT NULL").fetchall():
        if lid not in keep:
            c.execute("UPDATE loops SET heavy_since=NULL WHERE id=?", (lid,))
    for lid, kind, _ in cands if why else ():
        loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        if loop["state"] not in WAITING_STATES or c.execute(
                "SELECT 1 FROM loop_units WHERE loop=? AND outcome IS NULL", (lid,)).fetchone():
            continue
        if loop["state"] == "waiting:admission":
            keeps = "" if loop["wait_kind"] == "merge" else ", wait_since=NULL, wait_kind=NULL"
            c.execute(f"UPDATE loops SET state='running'{keeps}, updated=? WHERE id=?", (core.now(), lid))
        if loop["heavy_since"] is None:
            c.execute("UPDATE loops SET heavy_since=? WHERE id=?", (loop_ts(loop_clock()), lid))
            core.event(c, loop["job"], f"L{lid}", "heavy-wait", f"{kind}: waits for {why}")
        else:
            waits.wait_long(c, loop, "heavy", loop_epoch(loop["heavy_since"]), prof)


def cap_holder(c, prof):
    """The holder that keeps the remaining candidates waiting after the start cap ended the heavy pass, or None
    while a place is free."""
    try:
        return places.holder(c, prof)
    except places.Unknown:
        return NO_ANSWER


def heavy_pass(c, prof, meas, starts, max_starts, cands, held, out):
    """Design of #341: each candidate once, nearest to the merge first, while the start cap allows. No place or no
    answer from systemctl ends the pass, and so does an admission refusal. Returns the starts of the pass."""
    why, done = None, 0
    for lid, kind, queued in cands:
        if starts + done >= max_starts:
            why = tick.tick_guard(c, "places", cap_holder, prof)
            break
        before = c.execute("SELECT seq FROM loops WHERE id=?", (lid,)).fetchone()[0] or 0
        res = {}
        tick.loop_guard(c, lid, heavy_start, prof, meas, starts + done, out, queued, res)
        done += (c.execute("SELECT seq FROM loops WHERE id=?", (lid,)).fetchone()[0] or 0) != before
        if res.get("unknown"):
            print("places: systemctl gives no answer; no heavy step starts this tick", file=sys.stderr)
            why = NO_ANSWER
            break
        if res.get("holder"):
            why = res["holder"]
            break
        if out.get("refused"):
            break
    tick.tick_guard(c, "places", heavy_waits, prof, cands, held, why)
    return done


def clear_heavy(c):
    c.execute("UPDATE loops SET heavy_since=NULL WHERE heavy_since IS NOT NULL")


def light_queued(c, lid, prof, meas, starts, out):
    """The light pass for one queued loop (a tick with a heavy limit), in one locked guard call: a start that runs a
    suite is left to the heavy pass; a config that cannot be read raises."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if not loop or loop["state"] != "queued" or places.heavy("start", loop_cfg(c, loop)):
        return
    ok, reason = start.admit_unit(c, prof, meas, starts)
    if not ok:
        out["refused"] = reason
        return
    loop_promote(c, lid)
    launch.loop_start_next(c, lid, prof)
