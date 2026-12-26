"""Which built promise the runner checks next: starts and collects its unit (#432).

One unit at a time, a loop_units row without a loop (role recheck). What it checks is in item.json in its folder."""
import json
import os
import shutil
import sys

from . import places, post, queue, start as start_mod, store, tick
from .admission import step_peak
from ..plan import recheck as rule
from ..round import collect as collect_mod
from ..state import core, integrity
from ..state.config import loop_config
from ..step import steps
from ..step.recheck import ITEM


UNIT_LIMIT_MIN = 60
AWAY_S = 600
idle = None


def open_unit(c):
    return c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND role=? AND outcome IS NULL", (places.RECHECK,)).fetchone()


def away_path():
    return os.path.join(core.STATE, "loops", "recheck-away.json")


def away():
    """{repository: time} of the repositories whose origin gave no answer in the last AWAY_S seconds."""
    try:
        with open(away_path()) as f:
            found = json.load(f)
        return {repo: at for repo, at in found.items() if 0 <= store.loop_clock() - at < AWAY_S}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def item_of(u):
    return collect_mod.loop_json(store.loop_read(u["dir"], ITEM) or "") or {}


def collect(c, prof):
    if open_unit(c):
        tick.tick_guard(c, "recheck", collect_unit, prof)


def collect_unit(c, prof):
    """Collect the open unit: write what it found. Run under core.locked(). A unit that is lost once (the machine went
    down) leaves its promise due; lost twice in a row, or timed out or failed, its promise cannot be checked."""
    u = open_unit(c)
    if u is None:
        return
    D, rc = u["dir"], (store.loop_read(u["dir"], "rc") or "").strip()
    outcome, err = steps.unit_outcome(D, rc, True) if rc else collect_mod.loop_unit_gone(u, prof) or (None, None)
    if outcome is None:
        return
    c.execute("UPDATE loop_units SET outcome=?, ended=?, peak_bytes=?, error=? WHERE id=?",
              (outcome, store.loop_ts(store.loop_clock()), step_peak(D) or None, err, u["id"]))
    old = c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND role=? AND id<? ORDER BY id DESC",
                    (places.RECHECK, u["id"])).fetchall()
    item, found = item_of(u), collect_mod.loop_json(store.loop_read(D, "out.json") or "") or {}
    again = old and old[0]["outcome"] == "lost" and item_of(old[0]).get("promise") == item.get("promise")
    if outcome == "ok" and found.get("event") == "away":
        with open(away_path(), "w") as f:
            json.dump(dict(away(), **{item["repo"]: store.loop_clock()}), f)
        print(f"recheck: {item['promise']}: {found.get('detail')}", file=sys.stderr)
    elif item and (outcome != "lost" or again):
        result = found["result"] if outcome == "ok" else unclear(item, err)
        tell(c, item, result, rule.store(c, item, result))
    for r in old:
        shutil.rmtree(r["dir"], ignore_errors=True)
        c.execute("DELETE FROM loop_units WHERE id=?", (r["id"],))


def tell(c, item, result, change):
    """One notify row per repository and checked commit for broken promises, and one per repository and merge for
    promises that begin to be unclear: a broken SETUP or a lost network makes many of them unclear at once."""
    row = result["row"]
    if change == "promise-broken":
        mark, reason = [item["repo"], row["sha"]], f"{item['promise']} {result['range']}; see ork spec gaps"
    elif change == "promise-unclear":
        at = f" at {row['sha'][:12]}" if row["sha"] else ""
        mark, reason = [item["repo"], row["merge"]], f"{item['promise']} cannot be checked{at}: {row['why']}"
    else:
        return
    if not any(json.loads(p).get("recheck") == mark for (p,) in c.execute("SELECT payload FROM outbox WHERE kind='notify'")):
        post.outbox_add(c, "notify", None, {"reason": f"{change}: {reason}", "recheck": mark})


def unclear(item, err):
    """The result of a check whose unit gave none; a broken promise stays broken."""
    row = dict({"sha": "", "good": "", "word": "unclear", "broken": ""}, **item["row"])
    row.update(merge=item["newest"], why="")
    if row["word"] != "broken":
        row.update(sha="", word="unclear", why=f"its unit gave no result: {rule.spec.one_line(err or '')}")
    return {"row": row, "flaky": False, "range": ""}


def start(c, prof, meas, starts):
    """Start the check of the due promise that was checked longest ago, when no loop wants a place. The due promises are
    looked for without the lock, and not again while ork.db has no new event since a look that found none."""
    global idle
    now = core.STATE, c.execute("SELECT MAX(rowid) FROM events").fetchone()[0]
    if now == idle or open_unit(c):
        return
    try:
        due = [x for x in rule.candidates(c) if x["due"]]
    except Exception as e:
        integrity.stop_if_damaged(e)
        print(f"recheck: {type(e).__name__}: {e}", file=sys.stderr)
        return
    if not due:
        idle = now
        return
    gone = away()
    item = next((x for x in due if x["repo"] not in gone), None)
    if item:
        tick.tick_guard(c, "recheck", start_unit, prof, meas, starts, item)


def start_unit(c, prof, meas, starts, item):
    """Start the unit, or nothing: a refusal changes no loop. Run under core.locked()."""
    if open_unit(c) or queue.draining() or c.execute("SELECT 1 FROM loops WHERE heavy_since IS NOT NULL").fetchone():
        return
    try:
        if places.holder(c, prof) or not start_mod.admit_unit(c, prof, meas, starts)[0]:
            return
    except places.Unknown:
        return
    cfg = {k: v for k, (v, _level) in loop_config(c, item["job"], item["n"]).items()}
    cfg.update({k: v["value"] for k, v in store.job_values(core.get_job(c, item["job"])).items()})
    item = dict(rule.begin(c, item), cfg=cfg)
    seq = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM loop_units WHERE loop IS NULL AND role=?",
                    (places.RECHECK,)).fetchone()[0]

    def record(D, unit):
        with open(os.path.join(D, ITEM), "w") as f:
            json.dump(item, f)
        loose_row(c, seq, places.RECHECK, unit, D)
    steps.unit_launch(dict(cfg, **{"loop.step_timeout_min": str(UNIT_LIMIT_MIN)}), None, seq, places.RECHECK, record)


def loose_row(c, seq, role, unit, D):
    """The row of a unit that belongs to no loop."""
    c.execute("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started, runner_build)"
              " VALUES(NULL,?,'step',?,?,?,?,?)",
              (seq, role, unit, D, store.loop_ts(store.loop_clock()), core.runner_build()))
    c.commit()
