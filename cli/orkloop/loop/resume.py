"""ork loop: a loop that parked because the machine, the network or the provider failed resumes by itself (#119),
at most MAX times in its life, with one event and one notification each time. Every other park waits for a person.
The resume changes no limit: a loop that is at one parks again. When nothing else runs, probe starts the unit that shows
whether systemd works again, so the length of an outage does not matter. A start or sync step that could not reach the
git server of a job with landing pr or gitea counts apart (used), and its loop waits until that server has answered a
question of a post step (ask). Each question is one event: remote-answered or remote-silent, with the time before it."""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from . import post, queue, store
from ..state import core
from ..step import pullrequest
from .phase import loop_transition


MAX = 5
PROBE_S = 1800
ASK_S = 1800
ASK_LIMIT_S = 60
CUT_PARK = " after failed-twice: "
STEP_OK = re.compile(r"u\d+ step (start|sync) ok\b")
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


def has_remote(c, loop):
    return core.get_job(c, loop["job"])["landing"] in ("pr", "gitea")


def used(c, loop):
    """The number of automatic resumes that count for the park of the loop. All of them in a job that lands locally. Else a
    failed-twice park counts those after such a park since the last start or sync step that ended ok, and any other park
    counts the rest."""
    rows = [(r["kind"], r["detail"] or "") for r in c.execute(
        "SELECT kind, detail FROM events WHERE ref=? AND kind IN ('auto-resumed', 'unit-end') ORDER BY rowid",
        (f"L{loop['id']}",))]
    if not has_remote(c, loop):
        return sum(kind == "auto-resumed" for kind, _ in rows)
    if loop["park_reason"] != "failed-twice":
        return sum(kind == "auto-resumed" and CUT_PARK not in detail for kind, detail in rows)
    ok = max((i for i, (kind, detail) in enumerate(rows) if kind == "unit-end" and STEP_OK.match(detail)), default=-1)
    return sum(kind == "auto-resumed" and CUT_PARK in detail for kind, detail in rows[ok + 1:])


def waited(c, loop):
    """(used, since, id of the loop's last unit) when the parked loop has waited long enough to resume, else None. since is
    the epoch the wait counts from: the end of the loop's last unit, or for loop-error the park itself when that is
    later. The error of the last
    unit is its whole err.log, else the row's: the last 3 lines that the row keeps are only advice when git speaks
    ssh (#198). Writes nothing."""
    if loop["state"] != "parked" or queue.holding():
        return None
    lid, ref = loop["id"], f"L{loop['id']}"
    last = c.execute("SELECT * FROM loop_units WHERE loop=? AND outcome IS NOT 'ended' ORDER BY seq DESC LIMIT 1",
                     (lid,)).fetchone()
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
    count = used(c, loop)
    wait = wait_s(reason, last["role"], error, count)
    if wait is None or store.loop_clock() - since < wait:
        return None
    return count, since, last["id"]


def proven(c, since, unit):
    """Whether a unit of any loop, or a post step, that began at or after since and after that unit ended ok: systemd
    starts units again."""
    return c.execute("SELECT 1 FROM loop_units WHERE id>? AND started>=? AND outcome='ok'",
                     (unit, store.loop_ts(since))).fetchone() is not None


def remote(c, loop):
    """(repository, base) whose server must answer before a loop that waited gives a time for resumes, else None."""
    job = core.get_job(c, loop["job"])
    return (job["repo"], job["base"]) if loop["park_reason"] == "failed-twice" and has_remote(c, loop) else None


def answered(c, key, since):
    """Whether the server answered a question about key that began after since, the end of the loop's last unit."""
    return c.execute("SELECT 1 FROM events WHERE ref=? AND kind='remote-answered' AND detail>?",
                     (ask_ref(key), store.loop_ts(since))).fetchone() is not None


def ask_ref(key):
    return f"remote {key[1]} {key[0]}"


def ready(c, loop):
    """(used, since) of waited when the parked loop is to resume now, else None. Writes nothing."""
    found = waited(c, loop)
    if found is None:
        return None
    key = remote(c, loop)
    return found[:2] if (answered(c, key, found[1]) if key else proven(c, *found[1:])) else None


def held(c):
    """({(repository, base): whether it may be asked now}, whether another loop waits for proven) of the parked loops that
    waited long enough. One question in ASK_S for each key; a time after now comes from a clock that was set back."""
    keys, unproven = {}, False
    for loop in c.execute("SELECT * FROM loops WHERE state='parked' ORDER BY id").fetchall():
        if not waited(c, loop) or ready(c, loop):
            continue
        key = remote(c, loop)
        if key is None:
            unproven = True
        elif key not in keys:
            last = c.execute("SELECT detail FROM events WHERE ref=? AND kind IN ('remote-answered', 'remote-silent')"
                             " ORDER BY rowid DESC LIMIT 1", (ask_ref(key),)).fetchone()
            keys[key] = last is None or not 0 <= store.loop_clock() - store.loop_epoch(last["detail"]) < ASK_S
    return keys, unproven


def answers(key):
    """Whether the server of repository key[0] answers. It brings no object and moves no ref, as a fetch would."""
    return core.sh(["git", "-C", key[0], "ls-remote", "origin", f"refs/heads/{key[1]}"], check=False,
                   limit=ASK_LIMIT_S)[0] == 0


def ask(c):
    """The post step's hook: ask each server that a parked loop waits for, all at once and without a lock, and note the
    time before the question, because an answer proves nothing about later. A step that is killed here notes nothing."""
    keys = [key for key, due_now in held(c)[0].items() if due_now]
    if not keys:
        return []
    at = store.loop_ts(store.loop_clock())
    with ThreadPoolExecutor(len(keys)) as pool:
        found = [(key, "answered" if ok else "silent") for key, ok in zip(keys, pool.map(answers, keys))]
    with core.locked():
        for key, how in found:
            core.event(c, None, ask_ref(key), f"remote-{how}", at)
        c.commit()
    return [f"{ask_ref(key)} {how}" for key, how in found]


post.SENT_HOOKS.append(ask)


def asked_alone(c):
    """The start of the last post step that was handed no row, "" when there is none."""
    last = c.execute("SELECT detail FROM events WHERE ref='post' AND kind='unit-start' AND detail LIKE '%: outbox -'"
                     " ORDER BY rowid DESC LIMIT 1").fetchone()
    row = last and c.execute("SELECT started FROM loop_units WHERE loop IS NULL AND role='post' AND seq=?",
                             (int(last["detail"].split()[0][1:]),)).fetchone()
    return row["started"] if row else ""


def probe(c, prof):
    """Start a post step without a row when a parked loop waits for nothing but an answer of its server that may be asked
    now, or for nothing but proven and no post step began in the last PROBE_S; at most one without a row in PROBE_S.
    Without a pending outbox row nothing else starts a unit; a resume as the try would use up one of the loop's MAX. While
    a question is not due yet, proven waits too: the step that asks it shows the same."""
    if post.post_open(c):
        return
    late = store.loop_ts(store.loop_clock() - PROBE_S)
    keys, unproven = held(c)
    if keys:
        start = any(keys.values()) and asked_alone(c) <= late
    else:
        start = unproven and not c.execute("SELECT 1 FROM loop_units WHERE loop IS NULL AND role='post' AND started>?",
                                           (late,)).fetchone()
    if start:
        post.post_launch(c, [])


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
    count, since = found
    cfg = store.loop_cfg(c, loop)
    store.loop_apply(c, loop, loop_transition(store.loop_state(c, loop, cfg), "resume", cfg))
    detail = (f"in {loop['phase']} after {loop['park_reason']}: {count + 1} of {MAX},"
              f" waited {(store.loop_clock() - since) // 60} min")
    core.event(c, loop["job"], f"L{lid}", "auto-resumed", detail)
    post.outbox_add(c, "notify", lid, {"loop": lid, "reason": "auto-resumed",
                                       "text": f"L{lid} {loop['job']} T{loop['n']} resumed by itself {detail}"})
