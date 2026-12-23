"""GitHub pull requests through gh: checks and merge."""
import json
import subprocess

from ..attempt import settle
from ..state import core
from ..state.config import not_posted
from ..state.core import Failed, get_attempt, git, sh, tail


QUEUED = "GitHub took the merge, but the PR is not merged yet (a merge queue?)"


def gh(*args, repo=None, check=True):
    return sh([core.GH, *args], cwd=repo, check=check)


def failed_log(repo, jid):
    """(log, error) of the failed steps of the Actions job jid: error is what gh said and log "" when it gave none.
    Bytes that are not UTF-8 are replaced: a job may print anything."""
    p = subprocess.run([core.GH, "run", "view", "--job", jid, "--log-failed"], cwd=repo, stdin=subprocess.DEVNULL,
                       capture_output=True, encoding="utf-8", errors="replace")
    return ("", p.stderr or p.stdout) if p.returncode else (p.stdout, "")


def first_line(out):
    """The first line gh printed, which names the outage, the ended login or the refusal."""
    return (out.strip().splitlines() or ["no output"])[0][:200]


def pr_same(job, at):
    """Failed unless PR at['pr'] still has the verified head and goes into the base of job: every trial ran on that one
    (#507). An unreadable answer is Failed with what gh said."""
    n = at["pr"]
    code, out = gh("pr", "view", str(n), "--json", "headRefOid,baseRefName", repo=job["repo"], check=False)
    try:
        info = {} if code else json.loads(out)
        sha, base = info.get("headRefOid") or "", info.get("baseRefName")
    except (ValueError, AttributeError):
        sha = base = ""
    if sha != at["head"]:
        shown = sha[:12] or f"? ({first_line(out)})"
        raise Failed(f"PR #{n} not merged: PR head {shown} is not the verified head {at['head'][:12]}")
    if base != job["base"]:
        raise Failed(f"PR #{n} not merged: it goes into {base}, and the base of job {job['id']} is {job['base']}")


def pr_checks(job, at, expect=()):
    """D15: (pending, failed) names of the checks GitHub reports on PR at['pr'], read only while the PR head is
    the verified commit (a moved or unreadable head is Failed, the latter with what gh said; so is
    a PR into another base than the job's, where no trial ran, #507). Buckets pass and skipping count as passed, fail
    and cancel as failed, anything else waits; an unreadable answer waits, and so does
    none posted yet while the head has files in .github/workflows (a head without them has no CI to wait for). A name
    of expect that no check has waits too, after the others."""
    n = at["pr"]
    pr_same(job, at)
    code, out = gh("pr", "checks", str(n), "--json", "name,state,bucket", repo=job["repo"], check=False)
    try:
        checks = json.loads(out)
    except ValueError:
        checks = [] if "no checks reported" in out else None
    if not isinstance(checks, list):
        return [f"GitHub did not answer: {first_line(out)}"], []
    pending, failed = [], []
    for x in checks:
        x = x if isinstance(x, dict) else {}
        bucket, name = x.get("bucket"), x.get("name") or "?"
        if bucket in ("fail", "cancel"):
            failed.append(name)
        elif bucket not in ("pass", "skipping"):
            pending.append(name)
    if not checks and git(job["repo"], "ls-tree", "-r", "--name-only", at["head"], ".github/workflows", check=False):
        pending.append("none posted yet")
    posted = {x.get("name") for x in checks if isinstance(x, dict)}
    pending += [not_posted(name) for name in expect if name not in posted]
    return pending, failed


def pr_merge(c, job, at, method, before_merge=None, expect=()):
    """D15: merge GitHub PR at['pr'] with --match-head-commit only once every check on the verified head passed
    and each name of expect is among them (pr_checks). Returns (how, pending): "waiting" with the pending check
    names, or "merged". Failed checks, a moved head or a refused merge are Failed, logged as merge-refused.
    A refused merge is never queued with --auto: GitHub would merge later without a look at the base and at a review
    that blocked meanwhile (#507). gh's advice to add --auto or --admin is left out, because it goes around the checks
    of ork. Where the base has a merge queue gh exits 0 with the PR still open: that is "waiting" too. A PR that
    was closed meanwhile is Failed.
    before_merge, when given, runs once no check is pending or failed, right before gh pr merge; a non-empty str it
    returns is a reason to wait: merge-waiting, ("waiting", [reason]), no gh pr merge. It may run a trial for minutes,
    so pr_same is asked again after it."""
    try:
        pending, failed = pr_checks(job, at, expect)
        if failed:
            raise core.ChecksFailed(f"PR #{at['pr']} checks failed: {', '.join(failed)}")
    except Failed as e:
        core.event(c, job["id"], at["id"], "merge-refused", str(e))
        c.commit()
        raise
    if pending:
        core.event(c, job["id"], at["id"], "merge-waiting", f"waiting for checks: {', '.join(pending)}")
        c.commit()
        return "waiting", pending
    wait = before_merge() if before_merge else None
    if isinstance(wait, str) and wait:
        core.event(c, job["id"], at["id"], "merge-waiting", wait)
        c.commit()
        return "waiting", [wait]
    if before_merge:
        try:
            pr_same(job, at)
        except Failed as e:
            core.event(c, job["id"], at["id"], "merge-refused", str(e))
            c.commit()
            raise
    args = ["pr", "merge", str(at["pr"]), method, "--match-head-commit", at["head"]]
    code, out = gh(*args, repo=job["repo"], check=False)
    if code:
        out = "\n".join(x for x in out.splitlines() if "add the `--" not in x)
        core.event(c, job["id"], at["id"], "merge-refused", tail(out, 3))
        c.commit()
        raise Failed(f"PR #{at['pr']} not merged; ork reconcile asks again:\n{tail(out)}")
    settle.settle_pr(c, job, get_attempt(c, at["id"]))
    at = get_attempt(c, at["id"])
    if at["state"] == "pr_open":
        core.event(c, job["id"], at["id"], "merge-waiting", QUEUED)
    c.commit()
    if at["state"] == "kept":
        raise Failed(f"PR #{at['pr']} not merged: the attempt is kept ({at['note']})")
    return ("waiting", [QUEUED]) if at["state"] == "pr_open" else ("merged", [])


def pr_waiting(at, pending):
    """The line ork land and ork reconcile print for a PR pr_merge left open."""
    return f"PR #{at['pr']} open, waiting for checks: {', '.join(pending)}"
