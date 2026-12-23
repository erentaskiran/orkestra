"""The trial merge on the newest base and its gate."""
from . import mergeproof, proofs as proofs_mod, states, tree as tree_mod
from ..guards import proof
from ..state import core
from .prepare import in_fresh_worktree, run_setup
from ..state.core import Failed, Refused, get_attempt, git, record_check, sh, tail


def trial_merge(job, head, proofs=()):
    """Merge head onto the newest base in a throwaway worktree and run SETUP and the suite, then each of proofs
    ((promise, command) pairs) in its own fresh worktree at the merge commit.
    Returns (ok, info, blame): info is the tree id of the merge commit when it passed, else what failed; blame is
    "attempt" (conflict, red suite, a proof that does not pass) or "env" (SETUP). The caller holds the job's repo
    lock."""
    base = tree_mod.fresh_base(job)

    def go(wt):
        code, out = sh(["git", "-C", wt, "-c", "user.name=ork", "-c", "user.email=ork@localhost",
                        "merge", "--no-ff", "--no-edit", head], check=False)
        if code:
            return False, "conflict with the newest base:\n" + tail(out), "attempt"
        merged, tree = git(wt, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
        err = run_setup(job, wt)
        if err:
            return False, err, "env"
        if job["suite"]:
            code, out = sh(job["suite"], cwd=wt, check=False)
            if code:
                return False, f"suite fails on the newest base:\n$ {job['suite']}\n{tail(out)}", "attempt"
        for pid, cmd in proofs:
            err, code, out = proofs_mod.proof_run(job, merged, cmd, held=True)
            if err:
                return False, err, "env"
            word = proof.result(code, out)
            if word != "passed":
                return False, (f"the proof of {pid} {mergeproof.PROOF_FAULTS[word]} on the newest base:\n$ {cmd}\n"
                               f"{tail(out)}"), "attempt"
        return True, tree, None

    return in_fresh_worktree(job, base, go, held=True)


def trial_gate(c, job, at, trial=None):
    """Run the trial merge of the verified head; a failed one is Failed("TRIAL MERGE FAILED ..."). An attempt-blamed
    failure also moves the attempt to failed, an env-blamed one (SETUP) leaves its state alone. After a passed one
    the attempt must still have the state and head of at, else Refused: what the trial showed is not about it. Then
    each proof is recorded as proof-trial with the tree that was tried (#385), but not for a trial hook, which runs
    no proof. Without a hook the base is read again after the trial, which can take minutes: a rewritten one is Refused
    (tree.on_base) before the result counts. The caller does not hold the state lock."""
    proofs = [] if trial else proof.proofs(c, at["job"], at["n"])
    ok, info, blame = trial(job, at["head"]) if trial else trial_merge(job, at["head"], proofs)
    if not trial:
        tree_mod.on_base(job, at, tree_mod.fresh_base(job))
    if not ok:
        if blame == "attempt":
            states.move(c, get_attempt(c, at["id"]), "failed", info.splitlines()[0])
            c.commit()
        raise Failed("TRIAL MERGE FAILED" + (f" (not the attempt's fault; it stays {at['state']})"
                                              if blame == "env" else "") + "\n" + info)
    after = get_attempt(c, at["id"])
    if (after["state"], after["head"]) != (at["state"], at["head"]):
        raise Refused(f"{at['id']} changed while the trial merge ran: {after['state']} {(after['head'] or '-')[:12]}")
    if proofs:
        with core.locked():
            for pid, cmd in proofs:
                record_check(c, at["job"], at["n"], "proof-trial", proof.key(pid, cmd), True, info)
            c.commit()
