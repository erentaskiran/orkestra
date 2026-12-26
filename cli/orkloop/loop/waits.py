"""How long a loop waits for a merge, a provider, admission or the budget."""
import itertools
import os
import re

from . import admission, alive, provider, tick as tick_mod
from ..state import core
from .control import LIVE_STATES
from .listing import budget_today, merge_why, spend_day
from .phase import loop_transition
from .queue import frozen, refusal
from .store import loop_apply, loop_cfg, loop_clock, loop_epoch, loop_live, loop_state, loop_ts, ready_since, reminded
from .systemd import loop_systemctl
from ..round.collect import TOKEN_REFUSED


MERGE_BACKOFF_MAX = 60
READY_LOOK_S = 600
READY_LOOK_MIN_S = 300
OUTAGE_BACKOFF_MAX = 1800
OUTAGE_LONG_S = 3600
UNREACHED = re.compile(
    r"network: (?!.*\brpc failed\b).*("
    r"could not resolve host|temporary failure in name resolution|name or service not known|no such host"
    r"|failed to connect|error connecting to|connection refused|connection timed out|operation timed out|i/o timeout"
    r"|urlopen error timed out|gitea get \S+: timed out|no route to host|network is unreachable"
    r"|(http|returned error:) 50[234]\b|bad gateway|service unavailable|gateway timeout"
    r"|(?<!git push )gave no answer in)", re.I)


def charging(collect):
    """collect(c, lid, prof) followed, in the same transaction, by the day's spend for the rounds it collected
    (B1): the usage each one reported, or budget.round_usd for a lost, timed-out or ended round without a report."""
    def run(c, lid, prof):
        open_ = [r["id"] for r in c.execute("SELECT id FROM loop_units WHERE loop=? AND kind='round'"
                                            " AND outcome IS NULL", (lid,))]
        collect(c, lid, prof)
        for i in open_:
            u = c.execute("SELECT * FROM loop_units WHERE id=?", (i,)).fetchone()
            if u["outcome"] is None:
                continue
            usage = None if u["outcome"] in ("lost", "timeout", "ended") and not u["usd"] and not u["tokens"] else \
                {"usd": u["usd"], "tokens": u["tokens"]}
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
            usd, tokens = admission.charge(usage, frozen(loop) or {})
            c.execute("INSERT INTO spend(day, usd, tokens) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET"
                      " usd=COALESCE(usd, 0)+excluded.usd, tokens=COALESCE(tokens, 0)+excluded.tokens",
                      (spend_day(loop_clock()), usd, tokens))
    return run


def proc_root():
    return os.environ.get("ORK_PROC_ROOT", "/proc")


def slice_ensure(c, prof):
    """Design §15, B3: give admission.slice its MemoryMax and MemoryHigh when it has no MemoryMax, and keep its
    CPUWeight and optional CPU cap at admission.cpu_weight and admission.cpus. Nothing is set when `show` fails;
    a failed set-property does not hold back the other, and one error names every failed call."""
    name = loop_live(prof, "admission.slice")
    args = ["show", "-p", "MemoryMax", "-p", "CPUWeight", "-p", "CPUQuotaPerSecUSec", name]
    rc, out = loop_systemctl(*args)
    if rc:
        raise RuntimeError(f"systemctl --user {' '.join(args)} exit {rc}")
    shown = {}
    for line in out.splitlines():
        key, eq, value = line.partition("=")
        if eq:
            shown[key.strip()] = value.strip()
    calls = []
    if shown.get("MemoryMax", "") in ("", "infinity"):
        calls.append(admission.slice_limits(admission.read_meminfo(proc_root())["MemTotal"], prof))
    cpu = admission.slice_cpu(shown, prof)
    if cpu:
        calls.append(["set-property", name, *cpu])
    failed = []
    for call in calls:
        rc, _ = loop_systemctl(*call)
        if rc:
            failed.append(f"systemctl --user {' '.join(call)} exit {rc}")
    if failed:
        raise RuntimeError("; ".join(failed))


def wait_long(c, loop, kind, since, prof, why=""):
    """Q7, O3: a wait longer than notify.wait_hours notifies once (marked by its wait-long event). A wait for admission
    names the limit (queue.refusal), a merge wait the last step's detail (merge_why), any other the caller's why;
    without a loop it is the wait of the queued loops. The mark of a refused token differs: before #535 the
    notification of an outage could carry the time of the first refusal."""
    hours = float(loop_live(prof, "notify.wait_hours"))
    if loop_clock() - since <= hours * 3600:
        return
    lid, job = (loop["id"], loop["job"]) if loop else (None, None)
    ref, mark = f"L{lid}" if loop else "loops", f"{kind} wait since {loop_ts(since)}"
    if why.startswith(TOKEN_REFUSED):
        mark += " (token)"
    if c.execute("SELECT 1 FROM events WHERE ref=? AND kind='wait-long' AND detail=?", (ref, mark)).fetchone():
        return
    if kind == "admission" and refusal():
        why = refusal()[1]
    if kind == "merge":
        why = merge_why(c, lid)
    core.event(c, job, ref, "wait-long", mark)
    tick_mod.notify(c, lid, "wait-long", f"{ref} {kind} wait over {hours:g} h (since {loop_ts(since)})"
                    + (f": {why}" if why else ""))


def merge_steps(c, loop):
    """(started, whether it could not reach the server) of the ended land and trial steps of the loop's merge wait, newest
    first. The server is unreached only by the short list UNREACHED: any other network fault can last while the server is
    there, and a wait without an end would hide it. The error of a step that ended ok is the detail of its verdict."""
    since = loop["wait_since"]
    for u in c.execute("SELECT started, outcome, error FROM loop_units WHERE loop=? AND kind='step' AND role IN"
                       " ('land', 'trial') AND ended>=? AND outcome IS NOT 'ended' ORDER BY seq DESC", (loop["id"], since)):
        yield (loop_epoch(max(u["started"], since)),
               u["outcome"] == "ok" and UNREACHED.match(u["error"] or "") is not None)


def outage_since(c, loop):
    """The start of the first of the steps in a row up to the last one that could not reach the server, or None."""
    return min((at for at, _ in itertools.takewhile(lambda step: step[1], merge_steps(c, loop))), default=None)


def outage_s(c, loop):
    """The seconds of the loop's merge wait that its steps without a server and the waits after them took, up to the next
    step that reached it. Each is a difference of two alive.waited, so that a pause of the runner is left out once."""
    total, end = 0, None
    for away, run in itertools.groupby(merge_steps(c, loop), key=lambda step: step[1]):
        start = min(at for at, _ in run)
        if away:
            total += alive.waited(c, start) - (alive.waited(c, end) if end is not None else 0)
        end = start
    return total


def merge_expired(c, loop):
    """S1: past loop.merge_wait_max_h since the loop's wait_since the loop parks merge-wait-max (which ends the
    merge wait) and this returns True. The limit counts without the time in which the runner made no tick
    (alive.waited) and without the time in which the server could not be reached (outage_s); while the last step could
    not reach it, no wait ends."""
    cfg = loop_cfg(c, loop)
    over = alive.waited(c, loop_epoch(loop["wait_since"])) - float(cfg["loop.merge_wait_max_h"]) * 3600
    if over <= 0 or next(merge_steps(c, loop), (0, False))[1] or over <= outage_s(c, loop):
        return False
    loop_apply(c, loop, loop_transition(loop_state(c, loop, cfg), "merge-wait-max", cfg), merge_why(c, loop["id"]))
    return True


def ready_look_due(c, loop, prof, ready, ended):
    """Whether a ready pull request that waits for a person is looked at now: READY_LOOK_S after the last look ended.
    While the reminder is owed, a look is due at its time, at least READY_LOOK_MIN_S after the last one, and none starts
    in the READY_LOOK_MIN_S before it."""
    now, owed = loop_clock(), not reminded(c, loop)
    remind = ready + float(loop_live(prof, "notify.wait_hours")) * 3600
    if owed and remind - READY_LOOK_MIN_S < now < remind:
        return False
    return now >= ended + READY_LOOK_S or owed and ended < remind <= now and now >= ended + READY_LOOK_MIN_S


def merge_wait(c, loop, prof):
    """S1, Q7: waiting:merge. The merge wait starts at the first trial-due verdict of a land step, or else at the
    end of the land step that first reported merge-pending (wait_kind merge, backoff loop.tick_s), and runs on over
    the trial steps; any other verdict of a land step, every park and every resume end it. Past
    loop.merge_wait_max_h it parks; otherwise the loop runs again, so its land step is due (steps.step_due), once
    the backoff after the last land or trial step has passed, the next backoff doubled up to MERGE_BACKOFF_MAX, or up to
    OUTAGE_BACKOFF_MAX while the steps have not reached the server for OUTAGE_LONG_S. A ready pull request that waits
    for a person has no limit and no wait-long notification and is looked at as ready_look_due says."""
    lid, now = loop["id"], loop_clock()
    last = c.execute("SELECT ended FROM loop_units WHERE loop=? AND kind='step' AND role IN ('land', 'trial') AND"
                     " ended IS NOT NULL AND outcome IS NOT 'ended' ORDER BY seq DESC LIMIT 1", (lid,)).fetchone()
    ended = loop_epoch(last["ended"]) if last else now
    if loop["wait_kind"] != "merge":
        tick = int(float(loop_live(prof, "loop.tick_s")))
        c.execute("UPDATE loops SET wait_since=?, wait_kind='merge', backoff_s=? WHERE id=?",
                  (loop_ts(ended), tick, lid))
        core.event(c, loop["job"], f"L{lid}", "merge-wait", f"land step re-run after {tick} s")
        loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    ready = ready_since(c, loop)
    if ready is not None:
        if ready_look_due(c, loop, prof, ready, ended):
            c.execute("UPDATE loops SET state='running', updated=? WHERE id=?", (core.now(), lid))
        return
    if merge_expired(c, loop):
        return
    wait_long(c, loop, "merge", loop_epoch(loop["wait_since"]), prof)
    away = outage_since(c, loop)
    top = OUTAGE_BACKOFF_MAX if away is not None and ended - away >= OUTAGE_LONG_S else MERGE_BACKOFF_MAX
    backoff = min(loop["backoff_s"], top)
    if now >= ended + backoff:
        c.execute("UPDATE loops SET state='running', backoff_s=?, updated=? WHERE id=?",
                  (min(backoff * 2, top), core.now(), lid))


def loop_wait(c, lid, prof):
    """Design §15 waits for one loop. waiting:provider: parked past loop.provider_wait_max_h, else back to
    running (its next round starts through admission) once the backoff of 1, 2, 4 ... 60 min after its last
    provider-limit round has passed (B1, Q7). waiting:admission: the wait-long notification. waiting:merge:
    merge_wait. A running loop in phase land with a merge wait and no open unit (the trial step is due, or one
    just ended) is parked by merge_expired past the limit, else gets the wait-long notification."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    now = loop_clock()
    if loop["state"] == "waiting:merge":
        merge_wait(c, loop, prof)
        return
    if loop["wait_kind"] == "merge" and loop["state"] in ("running", "waiting:admission") \
            and ready_since(c, loop) is not None:
        return
    if loop["state"] == "running":
        if loop["phase"] == "land" and loop["wait_kind"] == "merge" and not merge_expired(c, loop):
            wait_long(c, loop, "merge", loop_epoch(loop["wait_since"]), prof)
        return
    if loop["state"] == "waiting:admission":
        try:
            since = loop_epoch(loop["wait_since"])
        except (TypeError, ValueError):
            since = now
            c.execute("UPDATE loops SET wait_since=? WHERE id=?", (loop_ts(now), lid))
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        merging = loop["wait_kind"] == "merge"
        if merging and merge_expired(c, loop):
            return
        wait_long(c, loop, "merge" if merging else "admission", since, prof)
        return
    if loop["state"] == "waiting:provider":
        provider_wait(c, loop, prof)


def provider_wait(c, loop, prof):
    """waiting:provider. A reset time in the future holds the loop until then (a provider-hold event, no cap, no
    backoff). Otherwise parked past loop.provider_wait_max_h, counted without the time in which the runner made no tick
    (alive.waited), else back to running once the backoff of 1, 2, 4 ... 60 min has passed. While the provider refuses
    the agent token, or its file holds none, the loop never parks: only a person can end that, and each next loop would
    wait and park the same way. A refused token, a bad file and an outage are three causes, and each has its own start and
    its own notification. The first two count from their first round in this wait, because an error in between does not
    say that they are over. An outage counts from the first error after the last refusal, because a provider that refuses
    a token has answered; a bad file says nothing about the provider, so it starts only the limit of the park again. What
    came first is told by the order of the rounds, not by their times, because the clock can be set back (#559): then the
    earliest time counts as the start, and the next round begins at once instead of when the clock is there again."""
    lid, now = loop["id"], loop_clock()
    rounds, reset = provider.streak(c, lid)
    if reset is not None and reset > now:
        provider.hold_event(c, loop, reset)
        return
    if not rounds:
        if reset is not None:
            c.execute("UPDATE loops SET state='running', wait_since=NULL, wait_kind=NULL, backoff_s=0, updated=?"
                      " WHERE id=?", (core.now(), lid))
        return
    _, last, why, cause = rounds[-1]
    answered = max((i for i, r in enumerate(rounds) if r[3] == TOKEN_REFUSED), default=-1)
    first = min(r[1] for i, r in enumerate(rounds) if r[3] == cause and (cause or i > answered))
    outage = list(itertools.takewhile(lambda r: not r[3], reversed(rounds)))
    cfg = loop_cfg(c, loop)
    if outage and alive.waited(c, min(r[1] for r in outage)) > float(cfg["loop.provider_wait_max_h"]) * 3600:
        loop_apply(c, loop, loop_transition(loop_state(c, loop, cfg), "provider-wait-max", cfg), why)
        return
    wait_long(c, loop, "provider", first, prof, why)
    backoff = min(60 * 2 ** (len(rounds) - 1), 3600)
    if not last <= now < last + backoff:
        c.execute("UPDATE loops SET state='running', wait_since=NULL, wait_kind=NULL, backoff_s=?, updated=?"
                  " WHERE id=?", (backoff, core.now(), lid))
    else:
        c.execute("UPDATE loops SET backoff_s=? WHERE id=?", (backoff, lid))


def provider_waiting(c):
    """B1: a started loop is in a provider wait, from its provider-limit round until a later round of it ends
    otherwise (a retry in flight still counts)."""
    marks = ",".join("?" * len(LIVE_STATES))
    return c.execute(f"SELECT 1 FROM loops l WHERE l.state IN ({marks}) AND (SELECT u.outcome FROM loop_units u"
                     " WHERE u.loop=l.id AND u.kind='round' AND u.outcome IS NOT NULL AND u.outcome<>'ended' ORDER BY u.seq DESC LIMIT 1)"
                     "='provider-limit'", LIVE_STATES).fetchone() is not None


def budget_check(c):
    """B1: True when a daily budget is hit today; the first time each day writes budget-stop and notifies."""
    b = budget_today(c)
    if not b["hit"]:
        return False
    if not c.execute("SELECT 1 FROM events WHERE kind='budget-stop' AND detail LIKE ?", (b["day"] + ":%",)).fetchone():
        text = f"{b['day']}: ${b['usd']:.2f}, {b['tokens']} tokens; no new loop starts today"
        core.event(c, None, "loops", "budget-stop", text)
        tick_mod.notify(c, None, "budget-stop", text)
    return True
