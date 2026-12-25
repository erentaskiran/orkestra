"""The last look before a merge: every fact that decides it, read again."""
from . import landing, tree, trial
from ..forge import gitea, issue_claim, issues, pull
from ..loop.issue import run_of
from ..state import core


def checks(_c, job, at, _tried, expect):
    """The PR's checks passed on the verified head, and each expected name is among them."""
    if trial.lands_locally(job, at):
        return None
    if job["landing"] == "gitea":
        return gitea.gate_problem(*gitea.gitea_gates(gitea.Gitea(job["repo"]), at["pr"], at["head"], expect())[3:])
    pending, failed = pull.pr_checks(job, at, expect())
    if failed:
        raise core.ChecksFailed(f"PR #{at['pr']} checks failed: {', '.join(failed)}")
    return pull.CHECKS + ", ".join(pending) if pending else None


def issue_moved(repo, row):
    """Why the work of an issue_runs row must stop, None while its issue is open and as it was when the work began. One
    line without a word of the issue: the land step looks for network errors in it. Failed when it cannot be read."""
    now, name = issues.read(repo, row["repo"], row["number"]), f"issue #{row['number']}"
    if now["state"] != "OPEN":
        return f"{name} is closed; reopen it and run ork loop resume, or run ork loop cancel"
    if issues.digest(now["title"], now["body"]) != row["hash"]:
        return (f"the title or text of {name} changed since the work began; undo the edit and run ork loop resume, "
                "or run ork loop cancel and start again")
    return None


def issue(c, job, at, _tried, _expect):
    """The GitHub issue the task was made from is open and has the title and text the work began with, and no other ork has
    its claim."""
    row = run_of(c, at["job"], at["n"])
    if row is None:
        return None
    try:
        why = issue_moved(job["repo"], row) or issue_claim.elsewhere(job["repo"], row["number"])
    except core.Failed as e:
        return str(e)
    if why:
        raise core.Failed(f"{at['id']} not merged: {why}")
    return None


def base(_c, job, at, tried, _expect):
    """The base holds the commit the attempt stands on, and the trial that passed was of this base."""
    now = tree.fresh_base(job)
    tree.on_base(job, at, now)
    return tried(now)


def request(c, job, at, _tried, _expect):
    """The pull request has the verified head and goes into the base of the job."""
    if job["landing"] == "gitea":
        landing.gitea_same(c, job, at, gitea.Gitea(job["repo"]))
    elif not trial.lands_locally(job, at):
        pull.pr_same(job, at)


def target(c, job, at, _tried, _expect):
    """The job still lands the same way into the same base."""
    now = core.get_job(c, job["id"])
    if (now["landing"], now["base"]) == (job["landing"], job["base"]):
        return None
    again = f"ork land {at['id']}" if now["landing"] == "gitea" or not at["pr"] else f"ork reconcile {job['id']}"
    first = f"{pull.base_ways(now, at, job['base'])}, then " if at["pr"] and now["base"] != job["base"] else ""
    return f"job {job['id']} now lands with {now['landing']} into {now['base']}; {first}run {again}"


def approval(c, _job, at, _tried, _expect):
    """The attempt is still approved at the head that is merged. A failed verify, a review or acceptance that does not
    pass, ork loop cancel and ork discard all take the attempt out of these two states."""
    now = core.get_attempt(c, at["id"])
    if now["state"] not in ("approved", "pr_open") or now["head"] != at["head"]:
        raise core.Refused(f"{at['id']} changed before the merge: {now['state']} {(now['head'] or '-')[:12]}")


FACTS = (checks, issue, base, request, target, approval)


def compared(c, job, at, expect, loop=None):
    """(names, still) for pull.pr_merge and landing.gitea_land: names is expect() now, for the checks. still() compares what a
    command or round may have changed in ork.db since then: why the merge waits, None when nothing differs, Refused when the
    attempt is not approved any more. It runs no command, asks nobody and takes no lock; the caller merges directly after it,
    on GitHub under the state lock. loop is that of a land step."""
    def now():
        return expect(), landing.suite_now(c, at, loop)
    before = now()

    def still():
        why = target(c, job, at, None, None) or approval(c, job, at, None, None)
        if why or now() == before:
            return why
        return f"loop.ci.expect, SUITE or SETUP changed since ork looked at the checks and the trial; {pull.again(job, at)}"
    return before[0], still


def last_look(c, job, at, tried, expect=tuple):
    """Why attempt at may not be merged at this moment, None when it may. Every way to a merge calls this directly before
    the call that merges, and cli/tests/attempt/test_gate.py tries each way with each fact out of date. A reason that can
    pass by itself is returned; Failed and Refused are raised. job and at are the rows the caller decided on;
    tried(base) says why the trial that passed does not hold for that base, None when it does; expect() gives the names
    of the expected checks. The rows of ork.db are read last: that takes no time, so no change is missed there."""
    for fact in FACTS:
        why = fact(c, job, at, tried, expect)
        if why:
            return why
    return None
