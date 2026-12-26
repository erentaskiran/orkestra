"""The verify step.

ork loop: the flow after green (design §3, §5, §14). The verify and proofs steps and the review collect's
quote checks (R3), registered in kinds.STEP_KINDS; what a collected round writes (dossier and outbox rows, D9;
follow-up notes, R6; reviews and dispatches rows, §14); approval on the way into land; the prompt inputs that
later rounds read from the steps' files (design §5.1)."""
import json
import os
import re
import shlex
import subprocess

from . import briefing, mutation, proofrun, quick, redphase, start, steps
from ..attempt import states, verify
from ..guards import gaming, t12
from ..loop import allow, store
from ..loop.phase import LOOP_PHASES
from ..round import collect, inputs, launch
from ..state import briefs, core
from ..guards.guards import changed_protected, match_globs, parse_junit
from ..sandbox.isolation import git_safe_args, worktree_pointer_ok
from .failure import failing_names, failure_text


SUITE_FILE = "suite.json"


def _globs(value):
    return [g.strip() for g in value.split(",") if g.strip()]


def _structured(u):
    return (collect.loop_json(store.loop_read(u["dir"], "out.json") or "") or {}).get("structured_output") or {}


def _checks(rnd):
    return (collect.loop_json(store.loop_read(rnd["dir"], proofrun.CHECKS_FILE) or "") or {}).get("dismissed") or {}


def _write_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=1)


def _blockers(result):
    return [f for f in result.get("findings") or () if f.get("blocks")]


def trial(repo, lid, sha, name=""):
    """start.trial_worktree, for tdd's hidden and mutation runs."""
    return start.trial_worktree(repo, lid, sha, name)


def trial_merge(repo, lid, ours, theirs):
    """What git itself makes of the merge of theirs into ours, in a trial worktree: ({path: (mode, object)} of the paths
    without a conflict, the set of the paths with one)."""
    with trial(repo, lid, ours, "-merge") as t:
        p = subprocess.run(["git", *git_safe_args(), "-C", t, "-c", "user.name=ork", "-c", "user.email=ork@localhost",
                            "merge", "--no-ff", "--no-commit", "--no-rerere-autoupdate", theirs],
                           capture_output=True, encoding="utf-8", errors="replace")
        clean, conflicted = {}, set()
        for entry in filter(None, steps.step_git(t, "ls-files", "-s", "-z").split("\0")):
            (mode, obj, stage), path = entry.split("\t", 1)[0].split(), entry.split("\t", 1)[1]
            if stage == "0":
                clean[path] = (mode, obj)
            else:
                conflicted.add(path)
        if p.returncode and not conflicted:
            raise core.Failed(f"trial merge of {theirs[:12]} into {ours[:12]} failed: {core.tail(p.stdout + p.stderr)}")
    return clean, conflicted


def _tree(wt, sha):
    entries = filter(None, steps.step_git(wt, "ls-tree", "-r", "-z", "--full-tree", sha).split("\0"))
    return {path: (head.split()[0], head.split()[2]) for head, path in (e.split("\t", 1) for e in entries)}


def unmerged_by_green(wt, repo, lid, since, base, head):
    """(dropped, touched) for a base merged after since: dropped holds the paths that head has as git merges since and
    base without a conflict, and those in conflict that head left as the base has them; touched the paths that the base
    changed and head does not have as git merged them. Both are empty when since holds base already."""
    fork = steps.step_git(wt, "merge-base", since, base, check=False).strip()
    if not fork or fork == base:
        return set(), set()
    clean, conflicted = trial_merge(repo, lid, since, base)
    now = _tree(wt, head)
    paths = gaming.diff_names(wt, since, head) | gaming.diff_names(wt, fork, base)
    kept = {p for p in paths if p not in conflicted and now.get(p) == clean.get(p)}
    dropped = kept | (gaming.base_only_files(wt, since, base, head) & conflicted)
    return dropped, gaming.diff_names(wt, fork, base) - kept


def _git_run(wt):
    """run(*git args) -> (exit code, output) in wt with hooks and fsmonitor off, for attempt/verify's tree_problems."""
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


def _only_green_since_log(c, lid, head):
    """Whether green is all that ran since a land step read the log of the red checks of head (#463). After any other
    phase, such as a contract or a verify a person resumed the loop in, head is verified and reviewed again."""
    marks = ",".join("?" * len(LOOP_PHASES))
    rows = c.execute(f"SELECT role, dir FROM loop_units WHERE loop=? AND outcome='ok' AND role IN ({marks}) ORDER BY seq"
                     " DESC", (lid, *LOOP_PHASES)).fetchall()
    last = next((i for i, r in enumerate(rows) if r["role"] != "green"), 0)
    if not last or rows[last]["role"] != "land":
        return False
    old = collect.loop_json(store.loop_read(rows[last]["dir"], "out.json") or "") or {}
    return bool(old.get("log")) and old.get("head") == head


TEST_WORDS = {"test", "spec"}
WORD_ENDS = re.compile(r"[\W\d_]+|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def test_beside(path, fixed, cfg):
    """Whether path is named like a test and lies beside one of the fixed tests: in its folder and with its ending. Any other
    name could take the place of a module that the fixed test loads, such as unittest.py."""
    folder, name = os.path.split(path)
    stem, ending = os.path.splitext(name)
    return ((folder, ending) in {(os.path.dirname(p), os.path.splitext(p)[1]) for p in fixed}
            and not TEST_WORDS.isdisjoint(word.lower() for word in WORD_ENDS.split(stem))
            and match_globs(path, _globs(cfg["loop.test_globs"])) and not match_globs(path, _globs(cfg["loop.protected_globs"])))


def extra_tests(c, lid, cfg, wt, base, changed):
    """The files of changed that need no line in EDIT or CREATE: the tests that green adds for the open findings of the
    challenges. No file of the base, no fixed test and none that a red round committed is one."""
    if not inputs.open_findings(c, lid):
        return []
    fixed, held = briefing.fixed_tests(c, wt, lid, base)[1], set(briefing._entries(wt, base))
    for (sha,) in c.execute("SELECT sha FROM loop_commits WHERE loop=? AND role='red'", (lid,)):
        held |= set(briefing._paths(wt, "diff-tree", "-r", "--no-commit-id", "--name-only", "-z", sha))
    return [p for p in changed if p not in held and p not in fixed and test_beside(p, fixed, cfg)]


def free_by_hand(c, lid, cfg, wt, base, head, changed):
    """The paths that the scope check of `ork verify` by hand accepts outside EDIT and CREATE: the extra_tests of changed,
    the files a person allowed that are no fixed tests, and each fixed test about which briefing.changed_fixed has no problem."""
    fixed = set(briefing.fixed_tests(c, wt, lid, base)[1])
    kept = fixed - set(briefing.changed_fixed(c, wt, lid, base, head, paths=True))
    return kept | set(allow.files(c, lid)) - fixed | set(extra_tests(c, lid, cfg, wt, base, changed))


def step_verify(c, ctx):
    """Design §14: first, before every suite, the promise proofs of the task must have been seen failing at the
    attempt's base (proofs_red, #366: one that was not fails the step and starts no green round). Then cmd_verify's
    clean-tree and scope checks (green scope: the brief's EDIT/CREATE; T5: no
    protected or test file; with TDD off the test files that the brief lists are free, and all of them when the task has
    no brief and no red round ran; extra_tests and the files a person allowed (loop/allow) are free in both;
    never the tests of the brief round, briefing.changed_fixed), the loop_commits check (L8), the T12 static scan of green's changed non-test files
    (t12.t12_problems), then loop.suite_junit_cmd (unset: the task's ACCEPT and the loop's SUITE, #88) on a fresh
    trial worktree in the step sandbox (SETUP first, then the quick check, whose finding ends the run there, the environment hash around the suite, with TDD on a canary
    pair) against the baseline and red's visible tests (T7, visible part); with TDD on the hidden run in its own
    trial; the mutation run (T8); last, when all of that passed, each promise proof at head alone in its own trial
    (proofs_head). Pass: loops.verified_head, a proof-green row per proof and the attempt verified at head. Fail: the
    reasons go to the dossier's Rounds (D9) and a verified, approved or pr_open attempt is live again (#361); findings
    that the last green round got and left as they are (inputs.failed_again) start another verify, no green round, unless
    this blocked round is the one after which green runs on another model (launch.green_model, #536); a wrong canary, a
    changed environment or a T12 hit is also a tampered event.
    With loop.trial_suite=ci (#344) the SUITE is left to the PR's checks while suite_waits is true; all other checks
    run here as before. After a sync, such as the one that follows red checks without a log, the SUITE runs here.
    A head that passed before and is unchanged after the green round that got the log of its red checks (#463) runs
    nothing (_only_green_since_log): verify-unchanged leads back to land, without another review."""
    loop, u, cfg, wt = ctx["loop"], ctx["unit"], ctx["cfg"], ctx["wt"]
    lid = loop["id"]
    seen = c.execute("SELECT MAX(id) FROM dossier WHERE loop=?", (lid,)).fetchone()[0] or 0
    if not worktree_pointer_ok(wt, ctx["common"]):
        return {"event": "git-tamper", "detail": f"{wt}/.git does not point to {ctx['common']}/worktrees/<name>"}
    at = core.get_attempt(c, loop["attempt"])
    repo = core.get_job(c, loop["job"])["repo"]
    head = steps.step_git(wt, "rev-parse", "HEAD").strip()
    if at["state"] in ("live", "verified") and head == at["head"] == loop["verified_head"] \
            and _only_green_since_log(c, lid, head):
        with core.locked():
            states.move(c, core.get_attempt(c, at["id"]), "verified",
                        f"head {head[:12]} is unchanged (L{lid} u{u['seq']})")
            c.commit()
        return {"event": "verify-unchanged", "detail": f"head {head} passed before; the green round after its red "
                                                       "checks changed nothing"}
    proofs = proofrun.proofs_red(c, ctx, repo, at)
    problems = verify.tree_problems(_git_run(wt), at, head)
    recorded = {r["sha"] for r in c.execute("SELECT sha FROM loop_commits WHERE loop=?", (lid,))}
    foreign = [s for s in steps.step_git(wt, "rev-list", f"{at['base_sha']}..{head}").split() if s not in recorded]
    if foreign:
        problems.append("commit(s) in base..HEAD not made by ork (L8): " + ", ".join(foreign))
    since = loop["red_head"] or at["base_sha"]
    merged = at["base_sha"] if steps.step_git(wt, "rev-list", "--min-parents=2", "-n1",
                                              f"{at['base_sha']}..{head}").strip() else None
    if merged:
        drop, touched = unmerged_by_green(wt, repo, lid, since, at["base_sha"], head)
    else:
        drop, touched = gaming.base_only_files(wt, since, at["base_sha"], head), set()
    guarded = _globs(cfg["loop.test_globs"]) + _globs(cfg["loop.protected_globs"])
    changed = sorted((gaming.diff_names(wt, since, head) | set(changed_protected(touched, guarded))) - drop)
    task = c.execute("SELECT brief, brief_text, accept FROM tasks WHERE job=? AND n=?",
                     (loop["job"], loop["n"])).fetchone()
    text = task["brief_text"]
    if not text and task["brief"] and os.path.exists(task["brief"]):
        with open(task["brief"]) as f:
            text = f.read()
    tests = changed_protected(changed, _globs(cfg["loop.test_globs"]))
    if not store.loop_tdd(cfg, c.execute("SELECT 1 FROM baseline WHERE loop=?", (lid,)).fetchone() is not None):
        listed = briefs.brief_paths(text or "")
        tests = [p for p in tests if not briefs.in_scope(p, listed)] if text or task["brief"] or loop["red_head"] else []
    bad = sorted(set(changed_protected(changed, _globs(cfg["loop.protected_globs"]))) | set(tests))
    extra = extra_tests(c, lid, cfg, wt, at["base_sha"], changed)
    free = {*extra, *allow.files(c, lid)}
    closed = {*briefing.fixed_tests(c, wt, lid, at["base_sha"])[1],
              *changed_protected(changed, _globs(cfg["loop.protected_globs"]))}
    unlisted = {p for p in changed if text and not briefs.in_scope(p, briefs.brief_paths(text))}
    made, beyond = allow.judge(c, lid, wt, since, head, {*bad, *unlisted} - free - closed)
    problems += beyond.values()
    free |= made | set(beyond)
    bad = [p for p in bad if p not in free]
    if bad:
        problems.append("green changed protected or test file(s) (T5): " + ", ".join(bad))
    scoped = [p for p in changed if p not in free]
    if text:
        problems += verify.scope_problems(scoped, text)
    problems += briefing.changed_fixed(c, wt, lid, at["base_sha"], head)
    outside = [p for p in scoped if text and not briefs.in_scope(p, briefs.brief_paths(text))]
    refused = sorted({*bad, *outside, *beyond, *briefing.changed_fixed(c, wt, lid, at["base_sha"], head, paths=True)})
    problems += [p for p in t12.t12_problems(c, ctx, since, head, merged)
                 if not any(p.startswith(f"{t12.TAMPERED_T12}{d}: ") for d in drop)]
    marked = gaming.conflict_marker_files(wt, steps.step_git(wt, "diff", "--name-only", "-z", f"{at['base_sha']}..{head}").split("\0"))
    if marked:
        problems.append("conflict markers left in: " + ", ".join(marked))
    advisory = []
    problems += gaming.gaming_problems(wt, since, head, _globs(cfg["loop.test_globs"]), text, drop, advisory, merged)
    visible, cmd = {}, cfg["loop.suite_junit_cmd"]
    red = redphase.red_result(c, lid) if loop["red_head"] else None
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
            err = redphase.setup_trial(c, ctx, t) or quick.finding(c, ctx, t)
            if not err:
                before = mutation.env_hash(t)
                can = mutation.canaries(cfg, t, mutation.canary_dir(cfg, lid, red.get("tests") or ())) if red else None
                rc = redphase.step_cmd(ctx, "suite", t, cmd.replace("{junit}", shlex.quote(junit)), junit_dir)[1]
                if mutation.env_hash(t) != before:
                    problems.append(mutation.TAMPERED + "the environment (.venv, node_modules, target) changed during "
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
                    visible, bad = mutation.canary_check(visible, can)
                    problems += [bad] if bad else []
                problems += visible_problems(visible, c.execute("SELECT * FROM baseline WHERE loop=?",
                                                                (lid,)).fetchone(), [t["id"] for t in shown])
    if not problems and red:
        problems += mutation.hidden_run(c, ctx, repo, head, red)
    if not problems:
        problems += mutation.mutation_run(c, ctx, repo, head) or proofrun.proofs_head(c, ctx, repo, head, proofs)
    rng = f"{at['base_sha']}..{head}"
    with open(os.path.join(u["dir"], inputs.DIFF_FILE), "w") as f:
        f.write(steps.step_git(wt, "diff", "--no-color", rng))
    report = {"head": head, "base": at["base_sha"], "visible": visible, "problems": problems, "advisory": advisory, "refused": refused,
              "files": list(filter(None, steps.step_git(wt, "diff", "--name-only", "-z", rng).split("\0"))),
              "stat": steps.step_git(wt, "diff", "--stat", rng), "seen": seen}
    _write_json(os.path.join(u["dir"], inputs.VERIFY_FILE), report)
    with core.locked():
        if core.get_attempt(c, at["id"])["state"] == "merged":
            raise core.Refused(f"{at['id']} is merged already; ork loop resume L{lid} --phase land ends the loop")
        c.execute("UPDATE attempts SET head=? WHERE id=?", (head, at["id"]))
        proofrun.record_failing(c, lid, _failing(c, lid, ctx, visible, problems, [t["id"] for t in shown]))
        tampered = [p for p in problems if p.startswith((mutation.TAMPERED, t12.TAMPERED_T12))]
        if tampered:
            core.event(c, loop["job"], f"L{lid}", "tampered", f"u{u['seq']} verify: " + "; ".join(tampered))
        blocked = loop["blocked_rounds"] or 0
        same_try = launch.green_model(cfg, blocked + 1) == launch.green_model(cfg, blocked)
        again = bool(problems) and same_try and inputs.failed_again(c, loop, report)
        if problems:
            inputs.dossier_add(c, lid, "Rounds", "ork", f"u{u['seq']} verify failed at {head}:\n"
                        + "\n".join(f"- {p}" for p in problems), u["id"])
            states.unverify(c, at["id"], head)
        else:
            c.execute("UPDATE loops SET verified_head=?, updated=? WHERE id=?", (head, core.now(), lid))
            proofrun.record_green(c, loop, proofs, head)
            states.move(c, core.get_attempt(c, at["id"]), "verified", f"head {head[:12]} (L{lid} u{u['seq']})")
        c.commit()
    if problems:
        return {"event": "verify-fail-again" if again else "verify-fail",
                "detail": "; ".join(p.splitlines()[0] for p in problems)}
    proved = f"; {len(proofs)} proof(s) passed" if proofs else ""
    if cmd in ("", "unset"):
        return {"event": "verify-pass", "detail": f"head {head}; "
                + (" and ".join(ran) + " passed" if ran else "no ACCEPT or SUITE to run") + proved}
    return {"event": "verify-pass", "detail": f"head {head}; {len(visible)} test(s) passed{proved}"}


def _failing(c, lid, ctx, visible, problems, new):
    """The ids of the tests that failed in this verify and not on the base; [] for a green run, None when something
    failed that cannot be named."""
    runs = ctx.pop("failed_runs", [])
    if not problems:
        return []
    named = None if None in runs else proofrun.names_not_on_base(c, lid, [t for run in runs for t in run], new)
    if named is None:
        return None
    red = proofrun.base_tests(c, lid, new)[1]
    reported = [t for t, o in visible.items() if o in ("failed", "error") and t not in red]
    return list(dict.fromkeys([*named, *reported])) or None


RAN_ZERO = re.compile(r"^Ran 0 tests\b.*$", re.M)


def _suite_accept(c, ctx, repo, head, accept, ran):
    """Without loop.suite_junit_cmd (#88): the task's ACCEPT and the loop's SUITE, as cmd_verify runs them, each a
    suite step command on a fresh trial worktree at head (SETUP and the quick check first, the environment hash around
    them); the problems, a failed command's with its output. Appends each command's name to ran. While suite_waits is true
    (loop.trial_suite=ci) the SUITE is left out, as the PR's checks run it."""
    lid, out = ctx["loop"]["id"], []
    suite = "" if proofrun.suite_waits(c, ctx["loop"], ctx["cfg"]) else ctx["cfg"]["job.suite"]
    cmds = [(n, v.strip()) for n, v in (("ACCEPT", accept), ("SUITE", suite)) if (v or "").strip()]
    if not cmds:
        return ["nothing ran: the task has no ACCEPT and the loop no SUITE"]
    with trial(repo, lid, head) as t:
        err = redphase.setup_trial(c, ctx, t) or quick.finding(c, ctx, t)
        if err:
            return [err]
        before = mutation.env_hash(t)
        for name, cmd in cmds:
            if name == "SUITE":
                _write_json(os.path.join(ctx["unit"]["dir"], SUITE_FILE), {"k": ctx.get("k", 0) + 1})
            k, rc = redphase.step_cmd(ctx, "suite", t, cmd)
            ran.append(name)
            d = os.path.join(ctx["unit"]["dir"], f"c{k}")
            if rc != 0:
                printed = (store.loop_read(d, "out.json") or "") + (store.loop_read(d, "err.log") or "")
                ctx.setdefault("failed_runs", []).append(failing_names(rc, printed))
                out.append(failure_text(f"{name} failed", rc, cmd, printed))
                continue
            for fname in ("out.json", "err.log"):
                m = RAN_ZERO.search(store.loop_read(d, fname) or "")
                if m:
                    out.append(f'nothing ran: {name} printed "{m.group(0).strip()}"')
                    break
        if mutation.env_hash(t) != before:
            out.append(mutation.TAMPERED + "the environment (.venv, node_modules, target) changed during SUITE/ACCEPT")
    return out
