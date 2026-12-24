"""The start step and the trial worktree."""
import argparse
import contextlib
import io
import json
import os
import shlex
import shutil
import stat

from . import redphase, steps
from ..attempt import create, gate
from ..forge import issue_claim
from ..loop import store
from ..loop.issue import run_of
from ..plan import tasks
from ..round import dirs
from ..state import core
from ..guards.guards import parse_junit
from ..sandbox.isolation import git_config_hash, worktree_pointer_ok
from ..state.core import Refused, Usage


def held_round(c, u):
    """The round a commit or collect step follows: the last round before it."""
    r = c.execute("SELECT * FROM loop_units WHERE loop=? AND kind='round' AND seq<? ORDER BY seq DESC LIMIT 1",
                  (u["loop"], u["seq"])).fetchone()
    if r is None:
        raise Usage(f"L{u['loop']} u{u['seq']}: no round before this step")
    return r


def git_tamper(ctx, rnd):
    """Design §7.2, S4: the loop worktree's .git must point into the repo's common dir (checked before any git
    call on it), and the hooks and code-executing config must hash as they did when round rnd started. A worktree
    directory that no longer exists is not tampering: it returns worktree-missing."""
    wt, common = ctx["wt"], ctx["common"]
    if not wt or not os.path.isdir(wt):
        return {"event": "worktree-missing", "detail": f"the attempt worktree {wt} is gone (removed by ork clean, "
                                                       f"cleanup or reconcile, or by hand)"}
    if not worktree_pointer_ok(wt, common):
        return {"event": "git-tamper", "detail": f"{wt}/.git does not point to {common}/worktrees/<name>"}
    want = (store.loop_read(rnd["dir"], "githash") or "").strip()
    if not want:
        return {"event": "git-tamper", "detail": f"no git hash was taken when u{rnd['seq']} started"}
    if git_config_hash(common) != want:
        return {"event": "git-tamper", "detail": f"git hooks or core/include/filter/diff/merge config changed "
                                                 f"during u{rnd['seq']}"}
    return None


def _unlock_folders(top):
    """Give the owner all rights on top and every folder below it, so that they can be listed and emptied. No symbolic link
    is followed and no file changes. A folder that cannot be changed stays, and the next git worktree add then fails."""
    folders = [top]
    while folders:
        folder = folders.pop()
        try:
            mode = os.lstat(folder).st_mode
            if not stat.S_ISDIR(mode):
                continue
            if mode & stat.S_IRWXU != stat.S_IRWXU:
                os.chmod(folder, stat.S_IMODE(mode) | stat.S_IRWXU)
            with os.scandir(folder) as entries:
                folders += [e.path for e in entries if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue


def _unlock_entries(repo, path):
    """Remove git's lock from each worktree entry of repo whose file gitdir names path: a step killed during
    `git worktree add` leaves it, and git then neither removes nor prunes the entry. An entry without a gitdir that
    names path keeps its lock."""
    common = steps.step_git(repo, "rev-parse", "--git-common-dir", check=False).rstrip("\n")
    entries = os.path.join(repo, common, "worktrees")
    if not common or not os.path.isdir(entries):
        return
    want = (os.path.realpath(os.path.dirname(path)), os.path.basename(path))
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
        if (os.path.realpath(parent), folder) == want:
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(entry, "locked"))


def drop_trial(repo, path):
    """Remove the trial worktree at path, also one with locked folders, one that git still holds locked or one that git
    no longer knows. The caller holds the lock of repo."""
    _unlock_entries(repo, path)
    if os.path.exists(path):
        _unlock_folders(path)
        steps.step_git(repo, "worktree", "remove", "--force", path, check=False)
        shutil.rmtree(path, ignore_errors=True)
    steps.step_git(repo, "worktree", "prune", check=False)


@contextlib.contextmanager
def trial_worktree(repo, lid, sha, name=""):
    """A fresh trial worktree STATE/trial/L<id><name> at sha (B4, design §4: one per loop and name, so a re-run
    after a kill drops the last; verify's hidden and mutation runs take their own names), removed when the block
    ends."""
    path = os.path.join(os.path.abspath(core.STATE), "trial", f"{dirs.owner(lid)}{name}")

    def drop():
        with core.locked(repo):
            drop_trial(repo, path)

    drop()
    with core.locked(repo):
        steps.step_git(repo, "worktree", "add", "-q", "--detach", path, sha)
    try:
        for p in (".ork-tmp", ".pytest_cache"):
            os.makedirs(os.path.join(path, p), exist_ok=True)
        yield path
    finally:
        drop()


def _issue_refusal(c, loop):
    """Why loop may not start on the GitHub issue its task was made from, None when it may: the issue is not as it was, or
    another task of the same issue is at work in an older loop or by hand, or was made later and is merged. Of two live
    loops only the younger gives way. Failed when the issue cannot be read."""
    row = run_of(c, loop["job"], loop["n"])
    if row is None:
        return None
    why = gate.issue_moved(core.get_job(c, loop["job"])["repo"], row)
    if why:
        return why
    for other in c.execute("SELECT o.job, o.n, (COALESCE(o.created, ''), o.rowid) > (COALESCE(m.created, ''), m.rowid) AS later"
                           " FROM issue_runs m JOIN issue_runs o ON o.repo=m.repo AND o.number=m.number AND o.rowid<>m.rowid"
                           " WHERE m.job=? AND m.n=? ORDER BY o.rowid", (loop["job"], loop["n"])).fetchall():
        what = f"issue #{row['number']}: {other['job']} T{other['n']}, another task of it,"
        work = tasks.live_work(c, other["job"], other["n"])
        if work and not (work[1:].isdecimal() and int(work[1:]) > loop["id"]):
            return f"{what} is at work in {work}; run ork loop resume once that has ended without a merge, or run ork loop cancel"
        if other["later"] and core.task_merged(c, other["job"], other["n"]):
            return f"{what} was made later and is merged; run ork loop cancel"
    return None


def _claim_refusal(c, loop, run):
    """Why loop may not have the claim of its issue, None once this ork has it. A loop that was cancelled meanwhile takes
    none: its claim may be freed already."""
    state = c.execute("SELECT state FROM loops WHERE id=?", (loop["id"],)).fetchone()["state"]
    if state in ("done", "cancelled"):
        return f"L{loop['id']} is {state}"
    return issue_claim.foreign(core.get_job(c, loop["job"])["repo"], run["number"])


def step_start(c, ctx):
    """The GitHub issue of the task is asked for first, also by a re-run (_issue_refusal), then its claim is taken or looked
    at again (_claim_refusal), which a loop queued by an older ork does not have yet.
    Design §14: attempt-new (marker collapsed='loop'), which records the attempt in loops.attempt in the
    commit that makes it, so the loop's own attempt is reused by a re-run after a kill and no other loop's is
    ever taken; then the baseline (T1): loop.suite_junit_cmd in the step sandbox on a trial worktree at the
    attempt's base, after the loop's SETUP when it has one (a SETUP failure fails the step). The baseline's failing
    list holds every test that did not pass on the base, skipped included. No baseline with
    loop.tdd auto turns TDD off, with one tdd-off event (_tdd_off)."""
    loop, u = ctx["loop"], ctx["unit"]
    lid, aid = loop["id"], loop["attempt"]
    refusal = _issue_refusal(c, loop)
    if refusal:
        return {"event": "start-refused", "detail": refusal}
    if aid and core.get_attempt(c, aid)["state"] == "planned":
        aid = None
    run = run_of(c, loop["job"], loop["n"])
    with issue_claim.lock() if run else contextlib.nullcontext():
        refusal = _claim_refusal(c, loop, run) if run else None
        if refusal:
            return {"event": "start-refused", "detail": refusal}
        if not aid:
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    create.cmd_attempt_new(argparse.Namespace(job=loop["job"], n=loop["n"], collapse="loop", loop=lid))
            except Refused as e:
                return {"event": "start-refused", "detail": str(e)}
            aid = json.loads(out.getvalue())["attempt"]
    at = core.get_attempt(c, aid)
    cmd = ctx["cfg"]["loop.suite_junit_cmd"]
    if cmd in ("", "unset"):
        _tdd_off(c, loop, ctx["cfg"], "loop.suite_junit_cmd is unset")
        return {"event": "started", "detail": f"attempt {aid}; loop.suite_junit_cmd unset: no baseline, TDD auto off"}
    have = c.execute("SELECT count FROM baseline WHERE loop=?", (lid,)).fetchone()
    if have:
        return {"event": "started", "detail": f"attempt {aid}; baseline already recorded ({have['count']} tests)"}
    repo = core.get_job(c, loop["job"])["repo"]
    junit_dir = os.path.join(u["dir"], "junit")
    junit = os.path.join(junit_dir, "baseline.xml")
    with trial_worktree(repo, lid, at["base_sha"]) as trial:
        if os.path.exists(junit):
            os.remove(junit)
        err = redphase.setup_trial(c, ctx, trial)
        if not err:
            rc = redphase.step_cmd(ctx, "suite", trial, cmd.replace("{junit}", shlex.quote(junit)), junit_dir)[1]
    if err:
        raise core.Failed(f"{err} before the baseline; see {u['dir']}/c{ctx['k']}")
    try:
        with open(junit) as f:
            ids = parse_junit(f.read())
    except (OSError, ValueError, SyntaxError) as e:
        _tdd_off(c, loop, ctx["cfg"], f"loop.suite_junit_cmd gave no JUnit report on the base (exit {rc})")
        return {"event": "started", "detail": f"attempt {aid}; loop.suite_junit_cmd gave no JUnit report on the "
                                              f"base (exit {rc}; {type(e).__name__}): TDD auto off"}
    failing = sorted(t for t, o in ids.items() if o != "passed")
    with core.locked():
        c.execute("INSERT OR REPLACE INTO baseline(loop, base, test_ids, failing, count) VALUES(?,?,?,?,?)",
                  (lid, at["base_sha"], json.dumps(sorted(ids)), json.dumps(failing), len(ids)))
        c.commit()
    return {"event": "started", "detail": f"attempt {aid}; baseline {len(ids)} tests, {len(failing)} not passed"}


def _tdd_off(c, loop, cfg, why):
    """T1: with loop.tdd auto and no baseline TDD is off; one tdd-off event per loop says so and why."""
    if cfg["loop.tdd"] != "auto" or c.execute("SELECT 1 FROM events WHERE ref=? AND kind='tdd-off'",
                                              (f"L{loop['id']}",)).fetchone():
        return
    with core.locked():
        core.event(c, loop["job"], f"L{loop['id']}", "tdd-off", f"loop.tdd auto is off: {why} (T1); no red round, "
                                                                "no hidden tests, no canaries")
        c.commit()


def commit_text(c, loop, tail):
    """A loop commit message: the task's title on one line, an empty line and tail; only tail without a title."""
    row = c.execute("SELECT title FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()
    title = " ".join((row[0] or "").split()) if row else ""
    return f"{title}\n\n{tail}" if title else tail
