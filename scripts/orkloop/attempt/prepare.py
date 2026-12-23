"""Fresh worktrees, the job's SETUP, and commands with a time limit."""
import contextlib
import os
import signal
import subprocess
import tempfile
import time

from ..state import core
from ..state.core import Failed, git, sh, tail

LOOK_S = 1


def setup_cmd(job):
    """The job's SETUP, or None. "none", "-" and blanks mean no setup."""
    s = (job["setup"] or "").strip()
    return None if s.lower() in ("", "none", "-", "n/a") else s


def in_fresh_worktree(job, base, fn, held=False):
    """Run fn(wt) in a throwaway detached worktree at base, after the job's SETUP. It lives under STATE/trial/
    (B4: never under $TMPDIR), named after this process so the loop runner removes it only once that is gone.
    Unless held, the add and the remove+prune each run under the job's repo lock and fn(wt) runs unlocked;
    held means the caller already holds that repo lock."""
    root = os.path.join(os.path.abspath(core.STATE), "trial")
    os.makedirs(root, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"p{os.getpid()}-", dir=root) as d:
        wt = os.path.join(d, "wt")
        with contextlib.nullcontext() if held else core.locked(job["repo"]):
            git(job["repo"], "worktree", "add", "-q", "--detach", wt, base)
        try:
            return fn(wt)
        finally:
            with contextlib.nullcontext() if held else core.locked(job["repo"]):
                git(job["repo"], "worktree", "remove", "--force", wt, check=False)
                git(job["repo"], "worktree", "prune", check=False)


def run_setup(job, wt):
    cmd = setup_cmd(job)
    if not cmd:
        return None
    code, out = sh(cmd, cwd=wt, check=False)
    return None if code == 0 else f"SETUP failed in a fresh worktree:\n$ {cmd}\n{tail(out)}"


def output_of(p, limit):
    """p.communicate(timeout=limit)[0], in waits of at most LOOK_S seconds: a signal that arrives just before a wait
    does not end it, so its Python handler runs when that wait is over (#474)."""
    end = time.monotonic() + limit
    while True:
        left = end - time.monotonic()
        try:
            return p.communicate(timeout=min(max(left, 0), LOOK_S))[0]
        except subprocess.TimeoutExpired:
            if left <= LOOK_S:
                raise


def sh_limited(cmd, cwd, limit):
    """sh(cmd, cwd=cwd, check=False) for a shell string, stopped after limit seconds (#418): Failed then.

    The command gets its own session, so that all its processes can be killed. A signal for ork does not reach it
    there: while it runs, SIGTERM and SIGHUP that would end ork at once raise SystemExit instead, Ctrl-C still raises
    KeyboardInterrupt, and whatever ends the wait early kills the command. A signal that arrives while Popen still
    starts the command is only recorded, and raised once the command can be killed. Only the first signal raises;
    later ones are only recorded, so that none keeps the command from being killed (#430). Its output is not read
    after the kill: a process that left the session may keep the pipe open."""
    got, ready = [], False

    def interrupt(number):
        return KeyboardInterrupt() if number == signal.SIGINT else SystemExit(128 + number)

    def stop(number, frame):
        nonlocal ready
        got.append(number)
        if ready:
            ready = False
            raise interrupt(number)

    usual = ((signal.SIGTERM, signal.SIG_DFL), (signal.SIGHUP, signal.SIG_DFL),
             (signal.SIGINT, signal.default_int_handler))
    ours = [(number, handler) for number, handler in usual if signal.getsignal(number) == handler]
    try:
        for number, _ in ours:
            signal.signal(number, stop)
        p = subprocess.Popen(cmd, cwd=cwd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             errors="replace", start_new_session=True)
        try:
            try:
                ready = True
                if got:
                    raise interrupt(got[0])
                out = output_of(p, limit)
            finally:
                ready = False
        except BaseException as e:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(p.pid, signal.SIGKILL)
            p.stdout.close()
            p.wait()
            if isinstance(e, subprocess.TimeoutExpired):
                raise Failed(f"the proof ran longer than {limit / 60:g} minutes and was stopped")
            raise
        return p.returncode, out
    finally:
        ready = False
        for number, handler in ours:
            signal.signal(number, handler)
        if got:
            raise interrupt(got[0])
