"""ork loop: a loop that parked because the machine, the network or the provider failed resumes by itself (#119),
at most MAX times in its life, with one event and one notification each time. Every other park waits for a person.
The resume changes no limit: a loop that is at one parks again. When nothing else runs, probe starts the unit that shows
whether systemd works again, so the length of an outage does not matter."""
import json
import re

from . import post, queue, store
from ..state import core
from ..step import pullrequest
from .phase import loop_transition


MAX = 5
PROBE_S = 1800
WAIT_S = {"provider-wait-max": 3600, "lost-twice": 600, "loop-error": 600, "failed-twice": 600}
TRANSIENT = re.compile(r"TimeoutExpired: .*systemctl|OperationalError: .*(locked|busy)")


def wait_s(reason, role, error, used):
    """The seconds a loop parked with reason waits before it resumes by itself, or None when it waits for a person.
    role is that of the loop's last unit, error that unit's (for loop-error the park's own), used the number of
    automatic resumes the loop already had. Of the failed-twice parks only a start or sync step that could not reach
    the network counts: every other failure is a result."""
    if used >= MAX or reason not in WAIT_S:
        return None
    if reason == "loop-error" and not TRANSIENT.search(error or ""):
        return None
    if reason == "failed-twice" and (role not in ("start", "sync") or pullrequest._network(error or "") is None):
        return None
    return WAIT_S[reason] * 2 ** used


def waited(c, loop):
    """(used, since, id of the loop's last unit) when the parked loop has waited long enough to resume, else None. since is
    the epoch the wait counts from: the end of the loop's last unit, or for loop-error the park itself when that is
    later. The error of the last
    unit is its whole err.log, else the row's: the last 3 lines that the row keeps are only advice when git speaks
    ssh (#198). Writes nothing."""
    if loop["state"] != "parked" or queue.draining():
        return None
    lid, ref = loop["id"], f"L{loop['id']}"
    last = c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq DESC LIMIT 1", (lid,)).fetchone()
    if last is None or last["ended"] is None:
        return None
    pause = c.execute("SELECT kind FROM events WHERE ref=? AND kind IN ('paused', 'resumed') ORDER BY rowid DESC"
                      " LIMIT 1", (ref,)).fetchone()
    if pause is not None and pause["kind"] == "paused":
        return None
    reason, since = loop["park_reason"], store.loop_epoch(last["ended"])
    error = store.loop_read(last["dir"], "err.log") or last["error"]
    if reason == "loop-error":
        event = c.execute("SELECT detail FROM events WHERE ref=? AND kind='loop-error' ORDER BY rowid DESC LIMIT 1",
                          (ref,)).fetchone()
        park = c.execute("SELECT payload FROM outbox WHERE kind='notify' AND loop=? AND"
                         " json_extract(payload, '$.reason')='loop-error' ORDER BY id DESC LIMIT 1",
                         (lid,)).fetchone()
        if event is None or park is None:
            return None
        error, since = event["detail"], max(since, store.loop_epoch(json.loads(park["payload"])["at"]))
    used = c.execute("SELECT COUNT(*) FROM events WHERE ref=? AND kind='auto-resumed'", (ref,)).fetchone()[0]
    wait = wait_s(reason, last["role"], error, used)
    if wait is None or store.loop_clock() - since < wait:
        return None
    return used, since, last["id"]


def proven(c, since, unit):
    """Whether a unit of any loop, or a post step, that began at or after since and after that unit ended ok: systemd
    starts units again."""
    return c.execute("SELECT 1 FROM loop_units WHERE id>? AND started>=? AND outcome='ok'",
                     (unit, store.loop_ts(since))).fetchone() is not None


def ready(c, loop):
    """(used, since) of waited when the parked loop is to resume now, else None. Writes nothing."""
    found = waited(c, loop)
    return found[:2] if found and proven(c, *found[1:]) else None


def probe(c, prof):
    """Start a post step without a row when a parked loop waits for nothing but proven and no post step began in the last
    PROBE_S. The outbox gives up after 5 tries, so in a longer outage nothing else starts a unit; a resume as the try
    would use up one of the loop's MAX."""
    late = store.loop_ts(store.loop_clock() - PROBE_S)
    if post.post_open(c) or c.execute("SELECT 1 FROM loop_units WHERE loop IS NULL AND role='post' AND started>?",
                                      (late,)).fetchone():
        return
    for loop in c.execute("SELECT * FROM loops WHERE state='parked' ORDER BY id").fetchall():
        found = waited(c, loop)
        if found and not proven(c, *found[1:]):
            post.post_launch(c, [])
            return


def due(c):
    """The ids of the parked loops that are to resume now."""
    return [loop["id"] for loop in c.execute("SELECT * FROM loops WHERE state='parked' ORDER BY id").fetchall()
            if ready(c, loop)]


def run(c, lid):
    """Resume loop L<lid> in the phase it parked in, when it is still ready; the caller holds the state lock and
    commits."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    found = ready(c, loop)
    if found is None:
        return
    used, since = found
    cfg = store.loop_cfg(c, loop)
    store.loop_apply(c, loop, loop_transition(store.loop_state(c, loop, cfg), "resume", cfg))
    detail = (f"in {loop['phase']} after {loop['park_reason']}: {used + 1} of {MAX},"
              f" waited {(store.loop_clock() - since) // 60} min")
    core.event(c, loop["job"], f"L{lid}", "auto-resumed", detail)
    post.outbox_add(c, "notify", lid, {"loop": lid, "reason": "auto-resumed",
                                       "text": f"L{lid} {loop['job']} T{loop['n']} resumed by itself {detail}"})
