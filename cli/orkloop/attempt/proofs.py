"""The proofs of an attempt run by hand: at the base and at the head."""
import time

from . import mergeproof, prepare
from ..guards import proof
from ..state import core
from .prepare import in_fresh_worktree, run_setup
from ..state.core import record_check, sh, tail


PROOF_LIMIT_S = 600


def proof_base_problem(c, job, at, pid, cmd):
    """Why this proof does not count as seen failing on the attempt's base_sha, or None. Seen failing only on other
    bases, it runs again at base_sha and that run is recorded."""
    task, base = (at["job"], at["n"]), at["base_sha"]
    where = f"on the attempt's base {base[:12]}"
    end = (f"; end the attempt (ork attempt-set {at['id']} --state failed), then change --covers or start a new "
           "attempt")
    was_red = proof.seen(c, *task, "proof-red", pid, cmd, base)
    if was_red is not None:
        return None if was_red else f"the proof of {pid} was not seen failing {where}{end}"
    if not proof.recorded(c, *task, "proof-red", pid, cmd):
        return f"the proof of {pid} was never seen failing: run ork brief-check {at['job']} {at['n']}"
    err, code, out = proof_run(job, base, cmd)
    if err:
        return f"the proof of {pid} did not run {where}: {err}"
    word = proof.result(code, out)
    red = word in ("failed", "no test")
    with core.locked():
        record_check(c, *task, "proof-red", proof.key(pid, cmd), red, base)
        c.commit()
    if red:
        return None
    fault = f"passes {where} before any change" if word == "passed" else f"has only skipped tests {where}"
    return f"the proof of {pid} {fault}{end}\n$ {cmd}\n{tail(out)}"


def proof_head_problems(job, head, proofs, results):
    """Run every proof in its own fresh worktree at head and add each run to results; what did not pass."""
    problems = []
    for pid, cmd in proofs:
        err, code, out = proof_run(job, head, cmd)
        if err:
            problems.append(f"the proof of {pid} did not run at the head: {err}")
            continue
        results.append(f"PROOF {pid} at {head[:12]}: $ {cmd} -> exit {code}\n{tail(out)}".rstrip())
        word = proof.result(code, out)
        if word != "passed":
            problems.append(f"the proof of {pid} {mergeproof.PROOF_FAULTS[word]} at the head" + (
                " (it runs in a fresh worktree after SETUP; git-ignored files are not there)"
                if word == "failed" else ""))
    return problems


def proof_run(job, sha, cmd, held=False, limit=None, took=None):
    """Run one proof after SETUP in its own fresh worktree at sha: (None, exit code, output), or
    (error text, None, "") when SETUP fails. held is in_fresh_worktree's. With a limit in seconds the proof command,
    not SETUP, is stopped after it: core.Stopped then. took gets the seconds of the proof command alone."""
    def go(wt):
        err = run_setup(job, wt)
        if err:
            return err, None, ""
        start = time.monotonic()
        try:
            code, out = sh(cmd, cwd=wt, check=False) if limit is None else prepare.sh_limited(cmd, wt, limit)
        except core.Failed as e:
            raise core.Stopped(str(e)) from None
        finally:
            if took is not None:
                took.append(time.monotonic() - start)
        return None, code, out

    return in_fresh_worktree(job, sha, go, held=held)
