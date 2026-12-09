"""What ork.py and the loop modules share, so that no orkloop module imports ork (as __main__, ork.py would
load a second time and its exception classes would exist twice, breaking `except Refused` in main()).

- The exception classes live here; ork.py imports them, so both sides raise and catch one class each.
- SKILL_DIR is the orkestra checkout, from this file's own path (scripts/orkloop/core.py).
- The rest is ork.py's: its state path, its own script path and its helpers (db, locked, event, now, git,
  tail, get_job, get_attempt). ork.py calls bind() each time it is executed (a reload or a second load
  re-binds), and the loop modules read them as core.<name> at call time, never with `from .core import`,
  so they always use the ork.py that loaded last and the ORK_* environment it read.
- LATE are ork.py commands defined after the bind() call (attempt_new = cmd_attempt_new, for the start step);
  ork.py calls bind_late() right after defining them."""
import os

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BOUND = ("STATE", "ORK_SCRIPT", "db", "locked", "event", "now", "git", "tail", "get_job", "get_attempt")
LATE = ("attempt_new",)


class Refused(Exception):
    """A rule says no. Exit 3."""


class Failed(Exception):
    """A check failed. Exit 1."""


class ChecksFailed(Failed):
    """GitHub checks failed on the verified head (pr_merge's "PR #<n> checks failed: ..."). Exit 1."""


class Usage(Exception):
    """Bad input or state. Exit 2."""


def bind(**helpers):
    """Set the BOUND names from ork.py, all of them every time."""
    if set(helpers) != set(BOUND):
        raise TypeError(f"bind() needs exactly {', '.join(BOUND)}")
    globals().update(helpers)


def bind_late(**helpers):
    """Set the LATE names from ork.py, all of them every time."""
    if set(helpers) != set(LATE):
        raise TypeError(f"bind_late() needs exactly {', '.join(LATE)}")
    globals().update(helpers)
