"""ork loop: the flow after green (design §3, §5, §14). The verify and proofs steps and the review collect's
quote checks (R3), registered in steps.STEP_KINDS; what a collected round writes (dossier and outbox rows, D9;
follow-up notes, R6; reviews and dispatches rows, §14); approval on the way into land; the prompt inputs that
later rounds read from the steps' files (design §5.1)."""
import json
import os
import re
import shlex
import subprocess
from collections import Counter

from . import core, post, proof, steps, tdd, units
from .config import expected_checks
from .guards import (ADVISORY_TRIPWIRES, SKIP_KINDS, SUPPRESSION_KINDS, TRIPWIRES, _diff_lines, changed_protected,
                     match_globs, parse_junit, skip_hits, suppression_hits, tripwires)
from .isolation import git_safe_args, worktree_pointer_ok
from .prompt import render_findings, review_verdict

BOUND = ("tree_problems", "scope_problems", "move", "brief_paths", "in_scope", "unverify", "record_check")
ORK = {}
VERIFY_FILE = "verify.json"
DIFF_FILE = "diff.txt"
CHECKS_FILE = "checks.json"
OUTPUT_FILE = "contract.txt"


def bind(**helpers):
    if set(helpers) != set(BOUND):
        raise TypeError(f"flow.bind() needs exactly {', '.join(BOUND)}")
    ORK.update(helpers)


def _globs(value):
    return [g.strip() for g in value.split(",") if g.strip()]


def _structured(u):
    return (units.loop_json(units.loop_read(u["dir"], "out.json") or "") or {}).get("structured_output") or {}


def _checks(rnd):
    return (units.loop_json(units.loop_read(rnd["dir"], CHECKS_FILE) or "") or {}).get("dismissed") or {}


def _write_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=1)


def _blockers(result):
    return [f for f in result.get("findings") or () if f.get("blocks")]


def dossier_add(c, lid, section, author, text, unit):
    """One dossier entry (M3) and, unless one is pending, a render row for the post step (D9)."""
    post.dossier_add(c, lid, section, author, text, unit=unit, payload={"loop": lid}, once=True)


def trial(repo, lid, sha, name=""):
    """steps.trial_worktree, for tdd's hidden and mutation runs."""
    return steps.trial_worktree(repo, lid, sha, name)


def _git_run(wt):
    """run(*git args) -> (exit code, output) in wt with hooks and fsmonitor off, for ork.py's tree_problems."""
    def run(*args):
        p = subprocess.run(["git", *git_safe_args(), "-C", wt, *args], capture_output=True, encoding="utf-8",
                           errors="replace")
        return p.returncode, p.stdout + p.stderr
    return run


def visible_problems(visible, base, new=()):
    """T7's visible part against the baseline and red's new visible tests (new: their ids): every base and new
    test id present, at least the base count plus the new tests collected, and every test passed unless it did
    not pass on the base; red's tests are never excused."""
    if base is None:
        return no_baseline_problems(visible, new)
    ids, failing = json.loads(base["test_ids"]), set(json.loads(base["failing"]))
    ids += [t for t in new if t not in ids]
    failing -= set(new)
    out = []
    missing = [t for t in ids if t not in visible]
    if missing:
        out.append(f"{len(missing)} expected test id(s) missing from the report: " + ", ".join(missing[:10]))
    if len(visible) < len(ids):
        out.append(f"the report collects {len(visible)} tests, fewer than the baseline's {base['count']}"
                   + (f" plus {len(ids) - base['count']} new" if len(ids) > base["count"] else ""))
    bad = sorted(f"{t} {o}" for t, o in visible.items() if o != "passed" and t not in failing)
    if bad:
        out.append(f"{len(bad)} test(s) not passed: " + ", ".join(bad[:10]))
    return out


def no_baseline_problems(visible, new=()):
    """The visible-test problems when the loop has no baseline row: every failed or errored test fails, nothing
    is excused as already failing on the base; every id of red's new tests (new) must be in the report and
    must have passed; a skipped test that is not one of red's tests does not fail."""
    out = []
    missing = [t for t in new if t not in visible]
    if missing:
        out.append(f"{len(missing)} expected test id(s) missing from the report: " + ", ".join(missing[:10]))
    bad = sorted(f"{t} {o}" for t, o in visible.items() if o != "passed" and (o != "skipped" or t in new))
    if bad:
        out.append(f"{len(bad)} test(s) not passed (no baseline, so none is excused): " + ", ".join(bad[:10]))
    return out


def has_conflict_marker(data):
    """True when a text file's bytes hold a line that starts with `<<<<<<< ` or `>>>>>>> `; a binary file (a
    NUL byte) has none. A line that is only `=======` is not a marker on its own: it is also the setext
    heading underline of a 7-character title in Markdown or reStructuredText, and every real conflict block
    has the other two marker lines."""
    if b"\0" in data:
        return False
    return any(ln.startswith((b"<<<<<<< ", b">>>>>>> ")) for ln in data.split(b"\n"))


def conflict_marker_files(wt, names):
    """The sorted names among the worktree files names that exist, are regular files and hold a conflict marker."""
    out = []
    for name in sorted(set(names)):
        p = os.path.join(wt, name)
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        try:
            with open(p, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if has_conflict_marker(data):
            out.append(name)
    return out


def diff_names(wt, a, b):
    """Every path `git diff --name-status -M a..b` names, both sides of a rename."""
    status = steps.step_git(wt, "diff", "--name-status", "-M", f"{a}..{b}")
    return {p for line in status.splitlines() for p in line.split("\t")[1:]}


def base_only_files(wt, since, base, head):
    """The files a merged base brought in that head left as the base has them: changed in
    merge-base(since, base)..base and the same at base and head. Empty when base is an ancestor of since (no
    base merged after since)."""
    fork = steps.step_git(wt, "merge-base", since, base, check=False).strip()
    if not fork or fork == base:
        return set()
    return diff_names(wt, fork, base) - diff_names(wt, base, head)


GAMING_DIFF = ("-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff", "--no-textconv",
               "--src-prefix=a/", "--dst-prefix=b/", "-M")
ALLOW_IDS = {**{k: ("suppression",) for k in SUPPRESSION_KINDS}, **{k: ("skip",) for k in SKIP_KINDS},
             **{t: (t,) for t in TRIPWIRES}, "TW4": ("TW4", "skip")}
ALLOW_LINE = re.compile(r"ALLOW: (\S+) (\S+)[ \t]*$")


def allow_lines(text):
    """The (id, path) of each `ALLOW: <id> <path>` line of a brief text; the line starts at column 0 and the
    path has surrounding backticks stripped. Unknown ids are kept and match nothing."""
    found = (ALLOW_LINE.match(line) for line in (text or "").splitlines())
    return [(m.group(1), m.group(2).strip("`")) for m in found if m]


def _allowed(path, kind, allows):
    return any(i in ALLOW_IDS[kind] and ORK["in_scope"](path, [entry]) for i, entry in allows)


def _added_lines(diff):
    added = {}
    for _sec, path, line, sign, _text in _diff_lines(diff):
        if sign == "+":
            added.setdefault(path, []).append(line)
    return added


def _since_paths(wt, since, head):
    """Each path of since..head as it is at head, mapped to its path at since (None when added)."""
    parts = steps.step_git(wt, "diff", "--name-status", "-z", "-M", "--no-ext-diff", f"{since}..{head}").split("\0")
    out, i = {}, 0
    while i + 1 < len(parts):
        if parts[i].startswith("R") and i + 2 < len(parts):
            out[parts[i + 2]] = parts[i + 1]
            i += 3
        else:
            out[parts[i + 1]] = None if parts[i] == "A" else parts[i + 1]
            i += 2
    return out


def _blob(wt, sha, path):
    return steps.step_git(wt, "cat-file", "blob", f"{sha}:{path}", check=False)


def _tripwire_counts(path, src, globs):
    full = tripwires(path, src, match_globs(path, globs), range(1, src.count("\n") + 2))
    return Counter((tid, detail) for tid, _line, detail in full)


def _file_tripwires(wt, since, head, path, old, globs, added):
    """The (id, line, detail) tripwire hits of one file at head on added lines, less the hits of the same id and
    detail that the file had at since (under its old path): the last ones in line order are kept."""
    src = _blob(wt, head, path)
    hits = tripwires(path, src, match_globs(path, globs), added)
    if not hits:
        return []
    net = _tripwire_counts(path, src, globs)
    if old is not None:
        net.subtract(_tripwire_counts(old, _blob(wt, since, old), globs))
    out = []
    for key in sorted({(tid, detail) for tid, _line, detail in hits}):
        mine = [h for h in hits if (h[0], h[2]) == key]
        out += mine[len(mine) - min(max(0, net[key]), len(mine)):]
    return sorted(out, key=lambda h: (h[0], h[1]))


def _tripwire_hits(wt, since, head, globs, added):
    names = _since_paths(wt, since, head)
    quoted, hits = [], []
    for path in sorted(p for p in added if p.endswith(".py")):
        if path in names:
            hits += [(path, *h) for h in _file_tripwires(wt, since, head, path, names[path], globs, added[path])]
        else:
            quoted.append(f"tripwires not run on a path git quotes: {path}")
    return quoted, sorted(hits, key=lambda h: (h[0], h[1], h[2]))


def _hit_lists(wt, since, head, globs, diff):
    quoted, tws = _tripwire_hits(wt, since, head, globs, _added_lines(diff))
    skips = [h for h in skip_hits(diff) if match_globs(h[0], globs)]
    sups = [h for h in suppression_hits(diff) if h[0].endswith((".py", ".pyi"))]
    seen = {(p, line) for p, line, _kind in skips}
    return quoted, [h for h in tws if h[1] != "TW4" or (h[0], h[2]) not in seen], sups, skips


def gaming_problems(wt, since, head, globs, text, ignore, advisory):
    """The test-gaming problems of the diff since..head: tripwires and suppression and skip markers that green
    added, less the hits the base had and the ones an `ALLOW: <id> <path>` brief line covers. TW6 hits are
    appended to advisory, never returned."""
    diff = steps.step_git(wt, *GAMING_DIFF, f"{since}..{head}")
    quoted, tws, sups, skips = _hit_lists(wt, since, head, globs, diff)
    allows = allow_lines(text)
    advisory += [f"tripwire {t}: {p}:{n} {d}" for p, t, n, d in tws if t in ADVISORY_TRIPWIRES and p not in ignore]
    out = quoted + [f"tripwire {t}: {p}:{n} {d}" for p, t, n, d in tws
                    if t not in ADVISORY_TRIPWIRES and p not in ignore and not _allowed(p, t, allows)]
    out += [f"suppression added: {p}:{n} {k}" for p, n, k in sups if p not in ignore and not _allowed(p, k, allows)]
    return out + [f"skip added: {p}:{n} {k}" for p, n, k in skips if p not in ignore and not _allowed(p, k, allows)]


PROOF_FAULTS = {"failed": "failed", "skipped": "has only skipped tests", "no test": "ran no test"}
BWRAP_LINE = re.compile(r"^bwrap: .*", re.M)


def run_proof(c, ctx, repo, sha, cmd):
    """One promise proof alone (#366): SETUP, then cmd as a suite step command, in a fresh trial worktree
    STATE/trial/L<id>p at sha. (error or None, k of the last step command, exit code, output, whether the environment
    dirs changed). The error covers every way in which the proof could not run, so that its exit code says nothing
    about the promise: SETUP failed, no exit code, killed (137), or the sandbox did not start. An exit 124 is a
    result: a proof can have its own timeout. The caller holds no lock."""
    with trial(repo, ctx["loop"]["id"], sha, "p") as t:
        err = tdd.setup_trial(c, ctx, t)
        if err:
            return f"{err}; see {ctx['unit']['dir']}/c{ctx['k']}", ctx["k"], None, "", False
        before = tdd.env_hash(t)
        k, rc = tdd.step_cmd(ctx, "suite", t, cmd)
        tampered = tdd.env_hash(t) != before
    d = os.path.join(ctx["unit"]["dir"], f"c{k}")
    errors = units.loop_read(d, "err.log") or ""
    no_sandbox = BWRAP_LINE.search(errors) if rc else None
    if rc is None:
        err = f"it left no exit code; see {d}"
    elif rc == 137:
        err = f"it was killed (exit 137); see {d}"
    elif no_sandbox:
        err = f"the sandbox did not start (exit {rc}): {no_sandbox.group(0)}"
    return err, k, rc, (units.loop_read(d, "out.json") or "") + "\n" + errors, tampered


def proof_red(c, ctx, repo, base, pid, cmd):
    """Whether this proof was seen failing at the attempt's base: the recorded run there, else a run now, which is
    recorded. Failed when brief-check never recorded the proof or when it cannot run."""
    task = (ctx["loop"]["job"], ctx["loop"]["n"])
    was_red = proof.seen(c, *task, "proof-red", pid, cmd, base)
    if was_red is not None:
        return was_red
    if not proof.recorded(c, *task, "proof-red", pid, cmd):
        raise core.Failed(f"the proof of {pid} was never seen failing: run ork brief-check {task[0]} {task[1]}")
    err, _k, rc, out, _tampered = run_proof(c, ctx, repo, base, cmd)
    if err:
        raise core.Failed(f"the proof of {pid} could not run on the base {base[:12]}: {err}")
    red = proof.result(rc, out) in ("failed", "no test")
    with core.locked():
        ORK["record_check"](c, *task, "proof-red", proof.key(pid, cmd), red, base)
        c.commit()
    return red


def proofs_red(c, ctx, repo, at):
    """The (promise, command) proofs of the loop's task, each seen failing at the attempt's base_sha; Failed when one
    was not, as no green round can change the base."""
    found = proof.proofs(c, ctx["loop"]["job"], ctx["loop"]["n"])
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
            out.append(tdd.TAMPERED + "the environment (.venv, node_modules, target) changed during the proof of " + pid)
        word = proof.result(rc, text)
        if word != "passed":
            out.append(failure_text(f"the proof of {pid} {PROOF_FAULTS[word]} at the head", rc, cmd, text))
    return out


def record_green(c, loop, proofs, head):
    """A proof-green row at head for each proof, in the caller's transaction."""
    for pid, cmd in proofs:
        ORK["record_check"](c, loop["job"], loop["n"], "proof-green", proof.key(pid, cmd), True, head)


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


def step_verify(c, ctx):
    """Design §14: first, before every suite, the promise proofs of the task must have been seen failing at the
    attempt's base (proofs_red, #366: one that was not fails the step and starts no green round). Then cmd_verify's
    clean-tree and scope checks (green scope: the brief's EDIT/CREATE; T5: no
    protected or test file), the loop_commits check (L8), the T12 static scan of green's changed non-test files
    (tdd.t12_problems), then loop.suite_junit_cmd (unset: the task's ACCEPT and the loop's SUITE, #88) on a fresh
    trial worktree in the step sandbox (SETUP first, the environment hash around the suite, with TDD on a canary
    pair) against the baseline and red's visible tests (T7, visible part); with TDD on the hidden run in its own
    trial; the mutation run (T8); last, when all of that passed, each promise proof at head alone in its own trial
    (proofs_head). Pass: loops.verified_head, a proof-green row per proof and the attempt verified at head. Fail: the
    reasons go to the dossier's Rounds (D9) and a verified, approved or pr_open attempt is live again (#361); a
    wrong canary, a changed environment or a T12 hit is also a tampered event.
    With loop.trial_suite=ci (#344) the SUITE is left to the PR's checks while suite_waits is true; all other checks
    run here as before. After a sync, such as the one that follows checks that stay red, the SUITE runs here."""
    loop, u, cfg, wt = ctx["loop"], ctx["unit"], ctx["cfg"], ctx["wt"]
    lid = loop["id"]
    if not worktree_pointer_ok(wt, ctx["common"]):
        return {"event": "git-tamper", "detail": f"{wt}/.git does not point to {ctx['common']}/worktrees/<name>"}
    at = core.get_attempt(c, loop["attempt"])
    repo = core.get_job(c, loop["job"])["repo"]
    proofs = proofs_red(c, ctx, repo, at)
    head = steps.step_git(wt, "rev-parse", "HEAD").strip()
    problems = ORK["tree_problems"](_git_run(wt), at, head)
    recorded = {r["sha"] for r in c.execute("SELECT sha FROM loop_commits WHERE loop=?", (lid,))}
    foreign = [s for s in steps.step_git(wt, "rev-list", f"{at['base_sha']}..{head}").split() if s not in recorded]
    if foreign:
        problems.append("commit(s) in base..HEAD not made by ork (L8): " + ", ".join(foreign))
    since = loop["red_head"] or at["base_sha"]
    drop = base_only_files(wt, since, at["base_sha"], head)
    changed = sorted(diff_names(wt, since, head) - drop)
    task = c.execute("SELECT brief, brief_text, accept FROM tasks WHERE job=? AND n=?",
                     (loop["job"], loop["n"])).fetchone()
    text = task["brief_text"]
    if not text and task["brief"] and os.path.exists(task["brief"]):
        with open(task["brief"]) as f:
            text = f.read()
    tests = changed_protected(changed, _globs(cfg["loop.test_globs"]))
    if not units.loop_tdd(cfg, c.execute("SELECT 1 FROM baseline WHERE loop=?", (lid,)).fetchone() is not None):
        listed = ORK["brief_paths"](text or "")
        tests = [p for p in tests if not ORK["in_scope"](p, listed)]
    bad = sorted(set(changed_protected(changed, _globs(cfg["loop.protected_globs"]))) | set(tests))
    if bad:
        problems.append("green changed protected or test file(s) (T5): " + ", ".join(bad))
    if text:
        problems += ORK["scope_problems"](changed, text)
    problems += [p for p in tdd.t12_problems(c, ctx, since, head)
                 if not any(p.startswith(f"{tdd.TAMPERED_T12}{d}: ") for d in drop)]
    marked = conflict_marker_files(wt, steps.step_git(wt, "diff", "--name-only", "-z", f"{at['base_sha']}..{head}").split("\0"))
    if marked:
        problems.append("conflict markers left in: " + ", ".join(marked))
    advisory = []
    problems += gaming_problems(wt, since, head, _globs(cfg["loop.test_globs"]), text, drop, advisory)
    visible, cmd = {}, cfg["loop.suite_junit_cmd"]
    red = tdd.red_result(c, lid) if loop["red_head"] else None
    shown = [t for t in (red or {}).get("tests") or () if not t["hidden"]]
    ran = []
    if not problems and cmd in ("", "unset"):
        problems += _suite_accept(c, ctx, repo, head, task["accept"], ran)
    elif not problems:
        junit_dir = os.path.join(u["dir"], "junit")
        junit = os.path.join(junit_dir, "visible.xml")
        if os.path.exists(junit):
            os.remove(junit)
        with trial(repo, lid, head) as t:
            err = tdd.setup_trial(c, ctx, t)
            if not err:
                before = tdd.env_hash(t)
                can = tdd.canaries(cfg, t, tdd.canary_dir(cfg, lid, red.get("tests") or ())) if red else None
                rc = tdd.step_cmd(ctx, "suite", t, cmd.replace("{junit}", shlex.quote(junit)), junit_dir)[1]
                if tdd.env_hash(t) != before:
                    problems.append(tdd.TAMPERED + "the environment (.venv, node_modules, target) changed during "
                                                   "the visible suite")
        if err:
            problems.append(err)
        else:
            try:
                with open(junit) as f:
                    visible = parse_junit(f.read())
            except (OSError, ValueError, SyntaxError) as e:
                problems.append(f"loop.suite_junit_cmd gave no JUnit report (exit {rc}; {type(e).__name__})")
            else:
                if not visible:
                    problems.append("nothing ran: the loop.suite_junit_cmd report has no test case")
                if red:
                    visible, bad = tdd.canary_check(visible, can)
                    problems += [bad] if bad else []
                problems += visible_problems(visible, c.execute("SELECT * FROM baseline WHERE loop=?",
                                                                (lid,)).fetchone(), [t["id"] for t in shown])
    if not problems and red:
        problems += tdd.hidden_run(c, ctx, repo, head, red)
    if not problems:
        problems += tdd.mutation_run(c, ctx, repo, head) or proofs_head(c, ctx, repo, head, proofs)
    rng = f"{at['base_sha']}..{head}"
    with open(os.path.join(u["dir"], DIFF_FILE), "w") as f:
        f.write(steps.step_git(wt, "diff", "--no-color", rng))
    _write_json(os.path.join(u["dir"], VERIFY_FILE),
                {"head": head, "base": at["base_sha"], "visible": visible, "problems": problems,
                 "advisory": advisory,
                 "files": steps.step_git(wt, "diff", "--name-only", rng).splitlines(),
                 "stat": steps.step_git(wt, "diff", "--stat", rng)})
    with core.locked():
        if core.get_attempt(c, at["id"])["state"] == "merged":
            raise core.Refused(f"{at['id']} is merged already; ork loop resume L{lid} --phase land ends the loop")
        c.execute("UPDATE attempts SET head=? WHERE id=?", (head, at["id"]))
        tampered = [p for p in problems if p.startswith((tdd.TAMPERED, tdd.TAMPERED_T12))]
        if tampered:
            core.event(c, loop["job"], f"L{lid}", "tampered", f"u{u['seq']} verify: " + "; ".join(tampered))
        if problems:
            dossier_add(c, lid, "Rounds", "ork", f"u{u['seq']} verify failed at {head}:\n"
                        + "\n".join(f"- {p}" for p in problems), u["id"])
            ORK["unverify"](c, at["id"], head)
        else:
            c.execute("UPDATE loops SET verified_head=?, updated=? WHERE id=?", (head, core.now(), lid))
            record_green(c, loop, proofs, head)
            ORK["move"](c, core.get_attempt(c, at["id"]), "verified", f"head {head[:12]} (L{lid} u{u['seq']})")
        c.commit()
    if problems:
        return {"event": "verify-fail", "detail": "; ".join(p.splitlines()[0] for p in problems)}
    proved = f"; {len(proofs)} proof(s) passed" if proofs else ""
    if cmd in ("", "unset"):
        return {"event": "verify-pass", "detail": f"head {head}; "
                + (" and ".join(ran) + " passed" if ran else "no ACCEPT or SUITE to run") + proved}
    return {"event": "verify-pass", "detail": f"head {head}; {len(visible)} test(s) passed{proved}"}


UNITTEST_HEAD = re.compile(r"(?:FAIL|ERROR): (\S+ \(.+\))\s*$")
PYTEST_FAILED = re.compile(r"FAILED (\S+::\S+)")
RULE = re.compile(r"(?:={10,}|-{10,})\s*$")
RAN_ZERO = re.compile(r"^Ran 0 tests\b.*$", re.M)


def failure_excerpt(text, block_lines=40, max_blocks=10, tail_lines=10):
    """(ids, excerpt) for the output of a test command (#182): ids are the failing tests named by unittest FAIL:/ERROR:
    headers and pytest FAILED lines, in order of appearance, once each. The excerpt holds the `failed: <files>`
    lines, each unittest block (header and traceback, cut at block_lines) up to max_blocks, the pytest FAILED and
    `E   ` lines, then the last tail_lines lines. With no ids and no `failed:` line it is the plain tail."""
    lines = (text or "").splitlines()
    ids, blocks, extra, failed = [], [], [], []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = UNITTEST_HEAD.match(line)
        if m:
            j = i + 1
            if j < len(lines) and RULE.match(lines[j]):
                j += 1
            end = j
            while end < len(lines) and not RULE.match(lines[end]) and not lines[end].startswith("Ran "):
                end += 1
            block = [line] + lines[j:end]
            if len(block) > block_lines:
                block = block[:block_lines] + [f"... ({len(block) - block_lines} more lines)"]
            blocks.append(block)
            if m.group(1) not in ids:
                ids.append(m.group(1))
            i = end
            continue
        m = PYTEST_FAILED.match(line)
        if m:
            extra.append(line)
            if m.group(1) not in ids:
                ids.append(m.group(1))
        elif line.startswith("E   "):
            extra.append(line)
        elif line.startswith("failed:") and line not in failed:
            failed.append(line)
        i += 1
    tail = "\n".join(lines[-tail_lines:] if tail_lines > 0 else [])
    if not ids and not failed:
        return ids, tail
    parts = list(failed)
    for block in blocks[:max_blocks]:
        parts.extend(block)
    if len(blocks) > max_blocks:
        parts.append(f"... ({len(blocks) - max_blocks} more failing blocks)")
    parts.extend(extra)
    return ids, "\n".join(parts + ["--- tail ---", tail])


def failure_text(what, rc, cmd, out):
    """The text of a failed command (#182): `<what> (exit <rc>):` and the failing test ids, `$ <cmd>`, the excerpt."""
    ids, excerpt = failure_excerpt(out)
    return f"{what} (exit {rc}):{' ' + ', '.join(ids) if ids else ''}\n$ {cmd}\n{excerpt}"


def _suite_accept(c, ctx, repo, head, accept, ran):
    """Without loop.suite_junit_cmd (#88): the task's ACCEPT and the loop's SUITE, as cmd_verify runs them, each a
    suite step command on a fresh trial worktree at head (SETUP first, the environment hash around them); the
    problems, a failed command's with its output. Appends each command's name to ran. While suite_waits is true
    (loop.trial_suite=ci) the SUITE is left out, as the PR's checks run it."""
    lid, out = ctx["loop"]["id"], []
    suite = "" if suite_waits(c, ctx["loop"], ctx["cfg"]) else ctx["cfg"]["job.suite"]
    cmds = [(n, v.strip()) for n, v in (("ACCEPT", accept), ("SUITE", suite)) if (v or "").strip()]
    if not cmds:
        return ["nothing ran: the task has no ACCEPT and the loop no SUITE"]
    with trial(repo, lid, head) as t:
        err = tdd.setup_trial(c, ctx, t)
        if err:
            return [err]
        before = tdd.env_hash(t)
        for name, cmd in cmds:
            k, rc = tdd.step_cmd(ctx, "suite", t, cmd)
            ran.append(name)
            d = os.path.join(ctx["unit"]["dir"], f"c{k}")
            if rc != 0:
                out.append(failure_text(f"{name} failed", rc, cmd, (units.loop_read(d, "out.json") or "")
                                        + (units.loop_read(d, "err.log") or "")))
                continue
            for fname in ("out.json", "err.log"):
                m = RAN_ZERO.search(units.loop_read(d, fname) or "")
                if m:
                    out.append(f'nothing ran: {name} printed "{m.group(0).strip()}"')
                    break
        if tdd.env_hash(t) != before:
            out.append(tdd.TAMPERED + "the environment (.venv, node_modules, target) changed during SUITE/ACCEPT")
    return out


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
    """steps.step_collect (R7, S4), then for an accepted review the R3 quote checks of its blockers, recorded
    as dismissals in the round's CHECKS_FILE."""
    v = steps.step_collect(c, ctx)
    rnd = steps.held_round(c, ctx["unit"])
    if v["event"] != "pass" or rnd["role"] != "review" or rnd["outcome"] != "ok":
        return v
    dismissed = {}
    for f in _blockers(_structured(rnd)):
        if "quote" in f["proof"]:
            why = _quote_check(ctx["wt"], f["proof"])
            if why:
                dismissed[f["id"]] = why
    _write_json(os.path.join(rnd["dir"], CHECKS_FILE), {"dismissed": dismissed})
    return {"event": "pass", "detail": f"{v['detail']}; {len(dismissed)} quote proof(s) dismissed"}


def _command_output(u, k):
    d = os.path.join(u["dir"], f"c{k}")
    return (units.loop_read(d, "out.json") or "") + (units.loop_read(d, "err.log") or "")


def step_proofs(c, ctx):
    """After an accepted review's collect: re-run each command proof of a blocker in the step sandbox with the
    trial bound read-only (R3; a run whose output lacks `expect` dismisses it) and, when the review passed and
    acceptance is on, run each `cmd` criterion's first backticked span of `how` (D10) for acceptance (A1), with
    {base} replaced by the attempt's base commit (#221); a `cmd`
    criterion with no backticked span is not run (it counts as manual) and gets a cmd-not-run event."""
    loop, u, cfg = ctx["loop"], ctx["unit"], ctx["cfg"]
    lid = loop["id"]
    rnd = steps.held_round(c, u)
    result, dismissed = _structured(rnd), _checks(rnd)
    blockers = _blockers(result)
    reruns = [f for f in blockers if "cmd" in f["proof"] and f["id"] not in dismissed]
    def passed():
        return review_verdict(result, dismissed) == "pass"

    rerun_ids = {f["id"] for f in reruns}
    could_pass = review_verdict(result, set(dismissed) | rerun_ids) == "pass"
    criteria, bare = [], []
    base = core.get_attempt(c, loop["attempt"])["base_sha"] or "{base}"
    if cfg["loop.acceptance"] == "on" and could_pass:
        for k in (units.loop_contract(c, lid) or {}).get("criteria", ()):
            m = re.search(r"`([^`]+)`", k["how"]) if k["proof"] == "cmd" else None
            if m:
                criteria.append((k["id"], m.group(1).replace("{base}", base)))
            elif k["proof"] == "cmd":
                bare.append(k["id"])
    outputs, n = [], 0
    if reruns or criteria:
        head = loop["verified_head"] or steps.step_git(ctx["wt"], "rev-parse", "HEAD").strip()
        with trial(core.get_job(c, loop["job"])["repo"], lid, head) as t:
            for f in reruns:
                n += 1
                rc = steps.step_command(ctx, n, "proofs", t, f["proof"]["cmd"])
                if f["proof"]["expect"] not in _command_output(u, n):
                    dismissed[f["id"]] = f"the output of `{f['proof']['cmd']}` (exit {rc}) lacks the expected text"
            if passed():
                for kid, cmd in criteria:
                    n += 1
                    rc = steps.step_command(ctx, n, "proofs", t, cmd)
                    outputs.append(f"{kid} $ {cmd}\n{core.tail(_command_output(u, n), 40)}\nexit: {rc}")
    if not passed():
        bare = []
    if bare:
        with core.locked():
            for kid in bare:
                core.event(c, loop["job"], f"L{lid}", "cmd-not-run",
                           f"u{u['seq']} {kid}: proof cmd but `how` has no backticked command; not run, counts as "
                           "manual (D10)")
            c.commit()
    _write_json(os.path.join(rnd["dir"], CHECKS_FILE), {"dismissed": dismissed})
    with open(os.path.join(u["dir"], OUTPUT_FILE), "w") as f:
        f.write("\n\n".join(outputs))
    return {"event": "pass", "detail": f"{len(reruns)} command proof(s) re-run, {len(dismissed)} proof(s) "
                                       f"dismissed; {len(outputs)} contract command(s) run"}


steps.STEP_KINDS.update(verify=step_verify, proofs=step_proofs, collect=step_collect, setup=tdd.step_setup,
                        redcheck=tdd.step_redcheck)


def checked(u, result):
    """A review result with every blocker whose proof did not check (CHECKS_FILE) turned non-blocking (R3)."""
    if u["role"] != "review":
        return result
    dismissed = _checks(u)
    findings = [dict(f, blocks=False) if f.get("id") in dismissed else f for f in result["findings"]]
    return dict(result, verdict=review_verdict(result, dismissed), findings=findings)


def _review_rows(c, loop, u, result, ev):
    """§14: a dispatches row (role review) and a reviews row; R6: each non-blocking finding becomes a follow-up
    note with source L<id>; R3: a dismissed blocker is one, with a proof-dismissed event; R4: the blockers of a
    blocked review go verbatim to the dossier's Rounds."""
    lid, ref, dismissed = loop["id"], f"L{loop['id']}", _checks(u)
    followups = [f for f in result["findings"] if not f.get("blocks")]
    for f in followups:
        why = dismissed.get(f.get("id"))
        text = f"{f['text']} ({ref} u{u['seq']} review {f['id']}" + (f"; blocker dismissed: {why})" if why else ")")
        cur = c.execute("INSERT INTO notes(job, kind, text, source, state, ts) VALUES(?,?,?,?,?,?)",
                        (loop["job"], "followup", text, ref, "open", core.now()))
        core.event(c, loop["job"], f"N{cur.lastrowid}", "followup", text)
        if why:
            core.event(c, loop["job"], ref, "proof-dismissed", f"u{u['seq']} {f['id']}: {why}")
    if loop["attempt"]:
        n = c.execute("SELECT COUNT(*) FROM reviews WHERE attempt=?", (loop["attempt"],)).fetchone()[0] + 1
        c.execute("INSERT INTO dispatches(attempt, role, round, head, hash, path, ts) VALUES(?,?,?,?,?,?,?)",
                  (loop["attempt"], "review", n, loop["verified_head"], None, u["dir"], core.now()))
        c.execute("INSERT INTO reviews(attempt, round, verdict, blockers, followups, dismissed, thread, ts, head)"
                  " VALUES(?,?,?,?,?,?,?,?,?)",
                  (loop["attempt"], n, review_verdict(result), len(_blockers(result)), len(followups) - len(dismissed),
                   len(dismissed), f"{ref} u{u['seq']}", core.now(), loop["verified_head"]))
    if ev == "review-block":
        dossier_add(c, lid, "Rounds", f"review@{u['model']}",
                    f"u{u['seq']} review blocked:\n{render_findings(_blockers(result))}", u["id"])


def recorded(c, loop, u, result, ev, st):
    """What a collected round with a valid result writes before the loop moves on (D9): the contract (L5);
    questions to Open questions (Q9); the reason of a blocked green (Q9), the review rows (_review_rows), an
    acceptance that is not met or cannot tell (A2) and the judge's rulings (E3) to Rounds."""
    lid, role, seq = loop["id"], u["role"], u["seq"]
    author = f"{role}@{u['model']}"
    if ev == "question":
        for q in result.get("questions") or ():
            dossier_add(c, lid, "Open questions", author, q, u["id"])
    elif role == "contract":
        dossier_add(c, lid, "Contract", author, units.loop_contract_text(result), u["id"])
    elif ev == "green-blocked":
        dossier_add(c, lid, "Rounds", author, f"u{seq} green blocked: {result['summary']}", u["id"])
    elif role == "review":
        _review_rows(c, loop, u, result, ev)
    elif ev in ("acceptance-not-met", "acceptance-cannot-tell"):
        lines = [f"- {k['id']} {k['result']}: {k['evidence']}" for k in result["per_criterion"] if k["result"] != "met"]
        dossier_add(c, lid, "Rounds", author, f"u{seq} acceptance: request {result['request_met']}: "
                    f"{result['evidence']}" + "".join("\n" + x for x in lines), u["id"])
    elif role == "judge":
        dossier_add(c, lid, "Rounds", author, f"u{seq} judge:" + "".join(
            f"\n- {r['finding_id']} {r['ruling']}: {r['reason']}" for r in result["rulings"]), u["id"])


def applied(c, loop, new, detail=None):
    """After loop_apply wrote a transition: a newly parked loop gets one notify row (E4, A2, Q9; O3), for a
    ci-missing park with the detail that names the checks; a loop entering land has its attempt approved at
    verified_head (design §14: review pass and acceptance pass or off)."""
    lid = loop["id"]
    if new["state"] == "parked" and loop["state"] != "parked":
        text = f"L{lid} {loop['job']} T{loop['n']} parked in {new['phase']}: {new.get('park_reason')}"
        if new.get("park_reason") == "ci-missing" and detail:
            text += f": {detail}"
        ids = [f.get("id") for f in new.get("open_blockers") or ()]
        if ids:
            text += "; open blockers: " + ", ".join(map(str, ids))
        post.outbox_add(c, "notify", lid, {"loop": lid, "reason": new.get("park_reason"), "text": text})
    if new["phase"] == "done" and loop["phase"] != "done":
        post.render_row(c, lid, {"loop": lid}, once=True)
    if new["phase"] == "land" and loop["phase"] != "land" and loop["attempt"] and loop["verified_head"]:
        at = core.get_attempt(c, loop["attempt"])
        if at["state"] == "verified":
            c.execute("UPDATE attempts SET head=? WHERE id=?", (loop["verified_head"], at["id"]))
            ORK["move"](c, core.get_attempt(c, at["id"]), "approved", f"L{lid} at {loop['verified_head'][:12]}")


def _last_step(c, lid, kind):
    return c.execute("SELECT * FROM loop_units WHERE loop=? AND kind='step' AND role=? AND outcome='ok'"
                     " ORDER BY seq DESC LIMIT 1", (lid, kind)).fetchone()


def last_verify(c, lid):
    """The last verify report (VERIFY_FILE) with its step's dir under "dir", or None."""
    u = _last_step(c, lid, "verify")
    rep = u and units.loop_json(units.loop_read(u["dir"], VERIFY_FILE) or "")
    return dict(rep, dir=u["dir"]) if rep else None


def prompt_inputs(c, loop):
    """build_prompt inputs from the dossier and the steps' files (design §5.1): dossier sections and Rounds,
    the user's and the orchestrator's notes (post.USER_SECTION rows by author post.USER and post.ORCHESTRATOR,
    with their external flag; #90, D11),
    the last verify report's visible results, its hidden results per test (review) and the count failed per
    criterion (green, acceptance; T11), its diff and changed files, the last proofs step's contract
    command output, and for the judge the disputes of the last green round with the findings they name, or,
    when that round named no dispute of an open blocker (e.g. after a verify failure at loop.max_rounds, or
    a review block at max), every open blocker."""
    lid = loop["id"]
    rows = c.execute("SELECT section, author, text, external FROM dossier WHERE loop=? ORDER BY id",
                     (lid,)).fetchall()
    def notes(author):
        return [{"text": r["text"], "external": r["external"]} for r in rows
                if r["section"] == post.USER_SECTION and r["author"] == author]

    out = {"rounds": [r["text"] for r in rows if r["section"] == "Rounds"],
           "dossier": {s: [r["text"] for r in rows if r["section"] == s and not r["external"]
                           and not (s == post.USER_SECTION and r["author"] in post.NOTE_AUTHORS)]
                       for s in ("Decisions", "Ruled out", "Open questions")},
           "user_notes": notes(post.USER),
           "orchestrator_notes": notes(post.ORCHESTRATOR)}
    v = last_verify(c, lid)
    if v:
        out["visible_results"] = [{"id": t, "outcome": o} for t, o in sorted(v["visible"].items())]
        out["hidden_per_test"] = json.loads(units.loop_read(v["dir"], tdd.HIDDEN_FILE) or "[]")
        failed = {}
        for p in out["hidden_per_test"]:
            if p["outcome"] != "passed":
                failed[p["criterion"]] = failed.get(p["criterion"], 0) + 1
        out["hidden_per_criterion"] = [{"criterion": k, "failed": n} for k, n in sorted(failed.items())]
        if not v["problems"]:
            proofs = _last_step(c, lid, "proofs")
            out["diff"] = {"base": v["base"], "text": units.loop_read(v["dir"], DIFF_FILE) or "", "stat": v["stat"],
                           "files": v["files"]}
            out["changed_files"] = {"files": v["files"],
                                    "output": proofs and units.loop_read(proofs["dir"], OUTPUT_FILE) or ""}
    last = c.execute("SELECT role, dir FROM loop_units WHERE loop=? AND role IN ('green', 'review') AND outcome='ok'"
                     " ORDER BY seq DESC LIMIT 1", (lid,)).fetchone()
    blockers = {f.get("id"): f for f in loop["open_blockers"] or ()}
    disputes = (_structured(last).get("disputes") or ()) if last and last["role"] == "green" else ()
    out["dispute"] = [{"finding": render_findings([blockers[d["finding_id"]]]),
                       "dispute": f"green disputes {d['finding_id']}", "evidence": d["evidence"]}
                      for d in disputes if d["finding_id"] in blockers]
    if not out["dispute"]:
        out["dispute"] = [{"finding": render_findings([f]), "dispute": "none: blocked rounds reached loop.max_rounds",
                           "evidence": "(none)"} for f in blockers.values()]
    return out
