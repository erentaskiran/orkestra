"""Provider limits with a reset time (#246): the reset a limit message names is read from the round's out.json on
each tick, so a loop waits until it and no other loop starts a round before it."""
import datetime as dt
import re
import zoneinfo

from ..state import core
from .store import loop_epoch, loop_read, loop_ts
from ..round.collect import TOKEN_REFUSED, TOKEN_UNREAD, loop_json


MAX_AHEAD = 8 * 86400
TOLERANCE = 3600
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"), 1)}
ISO = re.compile(r"\bresets?\s+(?:at\s+)?(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d)(?:\.\d+)?)?"
                 r"\s*(Z|[+-]\d\d:?\d\d)?", re.I)
CLOCK = re.compile(r"\bresets?\s+(?:(?P<mon>[a-z]{3})[a-z]*\.?\s+(?P<day>\d{1,2})(?:,?\s+(?P<year>\d{4}))?"
                   r"(?:,|\s+at)\s+)?(?P<h>\d{1,2})(?::(?P<m>\d\d))?\s*(?P<ap>[ap]m)\b"
                   r"(?:\s*\((?P<zone>[^)]*)\))?", re.I)


def pick(cands, base):
    """The earliest candidate epoch not before base - TOLERANCE, None when it is over MAX_AHEAD after base."""
    for t in sorted(cands):
        if t >= base - TOLERANCE:
            return t if t <= base + MAX_AHEAD else None
    return None


def iso_reset(m, base):
    y, mo, d, h, mi, s, off = m.groups()
    stamp = f"{y}-{mo}-{d}T{h}:{mi}:{s or '00'}"
    if off:
        off = "+00:00" if off.upper() == "Z" else off if ":" in off else off[:3] + ":" + off[3:]
        t = dt.datetime.fromisoformat(stamp + off)
    else:
        t = dt.datetime.fromisoformat(stamp).astimezone()
    return pick([int(t.timestamp())], base)


def clock_reset(m, base):
    hour = int(m["h"])
    if not 1 <= hour <= 12:
        return None
    hour = hour % 12 + (12 if m["ap"].lower() == "pm" else 0)
    minute = int(m["m"] or 0)
    zone = m["zone"].strip() if m["zone"] else None
    tz = zoneinfo.ZoneInfo(zone) if zone else None
    now = dt.datetime.fromtimestamp(base, tz)
    if m["mon"]:
        mon = MONTHS.get(m["mon"].lower())
        if not mon:
            return None
        years = [int(m["year"])] if m["year"] else [now.year, now.year + 1]
        days = [dt.datetime(y, mon, int(m["day"]), hour, minute, tzinfo=tz) for y in years]
    else:
        wall = now.replace(hour=hour, minute=minute, second=0, microsecond=0, tzinfo=None)
        days = [(wall + dt.timedelta(days=d)).replace(tzinfo=tz) for d in (-1, 0, 1)]
    return pick([int(d.timestamp()) for d in days], base)


def reset_at(text, base):
    """The epoch a provider-limit message says the limit resets, read relative to base (the round's start), or
    None when it names none, names one over 8 days after base or before base - 1 h, or cannot be read."""
    try:
        m = ISO.search(text)
        if m:
            return iso_reset(m, base)
        m = CLOCK.search(text)
        return clock_reset(m, base) if m else None
    except (ValueError, KeyError, OSError, OverflowError, TypeError, zoneinfo.ZoneInfoNotFoundError):
        return None


def limit_text(u):
    return str((loop_json(loop_read(u["dir"], "out.json") or "") or {}).get("result") or "")


def streak(c, lid):
    """(rounds, reset): the loop's trailing ended provider-limit rounds, newest first walked, and with them the
    commit steps that had no token (one with another verdict ends the walk, a lost or failed one does not); reset is the
    reset named by the newest of them that names one, or the start of the first round after that one that failed for its token:
    such a round ends the hold, because only a person can end its cause. rounds are their (started, ended, error, cause),
    oldest first, those that started at or after reset (all of them when reset is None); cause is TOKEN_REFUSED,
    TOKEN_UNREAD or, for an outage, ""."""
    got, reset = [], None
    for u in c.execute("SELECT * FROM loop_units WHERE loop=? AND (kind='round' OR role='commit' AND outcome IN"
                       " ('ok', 'provider-limit')) AND outcome IS NOT 'ended' ORDER BY seq DESC", (lid,)):
        if u["outcome"] != "provider-limit" or not u["ended"]:
            break
        started, error = loop_epoch(u["started"]) if u["started"] else loop_epoch(u["ended"]), u["error"] or ""
        if reset is None:
            reset = reset_at(limit_text(u), started)
            if reset is not None:
                reset = min([reset, *(r[0] for r in got if r[3])])
        cause = next((t for t in (TOKEN_REFUSED, TOKEN_UNREAD) if error.startswith(t)), "")
        got.append((started, loop_epoch(u["ended"]), error, cause))
    got = got[::-1]
    return ([r for r in got if r[0] >= reset] if reset is not None else got), reset


def hold_event(c, loop, until):
    ref, mark = f"L{loop['id']}", f"until {loop_ts(until)}"
    if c.execute("SELECT 1 FROM events WHERE ref=? AND kind='provider-hold' AND detail=?", (ref, mark)).fetchone():
        return
    core.event(c, loop["job"], ref, "provider-hold", mark)


def held(c, loop, now):
    """True when another loop waits in waiting:provider for a reset after now and this loop's own last round is
    not a provider-limit one; the loop gets a provider-hold event for the latest such reset."""
    last = c.execute("SELECT outcome FROM loop_units WHERE loop=? AND kind='round' AND outcome IS NOT NULL"
                     " AND outcome<>'ended' ORDER BY seq DESC LIMIT 1", (loop["id"],)).fetchone()
    if last and last["outcome"] == "provider-limit":
        return False
    until = max((streak(c, r["id"])[1] or 0 for r in c.execute(
        "SELECT id FROM loops WHERE state='waiting:provider' AND id<>?", (loop["id"],))), default=0)
    if until <= now:
        return False
    hold_event(c, loop, until)
    return True
