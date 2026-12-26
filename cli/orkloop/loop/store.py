"""The loop row and its frozen config: read, apply an event, park; unit clock."""
import calendar
import json
import os
import re
import time
from datetime import datetime, timezone

from . import issue, post
from ..claims import claims
from ..round import inputs
from ..state import core
from ..state.config import LOOP_KEYS


LOOP_TS = "%Y-%m-%dT%H:%M:%SZ"
WHY_CHARS = 600
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def loop_clock():
    """Epoch seconds for unit timestamps (design §4): ORK_CLOCK (a file holding epoch seconds, or the number
    itself), else the real time."""
    v = os.environ.get("ORK_CLOCK")
    if v:
        try:
            if os.path.isfile(v):
                with open(v) as f:
                    return int(float(f.read().strip()))
            return int(float(v))
        except ValueError:
            pass
    return int(time.time())


def loop_ts(t):
    return time.strftime(LOOP_TS, time.gmtime(t))


def loop_epoch(ts):
    return calendar.timegm(time.strptime(ts, LOOP_TS))


STORED_TIME = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})(?: ([0-9]{2}):([0-9]{2})|T([0-9]{2}):([0-9]{2}):([0-9]{2})Z)")


def epoch(ts):
    """Epoch seconds of a stored time, local `YYYY-MM-DD HH:MM` or UTC `YYYY-MM-DDTHH:MM:SSZ`; None when it cannot be
    read."""
    m = STORED_TIME.fullmatch(ts) if isinstance(ts, str) else None
    if not m:
        return None
    y, mo, d, h, mi, uh, um, us = m.groups()
    try:
        if h is not None:
            return int(datetime(int(y), int(mo), int(d), int(h), int(mi)).timestamp())
        return int(datetime(int(y), int(mo), int(d), int(uh), int(um), int(us), tzinfo=timezone.utc).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def since(updated, ends):
    """The later of loops.updated and the newest of ends (the stored ends of the loop's units) in epoch seconds; None
    when none can be read."""
    return max((t for t in map(epoch, (updated, *ends)) if t is not None), default=None)


def has_moved(c, loop, seen):
    """Whether seen is no longer the `since` that ork snapshot gives for the loop."""
    ends = [u["ended"] for u in c.execute("SELECT ended FROM loop_units WHERE loop=?", (loop["id"],))]
    return seen != since(loop["updated"], ends)


def loop_sess():
    return os.path.expanduser(os.environ.get("ORK_SESSIONS", "~/.local/share/orkestra-sessions"))


def loop_read(d, name):
    try:
        with open(os.path.join(d, name), errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return None


def loop_profile(c):
    return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM config")}


def loop_live(prof, key):
    return prof.get(key, LOOP_KEYS[key][0])


JOB_KEYS = {"job.suite": "SUITE", "job.setup": "SETUP"}
JOB_STORED = "the job's SUITE and SETUP stored: the loop had none"
CORRUPT_CONFIG = (TypeError, ValueError, KeyError, AttributeError)


def job_values(job, level="J"):
    """The job's SUITE and SETUP as entries of a loop's frozen config (#368); an unset one is ""."""
    return {"job.suite": {"value": job["suite"] or "", "level": level},
            "job.setup": {"value": job["setup"] or "", "level": level}}


def job_stored(config):
    """Whether a loop's frozen config holds the SUITE and SETUP (a loop of an older ork has none)."""
    return all(key in config for key in JOB_KEYS)


def take_command(loop):
    """The command that gives the loop the job's SUITE and SETUP, as a hint names it (#415)."""
    return f"ork loop resume L{loop['id']} --take-job-suite" + (
        ", which also resumes the loop" if loop["state"] in ("paused", "parked") else "")


def store_job(c, loop):
    """Store the job's SUITE and SETUP in the loop's config when it has none (#368). The caller holds the state lock
    and commits."""
    config = json.loads(c.execute("SELECT config FROM loops WHERE id=?", (loop["id"],)).fetchone()[0])
    if not job_stored(config):
        config.update(job_values(core.get_job(c, loop["job"])))
        c.execute("UPDATE loops SET config=? WHERE id=?", (json.dumps(config), loop["id"]))
        core.event(c, loop["job"], f"L{loop['id']}", "loop-config", JOB_STORED)


def store_job_all(c, job):
    """store_job for every loop of the job that is not done or cancelled, before the job's values change (#415). A
    loop whose config loop_cfg cannot read stays as it is. The caller holds the state lock and commits."""
    for loop in c.execute("SELECT * FROM loops WHERE job=? AND state NOT IN ('done','cancelled') ORDER BY id",
                          (job,)).fetchall():
        try:
            loop_cfg(c, loop)
        except CORRUPT_CONFIG:
            continue
        store_job(c, loop)


def loop_pin(c, loop):
    """The loops row, with the job's SUITE and SETUP stored in its config now when it had none (#368)."""
    if job_stored(json.loads(loop["config"])):
        return loop
    with core.locked():
        store_job(c, loop)
        c.commit()
    return c.execute("SELECT * FROM loops WHERE id=?", (loop["id"],)).fetchone()


def loop_cfg(c, loop):
    """The loop's configuration frozen at start (C3), with the live keys of design §13 read now: key -> value.
    A loop without a stored SUITE and SETUP gets the job's (#368). A corrupt config column raises (Q8 parks that
    loop)."""
    config = json.loads(loop["config"])
    if not job_stored(config):
        config.update(job_values(core.get_job(c, loop["job"])))
    cfg = {k: v["value"] for k, v in config.items()}
    prof = loop_profile(c)
    cfg.update({k: prof.get(k, row[0]) for k, row in LOOP_KEYS.items() if row[2]})
    return cfg


READY = "merge-ready"
REMINDED = "merge-reminded"


def person_merges(cfg):
    """Whether a person merges the pull request (loop.merge_by). A loop of an older ork has no such key."""
    return cfg.get("loop.merge_by") == "person"


def person_attempt(c, aid):
    """Whether the newest loop of attempt aid that is not done or cancelled leaves the merge to a person."""
    loop = c.execute("SELECT * FROM loops WHERE attempt=? AND state NOT IN ('done','cancelled') ORDER BY id DESC"
                     " LIMIT 1", (aid,)).fetchone()
    if not loop:
        return False
    try:
        return person_merges(loop_cfg(c, loop))
    except CORRUPT_CONFIG:
        return False


def ready_mark(c, loop):
    """`PR #<n> <head>` of the loop's attempt, which names what became ready, or None without a pull request."""
    at = c.execute("SELECT pr, head FROM attempts WHERE id=?", (loop["attempt"],)).fetchone()
    return f"PR #{at['pr']} {at['head']}" if at and at["pr"] else None


def ready_since(c, loop):
    """Epoch seconds at which the loop's pull request became ready for a person to merge, None while it is not."""
    mark = ready_mark(c, loop)
    row = mark and c.execute("SELECT detail FROM events WHERE ref=? AND kind=? AND detail LIKE ? ORDER BY rowid DESC"
                             " LIMIT 1", (f"L{loop['id']}", READY, mark + " %")).fetchone()
    return loop_epoch(row["detail"].split()[-1]) if row else None


def reminded(c, loop):
    """Whether the loop has sent the one reminder for its ready pull request."""
    return c.execute("SELECT 1 FROM events WHERE ref=? AND kind=? AND detail=?",
                     (f"L{loop['id']}", REMINDED, ready_mark(c, loop))).fetchone() is not None


def loop_tdd(cfg, baseline=None):
    """loop.tdd as a bool. auto: on when the start step recorded a baseline, i.e. loop.suite_junit_cmd is set
    and gave a JUnit report on the base (T1); a caller that passes no baseline gets whether the suite is set."""
    v = cfg["loop.tdd"]
    if v != "auto":
        return v == "on"
    return cfg["loop.suite_junit_cmd"] not in ("", "unset") if baseline is None else baseline


def loop_state(c, loop, cfg):
    """The loops row as the dict loop_transition takes. from_land: its review leads back to land (inputs.from_land). brief:
    a loop of ork issue, unless an older ork made it without loop.brief.model; challenge: the same with loop.challenge.model.
    challenges counts its accepted challenge rounds, carried holds their open findings (inputs.open_findings). Its way is one-way: once a phase after challenge ran, start, brief and
    challenge no longer count as reached, because the worktree may hold the fix."""
    d = dict(loop)
    phases = [r["phase"] for r in c.execute("SELECT phase FROM loop_units WHERE loop=? ORDER BY seq", (loop["id"],))]
    d["brief"] = "loop.brief.model" in cfg and issue.run_of(c, loop["job"], loop["n"]) is not None
    d["challenge"] = d["brief"] and "loop.challenge.model" in cfg
    d["challenges"] = c.execute("SELECT COUNT(*) FROM loop_units WHERE loop=? AND role='challenge' AND outcome='ok'",
                                (loop["id"],)).fetchone()[0]
    d["carried"] = inputs.open_findings(c, loop["id"])
    first, before = ["start", "contract"], ("start", "brief", "challenge")
    if d["brief"]:
        later = [p for p in phases if p not in before]
        first, phases = ([], later) if later else (["start"], phases)
    d["reached"] = list(dict.fromkeys([*first, *phases, loop["phase"]]))
    d["open_blockers"] = json.loads(loop["open_blockers"] or "[]")
    d["syncs"] = c.execute("SELECT COUNT(*) FROM loop_units WHERE loop=? AND kind='step' AND role='sync' AND "
                           "outcome='ok'", (loop["id"],)).fetchone()[0]
    d["looks"] = len(inputs.looks(c, loop["id"]))
    d["from_land"] = inputs.from_land(c, loop)
    d["tdd"] = loop_tdd(cfg, c.execute("SELECT 1 FROM baseline WHERE loop=?", (loop["id"],)).fetchone() is not None)
    return d


def why_line(text, most=WHY_CHARS):
    """text for a person's eyes: one line of at most most characters without colours, control characters and secrets. An agent may have
    written it, and a NUL byte would keep notify.cmd from starting. A character that nobody sees is dropped, not turned into
    a space, so that it cannot hide a token by cutting it in two."""
    text = "".join(ch if ch.isprintable() else " " if ch.isspace() else "" for ch in ANSI.sub("", text or ""))
    text = claims.hide_tokens(" ".join(text.split()))
    return text if len(text) <= most else text[:most] + " ..."


def loop_apply(c, loop, new, detail=None):
    """Write a loop_transition result back to the loops row, with its phase and parked events. detail says why the
    loop parks: the parked event and the notification hold its why_line; park_reason itself stays the bare reason."""
    detail = why_line(detail)
    c.execute("UPDATE loops SET phase=?, state=?, blocked_rounds=?, judged_at_max=?, open_blockers=?, park_reason=?,"
              " updated=? WHERE id=?", (new["phase"], new["state"], new.get("blocked_rounds") or 0,
                                        new.get("judged_at_max") or 0, json.dumps(new["open_blockers"]),
                                        new.get("park_reason"), core.now(), loop["id"]))
    ref = f"L{loop['id']}"
    if new["phase"] != loop["phase"]:
        core.event(c, loop["job"], ref, "phase", f"{loop['phase']} -> {new['phase']}")
    if new.get("lessons_lost") and not c.execute("SELECT 1 FROM loop_units WHERE loop=? AND role='distill' AND outcome='ok'",
                                                 (loop["id"],)).fetchone():
        core.event(c, loop["job"], ref, "lessons-lost", f"{new['lessons_lost']}: {detail}" if detail else new["lessons_lost"])
    if new["state"] == "parked":
        end_merge_wait(c, loop["id"])
        c.execute("UPDATE loops SET heavy_since=NULL WHERE id=?", (loop["id"],))
    if new["state"] == "parked" and loop["state"] != "parked":
        reason = new.get("park_reason") or ""
        core.event(c, loop["job"], ref, "parked", f"{reason}: {detail}" if detail else reason)
    inputs.applied(c, loop, new, detail)


def end_merge_wait(c, lid):
    """End loop lid's merge wait (wait_since, wait_kind, backoff_s to NULL); any other wait is left as it is."""
    c.execute("UPDATE loops SET wait_since=NULL, wait_kind=NULL, backoff_s=NULL WHERE id=? AND wait_kind='merge'",
              (lid,))


def loop_park(c, lid, reason, detail):
    """Park a loop outside the phase table, needing no config: Q8's loop-error."""
    row = c.execute("SELECT job, n, state, park_reason FROM loops WHERE id=?", (lid,)).fetchone()
    job = row["job"]
    told = row["state"] == "parked" and row["park_reason"] == "loop-error"
    c.execute("UPDATE loops SET state='parked', park_reason=?, heavy_since=NULL, updated=? WHERE id=?",
              (reason, core.now(), lid))
    c.execute("DELETE FROM loop_queue WHERE job=? AND n=?", (job, row["n"]))
    end_merge_wait(c, lid)
    if reason == "loop-error":
        core.event(c, job, f"L{lid}", "loop-error", detail)
        if not told:
            last = why_line((detail.strip().splitlines() or [""])[-1])
            post.outbox_add(c, "notify", lid, {"loop": lid, "reason": reason, "at": loop_ts(loop_clock()),
                                                    "text": f"L{lid} {job} T{row['n']} parked: {reason}: {last}"})
    core.event(c, job, f"L{lid}", "parked", f"{reason}: {detail}")
