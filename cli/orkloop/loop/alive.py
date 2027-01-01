"""ork loop: the time the runner was alive (#244). Each tick records when it began: in this process (TICKED), and in
STATE/loops/runner-tick at most once in MARK_EVERY_S, because each write of that file costs the disk about 40 KiB. Two
ticks further apart than max(MAX_TICK_S, 2 x loop.tick_s) mean that the runner was off or the machine slept: the
whole pause is written as one host-gap event, and waited() leaves these pauses out. After a new start the pause begins
at the time in the file, up to MARK_EVERY_S before the last tick."""
import os
import sys

from . import store as store_mod
from ..state import core, integrity


MAX_TICK_S = 300
MARK_EVERY_S = 60
TICKED = {}


def mark_path():
    return os.path.join(core.STATE, "loops", "runner-tick")


def last_tick():
    """The start of the last tick in epoch seconds: that of this process, else the recorded one."""
    return TICKED.get(mark_path(), marked())


def marked():
    """The start of the last tick in the file in epoch seconds, or None without a readable whole number."""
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
    event with the same start is added. The file is left alone while its time is less than MARK_EVERY_S ago. An error is
    printed and the tick goes on (never for a damaged ork.db)."""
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
        mark = marked()
        if mark is None or not 0 <= now - mark < MARK_EVERY_S:
            store(now)
        TICKED[mark_path()] = now
    except core.Damaged:
        raise
    except Exception as e:
        integrity.stop_if_damaged(e)
        c.rollback()
        print(f"host-gap: {type(e).__name__}: {e}", file=sys.stderr)


def waited(c, since):
    """The seconds from the epoch since to the newest recorded tick (to now when none is recorded) without the
    pauses of the host-gap events. A pause that ends after the newest tick is left out of the subtraction: it comes
    from a clock that ran ahead and was set back, and would stop the count. While the newest recorded tick is less than
    2 x MARK_EVERY_S ago the runner counts as alive until now, because another process sees only the time in the file."""
    end, now = last_tick(), store_mod.loop_clock()
    if end is None or 0 <= now - end < 2 * MARK_EVERY_S:
        end = now
    gaps = sorted(tuple(store_mod.loop_epoch(t) for t in r["detail"].split())
                  for r in c.execute("SELECT detail FROM events WHERE kind='host-gap'"))
    at, total = since, 0
    for start, stop in gaps:
        if stop <= at or stop > end:
            continue
        total += max(0, start - at)
        at = stop
    return total + max(0, end - at)
