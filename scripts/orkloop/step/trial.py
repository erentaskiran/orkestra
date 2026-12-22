"""The trial step."""
import json
import os
import shutil
import subprocess

from . import failure, land, proofrun, pullrequest, steps
from ..attempt import setup, tree as tree_mod, trial
from ..guards import proof
from ..loop import store
from ..round import collect
from ..state import core
from ..sandbox.isolation import git_safe_args


def land_due(c, loop):
    """steps.step_due in phase land: a retry of a lost, timed-out or failed step, only when that step was started
    in phase land (steps.step_retry); a trial step when the last unit is a land step with the verdict trial-due
    and the loop still has its merge wait (a park, a pause and a resume end the wait, so then the land step settles
    the attempt first, also after a failed trial step); else a land step."""
    last = c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq DESC LIMIT 1", (loop["id"],)).fetchone()
    if last is None or last["kind"] != "step" or (last["role"] == "trial" and loop["wait_kind"] != "merge"):
        return "land", None
    if steps.step_retry(loop, last):
        return last["role"], last
    if last["role"] == "land" and last["outcome"] == "ok" and loop["wait_kind"] == "merge":
        verdict = collect.loop_json(store.loop_read(last["dir"], "out.json") or "") or {}
        if verdict.get("event") == "trial-due":
            return "trial", None
    return "land", None


def _failure(u, k, what, rc, cmd):
    """what (exit rc): the failing test ids, the command and failure.failure_excerpt of step command k's output."""
    d = os.path.join(u["dir"], f"c{k}")
    out = (store.loop_read(d, "out.json") or "") + (store.loop_read(d, "err.log") or "")
    return failure.failure_text(what, rc, cmd, out)


def _trial_proofs(c, ctx, job, merged):
    """Each promise proof of the loop's task at the merge commit (proofrun.run_proof): loop_trial's result for the first
    one that did not pass or could not run, else None, and then each is recorded as proof-trial with the tree of the
    merge commit (#385). Their step commands start at c3, after SETUP and the suite. The caller holds no lock."""
    ctx["k"] = 2
    task, passed = (ctx["loop"]["job"], ctx["loop"]["n"]), []
    for pid, cmd in proof.proofs(c, *task):
        err, _k, rc, out, _tampered = proofrun.run_proof(c, ctx, job["repo"], merged, cmd)
        if err:
            return False, f"the proof of {pid} could not run on the newest base: {err}", "env", "setup"
        if not proof.passed(rc, out):
            return (False, failure.failure_text(f"the proof of {pid} does not pass on the newest base", rc, cmd, out),
                    "sync", "proof")
        passed.append((pid, cmd))
    if passed:
        tree = steps.step_git(job["repo"], "rev-parse", f"{merged}^{{tree}}").strip()
        with core.locked():
            for pid, cmd in passed:
                core.record_check(c, *task, "proof-trial", proof.key(pid, cmd), True, tree)
            c.commit()
    return None


def loop_trial(c, ctx, job, head, base):
    """ork.py's trial_merge for a loop (B4, design §14), the caller holding no lock: head merged onto base in
    STATE/trial/L<id>, then the loop's SETUP and SUITE as step commands in the step sandbox, then, after the suite
    passed, each promise proof of the task on the merge commit alone in its own trial (#366). The repo lock is taken
    here around the git operations only (worktree add, the merge, worktree remove); SETUP, the suite and the proofs
    run unlocked. Returns (ok, info, blame, kind): blame "sync" (kind conflict, suite or proof: the attempt is kept,
    the loop syncs the base) or "env" (kind setup, also for a proof that could not run)."""
    repo, u = job["repo"], ctx["unit"]
    path = os.path.join(os.path.abspath(core.STATE), "trial", f"L{ctx['loop']['id']}")

    def drop():
        if os.path.exists(path):
            steps.step_git(repo, "worktree", "remove", "--force", path, check=False)
            shutil.rmtree(path, ignore_errors=True)
        steps.step_git(repo, "worktree", "prune", check=False)

    with core.locked(repo):
        drop()
        steps.step_git(repo, "worktree", "add", "-q", "--detach", path, base)
        try:
            p = subprocess.run(["git", *git_safe_args(), "-C", path, "-c", "user.name=ork", "-c",
                                "user.email=ork@localhost", "merge", "--no-ff", "--no-edit", head],
                               capture_output=True, encoding="utf-8", errors="replace")
        except BaseException:
            drop()
            raise
    try:
        if p.returncode:
            return False, "conflict with the newest base:\n" + core.tail(p.stdout + p.stderr), "sync", "conflict"
        merged = steps.step_git(path, "rev-parse", "HEAD").strip()
        for d in (".ork-tmp", ".pytest_cache"):
            os.makedirs(os.path.join(path, d), exist_ok=True)
        cmd, suite = setup.setup_cmd({"setup": ctx["cfg"]["job.setup"]}), ctx["cfg"]["job.suite"]
        if cmd:
            rc = steps.step_command(ctx, 1, "setup", path, cmd)
            if rc != 0:
                return (False, _failure(u, 1, "SETUP failed in the trial worktree", rc, cmd), "env", "setup")
        if suite:
            rc = steps.step_command(ctx, 2, "suite", path, suite)
            if rc != 0:
                return (False, _failure(u, 2, "suite fails on the newest base", rc, suite), "sync", "suite")
        return _trial_proofs(c, ctx, job, merged) or (True, base, None, None)
    finally:
        with core.locked(repo):
            drop()


def _gates(at, job):
    """The gate state a probe records: "green" for a Gitea pr_open attempt, else None."""
    return "green" if at["state"] == "pr_open" and job["landing"] == "gitea" else None


def _probe(head, base, gates, cfg):
    """What loops.merge_probe holds after a passed trial of head on base with the SUITE and SETUP of cfg."""
    return json.dumps({"head": head, "base": base, "gates": gates, "suite": cfg["job.suite"],
                       "setup": cfg["job.setup"]})


def _moved(c, ctx, job, head, gates, base):
    """None when the stored probe is that of head on base with the SUITE and SETUP the loop has now, UNTRIED when
    only these differ (#415: an older ork stored none), else "base moved since the trial: <old> -> <new>"."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (ctx["loop"]["id"],)).fetchone()
    stored = loop["merge_probe"]
    if stored == _probe(head, base, gates, store.loop_cfg(c, loop)):
        return None
    old = json.loads(stored) if stored else {}
    if old and (old.get("head"), old.get("base"), old.get("gates")) == (head, base, gates):
        return land.UNTRIED
    return f"base moved since the trial: {(old.get('base') or '')[:12]} -> {base[:12]}"


def _trial(c, ctx):
    loop = ctx["loop"]
    at = core.get_attempt(c, loop["attempt"])
    job = core.get_job(c, loop["job"])
    state = pullrequest._settle(c, job, at) if at["state"] == "pr_open" else at["state"]
    if state not in ("approved", "pr_open"):
        return {"event": "trial-pass", "detail": f"attempt {at['id']} is {state}: the land step settles it"}
    at = core.get_attempt(c, at["id"])
    head, gates, lid = at["head"], _gates(at, job), loop["id"]
    with core.locked(job["repo"]):
        base = tree_mod.fresh_base(job)
    if _moved(c, ctx, job, head, gates, base) is None:
        return {"event": "trial-pass", "detail": f"trial of {head[:12]} on {base[:12]} passed before"}
    ok, info, blame, kind = loop_trial(c, ctx, job, head, base)
    with core.locked():
        result = kind or "passed"
        took = kind != "conflict" and land._took_job(c, ctx)
        if took:
            result += ", not stored: the loop took another SUITE or SETUP since"
        elif ok:
            c.execute("UPDATE loops SET merge_probe=? WHERE id=?", (_probe(head, base, gates, ctx["cfg"]), lid))
        core.event(c, job["id"], f"L{lid}", "merge-probe",
                   f"trial merge of {head[:12]} on {base[:12]} (gates {gates}): " + result)
        c.commit()
    if ok or took:
        return {"event": "trial-pass", "detail": f"trial of {head[:12]} on {base[:12]} " + (
            "passed" if ok else "failed with a SUITE or SETUP that the loop no longer has")}
    if kind in ("conflict", "suite", "proof"):
        return {"event": "land-conflict" if kind == "conflict" else "land-suite-red", "detail": info}
    trial.trial_gate(c, job, at, lambda j, h: (ok, info, blame))
    raise core.Failed("TRIAL MERGE FAILED: " + info)


def step_trial(c, ctx):
    """Design §14: the trial step, the only step that runs the trial merge, SETUP and the suite (loop_trial). It
    settles a pr_open attempt first: one merged or closed by hand while the trial waited gets trial-pass without a
    trial, and the land step settles it. Else the newest base is read under the repo lock and a trial runs only
    when (head, base, gates, SUITE, SETUP) differ from loops.merge_probe, which a passed trial stores unless the loop
    took another SUITE or SETUP while it ran (#368: the land step then asks for a new trial). Verdicts: trial-pass,
    land-conflict and land-suite-red (these two end the merge wait). A SETUP failure fails the step. A trial that
    failed on a SUITE or SETUP the loop no longer has is trial-pass too, with nothing stored (#415). A transient
    network error is a merge-pending verdict (`network: <line>`)."""
    v = land._verdict(_trial, c, ctx)
    if v["event"] in ("land-conflict", "land-suite-red"):
        with core.locked():
            store.end_merge_wait(c, ctx["loop"]["id"])
            c.commit()
    return v
