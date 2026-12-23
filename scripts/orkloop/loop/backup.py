"""The daily copy of ork.db.

ork loop: the daily backup copy of ork.db (#389). The runner tick keeps STATE/backup/ork-<local date>.db: one
verified copy per calendar day, the newest KEEP of them. The file name is the record of the day."""
import contextlib
import os
import re
import sqlite3
import sys

from . import post
from ..state import core, integrity
from .listing import spend_day
from .store import loop_clock
from ..state.integrity import NAME


KEEP = 14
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


def copy_checked(c, path):
    """Copy the database of c to path as one consistent state in journal mode delete (no -wal or -shm files appear
    beside it when it is read). Raises sqlite3.DatabaseError when the copy fails the integrity check."""
    with contextlib.closing(sqlite3.connect(path)) as dest:
        c.backup(dest)
        rows = dest.execute("PRAGMA integrity_check(1)").fetchall()
        if rows != [("ok",)]:
            text = " ".join(" ".join(str(r[0]) for r in rows).splitlines())
            raise sqlite3.DatabaseError(text[:300])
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
