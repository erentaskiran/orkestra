"""GitHub pull requests through gh: checks and merge."""
import json
import subprocess
import time

from ..attempt import settle
from ..state import core
from ..state.config import not_posted
from ..state.core import Failed, get_attempt, git, sh, tail


CHECKS = "waiting for checks: "
QUEUED = "GitHub took the merge, but the PR is not merged yet (a merge queue?)"
GH_LIMIT_S = 60
LOG_LIMIT_S = 600
LOCK_WAIT_S = 10


def gh(*args, repo=None, check=True):
    return sh([core.GH, *args], cwd=repo, check=check, limit=GH_LIMIT_S)


def failed_log(repo, jid):
    """(log, error) of the failed steps of the Actions job jid: error is what gh said and log "" when it gave none.
    Bytes that are not UTF-8 are replaced: a job may print anything."""
    try:
        p = subprocess.run([core.GH, "run", "view", "--job", jid, "--log-failed"], cwd=repo, stdin=subprocess.DEVNULL,
                           capture_output=True, encoding="utf-8", errors="replace", timeout=LOG_LIMIT_S)
    except subprocess.TimeoutExpired:
        return "", f"gh run view gave no answer in {LOG_LIMIT_S:g} s"
    return ("", p.stderr or p.stdout) if p.returncode else (p.stdout, "")


def first_line(out):
    """The first line gh printed, which names the outage, the ended login or the refusal."""
    return (out.strip().splitlines() or ["no output"])[0][:200]


def read_checks(out):
    """The list of check dicts in gh pr checks --json output (the first line starting with `[`, else the whole
    text), else None."""
    lines = [x for x in out.splitlines() if x.startswith("[")]
    for text in (lines[0] if lines else out, out):
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if isinstance(data, list) and all(isinstance(x, dict) for x in data):
            return data
    return None


def pr_same(job, at):
    """Failed unless PR at['pr'] still has the verified head and goes into the base of job: every trial ran on that one
    (#507). An unreadable answer is Failed with what gh said."""
    n = at["pr"]
    code, out = gh("pr", "view", str(n), "--json", "headRefOid,baseRefName,state", repo=job["repo"], check=False)
    try:
        info = {} if code else json.loads(out)
        sha, base = info.get("headRefOid") or "", info.get("baseRefName")
    except (ValueError, AttributeError):
        sha = base = ""
    if sha != at["head"]:
        shown = sha[:12] or f"? ({first_line(out)})"
        raise Failed(f"PR #{n} not merged: PR head {shown} is not the verified head {at['head'][:12]}")
    if base != job["base"]:
        raise Failed(f"PR #{n} not merged: {other_base(job, at, base, info.get('state') == 'MERGED')}")


def base_ways(job, at, base):
    """What a person can change when the PR goes into base and job lands into another one."""
    return f"change the base of PR #{at['pr']} to {job['base']}" + (f" or run ork plan-set {job['id']} --base {base}" if base else "")


def merged_elsewhere(job, base):
    """Why a PR that was merged into base is not merged for job, and the ways on. After a squash or a rebase of base its
    merge commit is not in the job's base, so nothing shows that the work is there."""
    return (f"it was merged into {base or '?'}, and the base of job {job['id']} is {job['base']}: merge {base or 'that branch'} "
            f"into {job['base']} with a merge commit (no squash, no rebase), "
            + (f"or run ork plan-set {job['id']} --base {base} if the job belongs there, " if base else "")
            + "or cancel the loop and run the task again")


def other_base(job, at, base, merged=False):
    """Why a PR into base, None when the forge did not name it, is not merged for job, and the ways on; merged when a
    person has merged it there."""
    if merged:
        return merged_elsewhere(job, base)
    return f"it goes into {base or '?'}, and the base of job {job['id']} is {job['base']}; {base_ways(job, at, base)}"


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


def pr_merge(c, job, at, method, *, before_merge, still, expect=(), hold=False):
    """D15: merge GitHub PR at['pr'] with --match-head-commit only once every check on the verified head passed
    and each name of expect is among them (pr_checks). Returns (how, pending): "waiting" with the pending check
    names, "stopped" with the reason of before_merge, or "merged". Failed checks, a moved head or a refused merge are
    Failed, logged as merge-refused. With hold nothing is merged: "ready" where gh pr merge would be called.
    After a gh pr merge that did not end with success the PR is read once, because GitHub may have merged it. When it is
    not merged and gh pr merge was cut off, that is not known for sure: merge-waiting and Failed.
    A refused merge is never queued with --auto: GitHub would merge later without a look at the base and at a review
    that blocked meanwhile (#507). gh's advice to add --auto or --admin is left out, because it goes around the checks
    of ork. Where the base has a merge queue gh exits 0 with the PR still open: that is "waiting" too. A PR that
    was closed meanwhile is Failed.
    before_merge runs once no check is pending or failed, and ends with attempt/gate's
    last_look, because a trial in it can take minutes. A non-empty str it returns is a reason to wait: merge-waiting,
    ("stopped", [reason]), or "waiting" with the names when a check became pending again, no gh pr merge. A Failed out of
    it is logged like the others.
    The caller does not hold the state lock: all this asks GitHub. Then the lock is taken, still (attempt/gate's compared)
    looks at ork.db again and gives a reason to wait or None, and the lock is held until the result of gh pr merge is
    committed, so that a cancel or a review comes before the merge and stops it, or after it. A wait of more than
    LOCK_WAIT_S for the lock is a reason too: GitHub does not look whether the base moved since before_merge.
    merge-called is committed directly before gh pr merge: a call that is cut off can leave a queue entry, which
    loop/takeback takes back once the attempt is not approved any more."""
    try:
        pending, failed = pr_checks(job, at, expect)
        if failed:
            raise core.ChecksFailed(f"PR #{at['pr']} checks failed: {', '.join(failed)}")
    except Failed as e:
        core.event(c, job["id"], at["id"], "merge-refused", str(e))
        c.commit()
        raise
    if pending:
        core.event(c, job["id"], at["id"], "merge-waiting", CHECKS + ", ".join(pending))
        c.commit()
        return "waiting", pending
    try:
        wait = before_merge()
    except Failed as e:
        core.event(c, job["id"], at["id"], "merge-refused", tail(str(e), 3))
        c.commit()
        raise
    if wait:
        core.event(c, job["id"], at["id"], "merge-waiting", wait)
        c.commit()
        return ("waiting" if wait.startswith(CHECKS) else "stopped"), [wait.removeprefix(CHECKS)]
    asked = time.monotonic()
    with core.locked():
        waited = time.monotonic() - asked
        wait = still()
        if not wait and waited > LOCK_WAIT_S:
            wait = f"ork waited {waited:.0f} s for its state lock, and the base can have moved since; {again(job, at)}"
        if wait:
            core.event(c, job["id"], at["id"], "merge-waiting", wait)
            c.commit()
            return "stopped", [wait]
        if hold:
            return "ready", []
        core.event(c, job["id"], at["id"], "merge-called", f"PR #{at['pr']} at {at['head']}")
        c.commit()
        args = ["pr", "merge", str(at["pr"]), method, "--match-head-commit", at["head"]]
        code, out = gh(*args, repo=job["repo"], check=False)
        settle.settle_pr(c, job, get_attempt(c, at["id"]), held=True)
        at = get_attempt(c, at["id"])
        if at["state"] == "merged":
            return "merged", []
        if at["state"] == "kept":
            raise Failed(f"PR #{at['pr']} not merged: the attempt is kept ({at['note']})")
        if not code:
            core.event(c, job["id"], at["id"], "merge-waiting", QUEUED)
            c.commit()
            return "waiting", [QUEUED]
        cut = code == core.NO_ANSWER
        out = "\n".join(x for x in out.splitlines() if "add the `--" not in x)
        why = f"it is not known whether PR #{at['pr']} was merged" if cut else f"PR #{at['pr']} not merged"
        core.event(c, job["id"], at["id"], "merge-waiting" if cut else "merge-refused",
                   f"{why}: {out}" if cut else tail(out, 3))
        c.commit()
        raise Failed(f"{why}; ork reconcile asks again:\n{tail(out)}")


def again(job, at):
    """Who looks at a merge again that was stopped in the last moment. ork reconcile merges nothing on Gitea."""
    command = f"land {at['id']}" if job["landing"] == "gitea" else f"reconcile {job['id']}"
    return f"a loop looks again by itself, by hand run ork {command}"


def pr_waiting(at, how, pending):
    """The line ork land and ork reconcile print for a PR pr_merge left open."""
    return f"PR #{at['pr']} open, {'not merged: ' if how == 'stopped' else CHECKS}{', '.join(pending)}"
