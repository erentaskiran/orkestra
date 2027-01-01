"""Errors, the ORK_* environment, clock, commands, git, locks, rows and events: what every other module uses.

- The exception classes live here, so that all modules raise and catch one class each.
- CHECKOUT is the orkestra checkout, from this file's own path, and SKILL_DIR the folder of the interactive skill in it.
- STATE, WT_ROOT, BRIEFS, GH, GITEA_ENV and ORK_SCRIPT are set by load_env(), which ork.py calls each time it is
  executed. Other modules read them, locked and event as core.<name> at call time, never with `from .core import`,
  so a reload or a test that replaces them is seen everywhere."""
import contextlib
import fcntl
import os
import re
import shlex
import signal
import subprocess
import time

from ..sandbox.isolation import git_safe_args


TIME = "%Y-%m-%d %H:%M"
LIMIT_DEFAULTS = {"limit.collapse_lines": 40, "limit.fix_lines": 10, "watchdog.stale_minutes": 15}
NO_ANSWER = 124
REMOTE_LIMIT_S = 1200
PUSH_LIMIT_S = 3000
KILL_AFTER_S = 10


def now():
    return os.environ.get("ORK_NOW") or time.strftime(TIME)


def minutes_between(a, b):
    """Whole minutes from timestamp a to timestamp b (both TIME strings)."""
    return int((time.mktime(time.strptime(b, TIME)) - time.mktime(time.strptime(a, TIME))) // 60)


def sh(cmd, cwd=None, check=True, env=None, limit=None):
    """Run a command (list or shell string). Returns (code, stdout+stderr); a byte that is no text becomes U+FFFD.
    A command that is not finished after limit seconds is ended with all that it started: the code is then NO_ANSWER and
    the text says only that it gave no answer. It may still have done its work."""
    if limit is None:
        p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        code, out = p.returncode, p.stdout
    else:
        done = _within(cmd, cwd, env, limit)
        if done is None:
            text = f"{_named(cmd)} gave no answer in {limit:g} s"
            if check:
                raise Failed(text)
            return NO_ANSWER, text
        code, out = done
    if check and code != 0:
        shown = cmd if isinstance(cmd, str) else " ".join(shlex.quote(c) for c in cmd)
        raise Failed(f"command failed ({code}): {shown}\n{tail(out)}")
    return code, out


def _named(cmd):
    """The program and subcommand of cmd, without an option, folder or title: this goes into events and messages."""
    if isinstance(cmd, str):
        return "the shell command"
    program = "gh" if cmd[0] == GH else os.path.basename(cmd[0])
    words, rest = [], iter(cmd[1:])
    for word in rest:
        if word in ("-C", "-c"):
            next(rest, None)
        elif not word.startswith("-"):
            words.append(word)
    return " ".join([program, *words[:{"git": 1, "gh": 2}.get(program, 0)]])


def _within(cmd, cwd, env, limit):
    """(code, output) of cmd, or None when it was ended at the limit. It stays in ork's process group, so that ssh and
    git can ask for a password at a terminal; what it started is found by a mark in the environment. Without /proc only
    the command itself is ended, and nothing waits for what it started."""
    mark, pipe = f"ORK_CALL_{os.urandom(8).hex()}", None
    p = subprocess.Popen(cmd, cwd=cwd, shell=isinstance(cmd, str), env={**(os.environ if env is None else env), mark: "1"},
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    try:
        with contextlib.suppress(OSError):
            pipe = os.readlink(f"/proc/self/fd/{p.stdout.fileno()}")
        out = p.communicate(timeout=limit)[0]
        return p.returncode, out
    except subprocess.TimeoutExpired:
        _end(p, pipe, mark)
        return None
    except BaseException:
        _end(p, pipe, mark)
        raise
    finally:
        p.stdout.close()
        p.wait()


def _started(pipe, mark):
    """The pids of the other processes that have mark in their environment or hold pipe open; none without /proc."""
    found, names = set(), []
    with contextlib.suppress(OSError):
        names = os.listdir("/proc")
    for name in names:
        if not name.isdigit() or int(name) == os.getpid():
            continue
        with contextlib.suppress(OSError):
            with open(f"/proc/{name}/environ", "rb") as f:
                marked = mark.encode() in f.read()
            if marked or any(os.readlink(f"/proc/{name}/fd/{fd}") == pipe for fd in os.listdir(f"/proc/{name}/fd")):
                found.add(int(name))
    return found


def _end(p, pipe, mark):
    """SIGTERM to the command and all that it started, then SIGKILL after KILL_AFTER_S to what is still there."""
    kill_at = time.monotonic() + KILL_AFTER_S
    asked = set()
    while time.monotonic() < kill_at + KILL_AFTER_S:
        left = _started(pipe, mark) | ({p.pid} if p.poll() is None else set())
        if not left:
            return
        late = time.monotonic() >= kill_at
        for pid in left if late else left - asked:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL if late else signal.SIGTERM)
        asked |= left
        time.sleep(0.05)


def git(repo, *args, check=True, limit=None):
    return sh(["git", "-C", repo, *args], check=check, limit=limit)[1].strip()


def worktree_entries(repo, common):
    """(entry, parent, folder) for each worktree entry below the git common dir common of repo: the entry's own folder
    in git, and the worktree that its file gitdir names, split into its parent with symbolic links resolved and its last
    name. The worktree need not be there. An entry without a readable gitdir that names one is left out."""
    entries = os.path.join(repo, common, "worktrees")
    if not common or not os.path.isdir(entries):
        return
    for name in os.listdir(entries):
        entry = os.path.join(entries, name)
        try:
            with open(os.path.join(entry, "gitdir"), "rb") as f:
                named = os.fsdecode(f.read()).rstrip()
        except OSError:
            continue
        if not named:
            continue
        parent, folder = os.path.split(os.path.join(entry, named.removesuffix("/.git")))
        yield entry, os.path.realpath(parent), folder


def process_lives(pid):
    """Whether process pid exists, also one that ork may not signal because it belongs to another user."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def tail(text, n=15):
    return "\n".join(text.rstrip().splitlines()[-n:])


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "job"


def lock_name(key="state"):
    return "ork.lock" if key == "state" else "repo-" + re.sub(r"[^A-Za-z0-9]+", "_", key)[-80:] + ".lock"


@contextlib.contextmanager
def locked(key="state", wait=True):
    """Without wait a lock that is held raises BlockingIOError. "state" guards short database updates; a repo path guards git changes in that
    repo (worktrees, merges, pushes, cleanup). Lock order: a repo lock before the state lock,
    never a repo lock while the state lock is held. Most long checks (ACCEPT, suite) run unlocked;
    cmd_land and cmd_close hold the repo lock across them. The state lock stops every loop and command, and a
    second flock on it in the same process waits for ever. So ask no forge and no remote while it is held: ask first,
    then take it, compare what decided again, and write. The one exception on purpose is `gh pr merge` with the
    reading of its result (forge/pull.pr_merge).
    The file is opened for appending: truncating it would change it on the disk each time, several times a tick."""
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, lock_name(key)), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


@contextlib.contextmanager
def repo_locks(c, job=None):
    """Hold the repo lock of every job's repo (or of job `job` only), sorted by lock file name, one per
    lock file. Lock order: take this before the state lock, never a repo lock while the state lock is held."""
    sql = "SELECT DISTINCT repo FROM jobs WHERE repo IS NOT NULL"
    rows = c.execute(sql + " AND id=?", (job,)) if job is not None else c.execute(sql)
    names = {}
    for r in rows.fetchall():
        names.setdefault(lock_name(r[0]), r[0])
    with contextlib.ExitStack() as stack:
        for name in sorted(names):
            stack.enter_context(locked(names[name]))
        yield


def limit(c, key):
    r = c.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
    try:
        return int(r["value"]) if r else LIMIT_DEFAULTS[key]
    except ValueError:
        return LIMIT_DEFAULTS[key]


def event(c, job, ref, kind, detail=""):
    c.execute("INSERT INTO events VALUES(?,?,?,?,?)", (now(), job, ref, kind, detail))


def get_job(c, job):
    r = c.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
    if not r:
        raise Usage(f"no job {job}")
    return r


def get_attempt(c, aid):
    r = c.execute("SELECT * FROM attempts WHERE id=?", (aid,)).fetchone()
    if not r:
        raise Usage(f"no attempt {aid}")
    return r


def record_check(c, job, n, kind, key, ok, detail):
    c.execute("INSERT INTO checks VALUES(?,?,?,?,?,?,?)", (job, n, kind, key, 1 if ok else 0, detail, now()))
    event(c, job, f"T{n}" if n else job, f"{kind}-{'passed' if ok else 'failed'}", detail[:300])


def check_passed(c, job, n, kind, key=None):
    """The newest check of this kind (and key) passed."""
    q = "SELECT ok FROM checks WHERE job=? AND kind=?" + (" AND n=?" if n is not None else "") \
        + (" AND key=?" if key is not None else "") + " ORDER BY rowid DESC LIMIT 1"
    r = c.execute(q, tuple(x for x in (job, kind, n, key) if x is not None)).fetchone()
    return bool(r and r["ok"])


CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SKILL_DIR = os.path.join(CHECKOUT, "skills", "orkestra")
DAMAGED_EXIT = 65
_RUNNER_BUILD = None
MERGED_ATTEMPT = ("(a.role='implement' AND a.head IS NOT NULL AND (a.state='merged' OR (a.state='cleaned' AND EXISTS"
                  " (SELECT 1 FROM events e WHERE e.ref=a.id AND e.kind='merged'))))")


def versions_root():
    """The folder that `ork install` keeps one folder per version of ork in."""
    return os.path.expanduser("~/.local/share/orkestra-cli")


def version_of(script):
    """The version whose folder in versions_root() holds this cli/ork.py, real paths compared; else None."""
    cli = os.path.dirname(os.path.realpath(script))
    folder = os.path.dirname(cli)
    name = os.path.basename(folder)
    ours = os.path.basename(cli) == "cli" and os.path.dirname(folder) == os.path.realpath(versions_root())
    return name if ours and not name.startswith(".") else None


def lasting_script():
    """The path of ork.py for a file that outlives a version: through R/current when this ork is a version in R."""
    return os.path.join(versions_root(), "current", "cli", "ork.py") if version_of(ORK_SCRIPT) else ORK_SCRIPT


class Refused(Exception):
    """A rule says no. Exit 3."""


class Failed(Exception):
    """A check failed. Exit 1."""


class Damaged(Failed):
    """ork.db is damaged. Exit DAMAGED_EXIT."""


class ChecksFailed(Failed):
    """GitHub checks failed on the verified head (pr_merge's "PR #<n> checks failed: ..."). Exit 1."""


class Stopped(Failed):
    """A command was stopped at its time limit. Exit 1."""


class Usage(Exception):
    """Bad input or state. Exit 2."""


def task_merged(c, job, n) -> bool:
    """True when an implement attempt of task <job> T<n> with a head was merged: it is in state merged, or in state
    cleaned with a merged event. A cleaned attempt without that event was thrown away, not merged."""
    return c.execute(f"SELECT 1 FROM attempts a WHERE a.job=? AND a.n=? AND {MERGED_ATTEMPT}",
                     (job, n)).fetchone() is not None


def _build_git(*args) -> str | None:
    """Stdout of a read-only git call on CHECKOUT, or None on any failure (OSError, timeout, non-zero exit)."""
    try:
        r = subprocess.run(["git", "--no-optional-locks", *git_safe_args(), "-C", CHECKOUT, *args],
                           capture_output=True, text=True, errors="replace", timeout=10,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return r.stdout if r.returncode == 0 else None


def _compute_runner_build() -> str:
    top = _build_git("rev-parse", "--show-toplevel")
    if top is None or os.path.realpath(top.strip()) != os.path.realpath(CHECKOUT):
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
    CHECKOUT is not the top of its own git work tree. Computed on first use, then cached for the process."""
    global _RUNNER_BUILD
    if _RUNNER_BUILD is None:
        try:
            _RUNNER_BUILD = _compute_runner_build()
        except Exception:
            _RUNNER_BUILD = "unknown"
    return _RUNNER_BUILD


OTHER_REPOSITORY = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE")

NO_BACKGROUND_PRUNE = "maintenance.worktree-prune.auto"


def keep_new_worktrees():
    """Tell every git this process starts not to prune worktrees in its background maintenance. A commit, fetch or merge
    starts one that holds no lock of ork and removes the entry of a worktree that `git worktree add` is still making."""
    n = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
    if NO_BACKGROUND_PRUNE not in [os.environ.get(f"GIT_CONFIG_KEY_{i}") for i in range(n)]:
        os.environ.update({f"GIT_CONFIG_KEY_{n}": NO_BACKGROUND_PRUNE, f"GIT_CONFIG_VALUE_{n}": "0",
                           "GIT_CONFIG_COUNT": str(n + 1)})


def end_silent_transfers():
    """Tell every git this process starts to give up a transfer over HTTP that moved no byte for 5 minutes: git has no
    limit of its own, and a fetch that waits for a silent server holds the repo lock, which stops every loop of the
    repository. A slow transfer moves bytes, and git's server sends a few every 5 seconds while it packs or runs the hooks
    of a push; they are so few that a limit of 2 minutes cut such a push, so do not lower this one."""
    os.environ.setdefault("GIT_HTTP_LOW_SPEED_LIMIT", "1")
    os.environ.setdefault("GIT_HTTP_LOW_SPEED_TIME", "300")


def load_env(script):
    """Read the ORK_* environment, and drop the git variables that a git hook or `git rebase --exec` sets for its own
    repository: they win over `git -C`, so every git call of ork would go there (#376). ork.py calls it each time it is
    executed, so a reload reads it again; every module reads these names as core.<name>."""
    global STATE, WT_ROOT, BRIEFS, GH, GITEA_ENV, ORK_SCRIPT
    for name in OTHER_REPOSITORY:
        os.environ.pop(name, None)
    keep_new_worktrees()
    end_silent_transfers()
    STATE = os.path.expanduser(os.environ.get("ORK_STATE", "~/.local/state/orkestra"))
    WT_ROOT = os.path.expanduser(os.environ.get("ORK_WORKTREES", "~/.local/share/orkestra/worktrees"))
    BRIEFS = os.path.expanduser(os.environ.get("ORK_BRIEFS") or (os.path.join(STATE, "briefs") if "ORK_STATE" in os.environ
                                                                   else "~/.local/share/orkestra/briefs"))
    GH = os.environ.get("ORK_GH", "gh")
    GITEA_ENV = os.path.expanduser(os.environ.get("ORK_GITEA_ENV", "~/.config/orkestra/gitea.env"))
    ORK_SCRIPT = os.path.abspath(script)


load_env(os.path.join(CHECKOUT, "cli", "ork.py"))
