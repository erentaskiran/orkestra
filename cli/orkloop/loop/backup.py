"""The daily copy of ork.db.

ork loop: the daily backup copy of ork.db (#389). The runner tick keeps STATE/backup/ork-<local date>.db: one
verified copy per calendar day, the newest KEEP of them. The file name is the record of the day."""
import contextlib
import os
import re
import sqlite3
import sys

from . import control, issue_watch, post, queue
from ..state import core, integrity, schema
from .listing import spend_day
from .store import loop_clock
from ..state.integrity import NAME


KEEP = 14
COPY_MARK = 1
TEMP = re.compile(r"\.ork-\d{4}-\d{2}-\d{2}\.db\.tmp(-journal|-wal|-shm)?")


def daily_copy(c):
    """Make today's copy of the database of c unless it exists. It is written under a temporary name, checked with
    PRAGMA integrity_check and only then renamed; older copies are removed only after that. A failure is reported
    and the call returns normally (the caller commits), unless the database of c is damaged: that raises
    core.Damaged and nothing is reported."""
    day = spend_day(loop_clock())
    folder = os.path.join(core.STATE, "backup")
    new = f"ork-{day}.db"
    if os.path.exists(os.path.join(folder, new)):
        return
    try:
        os.makedirs(folder, exist_ok=True)
        remove_temps(folder)
        tmp = os.path.join(folder, f".{new}.tmp")
        copy_checked(c, tmp)
        os.replace(tmp, os.path.join(folder, new))
        prune(folder, new)
    except (sqlite3.Error, OSError) as e:
        with contextlib.suppress(OSError):
            remove_temps(folder)
        integrity.stop_if_damaged(e)
        report(c, day, " ".join(str(e).splitlines()))


def hold_restored():
    """When ork.db is a daily copy that was put back (COPY_MARK), let none of its loops start by itself (#413): turn
    the drain on, pause every live loop, tell the user and take the mark away. The loops are as they were at the time
    of the copy, so some may have been cancelled or merged after it. The drain names the copy's last outbox row: what
    the copy still had to send or to verify may be done already, and waits for the end of the drain (queue.restored)."""
    with core.locked():
        c = schema.db()
        try:
            if c.execute("PRAGMA user_version").fetchone()[0] != COPY_MARK:
                return
            [last] = c.execute("SELECT COALESCE(MAX(id), 0) FROM outbox").fetchone()
            os.makedirs(os.path.dirname(queue.drain_flag()), exist_ok=True)
            with open(queue.drain_flag(), "w") as f:
                f.write(f"{core.now()} restored {last}")
            marks = ",".join("?" * len(control.LIVE_STATES))
            live = c.execute(f"SELECT id, job, state FROM loops WHERE state IN ({marks}) ORDER BY id",
                             control.LIVE_STATES).fetchall()
            for loop in live:
                core.event(c, loop["job"], f"L{loop['id']}", "paused", f"was {loop['state']}, restored copy")
            c.execute(f"UPDATE loops SET state='paused', heavy_since=NULL, updated=? WHERE state IN ({marks})",
                      (core.now(), *control.LIVE_STATES))
            ids = ", ".join(f"L{loop['id']}" for loop in live) or "no loop"
            watched = ", ".join(issue_watch.end_all(c))
            watch = (f"Watching for issues is off now for {watched}: before you turn it on with ork issue watch <job> on, take the "
                     f"label {issue_watch.TAKE} off issues whose work began after the copy, because the copy does not know those "
                     "runs. ") if watched else ""
            text = (f"ork.db is a restored copy: the queue is drained, its unsent rows and claim checks wait, paused: "
                    f"{ids}. {watch}Cancel what was cancelled or merged after the copy (ork loop cancel L<id>), resume the "
                    "rest (ork loop resume L<id>), then ork loop drain --off")
            core.event(c, None, "runner", "restored-copy", text)
            post.outbox_add(c, "notify", None, {"reason": text})
            c.execute("PRAGMA user_version=0")
            c.commit()
        finally:
            c.close()
    print(text, file=sys.stderr)


def copy_checked(c, path):
    """Copy the database of c to path as one consistent state in journal mode delete (no -wal or -shm files appear
    beside it when it is read) and with COPY_MARK. Raises sqlite3.DatabaseError when the copy fails the integrity
    check."""
    with contextlib.closing(sqlite3.connect(path)) as dest:
        c.backup(dest)
        rows = dest.execute("PRAGMA integrity_check(1)").fetchall()
        if rows != [("ok",)]:
            text = " ".join(" ".join(str(r[0]) for r in rows).splitlines())
            raise sqlite3.DatabaseError(text[:300])
        dest.execute(f"PRAGMA user_version={COPY_MARK}")
        dest.execute("PRAGMA journal_mode=DELETE")


def remove_temps(folder):
    """Remove the temporary files of any day, as a killed run leaves them."""
    for name in os.listdir(folder):
        if TEMP.fullmatch(name):
            os.remove(os.path.join(folder, name))


def prune(folder, new):
    """Keep new and the KEEP - 1 newest other copies; files with any other name stay. One that cannot be removed
    does not stop the rest; the first such error is raised at the end."""
    older = sorted(n for n in os.listdir(folder) if NAME.fullmatch(n) and n != new)
    failed = None
    for name in older[:-(KEEP - 1)]:
        try:
            os.remove(os.path.join(folder, name))
        except OSError as e:
            failed = failed or e
    if failed:
        raise failed


def report(c, day, reason):
    """Print the failure; write its event and notify row unless the day already has one."""
    print(f"backup: {reason}", file=sys.stderr)
    if c.execute("SELECT 1 FROM events WHERE kind='backup-failed' AND detail LIKE ?", (f"{day}: %",)).fetchone():
        return
    core.event(c, None, "runner", "backup-failed", f"{day}: {reason}")
    post.outbox_add(c, "notify", None, {"reason": f"backup-failed: {reason}"})
