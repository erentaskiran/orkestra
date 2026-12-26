"""The trial step."""
import json
import os
import subprocess

from . import failure, land, proofrun, pullrequest, start, steps
from ..attempt import prepare, settle, tree as tree_mod, trial
from ..forge import pull
from ..guards import proof
from ..loop import store
from ..round import collect
from ..state import core
from ..sandbox.isolation import git_safe_args
from ..state.config import expected_checks


def land_due(c, loop):
    """steps.step_due in phase land: a retry of a lost, timed-out or failed step, only when that step was started
    in phase land (steps.step_retry); a trial step when the last unit is a land step with the verdict trial-due
    and the loop still has its merge wait (a park, a pause and a resume end the wait, so then the land step settles
    the attempt first, also after a failed trial step); else a land step."""
    last = c.execute("SELECT * FROM loop_units WHERE loop=? AND outcome IS NOT 'ended' ORDER BY seq DESC LIMIT 1",
                     (loop["id"],)).fetchone()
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


def _failed(c, ctx, rc, out):
    """Keep for _trial which tests a failed run of this trial names and that did not fail on the base."""
    ctx["failing"] = proofrun.names_not_on_base(c, ctx["loop"]["id"], failure.failing_names(rc, out)) or None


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
            _failed(c, ctx, rc, out)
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


def loop_trial(c, ctx, job, head, base, ci=False):
    """attempt/trial's trial_merge for a loop (B4, design §14), the caller holding no lock: head merged onto base in
    STATE/trial/L<id>, then the loop's SETUP and SUITE as step commands in the step sandbox, then, after the suite
    passed, each promise proof of the task on the merge commit alone in its own trial (#366). The repo lock is taken
    here around the git operations only (worktree add, the merge, worktree remove); SETUP, the suite and the proofs
    run unlocked. With ci the PR's checks run the suite (#342): only the merge and the proofs are done here. Returns
    (ok, info, blame, kind): blame "sync" (kind conflict, suite or proof: the attempt is kept, the loop syncs the
    base) or "env" (kind setup, also for a proof that could not run; kind refused for a merge that git refused without
    a conflict). The merge is not signed."""
    repo, u = job["repo"], ctx["unit"]
    path = os.path.join(os.path.abspath(core.STATE), "trial", f"L{ctx['loop']['id']}")

    with core.locked(repo):
        start.drop_trial(repo, path)
        steps.step_git(repo, "worktree", "add", "-q", "--detach", path, base)
        try:
            p = subprocess.run(["git", *git_safe_args(), "-C", path, "-c", "user.name=ork", "-c",
                                "user.email=ork@localhost", "merge", "--no-ff", "--no-edit", "--no-gpg-sign", head],
                               capture_output=True, encoding="utf-8", errors="replace")
            conflict = p.returncode and steps.step_git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)
        except BaseException:
            start.drop_trial(repo, path)
            raise
    try:
        if p.returncode:
            out = core.tail(p.stdout + p.stderr)
            if not conflict:
                return False, "git refused the trial merge:\n" + out, "env", "refused"
            return False, "conflict with the newest base:\n" + out, "sync", "conflict"
        merged = steps.step_git(path, "rev-parse", "HEAD").strip()
        for d in (".ork-tmp", ".pytest_cache"):
            os.makedirs(os.path.join(path, d), exist_ok=True)
        cmd, suite = prepare.setup_cmd({"setup": ctx["cfg"]["job.setup"]}), ctx["cfg"]["job.suite"]
        if cmd and not ci:
            rc = steps.step_command(ctx, 1, "setup", path, cmd)
            if rc != 0:
                return (False, _failure(u, 1, "SETUP failed in the trial worktree", rc, cmd), "env", "setup")
        if suite and not ci:
            rc = steps.step_command(ctx, 2, "suite", path, suite)
            if rc != 0:
                d = os.path.join(u["dir"], "c2")
                _failed(c, ctx, rc, (store.loop_read(d, "out.json") or "") + (store.loop_read(d, "err.log") or ""))
                return (False, _failure(u, 2, "suite fails on the newest base", rc, suite), "sync", "suite")
        failed = _trial_proofs(c, ctx, job, merged)
        if not failed and (not ci or proof.proofs(c, ctx["loop"]["job"], ctx["loop"]["n"])):
            ctx["failing"] = []
        return failed or (True, base, None, None)
    finally:
        with core.locked(repo):
            start.drop_trial(repo, path)


def _probe(head, base, cfg, ci=False):
    """What loops.merge_probe holds after a passed trial of head on base with the SUITE and SETUP of cfg; ci: that
    trial left the suite to the PR's checks. The key gates is always null."""
    probe = {"head": head, "base": base, "gates": None, "suite": cfg["job.suite"], "setup": cfg["job.setup"]}
    if ci:
        probe["ci"] = True
    return json.dumps(probe)


def _left_to_ci(c, ctx):
    """Whether the stored probe is that of a trial that left the suite to the PR's checks (#342)."""
    [stored] = c.execute("SELECT merge_probe FROM loops WHERE id=?", (ctx["loop"]["id"],)).fetchone()
    return bool(stored) and json.loads(stored).get("ci") is True


def _gh_list(job, *args):
    """The JSON list of objects gh answers with, None when gh fails or its answer cannot be read."""
    code, out = pull.gh(*args, repo=job["repo"], check=False)
    return None if code else pull.read_checks(out)


def _ci_can_prove(ctx, job, at, base):
    """Whether the PR's checks can prove the merge of the attempt's head with base, so that its trial may leave the
    suite out (#342). The caller read base before this call: a head without a run that is not on its branch yet gets
    its runs after the push, so on base or a later tip. An answer of gh that fails or cannot be read is no proof; a
    git call that fails raises."""
    if ctx["cfg"].get("loop.trial_suite", "always") not in ("moved", "ci") or job["landing"] != "pr" \
            or at["state"] != "approved" or not expected_checks(ctx["cfg"]):
        return False
    repo, head = job["repo"], at["head"]
    if steps.step_git(repo, "diff", "--no-renames", "--name-only", f"{base}...{head}", "--", ".github").strip():
        return False
    remote = core.sh(["git", *git_safe_args(), "-C", repo, "ls-remote", "origin", f"refs/heads/{at['branch']}"],
                     limit=core.REMOTE_LIMIT_S)[1]
    if head in remote.split():
        return False
    return _gh_list(job, "run", "list", "--commit", head, "--limit", "1", "--json", "databaseId") == []


def _ci_unproven(names, job, at):
    """None when the checks called names (those of loop.ci.expect) prove the merge of the attempt's PR (#342): each has
    an entry on the PR, and every entry of it passed in a run of this head and branch for the event pull_request, and
    each pull request of the branch, open or closed, goes into the job's base (#506: a run does not say for which of
    them it was). These are read last, so that they hold the pull request of every run read before. Else (reason,
    whether GitHub could be read)."""
    if not names:
        return "loop.ci.expect names no check", True
    checks = _gh_list(job, "pr", "checks", str(at["pr"]), "--json", "name,bucket,link")
    if checks is None:
        return f"GitHub did not answer for the checks of PR #{at['pr']}", False
    runs = _gh_list(job, "run", "list", "--commit", at["head"], "--branch", at["branch"], "--event", "pull_request",
                    "--limit", "100", "--json", "databaseId")
    if runs is None:
        return f"GitHub did not answer for the runs of {at['head'][:12]}", False
    ids = {str(x["databaseId"]) for x in runs if "databaseId" in x}
    for name in names:
        entries = [x for x in checks if x.get("name") == name]
        if not entries:
            return f"{name} is not on the PR", True
        for x in entries:
            if x.get("bucket") != "pass":
                return f"{name} did not pass ({x.get('bucket')})", True
            if pullrequest._ids(r"/actions/runs/(\d+)", x.get("link")) not in ids:
                return f"{name} is not from a pull_request run of {at['head'][:12]} on {at['branch']}", True
    prs = _gh_list(job, "pr", "list", "--head", at["branch"], "--state", "all", "--limit", "1000",
                   "--json", "number,baseRefName")
    if prs is None:
        return f"GitHub did not answer for the pull requests of {at['branch']}", False
    if at["pr"] not in [x.get("number") for x in prs]:
        return f"PR #{at['pr']} is not among the pull requests of {at['branch']}", True
    for x in prs:
        if x.get("baseRefName") != job["base"]:
            return f"PR #{x.get('number')} of {at['branch']} goes into {x.get('baseRefName')}, not {job['base']}", True
    return None


def _moved(c, ctx, job, head, base):
    """None when the stored probe is that of head on base with the SUITE and SETUP the loop has now, UNTRIED when
    only these differ (#415: an older ork stored none), else "base moved since the trial: <old> -> <new>". A probe
    that left the suite to the PR's checks counts only while the job lands with pull requests (#342). Every way of a loop
    to a merge asks this about the base it has just read, so a rewritten base is Refused here (tree.on_base)."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (ctx["loop"]["id"],)).fetchone()
    tree_mod.on_base(job, core.get_attempt(c, loop["attempt"]), base)
    stored, cfg = loop["merge_probe"], store.loop_cfg(c, loop)
    if stored == _probe(head, base, cfg):
        return None
    if job["landing"] == "pr" and stored == _probe(head, base, cfg, ci=True):
        return None
    old = json.loads(stored) if stored else {}
    if old and (old.get("head"), old.get("base")) == (head, base):
        return land.UNTRIED
    return f"base moved since the trial: {(old.get('base') or '')[:12]} -> {base[:12]}"


def _trial(c, ctx):
    loop = ctx["loop"]
    at = core.get_attempt(c, loop["attempt"])
    job = core.get_job(c, loop["job"])
    state = settle.settle_pr(c, job, at) if at["state"] == "pr_open" else at["state"]
    if state not in ("approved", "pr_open"):
        return {"event": "trial-pass", "detail": f"attempt {at['id']} is {state}: the land step settles it"}
    at = core.get_attempt(c, at["id"])
    head, lid = at["head"], loop["id"]
    with core.locked(job["repo"]):
        base = tree_mod.fresh_base(job)
    unproven = at["state"] == "pr_open" and _left_to_ci(c, ctx)
    if _moved(c, ctx, job, head, base) is None and not unproven:
        return {"event": "trial-pass", "detail": f"trial of {head[:12]} on {base[:12]} passed before"}
    ci = _ci_can_prove(ctx, job, at, base)
    ok, info, blame, kind = loop_trial(c, ctx, job, head, base, ci)
    with core.locked():
        result = kind or "passed"
        if ok and ci:
            result += " without the suite, which the PR's checks run"
        if "failing" in ctx:
            proofrun.record_failing(c, lid, ctx.pop("failing"))
        took = kind != "conflict" and land._took_job(c, ctx)
        if took:
            result += ", not stored: the loop took another SUITE or SETUP since"
        elif ok:
            c.execute("UPDATE loops SET merge_probe=? WHERE id=?", (_probe(head, base, ctx["cfg"], ci), lid))
        core.event(c, job["id"], f"L{lid}", "merge-probe",
                   f"trial merge of {head[:12]} on {base[:12]} (gates None): " + result)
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
    when (head, base, SUITE, SETUP) differ from loops.merge_probe, which a passed trial stores unless the loop
    took another SUITE or SETUP while it ran (#368: the land step then asks for a new trial). With
    loop.trial_suite=moved or ci the trial of an approved attempt can leave the suite to the PR's checks (_ci_can_prove);
    on a pr_open attempt with the probe of such a trial the full trial always runs (#342). Verdicts: trial-pass,
    land-conflict and land-suite-red (these two end the merge wait). A SETUP failure, a proof that could not run or a
    merge that git refused without a conflict fails the step. A trial that
    failed on a SUITE or SETUP the loop no longer has is trial-pass too, with nothing stored (#415). A transient
    network error is a merge-pending verdict (`network: <line>`)."""
    v = land._verdict(_trial, c, ctx)
    if v["event"] in ("land-conflict", "land-suite-red"):
        with core.locked():
            store.end_merge_wait(c, ctx["loop"]["id"])
            c.commit()
    return v
