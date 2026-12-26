"""Ork verify: clean tree, scope, ACCEPT, SUITE, proofs."""
import json
import os

from . import proofs as proofs_mod, states
from ..guards import gaming, proof
from ..loop import store
from ..state import core, schema
from .tree import changed_lines, parent_dirty
from ..state.briefs import brief_key, brief_paths, in_scope
from ..state.core import Failed, Refused, Usage, check_passed, get_attempt, get_job, git, limit, record_check, sh, tail


VERIFY_STATES = ("live", "review_block", "verified", "kept", "approved")


def hand_loop(c, aid):
    """(row, store.loop_cfg) of the newest loop of attempt aid that is not done or cancelled, whose settings work by
    hand on the attempt uses (#415), or (None, None). Refused when its config cannot be read. Takes no lock."""
    loop = c.execute("SELECT * FROM loops WHERE attempt=? AND state NOT IN ('done','cancelled')"
                     " ORDER BY id DESC LIMIT 1", (aid,)).fetchone()
    if not loop:
        return None, None
    try:
        return loop, store.loop_cfg(c, loop)
    except store.CORRUPT_CONFIG:
        raise Refused(f"the config of L{loop['id']}, the loop of {aid}, cannot be read; cancel the loop to work on "
                      f"its attempt by hand: ork loop cancel L{loop['id']}")


def settings(c, job, aid):
    """(SUITE, SETUP) for work by hand on attempt aid: those of its hand_loop, else those of job (#415)."""
    loop, cfg = hand_loop(c, aid)
    return (cfg["job.suite"], cfg["job.setup"]) if loop else (job["suite"], job["setup"])


def attempt_job(c, job, aid):
    """The job row for work by hand on attempt aid: with the SUITE and SETUP of its hand_loop, named in a printed
    line when the job has others, or as it is without such a loop (#415)."""
    loop, cfg = hand_loop(c, aid)
    if not loop:
        return job
    if any(cfg[key] != entry["value"] for key, entry in store.job_values(job).items()):
        print(f"{aid}: SUITE and SETUP of L{loop['id']}, the job has others ({store.take_command(loop)})")
    return dict(job, suite=cfg["job.suite"], setup=cfg["job.setup"])


def cmd_verify(a):
    """Check an attempt's head: the tree, the scope, ACCEPT and the suite in its worktree, then each promise proof
    alone in a fresh worktree, with the SUITE and SETUP of attempt_job. The proofs count (proof-green) only when all
    of it passed and neither the attempt's state nor what the task covers changed meanwhile."""
    c = schema.db()
    at = get_attempt(c, a.id)
    job = get_job(c, at["job"])
    t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
    if at["state"] not in VERIFY_STATES:
        raise Refused(f"{a.id} is {at['state']}; verify needs live, review_block, verified, kept or approved")
    job = attempt_job(c, job, a.id)
    if at["state"] == "kept" \
            and c.execute("SELECT 1 FROM checks WHERE job=? AND n=? AND kind='brief'", (at["job"], at["n"])).fetchone() \
            and not check_passed(c, at["job"], at["n"], "brief", brief_key(t["brief_text"], t["accept"])):
        raise Refused(f"{a.id} is kept and its task's current brief and ACCEPT have no passing brief-check: run "
                      f"ork brief-check {at['job']} {at['n']}")
    given = None
    if a.brief:
        if not os.path.isfile(a.brief):
            raise Usage(f"--brief takes a brief file; {a.brief!r} is not a file")
        with open(a.brief) as f:
            given = f.read()
        if t["brief_text"] and given.rstrip("\n") != t["brief_text"].rstrip("\n"):
            raise Refused(f"{at['job']} T{at['n']} has a stored brief and {a.brief} differs from it: change the "
                          f"brief with ork task-add and check it again (ork brief-check {at['job']} {at['n']})")
    wt = at["wt"]
    head = git(wt, "rev-parse", "HEAD")
    problems = tree_problems(lambda *args: sh(["git", "-C", wt, *args], check=False), at, head)
    changed = sorted(gaming.diff_names(wt, at["base_sha"], head))
    if a.brief:
        text = given
    elif t["brief_text"]:
        text = t["brief_text"]
    else:
        text = open(t["brief"]).read() if t["brief"] and os.path.exists(t["brief"]) else None
    if not problems and at["collapsed"] == "1":
        n_lines, cap = changed_lines(wt, at["base_sha"], head), limit(c, "limit.collapse_lines")
        if n_lines > cap:
            problems.append(f"collapsed attempt changed {n_lines} lines (limit.collapse_lines {cap}): "
                            "this is worker work; start a new attempt and ork dispatch it")
    last_rv = c.execute("SELECT * FROM reviews WHERE attempt=? ORDER BY rowid DESC LIMIT 1", (a.id,)).fetchone()
    if not problems and last_rv and last_rv["verdict"] == "block" and last_rv["head"] and last_rv["head"] != head:
        n_lines, cap = changed_lines(wt, last_rv["head"], head), limit(c, "limit.fix_lines")
        if n_lines > cap:
            problems.append(f"the fix after the round-{last_rv['round']} block changed {n_lines} lines "
                            f"(limit.fix_lines {cap}): a larger fix is a new attempt (ork attempt-new)")
    if text:
        problems += scope_problems_by_hand(c, at, head, changed, text)
    if not a.allow_parent_change:
        then = json.loads(at["parent_tree"] or "{}")
        new = sorted(p for p, b in parent_dirty(job["repo"]).items() if then.get(p) != b)
        if new:
            problems.append("the parent checkout has new uncommitted changes since dispatch (a worker wrote "
                            "there, or you did): " + ", ".join(new) + "; check them, then rerun with "
                            "--allow-parent-change")
    results, proofs = [], proof.proofs(c, at["job"], at["n"])
    if not problems:
        for name, cmd in (("ACCEPT", t["accept"]), ("SUITE", job["suite"])):
            if not cmd:
                continue
            code, out = sh(cmd, cwd=wt, check=False)
            results.append(f"$ {cmd}\n{tail(out)}\nexit: {code}")
            if code:
                problems.append(f"{name} failed")
        if git(wt, "status", "--porcelain"):
            problems.append("ACCEPT or the suite left files behind; add them to .gitignore:\n"
                            + git(wt, "status", "--porcelain"))
    if not problems:
        problems = [p for p in (proofs_mod.proof_base_problem(c, job, at, *x) for x in proofs) if p]
    if not problems:
        problems = proofs_mod.proof_head_problems(job, head, proofs, results)
    print("\n".join(results))
    with core.locked():
        c = schema.db()
        c.execute("BEGIN IMMEDIATE")
        state, refusal = get_attempt(c, a.id)["state"], None
        if state not in VERIFY_STATES and not (problems and state == "pr_open"):
            refusal = f"{a.id} is {state} now; this verify is not recorded"
        elif not problems and proof.proofs(c, at["job"], at["n"]) != proofs:
            refusal = f"what T{at['n']} covers changed while verify ran; run it again"
        if refusal:
            c.rollback()
            raise Refused(refusal)
        c.execute("UPDATE attempts SET head=? WHERE id=?", (head, a.id))
        if problems:
            core.event(c, at["job"], a.id, "verify-failed", "; ".join(p.splitlines()[0] for p in problems))
            states.unverify(c, a.id, head)
            c.commit()
            raise Failed("VERIFY FAILED\n- " + "\n- ".join(problems))
        for pid, cmd in proofs:
            record_check(c, at["job"], at["n"], "proof-green", proof.key(pid, cmd), True, head)
        states.move(c, get_attempt(c, a.id), "verified", f"head {head[:12]}")
        c.commit()
    print(f"VERIFIED {a.id} head {head} | {len(changed)} files")


def tree_problems(run, at, head):
    """ork verify's clean-tree checks, shared with the loop verify step (design §14). run(*git args) runs git in
    the attempt's worktree and returns (exit code, output)."""
    problems = []
    dirty = run("status", "--porcelain")[1].strip()
    if dirty:
        problems.append("uncommitted files in the worktree:\n" + dirty)
    if run("branch", "--show-current")[1].strip() != at["branch"]:
        problems.append(f"worktree is not on {at['branch']}")
    if run("merge-base", "--is-ancestor", at["base_sha"], head)[0]:
        problems.append("head does not descend from base")
    if head == at["base_sha"]:
        problems.append("no commit on top of base")
    return problems


def scope_problems(changed, text):
    """ork verify's scope check, shared with the loop verify step (design §14): changed paths outside the
    brief's EDIT/CREATE lines."""
    out = [p for p in changed if not in_scope(p, brief_paths(text))]
    return ["files outside EDIT/CREATE: " + ", ".join(out)] if out else []


def scope_problems_by_hand(c, at, head, changed, text):
    """scope_problems without the files that the step of the attempt's hand_loop accepts outside EDIT and CREATE."""
    from ..step import verify as step_verify
    loop, cfg = hand_loop(c, at["id"])
    free, beyond = set(), {}
    if loop:
        free = step_verify.free_by_hand(c, loop["id"], cfg, at["wt"], at["base_sha"], head, changed)
        outside = {p for p in changed if p not in free and not in_scope(p, brief_paths(text))}
        fixed = set(step_verify.briefing.fixed_tests(c, at["wt"], loop["id"], at["base_sha"])[1])
        protected = set(step_verify.changed_protected(changed, step_verify._globs(cfg["loop.protected_globs"])))
        made, beyond = step_verify.allow.judge(c, loop["id"], at["wt"], at["base_sha"], head, outside - fixed - protected)
        free |= made | set(beyond)
    return [*beyond.values(), *scope_problems([p for p in changed if p not in free], text)]


def args_verify(s):
    x = s.add_parser("verify", help="clean tree, scope, parent untouched, ACCEPT, suite")
    x.add_argument("id"); x.add_argument("--brief"); x.add_argument("--allow-parent-change", action="store_true")
    x.set_defaults(f=cmd_verify)
