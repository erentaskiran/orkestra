"""Git facts of a checkout: snapshot, dirty parent, fresh base, changed lines, merge count."""
import os
import re
import tempfile

from ..state import core
from ..state.core import git, sh, task_merged

NAMES = 3
STATUS = ("--no-optional-locks", "-c", "core.quotepath=off", "status", "--porcelain", "--no-renames",
          "--untracked-files=normal", "--ignore-submodules=dirty")


def changed_lines(wt, old, new):
    """Lines added plus removed between two commits (binary files count 0)."""
    total = 0
    for line in git(wt, "diff", "--numstat", old, new).splitlines():
        a, d = line.split("\t")[:2]
        total += (int(a) if a.isdigit() else 0) + (int(d) if d.isdigit() else 0)
    return total


def snap(repo):
    """Tree id of the working tree as it is (tracked + untracked, .gitignore respected)."""
    with tempfile.TemporaryDirectory() as d:
        idx = git(repo, "rev-parse", "--git-path", "index")
        if not os.path.isabs(idx):
            idx = os.path.join(repo, idx)
        tmp = os.path.join(d, "index")
        if os.path.exists(idx):
            with open(idx, "rb") as s, open(tmp, "wb") as t:
                t.write(s.read())
        env = dict(os.environ, GIT_INDEX_FILE=tmp)
        sh(["git", "-C", repo, "add", "-A"], env=env)
        return sh(["git", "-C", repo, "write-tree"], env=env)[1].strip()


def parent_dirty(repo):
    """Uncommitted changes of the parent checkout as {path: blob}. A worker that writes
    into the parent shows up here; merges and pulls (new commits) do not."""
    head = git(repo, "rev-parse", "-q", "--verify", "HEAD^{tree}", check=False)
    if not head:
        head = git(repo, "hash-object", "-t", "tree", "/dev/null")
    out = {}
    for line in git(repo, "diff", "--raw", "--no-renames", head, snap(repo)).splitlines():
        meta, path = line.split("\t", 1)
        out[path] = meta.split()[3]
    return out


def not_ready(job):
    """What keeps ork from a local merge into the checkout of job's repository, "" when nothing: git merges into the
    branch that is checked out there, and would mix the merge with changes that are not committed. git status also sees
    a change that is only staged, and stores no file of the user in the repository."""
    repo = job["repo"]
    branch = git(repo, "branch", "--show-current")
    if branch != job["base"]:
        return f"the checkout {repo} is not on {job['base']} but on {branch or 'no branch'}: check out {job['base']} there"
    names = re.findall(r"(?m)^ ?[MTADRCU?]{1,2} +(.+)$", git(repo, *STATUS))
    if not names:
        return ""
    more = f" and {len(names) - NAMES} more" if len(names) > NAMES else ""
    return (f"the checkout {repo} has changes that are not committed ({', '.join(names[:NAMES])}{more}): commit them or "
            "take them out of it")


def base_ref(job):
    return f"origin/{job['base']}" if job["landing"] in ("pr", "gitea") else job["base"]


def fresh_base(job):
    if job["landing"] in ("pr", "gitea"):
        git(job["repo"], "fetch", "-q", "origin", job["base"])
    return git(job["repo"], "rev-parse", base_ref(job))


def on_base(job, at, base):
    """Refused when the commit that attempt at was made from or last synced on is not in base: somebody rewrote the
    base or gave the job another one, and a merge of the attempt would bring that commit into it."""
    if sh(["git", "-C", job["repo"], "merge-base", "--is-ancestor", at["base_sha"], base], check=False)[0]:
        again = f"{at['job']} {at['n']}"
        raise core.Refused(f"{base_ref(job)} at {base[:12]} does not hold {at['base_sha'][:12]}, on which {at['id']} "
                           "stands: the branch was rewritten, or the job got another base. A merge would bring that "
                           "commit into it. Put the commit back and resume (ork loop resume, by hand ork land or ork "
                           f"reconcile), or start again (ork loop cancel and ork loop enqueue {again}, by hand ork "
                           f"attempt-new {again})")


def record_tip(c, job, at):
    """Write the branch tip as the attempt's head before it is superseded or discarded,
    so the Log holds what is thrown away. Returns the tip."""
    tip = git(job["repo"], "rev-parse", "--verify", "-q", f"refs/heads/{at['branch']}", check=False) \
        if at["branch"] else ""
    if tip and tip != at["head"]:
        c.execute("UPDATE attempts SET head=? WHERE id=?", (tip, at["id"]))
        core.event(c, at["job"], at["id"], "tip", f"recorded head {tip} (was {at['head']})")
    return tip or at["head"]


def merge_count(c, job):
    """(merged, total) for progress lines. A cancelled task that never merged is out of
    scope, so it counts in neither number (close treats it the same way)."""
    merged = total = 0
    for t in c.execute("SELECT n, state FROM tasks WHERE job=?", (job,)).fetchall():
        done = task_merged(c, job, t["n"])
        if done or t["state"] != "cancelled":
            total += 1
            merged += done
    return merged, total
