"""Promise proofs in the loop, the proofs step, quote checks, and the collect step (its step_collect is the one in step/kinds)."""
import json
import os
import re
import shlex

from . import commit, mutation, redphase, start, steps, verify
from ..attempt import prepare
from ..guards import proof as proof_mod
from ..loop import store, systemd
from ..round import collect, inputs
from ..state import core
from ..round.prompt import review_verdict
from ..state.config import expected_checks
from .failure import failing_names, failure_text, not_on_base


CHECKS_FILE = "checks.json"
PROOF_FAULTS = {"failed": "failed", "skipped": "has only skipped tests", "no test": "ran no test"}
BWRAP_LINE = re.compile(r"bwrap: .*")
NOT_STARTED = re.compile(r"^(?:sh|bwrap): .*", re.M)
PYTHON_M = re.compile(r"\s*(python(?:3(?:\.\d+)?)?(?:\s+-(?:[WX]\s*[\w.:=,]+|[bBdEiIOPqsSuvx]+))*)\s+-m\s+([^\W\d]\w*)(?=[\s;|&<>]|\Z)")
SHELL_SAYS = re.compile(r"""^(?:
    (?:(?:[^:\n]*/)?(?:ba|da|z)?sh:\ (?:(?:-c|eval|command\ substitution):\ )*(?:(?:line\ )?\d+:\ )?
      |[^:\n]+:\ (?:(?:-c|eval|command\ substitution):\ )*(?:line\ )?\d+:\ )
    (?:[Ss]yntax\ error(?:\ near|\ in|:)|unexpected\ EOF|(?:exec:\ )?(?:[^:\n]|:(?!\ ))+:\ (?:(?:command\ )?not\ found\r?$
      |Permission\ denied|No\ such\ file|Is\ a\ directory|cannot\ execute|[^:\n]+:\ bad\ interpreter))
    |(?:(?:[^:\n]*/)?zsh:(?:\d+:)?|[^:\n]+:\d+:)\ (?:command\ not\ found:|permission\ denied:|no\ such\ file\ or\ directory:
      |exec\ format\ error:|parse\ error(?:\ near|:)|unmatched\ |[^:\n]+:\ bad\ interpreter:)).*""", re.M | re.X)
STARTS_M = re.compile(r"""(?<![\w.-])python[\w.]*["']?(?:(?:\\?\s)+-(?:[bBdEiIOPqRsSuvx]*[WX]\s*(?:"[^"]*"|'[^']*'|\S+)
    |[bBdEiIOPqRsSuvx]+|-check-hash-based-pycs\s+\w+))*(?:\\?\s)+-[bBdEiIOPqRsSuvx]*m(?:\\?\s)*[\\"']*([\w.-]+)""", re.X)
MISSING = 93
FIND = f"import importlib.util, sys; sys.exit({MISSING} if importlib.util.find_spec(sys.argv[1]) is None else 0)"
CANNOT_START = """The commands of these criteria cannot start in this loop, so no round could judge them. Start a test runner the way the SUITE does: {suite}
{lines}"""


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


FAILING_MOST = 50


def base_tests(c, lid, new=()):
    """(all ids, failed ids) of the baseline of the loop, without the ids of new, which are never excused."""
    row = c.execute("SELECT test_ids, failing FROM baseline WHERE loop=?", (lid,)).fetchone()
    if row is None:
        return set(), set()
    return set(json.loads(row["test_ids"])), set(json.loads(row["failing"])) - set(new)


def names_not_on_base(c, lid, names, new=()):
    """not_on_base against the loop's baseline; None stays None."""
    return None if names is None else not_on_base(names, *base_tests(c, lid, new))


def record_failing(c, lid, ids):
    """What a run of tests at the loop's newest commit found, for ork snapshot (ids None: it cannot be named), in the
    caller's transaction."""
    newest = c.execute("SELECT sha FROM loop_commits WHERE loop=? ORDER BY rowid DESC LIMIT 1", (lid,)).fetchone()
    found = {"at": newest and newest[0], "ids": None if ids is None else ids[:FAILING_MOST],
             "more": None if ids is None else max(0, len(ids) - FAILING_MOST)}
    c.execute("UPDATE loops SET failing=? WHERE id=?", (json.dumps(found), lid))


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
            ctx.setdefault("failed_runs", []).append(failing_names(rc, text))
            out.append(failure_text(f"the proof of {pid} {PROOF_FAULTS[word]} at the head", rc, cmd, text))
    return out


def record_green(c, loop, proofs, head):
    """A proof-green row at head for each proof, in the caller's transaction."""
    for pid, cmd in proofs:
        core.record_check(c, loop["job"], loop["n"], "proof-green", proof_mod.key(pid, cmd), True, head)


def checks_run_suite(cfg, landing, accept):
    """Whether the PR's checks run the SUITE: loop.trial_suite is ci, the job lands with pull requests, loop.ci.expect
    names a check, loop.suite_junit_cmd is unset and the task has an ACCEPT. A config without loop.trial_suite counts as
    always."""
    return cfg.get("loop.trial_suite", "always") == "ci" and bool(expected_checks(cfg)) \
        and cfg.get("loop.suite_junit_cmd", "unset") in ("", "unset") and landing == "pr" and bool((accept or "").strip())


def suite_waits(c, loop, cfg):
    """Whether the loop's verify leaves the SUITE to the PR's checks (#344): they run it (checks_run_suite) and the loop
    has no sync step."""
    [accept] = c.execute("SELECT accept FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()
    return checks_run_suite(cfg, core.get_job(c, loop["job"])["landing"], accept) and not c.execute(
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


def contract_commands(c, ctx):
    """What the proofs step runs of the loop's contract for acceptance (A1): ([(id, command)], [id without one]). The
    command of a `cmd` criterion is the first backticked span of its `how` (D10), with {base} replaced by the attempt's
    base commit (#221). Both are empty when loop.acceptance is not on."""
    commands, bare = [], []
    if ctx["cfg"]["loop.acceptance"] == "on":
        base = core.get_attempt(c, ctx["loop"]["attempt"])["base_sha"] or "{base}"
        for k in (collect.loop_contract(c, ctx["loop"]["id"]) or {}).get("criteria", ()):
            m = re.search(r"`([^`]+)`", k["how"]) if k["proof"] == "cmd" else None
            if m:
                commands.append((k["id"], m.group(1).replace("{base}", base)))
            elif k["proof"] == "cmd":
                bare.append(k["id"])
    return commands, bare


def suite_tools(suite):
    """The words of the SUITE that stand in the place of a program: the first of each command (the last part of its
    path), and the one after `-m` or `run`. The SUITE passes on the base, so these are there before the work begins."""
    lex = shlex.shlex(suite, posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace, lex.whitespace_split = " \t\r", True
    tools, before = set(), None
    try:
        for word in lex:
            if word and set(word) <= set("();|&\n"):
                before = None
            elif before is None and not re.match(r"\w+=", word):
                tools.add(os.path.basename(word))
                before = word
            elif before is not None:
                if before in ("-m", "run"):
                    tools.add(word)
                before = word
    except ValueError:
        return set()
    return tools


def _module_missing(ctx, python, module):
    """Whether this Python, with its options, does not find module in the sandbox of the proofs step (#623). Nothing of
    the module runs. Only the exit code MISSING says so; whatever else goes wrong counts as found. A folder of
    loop.step_path in the worktree can hold a Python that SETUP has yet to make, so then nothing is asked."""
    if not all(os.path.isabs(os.path.expanduser(p)) for p in ctx["cfg"]["loop.step_path"].split(":")):
        return False
    try:
        return redphase.step_cmd(ctx, "proofs", ctx["wt"], f"{python} -c {shlex.quote(FIND)} {module}")[1] == MISSING
    except core.Failed:
        return False


def cannot_start(c, ctx):
    """Why the commands of an accepted contract cannot start (#623), as the error of its round, or None: the program is
    not on loop.step_path, or `python -m` starts a tool of the SUITE that this Python does not have."""
    if (collect.loop_contract(c, ctx["loop"]["id"]) or {}).get("status") != "done":
        return None
    suite, lines = ctx["cfg"]["job.suite"], []
    tools = suite_tools(suite)
    for kid, cmd in contract_commands(c, ctx)[0]:
        program, m = prepare.not_on_path(cmd, ctx["cfg"]["loop.step_path"]), PYTHON_M.match(cmd)
        if program:
            lines.append(f"{kid}: `{cmd}`: the program {program} is not on the PATH of a loop")
        elif m and m.group(2) in tools and _module_missing(ctx, *m.groups()):
            lines.append(f"{kid}: `{cmd}`: this Python has no module {m.group(2)}")
    return CANNOT_START.format(suite=suite, lines="\n".join(lines)) if lines else None


def step_collect(c, ctx):
    """commit.step_collect (R7, S4), then for an accepted contract that is no retry the look whether its commands can
    start (#623), and for an accepted review the R3 quote checks of its blockers, recorded as dismissals in the round's
    CHECKS_FILE."""
    v = commit.step_collect(c, ctx)
    rnd = start.held_round(c, ctx["unit"])
    if v["event"] != "pass" or rnd["outcome"] != "ok":
        return v
    if rnd["role"] == "contract" and rnd["retry_of"] is None:
        why = cannot_start(c, ctx)
        return {"event": "contract-refused", "detail": why} if why else v
    if rnd["role"] != "review":
        return v
    dismissed = {}
    for f in verify._blockers(verify._structured(rnd)):
        if "quote" in f["proof"]:
            why = _quote_check(ctx["wt"], f["proof"])
            if why:
                dismissed[f["id"]] = why
    verify._write_json(os.path.join(rnd["dir"], CHECKS_FILE), {"dismissed": dismissed})
    with core.locked():
        inputs.dismiss_findings(c, rnd["loop"], rnd["seq"], dismissed)
        c.commit()
    return {"event": "pass", "detail": f"{v['detail']}; {len(dismissed)} quote proof(s) dismissed"}


def _command_output(u, k):
    d = os.path.join(u["dir"], f"c{k}")
    return (store.loop_read(d, "out.json") or "") + (store.loop_read(d, "err.log") or "")


def _module_line(cmd, output):
    """The line of output in which Python has no module that cmd starts with `-m`, or none of its parents (#637)."""
    names = set()
    for module in STARTS_M.findall(cmd):
        parts = module.split(".")
        names |= {".".join(parts[:n]) for n in range(1, len(parts) + 1)} | {f"{module}.__main__"}
    if not names:
        return None
    found = "|".join(map(re.escape, names))
    return re.search(rf"^.*(?:No module named|while trying to find) '?(?:{found})(?![\w.-]).*", output, re.M)


def _not_run(d, rc, cmd):
    """Why the step command cmd with folder d and exit code rc did not run (#626), so that its output refutes nothing,
    or None. A pipe can hide the exit code: then only a line of the shell, the sandbox or Python (#637), or the kernel's
    kill, tells."""
    if rc is None:
        return "it left no exit code"
    if rc >= 124:
        return f"exit {rc}"
    output = "\n".join(store.loop_read(d, name) or "" for name in ("out.json", "err.log"))
    line = NOT_STARTED.search(output) or SHELL_SAYS.search(output) or _module_line(cmd, output)
    return systemd.memory_kill(d) or (line and line.group(0)[:200].rstrip())


def _rerun_findings(ctx, trial, findings, dismissed):
    """Run the command proof of each finding in trial; one that ran and whose output lacks `expect` goes to dismissed.
    What stands because its command could not run, as "<id>: <reason>"."""
    stands = []
    for f in findings:
        cmd = f["proof"]["cmd"]
        k, rc = redphase.step_cmd(ctx, "proofs", trial, cmd)
        if f["proof"]["expect"] in _command_output(ctx["unit"], k):
            continue
        why = _not_run(os.path.join(ctx["unit"]["dir"], f"c{k}"), rc, cmd)
        if why:
            stands.append(f"{f['id']}: {why}")
        else:
            dismissed[f["id"]] = f"the output of `{cmd}` (exit {rc}) lacks the expected text"
    return stands


def step_proofs(c, ctx):
    """After an accepted review's collect: re-run each command proof of a blocker in the step sandbox with the
    trial bound read-only (R3; a run whose output lacks `expect` dismisses it) and, when the review passed and
    acceptance is on, run the contract_commands for acceptance (A1); a `cmd`
    criterion with no backticked span is not run (it counts as manual) and gets a cmd-not-run event. SETUP runs before
    the first command (#626); when it fails, no command of a finding runs, each of these findings stands, and the
    acceptance round is told."""
    loop, u = ctx["loop"], ctx["unit"]
    lid = loop["id"]
    rnd = start.held_round(c, u)
    result, dismissed = verify._structured(rnd), verify._checks(rnd)
    blockers = verify._blockers(result)
    reruns = [f for f in blockers if "cmd" in f["proof"] and f["id"] not in dismissed]
    def passed():
        return review_verdict(result, dismissed) == "pass"

    rerun_ids = {f["id"] for f in reruns}
    could_pass = review_verdict(result, set(dismissed) | rerun_ids) == "pass"
    criteria, bare = contract_commands(c, ctx) if could_pass else ([], [])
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
