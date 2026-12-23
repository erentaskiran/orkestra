"""What follows a step that ended."""
import os

from . import start, steps
from ..loop import store, systemd
from ..round import collect, launch
from ..state import core
from ..loop.admission import step_peak
from ..loop.phase import loop_transition


STEP_PARKS = ("git-tamper", "secret-in-diff", "readonly-violation", "worktree-missing")


def red_refused(u):
    """A redcheck step that refused red's result (REFUSED, exit 3: T3, T4, T10). Re-running the step would refuse
    the same result, so it is not retried: step_after makes the red round invalid and red runs again."""
    return (u["kind"] == "step" and u["role"] == "redcheck" and u["outcome"] == "failed"
            and (store.loop_read(u["dir"], "rc") or "").strip() == "3")


def step_after(c, lid, u, outcome, result):
    """Advance the loop with a collected step: `pass` releases the round it follows (collect.loop_after);
    start's events and the parking verdicts go to the phase table; lost, timeout and failed are retried once,
    except a redcheck refusal (red_refused): the red round it checked becomes invalid with the refusal as its
    error, so red is retried once with the gap in its prompt (L4) and a second refusal parks invalid-twice."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop["state"] != "running":
        return
    detail = None
    if red_refused(u):
        rnd = start.held_round(c, u)
        refusal = core.tail(store.loop_read(u["dir"], "err.log") or "", 3)
        err = (f"the redcheck step u{u['seq']} refused this result: {refusal}\nReturn every test in tests[], those "
               "already committed included: the redcheck reads only the latest red result.")
        c.execute("UPDATE loop_units SET outcome='invalid', error=? WHERE id=?", (err, rnd["id"]))
        core.event(c, loop["job"], f"L{lid}", "invalid-result", f"u{rnd['seq']} red invalid: {core.tail(err, 3)}")
        collect.loop_after(c, lid, c.execute("SELECT * FROM loop_units WHERE id=?", (rnd["id"],)).fetchone(),
                         "invalid", None)
        return
    if outcome != "ok":
        chain, uid = [], u["id"]
        while uid:
            r = c.execute("SELECT outcome, retry_of FROM loop_units WHERE id=?", (uid,)).fetchone()
            chain.append(r["outcome"])
            uid = r["retry_of"]
        if chain.count(outcome) < 2:
            return
        ev = f"{outcome}-twice"
        detail = f"u{u['seq']} {u['role']}: {core.tail(u['error'] or '', 3)}"
    else:
        ev = result["event"]
        if ev == "pass":
            rnd = start.held_round(c, u)
            if u["role"] not in launch.round_steps(loop, rnd):
                return
            out = collect.loop_json(store.loop_read(rnd["dir"], "out.json") or "") or {}
            collect.loop_after(c, lid, rnd, rnd["outcome"], out.get("structured_output"))
            return
        if ev in STEP_PARKS:
            core.event(c, loop["job"], f"L{lid}", ev, f"u{u['seq']} {u['role']}: {result.get('detail') or ''}")
        if ev == "land-ci-missing":
            detail = result.get("detail")
    cfg = store.loop_cfg(c, loop)
    store.loop_apply(c, loop, loop_transition(store.loop_state(c, loop, cfg), ev, cfg), detail)


def step_collect_unit(c, lid, u, prof):
    """Collect one step unit (design §15): no rc -> collect.loop_unit_gone; rc 0 and a verdict in out.json -> ok;
    124/137 -> timeout; anything else -> failed. The recorded peak is max(D/peak, D/c<k>/peak) (design §7.4)."""
    D, rc, result = u["dir"], (store.loop_read(u["dir"], "rc") or "").strip(), None
    if not rc:
        gone = collect.loop_unit_gone(u, prof)
        if gone is None:
            return
        outcome, err = gone
        for k in range(1, 100):
            if not os.path.isdir(os.path.join(D, f"c{k}")):
                break
            systemd.loop_systemctl("stop", f"{u['unit']}-c{k}.scope")
    else:
        result = collect.loop_json(store.loop_read(D, "out.json") or "")
        outcome, err = steps.unit_outcome(D, rc, True)
    peak = step_peak(D)
    c.execute("UPDATE loop_units SET outcome=?, ended=?, peak_bytes=?, error=? WHERE id=?",
              (outcome, store.loop_ts(store.loop_clock()), peak or None, err or None, u["id"]))
    job = c.execute("SELECT job FROM loops WHERE id=?", (lid,)).fetchone()["job"]
    kind = {"lost": "unit-lost", "timeout": "timeout"}.get(outcome, "unit-end")
    verdict = f" {result['event']}" if outcome == "ok" else ""
    detail = (result or {}).get("detail") if outcome == "ok" else err
    core.event(c, job, f"L{lid}", kind, f"u{u['seq']} step {u['role']} {outcome}{verdict}"
               + (f": {core.tail(detail, 3)}" if detail else ""))
    step_after(c, lid, c.execute("SELECT * FROM loop_units WHERE id=?", (u["id"],)).fetchone(), outcome, result)
