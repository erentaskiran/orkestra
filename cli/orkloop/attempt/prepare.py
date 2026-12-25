"""Fresh worktrees, the job's SETUP, commands with a time limit, and programs that a loop would not find."""
import contextlib
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time

from ..sandbox.isolation import git_safe_args
from ..state import core
from ..state.core import Failed, git, sh, tail

LOOK_S = 1
NOT_JUDGED = re.compile(r"[;|`$(){}<>\n\\#*?]|(?<!&)&(?!&)")
HARMLESS = {"cd", "echo", "false", "printf", "pwd", "set", "test", "true", "ulimit", "umask", "[", ":"}
SHELL_WORDS = set("""alias bg bind break builtin caller case command compgen complete compopt continue coproc declare dirs disown
    do done elif else enable esac eval exec exit export fc fg fi for function getopts hash help history if in jobs kill let
    local logout mapfile popd pushd read readarray readonly return select shift shopt source suspend then time times trap type
    typeset unalias unset until wait while .""".split())


def setup_cmd(job):
    """The job's SETUP, or None. "none", "-" and blanks mean no setup."""
    s = (job["setup"] or "").strip()
    return None if s.lower() in ("", "none", "-", "n/a") else s


def _unlock_dead_runs(repo):
    """Remove git's lock from each worktree entry of repo that names STATE/trial/p<pid>-*/wt, with or without that
    folder, when process pid no longer lives: a run of in_fresh_worktree killed during `git worktree add` leaves it,
    and git then does not prune the entry. All other locks stay. The caller holds the lock of repo."""
    root = os.path.realpath(os.path.join(core.STATE, "trial"))
    common = git(repo, "rev-parse", "--git-common-dir", check=False)
    for entry, parent, folder in core.worktree_entries(repo, common):
        above, run = os.path.split(parent)
        m = re.match(r"p([0-9]+)-", run)
        if folder == "wt" and above == root and m and not core.process_lives(int(m.group(1))):
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(entry, "locked"))


def in_fresh_worktree(job, base, fn, held=False):
    """Run fn(wt) in a throwaway detached worktree at base, after the job's SETUP. It lives under STATE/trial/
    (B4: never under $TMPDIR), named after this process so the loop runner removes it only once that is gone.
    Unless held, the add and the remove+prune each run under the job's repo lock and fn(wt) runs unlocked;
    held means the caller already holds that repo lock. The add runs none of the user's hooks (#614).
    A run that is killed during the add leaves its entry locked by git. A later run in that repo that gets as far as
    its remove+prune removes that lock once the killed process no longer lives (_unlock_dead_runs); the prune then
    drops the entry if its folder is gone."""
    root = os.path.join(os.path.abspath(core.STATE), "trial")
    os.makedirs(root, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"p{os.getpid()}-", dir=root) as d:
        wt = os.path.join(d, "wt")
        with contextlib.nullcontext() if held else core.locked(job["repo"]):
            git(job["repo"], *git_safe_args(), "worktree", "add", "-q", "--detach", wt, base)
        try:
            return fn(wt)
        finally:
            with contextlib.nullcontext() if held else core.locked(job["repo"]):
                git(job["repo"], "worktree", "remove", "--force", wt, check=False)
                _unlock_dead_runs(job["repo"])
                git(job["repo"], "worktree", "prune", check=False)


def not_on_path(cmd, step_path):
    """The first program of cmd when a loop certainly does not find it on step_path, its loop.step_path, else None. Only
    a chain of simple commands joined by && is judged, and only up to its first program, because that one can make the
    next, for example in ~/.local/bin. Nothing is said when a word before it can change what is found, such as `.` or
    PATH=, for a program with a /, and when a folder of step_path is relative: it is then one of the worktree."""
    folders = [os.path.expanduser(p) for p in step_path.split(":")]
    if NOT_JUDGED.search(cmd or "") or not all(map(os.path.isabs, folders)):
        return None
    for part in (cmd or "").split("&&"):
        try:
            words = shlex.split(part)
        except ValueError:
            return None
        while words and re.match(r"(?!PATH=)\w+=", words[0]):
            words.pop(0)
        if words and words[0] not in HARMLESS:
            known = words[0] in SHELL_WORDS or not re.fullmatch(r"[\w.+-]*\w[\w.+-]*", words[0])
            return None if known or shutil.which(words[0], path=os.pathsep.join(folders)) else words[0]
    return None


def path_problems(cmds, step_path):
    """One line for each of cmds, {name: command}, that starts with a program that no loop would find."""
    out = []
    for name, cmd in cmds.items():
        program = not_on_path(cmd, step_path)
        if program:
            here = shutil.which(program)
            out.append(f"a loop does not find {program}, a program of {name}: its PATH is loop.step_path, {step_path}"
                       + (f", and not that of your shell, which has {here}" if here else "")
                       + ". Let ork plan-set --setup install it in the worktree and call it by its path there, such as "
                         f".venv/bin/{program}, or install it in a folder of that PATH")
    return out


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
