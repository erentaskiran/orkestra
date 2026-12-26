"""The spans of one loop: its stages and, between them, what it waited for, without a hole. Pure: rows in, list out.

The time of a unit has seconds, that of an event whole minutes, so units and events are put in order by the unit-start
and unit-end events, and the time of an event is moved into the wait it belongs to. A cause that no event tells is
`other`."""
import bisect
import math
import re

from .phase import STAGES
from .store import epoch


UNIT_ENDS = ("unit-end", "unit-lost", "timeout", "invalid-result", "budget-hit", "unit-ended")
KINDS = ("unit-start", *UNIT_ENDS, "phase", "parked", "resumed", "auto-resumed", "paused", "heavy-wait",
         "admission-wait", "provider-wait", "provider-hold")
RED_EDGES = {("challenge", "brief"), ("verify", "green"), ("verify", "judge"), ("review", "green"),
             ("review", "judge"), ("acceptance", "green"), ("acceptance", "judge"), ("land", "green"),
             ("land", "judge"), ("land", "sync"), ("sync", "green")}
RED_PARKS = ("max-rounds", "max-challenges", "failed-ci", "ci-missing", "red-suite", "conflict", "refused-5-times")
OTHER_PARKS = ("start-refused", "question", "not-for-a-loop", "request-gap", "cannot-tell", "merge-wait-max",
               "max-total-rounds", "loop-usd", "invalid-twice", "lost-twice", "timeout-twice", "budget-hit-twice",
               "policy", "no-sandbox", "git-tamper", "secret-in-diff", "readonly-violation", "provider-wait-max",
               "failed-twice", "worktree-missing", "pr-closed", "merge-not-counted")
PRECISION_S = 60
UNIT = re.compile(r"u([0-9]{1,18}) ")
PENDING = re.compile(r"u[0-9]+ step \S+ ok merge-pending: (.*)", re.S)
AWAITS_CI = re.compile(r"(?:(?:PR #[0-9]+|\S+) not merged: )?waiting for CI: |ci-rerun: |PR #[0-9]+ (?:"
                       r"open, waiting for checks: |CI failed .*waiting for run |rerun not visible yet)", re.S)


def spans(loop, units, events, end):
    """The spans of one loop: loop its row, units its unit rows by seq, events its event rows by rowid, end the epoch
    of its `ended` or None for a loop that has not ended."""
    created = epoch(loop["created"])
    timed = _timed(units)
    first = created if created is not None else timed[0][1] if timed else None
    if first is None:
        return []
    timed = _in_order(timed, first, end)
    gaps = _gaps(timed, events, first, end)
    looks = _looks(timed, gaps)
    pieces, rounds, stage, left = [], {}, None, None
    for i, gap in enumerate(gaps):
        pieces += gap["pieces"]
        for source in gap["red"]:
            if left is not None and source in (None, left["kind"]):
                left["red"] = True
        if i == len(timed):
            break
        u, start, stop = timed[i]
        usd = _usd(u["usd"])
        bad = u["outcome"] not in (None, "ok", "provider-limit", "ended")
        kind = STAGES.get(u["phase"])
        if i in looks:
            pieces.append(_piece(looks[i][0], start, stop, looks[i][1], usd=usd))
        elif kind is None:
            pieces.append(_piece("other", start, stop, usd=usd))
        else:
            if kind != stage:
                rounds[kind] = rounds.get(kind, 0) + 1
                stage = kind
            left = _piece(kind, start, stop, usd=usd, number=rounds[kind], bad=bad)
            pieces.append(left)
    return [{"kind": p["kind"], "round": p["round"], "start": p["start"], "end": p["end"], "usd": p["usd"],
             "failed": p["red"] or bool(p["bad"]), "why": p["why"]} for p in _joined(pieces)]


def _piece(kind, start, end, why=None, usd=0.0, number=None, bad=None):
    return {"kind": kind, "round": number, "start": start, "end": end, "usd": usd, "why": why, "red": False, "bad": bad}


def _usd(value):
    return value if isinstance(value, (int, float)) and math.isfinite(value) else 0.0


def _timed(units):
    """(unit, start, end or None while it runs) of the units whose times can be read."""
    out = []
    for u in units:
        start = epoch(u["started"])
        stop = None if u["ended"] is None else epoch(u["ended"])
        if start is not None and (u["ended"] is None or stop is not None):
            out.append((u, start, stop))
    return out


def _in_order(timed, first, end):
    """timed with no unit before the one before it, so a clock that was set back leaves no overlap."""
    def within(t):
        return t if end is None else min(t, end)

    out, cursor = [], first
    for i, (u, start, stop) in enumerate(timed):
        start = within(max(start, cursor))
        if stop is None:
            stop = max(timed[i + 1][1], start) if i + 1 < len(timed) else end
        if stop is not None:
            stop = cursor = within(max(stop, start))
        out.append((u, start, stop))
    return out


def _by_gap(timed, events):
    """(events of each gap with whether a unit ran then, the merge-pending detail of the units that ended with one).
    Gap i lies before unit i of timed; it also holds the events of the unit before it."""
    seqs = [u["seq"] for u, _, _ in timed]
    buckets = [[] for _ in range(len(timed) + 1)]
    pending, seq, running = {}, 0, False
    for e in events:
        detail = e["detail"] if isinstance(e["detail"], str) else ""
        if e["kind"] == "unit-start" or e["kind"] in UNIT_ENDS:
            unit = UNIT.match(detail)
            if unit and int(unit.group(1)) >= seq:
                seq, running = int(unit.group(1)), e["kind"] == "unit-start"
                merge = PENDING.match(detail)
                if merge:
                    pending[seq] = merge.group(1)
        else:
            buckets[bisect.bisect_right(seqs, seq)].append((e, detail, running))
    return buckets, pending


def _gaps(timed, events, first, end):
    """For each gap: its pieces, the kind it begins and ends with, whether a provider wait is told in it, and the red
    events in it (the stage a phase event left, None for a red park)."""
    buckets, pending = _by_gap(timed, events)
    gaps, held = [], None
    for i, bucket in enumerate(buckets):
        low = timed[i - 1][2] if i else first
        high = timed[i][1] if i < len(timed) else end
        why = pending.get(timed[i - 1][0]["seq"]) if i else None
        default = (("queue", None) if not i else ("other", None) if why is None else
                   ("ci" if AWAITS_CI.match(why) else "other", why))
        base, cursor = default, low
        now = held or base
        gap = {"pieces": [], "head": now[0], "provider": False, "red": []}
        gaps.append(gap)
        if low is None:
            gap["tail"] = None
            continue
        for e, detail, running in bucket:
            kind = e["kind"]
            at = epoch(e["ts"])
            if at is None:
                continue
            if kind == "phase":
                edge = tuple(detail.split(" -> "))
                if edge in RED_EDGES and not (held and held[0] == "person"):
                    gap["red"].append(STAGES[edge[0]])
                continue
            if kind == "parked":
                reason = detail.split(":", 1)[0]
                held = ("person", reason)
                if reason in RED_PARKS:
                    gap["red"].append(None)
            elif kind == "paused":
                held = ("paused", None)
            elif kind in ("resumed", "auto-resumed"):
                if not held:
                    continue
                held = None
                base = default if running or not i else ("other", None)
            elif held:
                continue
            elif kind in ("heavy-wait", "admission-wait"):
                base = ("place", detail)
            else:
                base = ("provider", None)
                gap["provider"] = True
            if (held or base) != now:
                if not running:
                    at = max(at, cursor) if high is None else min(max(at, cursor), high)
                    gap["pieces"].append(_piece(now[0], cursor, at, now[1]))
                    cursor = at
                now = held or base
        gap["pieces"].append(_piece(now[0], cursor, high, now[1]))
        gap["tail"] = now[0]
    return gaps


def _looks(timed, gaps):
    """{index of a unit that belongs to a wait: (kind, why) of that wait}: a look at CI between two waits for it, and a
    provider-limit round between two waits for the provider, with the collect step before its provider-wait."""
    looks = {}
    for i, (u, start, stop) in enumerate(timed):
        if i in looks or stop is None:
            continue
        before, after = gaps[i]["tail"], gaps[i + 1]
        if before == "ci" and after["head"] == "ci":
            looks[i] = ("ci", after["pieces"][0]["why"])
        elif before == "provider" and u["outcome"] == "provider-limit":
            if after["provider"]:
                looks[i] = ("provider", None)
            elif (u["role"] != "green" and i + 1 < len(timed) and timed[i + 1][0]["kind"] == "step"
                  and [p["kind"] for p in after["pieces"]] == ["other"] and timed[i + 1][2] is not None
                  and gaps[i + 2]["provider"]):
                looks[i] = looks[i + 1] = ("provider", None)
                after["pieces"][0]["kind"] = "provider"
    return looks


def _absorb(into, piece):
    into["end"] = piece["end"]
    into["usd"] += piece["usd"]
    into["red"] = into["red"] or piece["red"]
    if piece["bad"] is not None:
        into["bad"] = piece["bad"]
    if piece["kind"] == into["kind"] and piece["why"] is not None:
        into["why"] = piece["why"]


def _joined(pieces):
    """pieces without the empty ones, neighbours of one kind as one, and an `other` below the precision of the event
    times as part of the span before it."""
    full, carried = [], 0.0
    for p in pieces:
        empty = p["end"] is not None and p["end"] <= p["start"]
        if full and full[-1]["kind"] == p["kind"]:
            _absorb(full[-1], p)
        elif empty:
            carried += p["usd"]
        else:
            p["usd"] += carried
            carried = 0.0
            full.append(p)
    if full:
        full[-1]["usd"] += carried
    out = []
    for p in full:
        short = p["kind"] == "other" and p["end"] is not None and p["end"] - p["start"] < PRECISION_S
        if out and (short or out[-1]["kind"] == p["kind"]):
            _absorb(out[-1], p)
        else:
            out.append(p)
    return out
