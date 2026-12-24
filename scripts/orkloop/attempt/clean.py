"""Removes worktrees and branches that are safe to remove (ork clean, cleanup)."""
import contextlib
import os

from . import states
from ..forge import gitea, pull
from ..state import core, schema
from .tree import base_ref
from ..forge.gitea import message
from ..state.core import Failed, get_attempt, get_job, git, now, repo_locks, sh, task_merged


def removable(c, at):
    """(yes/no, why). The only place that decides what may be deleted. An attempt whose loop is not done or
    cancelled is never removable, whatever its state."""
    lp = c.execute("SELECT id, phase, state FROM loops WHERE attempt=? AND state NOT IN ('done','cancelled') "
                   "ORDER BY id LIMIT 1", (at["id"],)).fetchone()
    if lp:
        return False, f"loop live: L{lp['id']} {lp['phase']}/{lp['state']}"
    s = at["state"]
    if s == "merged":
        return True, "merged"
    if s == "superseded":
        return (True, "superseded, task merged") if task_merged(c, at["job"], at["n"]) \
            else (False, "superseded, but its task is not merged yet")
    if s == "discarded":
        return True, "discarded by the user"
    return False, s


@contextlib.contextmanager
def recording(c):
    """The state lock for one record of a cleaning, which is committed before the lock is given back."""
    with core.locked():
        yield
        c.commit()


def clean_now(c, at, dry=False):
    """clean_one with each record made under the state lock and committed at once. The caller holds the repo lock of
    the attempt's job and not the state lock."""
    return clean_one(c, at, dry, lambda: recording(c))


def clean_one(c, at, dry, writing=contextlib.nullcontext):
    """Clean one attempt, or only describe it when dry. Without dry the caller holds the repo lock of the
    attempt's job, taken before the state lock. Git and the forge are asked outside of writing(), which surrounds each
    write to ork.db."""
    job = get_job(c, at["job"])
    repo = job["repo"]
    ok, why = removable(c, at)
    if not ok:
        return f"keep   {at['id']} ({why})"
    steps = []
    def keep(why):
        if not dry:
            with writing():
                if at["state"] == "merged":
                    c.execute("UPDATE attempts SET note=?, updated=? WHERE id=?",
                              (f"leftover kept: {why}", now(), at["id"]))
                else:
                    states.move(c, at, "kept", why)
        return f"keep   {at['id']} ({why})"

    if at["wt"] and os.path.isdir(at["wt"]):
        if git(at["wt"], "status", "--porcelain", check=False):
            return keep(f"uncommitted files in {at['wt']}")
        steps.append(("worktree", ["git", "-C", repo, "worktree", "remove", at["wt"]]))
    local = git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{at['branch']}", check=False)
    if local:
        if at["state"] == "merged" and sh(["git", "-C", repo, "merge-base", "--is-ancestor", local,
                                           base_ref(job)], check=False)[0] == 0:
            steps.append(("branch", ["git", "-C", repo, "branch", "-D", at["branch"]]))
        elif local == at["head"]:
            steps.append(("branch", ["git", "-C", repo, "branch", "-D", at["branch"]]))
        else:
            return keep(f"branch tip {local[:12]} != recorded head; unreviewed commits")
    if job["landing"] in ("pr", "gitea"):
        code, out = sh(["git", "-C", repo, "ls-remote", "--heads", "origin", at["branch"]], check=False,
                       limit=core.REMOTE_LIMIT_S)
        if code == core.NO_ANSWER:
            return f"keep   {at['id']} ({out})"
        if out.strip():
            if at["pr"] and at["state"] != "merged":
                steps.append(("close pr", (lambda: gitea_close(repo, at["pr"])) if job["landing"] == "gitea"
                              else lambda: pull.gh("pr", "close", str(at["pr"]), repo=repo)))
            steps.append(("remote", lambda: sh(["git", "-C", repo, "push", "-q", "origin", "--delete", at["branch"]],
                                               limit=core.PUSH_LIMIT_S)))
    label = f"remove {at['id']} ({why}): " + (", ".join(s for s, _ in steps) or "nothing left")
    if dry:
        return label
    for name, cmd in steps:
        cmd() if callable(cmd) else sh(cmd, cwd=repo)
    with writing():
        if at["state"] != "merged":
            core.event(c, at["job"], at["id"], "removed", f"head {at['head']} branch {at['branch']} pr {at['pr']}")
        states.move(c, at, "cleaned")
    git(repo, "worktree", "prune", check=False)
    parent = os.path.dirname(at["wt"] or "")
    for d in (parent, os.path.dirname(parent)):
        with contextlib.suppress(OSError):
            os.rmdir(d)
    return label


def gitea_close(repo, n):
    status, body = gitea.Gitea(repo).call("PATCH", f"/pulls/{n}", {"state": "closed"})
    if status not in (200, 201):
        raise Failed(f"Gitea did not close PR #{n} (HTTP {status}): {message(body)}")


def cmd_clean(a):
    c0 = schema.db()
    with repo_locks(c0, get_attempt(c0, a.id)["job"] if a.id else a.job):
        with core.locked():
            c = schema.db()
            rows = [get_attempt(c, a.id)] if a.id else c.execute(
                "SELECT * FROM attempts WHERE state IN ('merged','superseded','discarded')"
                + (" AND job=?" if a.job else ""), ((a.job,) if a.job else ())).fetchall()
        for at in rows:
            print(clean_now(c, at, a.dry_run))


def cmd_cleanup(a):
    c = schema.db()
    print("== from the ledger ==")
    for at in c.execute("SELECT * FROM attempts WHERE state != 'cleaned' ORDER BY job, n, a").fetchall():
        print(clean_one(c, at, True))
    print("== not mine (never touched) ==")
    known_wt = {r["wt"] for r in c.execute("SELECT wt FROM attempts")}
    for repo in {r["repo"] for r in c.execute("SELECT repo FROM jobs WHERE repo IS NOT NULL")}:
        for line in git(repo, "worktree", "list", "--porcelain", check=False).splitlines():
            if line.startswith("worktree "):
                p = line[9:]
                if p != repo and p not in known_wt:
                    print(f"{repo}: worktree {p}")
    if not a.dry_run:
        print("== cleaning ==")
        with repo_locks(schema.db()):
            with core.locked():
                c = schema.db()
                rows = c.execute("SELECT * FROM attempts WHERE state IN ('merged','superseded','discarded')").fetchall()
            for at in rows:
                print(clean_now(c, at))


def args_clean(s):
    x = s.add_parser("clean", help="remove what is safe to remove")
    x.add_argument("id", nargs="?"); x.add_argument("--job"); x.add_argument("--dry-run", action="store_true")
    x.set_defaults(f=cmd_clean)


def args_cleanup(s):
    x = s.add_parser("cleanup", help="list what can go, what is kept, what is not mine, then remove"
                                           " what can go (--dry-run only lists)")
    x.add_argument("--dry-run", action="store_true"); x.set_defaults(f=cmd_cleanup)
