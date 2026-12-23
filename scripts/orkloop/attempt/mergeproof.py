"""The promise proofs owed at a merge commit."""
import sys

from . import proofs, tree as tree_mod, verify
from ..guards import proof
from ..plan import spec
from ..state import core
from ..state.core import Failed, Refused, git, record_check, sh, tail


MERGE_PROOF_LIMIT_S = 1800
PROOF_FAULTS = {"failed": "failed", "skipped": "has only skipped tests", "no test": "ran no test"}


def merged_tree(job, commit):
    """(tree id of the merge commit, whether it is on the newest base), read under the job's repo lock. A commit that
    is still missing after a fetch of the base may be on another branch of origin, so then every branch is fetched.
    Failed when git cannot read it."""
    repo, tree = job["repo"], f"{commit}^{{tree}}"
    with core.locked(repo):
        base = tree_mod.fresh_base(job)
        code, out = sh(["git", "-C", repo, "rev-parse", "-q", "--verify", tree], check=False)
        if code:
            if job["landing"] in ("pr", "gitea"):
                git(repo, "fetch", "-q", "origin", limit=core.REMOTE_LIMIT_S)
            out = git(repo, "rev-parse", "--verify", tree)
        on_base = sh(["git", "-C", repo, "merge-base", "--is-ancestor", commit, base], check=False)[0] == 0
    return out.strip(), on_base


def prove_merges(c, job, n=None, run=True):
    """The proofs of the job (of its task T<n> only) that must still pass at their merge commit (spec.owed_runs,
    #385): one with the tree of a passed trial counts at once, any other runs there in a fresh worktree after the
    SETUP of attempt_job, or is only named when run is False. Each result is recorded as proof-merged; a merge commit
    that cannot be read, is not on the base or whose SETUP fails gives no record. Returns the lines to print. The
    caller holds no lock."""
    lines = []
    for task, pid, cmd, commit in spec.owed_runs(c, job["id"]):
        if n not in (None, task):
            continue
        at, key, out = f"the merge commit {commit[:12]}", proof.key(pid, cmd), ""
        try:
            tree, on_base = merged_tree(job, commit)
        except (Failed, OSError) as e:
            lines.append(f"{pid} is unproven: {at} cannot be read: {spec.one_line(str(e))}")
            continue
        if not on_base:
            lines.append(f"{pid} is unproven: {at} is not on {job['base']}")
            continue
        tried = proof.seen(c, job["id"], task, "proof-trial", pid, cmd, tree)
        if tried:
            word = "passed"
        elif not run:
            lines.append(f"{pid} is unproven: no passed trial of {at} is recorded; run ork reconcile {job['id']}")
            continue
        else:
            try:
                merged = spec.merge_of(c, job["id"], task)["attempt"]
                err, code, out = proofs.proof_run(verify.attempt_job(c, job, merged), commit, cmd, limit=MERGE_PROOF_LIMIT_S)
            except (Failed, Refused, OSError, UnicodeDecodeError) as e:
                err = spec.one_line(str(e))
            if err:
                lines.append(f"{pid} is unproven: its proof could not run at {at}: {err}")
                continue
            word = proof.result(code, out)
        with core.locked():
            record_check(c, job["id"], task, "proof-merged", key, word == "passed", commit)
            c.commit()
        if word != "passed":
            lines.append(f"{pid} is unproven: its proof {PROOF_FAULTS[word]} at {at} ({job['id']} T{task}):\n"
                         f"$ {cmd}\n{tail(out)}".rstrip())
        elif not tried:
            lines.append(f"the proof of {pid} passed at {at} ({job['id']} T{task})")
    return lines


def print_proven(c, job, n=None):
    """prove_merges and its lines, after what is printed so far: a proof can take minutes, and a command stopped
    meanwhile must still have shown the merge."""
    sys.stdout.flush()
    for line in prove_merges(c, job, n):
        print(line)
