"""The folders of ended post steps.

ork loop: the runner tick removes STATE/loops/L0/u<seq> KEEP_DAYS days after post step <seq> ended (#664). The
folder is found by the number in its name, never by the dir of the row, which names the old place once the state
folder was copied or moved."""
import json
import os
import re
import shutil
import sys

from ..round import dirs
from ..state import core, integrity
from .store import loop_clock, loop_ts


KEEP_DAYS = 10
NAME = re.compile(r"u([1-9][0-9]*)")


def due(c):
    """The folders below STATE/loops/L0 whose post step ended more than KEEP_DAYS days ago. A folder that no row of
    a post step knows, and one of a step without an outcome, is never due."""
    parent = os.path.join(os.path.abspath(core.STATE), "loops", dirs.owner(0))
    try:
        names = os.listdir(parent)
    except FileNotFoundError:
        return []
    seqs = [int(m.group(1)) for m in map(NAME.fullmatch, names) if m]
    if not seqs:
        return []
    rows = c.execute("SELECT seq FROM loop_units WHERE loop IS NULL AND role='post' AND seq IN"
                     " (SELECT value FROM json_each(?)) GROUP BY seq HAVING COUNT(outcome)=COUNT(*) AND MAX(ended)<?",
                     (json.dumps(seqs), loop_ts(loop_clock() - KEEP_DAYS * 86400))).fetchall()
    return [os.path.join(parent, f"u{r[0]}") for r in rows]


def prune(c):
    """Remove the folders that are due. It only reads ork.db, so it takes no state lock. An error is reported and the
    tick goes on, except for a damaged ork.db."""
    try:
        paths = due(c)
    except Exception as e:
        integrity.stop_if_damaged(e)
        print(f"post-folders: {type(e).__name__}: {e}", file=sys.stderr)
        return
    remove(paths)


def remove(paths):
    """Remove the folders. What cannot be removed stays for a later tick and does not stop the rest; what is gone
    already is no error."""
    failed = []

    def note(function, path, exc_info):
        if not isinstance(exc_info[1], FileNotFoundError):
            failed.append(f"{path}: {exc_info[1]}")

    for path in paths:
        try:
            shutil.rmtree(path, onerror=note)
        except Exception as e:
            failed.append(f"{path}: {type(e).__name__}: {e}")
    if failed:
        print(f"post-folders: {len(failed)} removals failed, tried again next tick; first: {failed[0]}", file=sys.stderr)
