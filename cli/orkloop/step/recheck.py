"""The recheck step: checks one built promise at the newest base (#432).

It holds the repo lock only to fetch and for the worktree, never the state lock, and writes no row: loop/recheck
collects its result."""
import json
import os

from . import proofrun, steps
from ..attempt import proofs
from ..guards import proof
from ..plan import recheck as rule
from ..state import core


ITEM = "item.json"


def run_in(c, ctx, repo, command):
    """run for rule.judge: the proof in the step sandbox."""
    limit = proofs.PROOF_LIMIT_S

    def run(sha):
        try:
            err, _k, rc, out, _tampered = proofrun.run_proof(c, ctx, repo, sha, command, limit_min=limit / 60)
        except core.Failed as e:
            return "none", 0, rule.spec.one_line(str(e))
        took = ctx.get("proof_s", 0)
        if rc == 124 or rc == 137 and took >= limit:
            return "stopped", took, ""
        if err:
            return "none", took, rule.spec.one_line(err)
        return "passed" if proof.passed(rc, out) else "red", took, ""
    return run


def step_recheck(c, ctx):
    """One check of the promise in D/item.json: event checked with the result for rule.store, or away when origin gave
    no answer, which says nothing about the promise."""
    with open(os.path.join(ctx["unit"]["dir"], ITEM)) as f:
        item = json.load(f)
    job = core.get_job(c, item["job"])
    try:
        newest = rule.newest_base(job)
    except core.Failed as e:
        return {"event": "away", "detail": str(e)}
    if newest[0]:
        ctx.update(loop={"id": None, "job": item["job"], "n": item["n"]}, cfg=item["cfg"],
                   common=steps.loop_common(c, {"job": item["job"]}),
                   pkg=os.path.join(os.path.abspath(core.STATE), "pkgcache", os.path.basename(job["repo"])))
    result = rule.check(c, item, job, newest, run_in(c, ctx, job["repo"], item["command"]), proofs.PROOF_LIMIT_S, again=False)
    return {"event": "checked", "detail": result["row"]["word"], "result": result}
