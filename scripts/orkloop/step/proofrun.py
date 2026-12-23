"""Promise proofs in the loop, the proofs step, quote checks, and the collect step (its step_collect is the one in step/kinds)."""
import os
import re

from . import commit, mutation, redphase, start, steps, verify
from ..guards import proof as proof_mod
from ..loop import store, systemd
from ..round import collect, inputs
from ..state import core
from ..round.prompt import review_verdict
from ..state.config import expected_checks
from .failure import failure_text


CHECKS_FILE = "checks.json"
PROOF_FAULTS = {"failed": "failed", "skipped": "has only skipped tests", "no test": "ran no test"}
BWRAP_LINE = re.compile(r"bwrap: .*")
NOT_STARTED = re.compile(r"^(?:sh|bwrap): .*", re.M)


def run_proof(c, ctx, repo, sha, cmd, limit_min=None):
    """One promise proof alone (#366): SETUP, then cmd as a suite step command, in a fresh trial worktree
    STATE/trial/L<id>p at sha. (error or None, k of the last step command, exit code, output, whether the environment
    dirs changed). The error covers every way in which the proof could not run, so that its exit code says nothing
    about the promise: SETUP failed, no exit code, killed (137), or the sandbox did not start (bwrap's
    line comes before all other output). An exit 124 is a result: a proof can have its own timeout. The caller holds no
    lock. limit_min limits the proof command alone; ctx["proof_s"] gets its seconds."""
    with verify.trial(repo, ctx["loop"]["id"], sha, "p") as t:
        err = redphase.setup_trial(c, ctx, t)
        if err:
            return f"{err}; see {ctx['unit']['dir']}/c{ctx['k']}", ctx["k"], None, "", False
        before = mutation.env_hash(t)
        own, began = ctx.get("cfg"), store.loop_clock()
        if limit_min is not None:
            ctx["cfg"] = dict(own, **{"loop.step_timeout_min": str(limit_min)})
        try:
            k, rc = redphase.step_cmd(ctx, "suite", t, cmd)
        finally:
            ctx["proof_s"] = store.loop_clock() - began
            if limit_min is not None:
                ctx["cfg"] = own
        tampered = mutation.env_hash(t) != before
    d = os.path.join(ctx["unit"]["dir"], f"c{k}")
    printed, errors = (store.loop_read(d, name) or "" for name in ("out.json", "err.log"))
    no_sandbox = BWRAP_LINE.match(errors) if rc and not printed else None
    if rc is None:
        err = f"it left no exit code; see {d}"
    elif rc == 137:
        err = f"it was killed (exit 137); see {d}"
    elif no_sandbox:
        err = f"the sandbox did not start (exit {rc}): {no_sandbox.group(0)}"
    return err, k, rc, printed + "\n" + errors, tampered


def proof_red(c, ctx, repo, base, pid, cmd):
    """Whether this proof was seen failing at the attempt's base: the recorded run there, else a run now, which is
    recorded. Failed when brief-check never recorded the proof or when it cannot run."""
    task = (ctx["loop"]["job"], ctx["loop"]["n"])
    was_red = proof_mod.seen(c, *task, "proof-red", pid, cmd, base)
    if was_red is not None:
        return was_red
    if not proof_mod.recorded(c, *task, "proof-red", pid, cmd):
        raise core.Failed(f"the proof of {pid} was never seen failing: run ork brief-check {task[0]} {task[1]}")
    err, _k, rc, out, _tampered = run_proof(c, ctx, repo, base, cmd)
    if err:
        raise core.Failed(f"the proof of {pid} could not run on the base {base[:12]}: {err}")
    red = proof_mod.result(rc, out) in ("failed", "no test")
    with core.locked():
        core.record_check(c, *task, "proof-red", proof_mod.key(pid, cmd), red, base)
        c.commit()
    return red


def proofs_red(c, ctx, repo, at):
    """The (promise, command) proofs of the loop's task, each seen failing at the attempt's base_sha; Failed when one
    was not, as no green round can change the base."""
    found = proof_mod.proofs(c, ctx["loop"]["job"], ctx["loop"]["n"])
    for pid, cmd in found:
        if not proof_red(c, ctx, repo, at["base_sha"], pid, cmd):
            raise core.Failed(f"the proof of {pid} was not seen failing on the base {at['base_sha'][:12]}, so it proves "
                              "nothing: cancel the loop, then change --covers or start the task again")
    return found


def proofs_head(c, ctx, repo, head, proofs):
    """Run every proof at head, also after one failed: the problems. Failed when one could not run there."""
    out = []
    for pid, cmd in proofs:
        err, _k, rc, text, tampered = run_proof(c, ctx, repo, head, cmd)
        if err:
            raise core.Failed(f"the proof of {pid} could not run at the head: {err}")
        if tampered:
            out.append(mutation.TAMPERED + "the environment (.venv, node_modules, target) changed during the proof of " + pid)
        word = proof_mod.result(rc, text)
        if word != "passed":
            out.append(failure_text(f"the proof of {pid} {PROOF_FAULTS[word]} at the head", rc, cmd, text))
    return out


def record_green(c, loop, proofs, head):
    """A proof-green row at head for each proof, in the caller's transaction."""
    for pid, cmd in proofs:
        core.record_check(c, loop["job"], loop["n"], "proof-green", proof_mod.key(pid, cmd), True, head)


def suite_waits(c, loop, cfg):
    """Whether the loop's verify leaves the SUITE to the PR's checks (#344): loop.trial_suite is ci, the job lands with
    pull requests, loop.ci.expect names a check, loop.suite_junit_cmd is unset, the task has an ACCEPT and the loop
    has no sync step. A config without loop.trial_suite counts as always."""
    if cfg.get("loop.trial_suite", "always") != "ci" or not expected_checks(cfg) \
            or cfg.get("loop.suite_junit_cmd", "unset") not in ("", "unset") \
            or core.get_job(c, loop["job"])["landing"] != "pr":
        return False
    [accept] = c.execute("SELECT accept FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()
    return bool((accept or "").strip()) and not c.execute(
        "SELECT 1 FROM loop_units WHERE loop=? AND kind='step' AND role='sync'", (loop["id"],)).fetchone()


def _quote_check(wt, proof):
    """None when proof's quote is on its path:line in the worktree (R3, whitespace collapsed), else why not."""
    root = os.path.realpath(wt)
    path = os.path.realpath(os.path.join(root, proof["path"]))
    if not path.startswith(root + os.sep):
        return f"{proof['path']} is outside the worktree"
    try:
        with open(path, errors="replace") as f:
            lines = f.read().splitlines()
    except OSError as e:
        return f"{proof['path']}: {e.strerror}"
    if not 1 <= proof["line"] <= len(lines):
        return f"{proof['path']} has no line {proof['line']}"
    if " ".join(proof["quote"].split()) not in " ".join(lines[proof["line"] - 1].split()):
        return f"the quote is not on {proof['path']}:{proof['line']}"
    return None


def step_collect(c, ctx):
    """commit.step_collect (R7, S4), then for an accepted review the R3 quote checks of its blockers, recorded
    as dismissals in the round's CHECKS_FILE."""
    v = commit.step_collect(c, ctx)
    rnd = start.held_round(c, ctx["unit"])
    if v["event"] != "pass" or rnd["role"] != "review" or rnd["outcome"] != "ok":
        return v
    dismissed = {}
    for f in verify._blockers(verify._structured(rnd)):
        if "quote" in f["proof"]:
            why = _quote_check(ctx["wt"], f["proof"])
            if why:
                dismissed[f["id"]] = why
    verify._write_json(os.path.join(rnd["dir"], CHECKS_FILE), {"dismissed": dismissed})
    return {"event": "pass", "detail": f"{v['detail']}; {len(dismissed)} quote proof(s) dismissed"}


def _command_output(u, k):
    d = os.path.join(u["dir"], f"c{k}")
    return (store.loop_read(d, "out.json") or "") + (store.loop_read(d, "err.log") or "")


def _not_run(d, rc):
    """Why the step command with folder d and exit code rc did not run (#626), so that its output refutes nothing, or
    None. A pipe can hide the exit code: then only a line of the shell or the sandbox, or the kernel's kill, tells."""
    if rc is None:
        return "it left no exit code"
    if rc >= 124:
        return f"exit {rc}"
    line = NOT_STARTED.search("\n".join(store.loop_read(d, name) or "" for name in ("out.json", "err.log")))
    return systemd.memory_kill(d) or (line and line.group(0)[:200])


def _rerun_findings(ctx, trial, findings, dismissed):
    """Run the command proof of each finding in trial; one that ran and whose output lacks `expect` goes to dismissed.
    What stands because its command could not run, as "<id>: <reason>"."""
    stands = []
    for f in findings:
        cmd = f["proof"]["cmd"]
        k, rc = redphase.step_cmd(ctx, "proofs", trial, cmd)
        if f["proof"]["expect"] in _command_output(ctx["unit"], k):
            continue
        why = _not_run(os.path.join(ctx["unit"]["dir"], f"c{k}"), rc)
        if why:
            stands.append(f"{f['id']}: {why}")
        else:
            dismissed[f["id"]] = f"the output of `{cmd}` (exit {rc}) lacks the expected text"
    return stands


def step_proofs(c, ctx):
    """After an accepted review's collect: re-run each command proof of a blocker in the step sandbox with the
    trial bound read-only (R3; a run whose output lacks `expect` dismisses it) and, when the review passed and
    acceptance is on, run each `cmd` criterion's first backticked span of `how` (D10) for acceptance (A1), with
    {base} replaced by the attempt's base commit (#221); a `cmd`
    criterion with no backticked span is not run (it counts as manual) and gets a cmd-not-run event. SETUP runs before
    the first command (#626); when it fails, no command of a finding runs, each of these findings stands, and the
    acceptance round is told."""
    loop, u, cfg = ctx["loop"], ctx["unit"], ctx["cfg"]
    lid = loop["id"]
    rnd = start.held_round(c, u)
    result, dismissed = verify._structured(rnd), verify._checks(rnd)
    blockers = verify._blockers(result)
    reruns = [f for f in blockers if "cmd" in f["proof"] and f["id"] not in dismissed]
    def passed():
        return review_verdict(result, dismissed) == "pass"

    rerun_ids = {f["id"] for f in reruns}
    could_pass = review_verdict(result, set(dismissed) | rerun_ids) == "pass"
    criteria, bare = [], []
    base = core.get_attempt(c, loop["attempt"])["base_sha"] or "{base}"
    if cfg["loop.acceptance"] == "on" and could_pass:
        for k in (collect.loop_contract(c, lid) or {}).get("criteria", ()):
            m = re.search(r"`([^`]+)`", k["how"]) if k["proof"] == "cmd" else None
            if m:
                criteria.append((k["id"], m.group(1).replace("{base}", base)))
            elif k["proof"] == "cmd":
                bare.append(k["id"])
    outputs, stands, no_setup = [], [], None
    if reruns or criteria:
        head = loop["verified_head"] or steps.step_git(ctx["wt"], "rev-parse", "HEAD").strip()
        with verify.trial(core.get_job(c, loop["job"])["repo"], lid, head) as t:
            no_setup = redphase.setup_trial(c, ctx, t)
            if no_setup:
                reruns = []
            stands = _rerun_findings(ctx, t, reruns, dismissed)
            if passed():
                for kid, cmd in criteria:
                    k, rc = redphase.step_cmd(ctx, "proofs", t, cmd)
                    outputs.append(f"{kid} $ {cmd}\n{core.tail(_command_output(u, k), 40)}\nexit: {rc}")
    if not passed():
        bare = []
    if bare:
        with core.locked():
            for kid in bare:
                core.event(c, loop["job"], f"L{lid}", "cmd-not-run",
                           f"u{u['seq']} {kid}: proof cmd but `how` has no backticked command; not run, counts as "
                           "manual (D10)")
            c.commit()
    verify._write_json(os.path.join(rnd["dir"], CHECKS_FILE), {"dismissed": dismissed})
    with open(os.path.join(u["dir"], inputs.OUTPUT_FILE), "w") as f:
        f.write("\n\n".join(([f"{no_setup}, so what it makes is missing for these commands"] if no_setup else []) + outputs))
    detail = [f"{len(reruns) - len(stands)} command proof(s) re-run, {len(dismissed)} proof(s) dismissed",
              f"{len(outputs)} contract command(s) run"]
    if no_setup:
        detail.append(f"{no_setup}, so no command proof ran")
    if stands:
        detail.append("these findings stand, as their command could not run: " + ", ".join(stands))
    return {"event": "pass", "detail": "; ".join(detail)}
