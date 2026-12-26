"""The sync step."""
import os
import shutil
import subprocess
import tempfile

from . import steps
from ..attempt import states, tree
from ..state import core
from ..sandbox.isolation import git_safe_args, worktree_pointer_ok


def sync_due(c, loop):
    """steps.step_due in phase sync: a retry of a lost, timed-out or failed step, only when that step was started
    in phase sync (steps.step_retry), else a sync step."""
    last = c.execute("SELECT * FROM loop_units WHERE loop=? AND outcome IS NOT 'ended' ORDER BY seq DESC LIMIT 1",
                     (loop["id"],)).fetchone()
    if steps.step_retry(loop, last):
        return last["role"], last
    return "sync", None


def _sync_git(wt, *args, env=None):
    return subprocess.run(["git", *git_safe_args(), "-C", wt, *args], capture_output=True, encoding="utf-8",
                          errors="replace", env=env)


def _keep_copy(wt, head, message):
    """Commit on head the files of the index of wt as they are on the disk, without those deleted there, and point a
    ref below refs/ork/ to the commit. The worktree and its index stay as they are. Returns the commit id; raises
    core.Failed when git or the system refuses."""
    def git(*args, env=None):
        p = _sync_git(wt, *args, env=env)
        if p.returncode:
            raise core.Failed(f"git {args[0]}: {p.stderr.strip()[-500:]}")
        return p.stdout.rstrip("\n")

    try:
        with tempfile.TemporaryDirectory(prefix="ork-sync-") as d:
            index = os.path.join(d, "index")
            shutil.copy2(os.path.join(wt, git("rev-parse", "--git-path", "index")), index)
            env = dict(os.environ, GIT_INDEX_FILE=index, GIT_AUTHOR_NAME="ork", GIT_AUTHOR_EMAIL="ork@localhost",
                       GIT_COMMITTER_NAME="ork", GIT_COMMITTER_EMAIL="ork@localhost")
            git("add", "-u", env=env)
            sha = git("commit-tree", git("write-tree", env=env), "-p", head, "-m", message, env=env)
        git("update-ref", f"refs/ork/sync-kept/{sha}", sha)
    except OSError as e:
        raise core.Failed(str(e)) from e
    return sha


def _synced(c, ctx, at, base, sha, detail):
    loop, u = ctx["loop"], ctx["unit"]
    lid = loop["id"]
    with core.locked():
        if sha:
            c.execute("INSERT OR IGNORE INTO loop_commits(loop, unit, sha, role) VALUES(?,?,?,?)",
                      (lid, u["id"], sha, "sync"))
        c.execute("UPDATE attempts SET base_sha=?, head=? WHERE id=?", (base, sha or at["head"], at["id"]))
        if sha and loop["red_head"]:
            c.execute("UPDATE loops SET red_head=? WHERE id=?", (sha, lid))
        if at["state"] != "live":
            states.move(c, core.get_attempt(c, at["id"]), "live", f"synced on {base[:12]} (L{lid} u{u['seq']})")
        core.event(c, loop["job"], f"L{lid}", "synced", f"u{u['seq']} {base[:12]}: {detail}")
        c.commit()
    return {"event": "synced", "detail": detail}


def step_sync(c, ctx):
    """Merge the newest base into the attempt worktree (a --no-ff merge commit, recorded as an ork commit): the
    attempt goes back to live with the new base_sha and head, and the loop on to verify. A conflict leaves the merge
    in progress in the worktree: the attempt goes live with the new base_sha and sync-conflict sends the loop to a
    green round that resolves it. A resolution that git remembers (rerere) is not staged, so that its file counts as
    a conflict. A merge still in progress on the attempt head, left by a step that did not finish, is aborted and
    made anew on the newest base. Before that abort a copy of the files that git tracks there is kept (_keep_copy) and
    named in the event sync-kept; when the copy cannot be made, the step fails without the abort (core.Failed). A step
    whose abort git refuses fails too. A worktree head that is neither the attempt head nor a sync merge of it
    (two parents: the attempt head, then an ancestor of the newest base not already in the attempt head) returns
    git-tamper. A merge that fails with no conflicted files is aborted and fails the step (core.Failed)."""
    loop, u, wt = ctx["loop"], ctx["unit"], ctx["wt"]
    lid = loop["id"]
    at = core.get_attempt(c, loop["attempt"])
    job = core.get_job(c, loop["job"])
    with core.locked(job["repo"]):
        base = tree.fresh_base(job)
        tree.on_base(job, at, base)
        if not worktree_pointer_ok(wt, ctx["common"]):
            return {"event": "git-tamper", "detail": f"{wt}/.git does not point to {ctx['common']}/worktrees/<name>"}
        head = _sync_git(wt, "rev-parse", "HEAD").stdout.strip()
        if head != at["head"]:
            parents = _sync_git(wt, "rev-list", "--parents", "-n1", "HEAD").stdout.split()
            if (len(parents) != 3 or parents[:2] != [head, at["head"]]
                    or _sync_git(wt, "merge-base", "--is-ancestor", parents[2], base).returncode
                    or not _sync_git(wt, "merge-base", "--is-ancestor", parents[2], at["head"]).returncode):
                return {"event": "git-tamper",
                        "detail": f"worktree head moved: HEAD {head[:12]} is not the attempt head "
                                  f"{at['head'][:12]} nor a sync merge of it"}
            return _synced(c, ctx, at, parents[2], head,
                           f"merged {parents[2][:12]} into {at['head'][:12]}: {head}")
        if _sync_git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
            try:
                kept = _keep_copy(wt, head, f"L{lid} u{u['seq']} sync: files of the merge in progress")
            except core.Failed as e:
                raise core.Failed(f"sync of {base[:12]}: cannot keep a copy of the files before the merge left in the "
                                  f"worktree is aborted: {e}") from e
            with core.locked():
                core.event(c, loop["job"], f"L{lid}", "sync-kept",
                           f"u{u['seq']}: copy of the files of the merge in progress; see it with: git show {kept}")
                c.commit()
            p = _sync_git(wt, "merge", "--abort")
            if p.returncode:
                raise core.Failed(f"sync of {base[:12]}: cannot abort the merge left in the worktree: "
                                  f"{p.stderr.strip()[:500]}")
        if _sync_git(wt, "merge-base", "--is-ancestor", base, head).returncode == 0:
            return _synced(c, ctx, at, base, None, f"{base[:12]} is already in {head[:12]}")
        p = _sync_git(wt, "merge", "--no-ff", "--no-edit", "--no-log", "--no-rerere-autoupdate",
                      "-m", f"Merge {job['base']} {base[:12]}", "-m", f"L{lid} u{u['seq']} sync", base)
        if p.returncode:
            names = _sync_git(wt, "diff", "--name-only", "-z", "--diff-filter=U").stdout.split("\0")
            files = [f for f in names if f]
            if not files:
                _sync_git(wt, "merge", "--abort")
                out = "; ".join(x.strip() for x in (p.stdout + p.stderr).splitlines() if x.strip())
                raise core.Failed(f"sync of {base[:12]}: git merge failed with no conflicted files: {out[:500]}")
            with core.locked():
                c.execute("UPDATE attempts SET base_sha=? WHERE id=?", (base, at["id"]))
                if at["state"] != "live":
                    states.move(c, core.get_attempt(c, at["id"]), "live",
                                f"sync conflict on {base[:12]} (L{lid} u{u['seq']})")
                core.event(c, loop["job"], f"L{lid}", "sync-conflict",
                           f"u{u['seq']} {base[:12]}: conflict in {', '.join(files)}")
                c.commit()
            return {"event": "sync-conflict", "detail": "conflict in " + ", ".join(files), "files": files}
        sha = _sync_git(wt, "rev-parse", "HEAD").stdout.strip()
    return _synced(c, ctx, at, base, sha, f"merged {base[:12]} into {head[:12]}: {sha}")
