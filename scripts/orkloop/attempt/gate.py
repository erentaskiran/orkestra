"""The last look before a merge: every fact that decides it, read again."""
from . import landing, tree, trial
from ..forge import gitea, pull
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


FACTS = (checks, base, request, target, approval)


def last_look(c, job, at, tried, expect=tuple):
    """Why attempt at may not be merged at this moment, None when it may. Every way to a merge calls this directly before
    the call that merges, and tests/attempt/test_gate.py tries each way with each fact out of date. A reason that can
    pass by itself is returned; Failed and Refused are raised. job and at are the rows the caller decided on;
    tried(base) says why the trial that passed does not hold for that base, None when it does; expect() gives the names
    of the expected checks. The rows of ork.db are read last: that takes no time, so no change is missed there."""
    for fact in FACTS:
        why = fact(c, job, at, tried, expect)
        if why:
            return why
    return None
