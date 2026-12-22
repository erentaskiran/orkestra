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
import subprocess

from .isolation import git_safe_args

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DAMAGED_EXIT = 65
_RUNNER_BUILD = None
BOUND =("STATE", "ORK_SCRIPT", "db", "locked", "event", "now", "git", "tail", "get_job", "get_attempt")
LATE = ("attempt_new",)
MERGED_ATTEMPT = ("(a.role='implement' AND a.head IS NOT NULL AND (a.state='merged' OR (a.state='cleaned' AND EXISTS"
                  " (SELECT 1 FROM events e WHERE e.ref=a.id AND e.kind='merged'))))")


class Refused(Exception):
    """A rule says no. Exit 3."""


class Failed(Exception):
    """A check failed. Exit 1."""


class Damaged(Failed):
    """ork.db is damaged. Exit DAMAGED_EXIT."""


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


def task_merged(c, job, n) -> bool:
    """True when an implement attempt of task <job> T<n> with a head was merged: it is in state merged, or in state
    cleaned with a merged event. A cleaned attempt without that event was thrown away, not merged."""
    return c.execute(f"SELECT 1 FROM attempts a WHERE a.job=? AND a.n=? AND {MERGED_ATTEMPT}",
                     (job, n)).fetchone() is not None


def _build_git(*args) -> str | None:
    """Stdout of a read-only git call on SKILL_DIR, or None on any failure (OSError, timeout, non-zero exit)."""
    try:
        r = subprocess.run(["git", "--no-optional-locks", *git_safe_args(), "-C", SKILL_DIR, *args],
                           capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return r.stdout if r.returncode == 0 else None


def _compute_runner_build() -> str:
    top = _build_git("rev-parse", "--show-toplevel")
    if top is None or os.path.realpath(top.strip()) != os.path.realpath(SKILL_DIR):
        return "unknown"
    sha = (_build_git("rev-parse", "HEAD") or "").strip()
    if len(sha) != 40 or any(ch not in "0123456789abcdef" for ch in sha):
        return "unknown"
    dirty = _build_git("status", "--porcelain", "--untracked-files=no")
    if dirty is None:
        return "unknown"
    return sha + "+dirty" if dirty.strip() else sha


def runner_build() -> str:
    """The build of the checkout ork runs from: <HEAD sha>, <sha>+dirty when tracked files differ, or unknown when
    SKILL_DIR is not the top of its own git work tree. Computed on first use, then cached for the process."""
    global _RUNNER_BUILD
    if _RUNNER_BUILD is None:
        try:
            _RUNNER_BUILD = _compute_runner_build()
        except Exception:
            _RUNNER_BUILD = "unknown"
    return _RUNNER_BUILD
