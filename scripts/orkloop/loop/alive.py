"""ork loop: the time the runner was alive (#244). Each tick records when it began in STATE/loops/runner-tick. Two
ticks further apart than max(MAX_TICK_S, 2 x loop.tick_s) mean that the runner was off or the machine slept: the
whole pause is written as one host-gap event, and waited() leaves these pauses out."""
import os
import sys

from . import store as store_mod
from ..state import core, integrity


MAX_TICK_S = 300


def mark_path():
    return os.path.join(core.STATE, "loops", "runner-tick")


def last_tick():
    """The start of the last recorded tick in epoch seconds, or None without a readable whole number."""
    try:
        with open(mark_path()) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def store(now):
    """Replace the recorded tick with now; a power cut leaves the old or the new number, never an empty file."""
    path = mark_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w") as f:
        f.write(str(now))
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".new", path)


def tick(c, prof):
    """Record the start of this tick, and the pause before it as one host-gap event when it is longer than a tick
    can be. The event is committed before the new time is stored, and while that time cannot be stored no second
    event with the same start is added. An error is printed and the tick goes on (never for a damaged ork.db)."""
    try:
        now, last = store_mod.loop_clock(), last_tick()
        if last is not None:
            limit = max(MAX_TICK_S, 2 * float(store_mod.loop_live(prof, "loop.tick_s")))
            if now - last > limit:
                with core.locked():
                    last = last_tick()
                    if last is not None and now - last > limit:
                        newest = c.execute("SELECT detail FROM events WHERE kind='host-gap' ORDER BY rowid DESC"
                                           " LIMIT 1").fetchone()
                        if newest is None or newest["detail"].split()[0] != store_mod.loop_ts(last):
                            core.event(c, None, "runner", "host-gap", f"{store_mod.loop_ts(last)} {store_mod.loop_ts(now)}")
                            c.commit()
        store(now)
    except core.Damaged:
        raise
    except Exception as e:
        integrity.stop_if_damaged(e)
        c.rollback()
        print(f"host-gap: {type(e).__name__}: {e}", file=sys.stderr)


def waited(c, since):
    """The seconds from the epoch since to the newest recorded tick (to now when none is recorded) without the
    pauses of the host-gap events. A pause that ends after the newest tick is left out of the subtraction: it comes
    from a clock that ran ahead and was set back, and would stop the count."""
    end = last_tick()
    if end is None:
        end = store_mod.loop_clock()
    gaps = sorted(tuple(store_mod.loop_epoch(t) for t in r["detail"].split())
                  for r in c.execute("SELECT detail FROM events WHERE kind='host-gap'"))
    at, total = since, 0
    for start, stop in gaps:
        if stop <= at or stop > end:
            continue
        total += max(0, start - at)
        at = stop
    return total + max(0, end - at)
