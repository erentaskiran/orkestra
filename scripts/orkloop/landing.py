"""ork loop: the land step and the end of a loop (design §3, §9, §14; S1, M7, Q3, B4).

The land step branches on the attempt state (design §14): `approved` and a Gitea `pr_open` go through ork.py's
cmd_land (the Gitea one through its re-entry path); a GitHub
`pr_open` is settled with settle_pr and, still open, goes through ork.py's pr_merge again, which merges with
--match-head-commit only once every check on the verified head passed (D15); `merged`
is success, so a re-run after a kill finds a merge that already happened (Q3). The land step runs no trial and no
suite. When the PR head, the newest base sha or the loop's SUITE and SETUP differ from
loops.merge_probe, the probe of the last trial that passed, its verdict is `trial-due` and the next step is a trial
step (step_trial): the trial merge, SETUP and suite run there in the step sandbox, its verdict `trial-pass` leads back
to a land step, a red suite or a conflict to the sync phase. The merge wait starts at the first trial-due and runs on
over trials.
The land step never waits: its verdict `merge-pending` puts the loop in waiting:merge and the runner re-runs it after
a backoff (runner.merge_wait). A merge refusal ork cannot classify is a merge-pending verdict carrying the refusal
text; the 5th identical one in a row parks the loop (land-refused). A transient network or forge error (a failed
fetch, push or gh call) is a merge-pending verdict with the detail `network: <first matching line>`: the attempt is
left as it is and the merge wait re-runs the step. On a GitHub PR, failed checks of a head are rerun once
(`gh run rerun --failed`, a ci-rerun event) and the step waits; the same head red again parks failed-ci, except
while flow.suite_waits is true (below).

With loop.trial_suite=ci (#344) the trials are as with moved (below), and verify leaves the suite to the PR's checks
too (flow.suite_waits). While it does, checks that stay red after the one rerun give land-suite-red: the loop syncs,
and from then on its verify runs the suite here, and checks that are red again park failed-ci.

With loop.trial_suite=moved (#342) the trial before the push of a new head to a GitHub PR makes the trial merge and
runs the promise proofs, but neither SETUP nor the suite, and its probe holds `"ci": true`. The land step then only
pushes, and the checks named in loop.ci.expect are the proof of the merged tree: GitHub tests the merge of the head
with the tip the base has when the run is created, the run is created after the push, and the base is still the one of
the trial right before the merge. The suite still runs locally, in a trial step before the merge, when
- the base moved after the light trial;
- a check of the list is skipped or missing, or comes from another event, branch or head;
- the PR changes .github/;
- the head was on GitHub or had a run before the trial;
- gh did not answer before the push (right before the merge the step waits until gh answers);
- the job no longer lands with pull requests;
- loop.ci.expect names no check.

The dossier moves to the project's ork/archive/ (M7) in the post step's render once the loop is done
(post.render_loop)."""
import argparse
import contextlib
import io
import json
import os
import re
import shutil
import subprocess

from . import alive, core, flow, post, proof, queue, steps, units
from .config import LOOP_KEYS, expected_checks, not_posted
from .isolation import git_safe_args, worktree_pointer_ok

BOUND = ("cmd_land", "settle_pr", "Gitea", "gitea_gates", "fresh_base", "setup_cmd", "move", "gh", "pr_merge",
         "pr_waiting", "trial_gate", "prove_merges", "record_check")
ORK = {}
REFUSALS = 5
UNTRIED = "no passed trial with the loop's SUITE and SETUP is recorded"
NETWORK = (
    "Could not resolve host", "Failed to connect", "Connection timed out", "Connection reset",
    "Connection refused", "Operation timed out", "The requested URL returned error: 5", "TLS handshake",
    "Temporary failure in name resolution", "Name or service not known", "Network is unreachable",
    "No route to host", "error connecting to", "no such host", "Bad Gateway", "Service Unavailable",
    "Gateway Timeout", "HTTP 502", "HTTP 503", "HTTP 504", "rate limit", "i/o timeout",
)


def bind(**helpers):
    if set(helpers) != set(BOUND):
        raise TypeError(f"landing.bind() needs exactly {', '.join(BOUND)}")
    ORK.update(helpers)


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
        verdict = units.loop_json(units.loop_read(last["dir"], "out.json") or "") or {}
        if verdict.get("event") == "trial-due":
            return "trial", None
    return "land", None


def _failure(u, k, what, rc, cmd):
    """what (exit rc): the failing test ids, the command and flow.failure_excerpt of step command k's output."""
    d = os.path.join(u["dir"], f"c{k}")
    out = (units.loop_read(d, "out.json") or "") + (units.loop_read(d, "err.log") or "")
    return flow.failure_text(what, rc, cmd, out)


def _trial_proofs(c, ctx, job, merged):
    """Each promise proof of the loop's task at the merge commit (flow.run_proof): loop_trial's result for the first
    one that did not pass or could not run, else None, and then each is recorded as proof-trial with the tree of the
    merge commit (#385). Their step commands start at c3, after SETUP and the suite. The caller holds no lock."""
    ctx["k"] = 2
    task, passed = (ctx["loop"]["job"], ctx["loop"]["n"]), []
    for pid, cmd in proof.proofs(c, *task):
        err, _k, rc, out, _tampered = flow.run_proof(c, ctx, job["repo"], merged, cmd)
        if err:
            return False, f"the proof of {pid} could not run on the newest base: {err}", "env", "setup"
        if not proof.passed(rc, out):
            return (False, flow.failure_text(f"the proof of {pid} does not pass on the newest base", rc, cmd, out),
                    "sync", "proof")
        passed.append((pid, cmd))
    if passed:
        tree = steps.step_git(job["repo"], "rev-parse", f"{merged}^{{tree}}").strip()
        with core.locked():
            for pid, cmd in passed:
                ORK["record_check"](c, *task, "proof-trial", proof.key(pid, cmd), True, tree)
            c.commit()
    return None


def loop_trial(c, ctx, job, head, base, ci=False):
    """ork.py's trial_merge for a loop (B4, design §14), the caller holding no lock: head merged onto base in
    STATE/trial/L<id>, then the loop's SETUP and SUITE as step commands in the step sandbox, then, after the suite
    passed, each promise proof of the task on the merge commit alone in its own trial (#366). The repo lock is taken
    here around the git operations only (worktree add, the merge, worktree remove); SETUP, the suite and the proofs
    run unlocked. With ci the PR's checks run the suite (#342): only the merge and the proofs are done here. Returns
    (ok, info, blame, kind): blame "sync" (kind conflict, suite or proof: the attempt is kept, the loop syncs the
    base) or "env" (kind setup, also for a proof that could not run)."""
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
        cmd, suite = ORK["setup_cmd"]({"setup": ctx["cfg"]["job.setup"]}), ctx["cfg"]["job.suite"]
        if cmd and not ci:
            rc = steps.step_command(ctx, 1, "setup", path, cmd)
            if rc != 0:
                return (False, _failure(u, 1, "SETUP failed in the trial worktree", rc, cmd), "env", "setup")
        if suite and not ci:
            rc = steps.step_command(ctx, 2, "suite", path, suite)
            if rc != 0:
                return (False, _failure(u, 2, "suite fails on the newest base", rc, suite), "sync", "suite")
        return _trial_proofs(c, ctx, job, merged) or (True, base, None, None)
    finally:
        with core.locked(repo):
            drop()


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
    code, out = ORK["gh"](*args, repo=job["repo"], check=False)
    return None if code else _read_checks(out)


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
    if head in steps.step_git(repo, "ls-remote", "origin", f"refs/heads/{at['branch']}").split():
        return False
    return _gh_list(job, "run", "list", "--commit", head, "--limit", "1", "--json", "databaseId") == []


def _ci_unproven(ctx, job, at):
    """None when the checks of loop.ci.expect prove the merge of the attempt's PR (#342): each name has an entry on
    the PR, and every entry of it passed in a run of this head and branch for the event pull_request. Else (reason,
    whether GitHub could be read)."""
    names = expected_checks(ctx["cfg"])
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
            if _ids(r"/actions/runs/(\d+)", x.get("link")) not in ids:
                return f"{name} is not from a pull_request run of {at['head'][:12]} on {at['branch']}", True
    return None


def _moved(c, ctx, job, head, base):
    """None when the stored probe is that of head on base with the SUITE and SETUP the loop has now, UNTRIED when
    only these differ (#415: an older ork stored none), else "base moved since the trial: <old> -> <new>". A probe
    that left the suite to the PR's checks counts only while the job lands with pull requests (#342)."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (ctx["loop"]["id"],)).fetchone()
    stored, cfg = loop["merge_probe"], units.loop_cfg(c, loop)
    if stored == _probe(head, base, cfg):
        return None
    if job["landing"] == "pr" and stored == _probe(head, base, cfg, ci=True):
        return None
    old = json.loads(stored) if stored else {}
    if old and (old.get("head"), old.get("base")) == (head, base):
        return UNTRIED
    return f"base moved since the trial: {(old.get('base') or '')[:12]} -> {base[:12]}"


def _check(c, ctx, seen):
    """The trial hook handed to cmd_land, running under its repo lock: it never runs a suite, it only re-reads the
    newest base and compares the probe the trial step recorded. A moved base is seen kind base-moved."""
    def check(job, head):
        base = ORK["fresh_base"](job)
        why = _moved(c, ctx, job, head, base)
        if why is None:
            seen["probe"] = "unchanged"
            return True, base, None
        seen.update(kind="base-moved", info=why)
        return False, why, "env"
    return check


def _cmd_land(c, ctx, at, seen):
    """ork.py's cmd_land on the attempt with the loop's trial hook: (Failed or None, what it printed). It only pushes
    and opens the PR when the trial left the suite to the PR's checks (#342)."""
    no_merge = _left_to_ci(c, ctx)
    c.commit()
    out = io.StringIO()
    squash = ctx["cfg"].get("loop.merge_method", "merge") == "squash" and \
        core.get_job(c, ctx["loop"]["job"])["landing"] != "gitea"
    args = argparse.Namespace(id=at["id"], squash=squash, no_merge=no_merge, body=None,
                              trial=_check(c, ctx, seen), auto=False, expect=expected_checks(ctx["cfg"]))
    try:
        with contextlib.redirect_stdout(out):
            ORK["cmd_land"](args)
    except core.Failed as e:
        return e, out.getvalue()
    return None, out.getvalue()


def _network(text):
    """The first line of text that holds a transient network or forge error pattern (NETWORK), else None."""
    patterns = [p.lower() for p in NETWORK]
    for line in text.splitlines():
        low = line.lower()
        if any(p in low for p in patterns):
            return line
    return None


def _network_verdict(text):
    """The merge-pending verdict for a transient network error in the full error text, else None."""
    line = _network(text)
    return None if line is None else {"event": "merge-pending", "detail": f"network: {line}"}


def _refusal(c, u, text):
    """S1: a merge refusal ork cannot classify waits like a pending merge, until the REFUSALS-th identical one
    in a row (counted over this loop's earlier land step verdicts, trial-due ones skipped) parks the loop."""
    n = 1
    for r in c.execute("SELECT dir FROM loop_units WHERE loop=? AND kind='step' AND role='land' AND outcome='ok'"
                       " AND seq<? ORDER BY seq DESC", (u["loop"], u["seq"])):
        verdict = units.loop_json(units.loop_read(r["dir"], "out.json") or "") or {}
        if verdict.get("event") == "trial-due":
            continue
        if verdict.get("refusal") != text:
            break
        n += 1
    if n >= REFUSALS:
        return {"event": "land-refused", "detail": f"{n} identical merge refusals: {text}"}
    return {"event": "merge-pending", "detail": f"merge refused ({n}/{REFUSALS}): {text}", "refusal": text}


def _merged(c, loop, at, how):
    """The merged verdict, with the landed event and notification. A proof the merge still owes is only named, never
    run (#385): the land step runs no checks. The caller holds no lock."""
    how = "; ".join([how, *ORK["prove_merges"](c, core.get_job(c, loop["job"]), loop["n"], run=False)])
    with core.locked():
        core.event(c, loop["job"], f"L{loop['id']}", "landed", f"attempt {at['id']}: {how}")
        if not c.execute("SELECT 1 FROM outbox WHERE kind='notify' AND loop=? AND json_extract(payload, '$.reason')="
                         "'landed'", (loop["id"],)).fetchone():
            post.outbox_add(c, "notify", loop["id"], {
                "loop": loop["id"], "reason": "landed",
                "text": f"L{loop['id']} {loop['job']} T{loop['n']} landed: {how}"})
        c.commit()
    return {"event": "merged", "detail": how}


def _settle(c, job, at):
    with core.locked():
        state = ORK["settle_pr"](c, job, at)
        c.commit()
    return state


def _read_checks(out):
    """The list of check dicts in gh pr checks --json output (the first line starting with `[`, else the whole
    text), else None."""
    lines = [x for x in out.splitlines() if x.startswith("[")]
    for text in (lines[0] if lines else out, out):
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if isinstance(data, list) and all(isinstance(x, dict) for x in data):
            return data
    return None


def _ids(pattern, link):
    m = re.search(pattern, link or "")
    return m.group(1) if m else None


def _ci_failed(c, ctx, err):
    """The verdict for failed checks of a PR: land-suite-red while verify leaves the SUITE to them (flow.suite_waits),
    so that the loop syncs and runs it, else land-ci-failed."""
    event = "land-suite-red" if flow.suite_waits(c, ctx["loop"], ctx["cfg"]) else "land-ci-failed"
    return {"event": event, "detail": str(err)}


def _ci_rerun(c, ctx, job, at, verdict):
    """One rerun of the failed jobs per head: the verdict is one of _ci_failed, the result is that verdict, or
    merge-pending after `gh run rerun <run id> --failed` (a ci-rerun event, a PR comment). The same head red again
    gives the verdict: land-ci-failed parks failed-ci, land-suite-red (loop.trial_suite=ci) leads to a sync and a
    verify that runs the SUITE. No gh call runs under a lock."""
    loop, n, head = ctx["loop"], at["pr"], at["head"]
    ref = f"L{loop['id']}"
    code, out = ORK["gh"]("pr", "checks", str(n), "--json", "name,state,bucket,link", repo=job["repo"], check=False)
    checks = _read_checks(out)
    if checks is None:
        return (_network_verdict(out) if code else None) or verdict
    failed = [x for x in checks if x.get("bucket") in ("fail", "cancel")]
    if not failed:
        return {"event": "merge-pending", "detail": f"PR #{n} checks changed since pr_merge read them"}
    run_of = {id(x): _ids(r"/actions/runs/(\d+)", x.get("link")) for x in checks}
    if any(run_of[id(x)] is None for x in failed):
        return verdict
    names = [str(x.get("name")) for x in failed]
    runs = sorted({run_of[id(x)] for x in failed}, key=int)
    jobs = sorted({j for j in (_ids(r"/job/(\d+)", x.get("link")) for x in failed) if j}, key=int)
    earlier = [d for (d,) in c.execute("SELECT detail FROM events WHERE ref=? AND kind='ci-rerun'", (ref,))
               if d.startswith(head + " ")]
    if earlier:
        m = re.search(r": runs ([\d, ]*) jobs ([\d, ]*)$", earlier[-1])
        old_runs = set(m.group(1).split(", ")) if m else set()
        old_jobs = set(m.group(2).split(", ")) if m else set()
        seen_before = all(run_of[id(x)] in old_runs and _ids(r"/job/(\d+)", x.get("link")) in old_jobs
                          for x in failed)
        if seen_before:
            return {"event": "merge-pending", "detail": f"PR #{n} rerun not visible yet"}
        return {**verdict, "detail": verdict["detail"] + " (red again after one rerun)"}
    waiting = [x for x in checks if x.get("bucket") == "pending" and run_of[id(x)] in runs]
    if waiting:
        return {"event": "merge-pending", "detail": f"PR #{n} CI failed ({', '.join(names)}); waiting for run "
                                                    f"{', '.join(runs)} to finish before one rerun"}
    accepted = []
    for rid in runs:
        code, out = ORK["gh"]("run", "rerun", rid, "--failed", repo=job["repo"], check=False)
        if code == 0:
            accepted.append(rid)
            continue
        if accepted:
            break
        if _network(out):
            return _network_verdict(out)
        last = out.strip().splitlines()[-1] if out.strip() else ""
        return {**verdict, "detail": verdict["detail"] + f" (rerun failed: {last})"}
    ids = ", ".join(accepted)
    done_jobs = sorted({j for x in failed if run_of[id(x)] in accepted
                        for j in [_ids(r"/job/(\d+)", x.get("link"))] if j}, key=int)
    with core.locked():
        core.event(c, loop["job"], ref, "ci-rerun",
                   f"{head} {', '.join(names)}: runs {ids} jobs {', '.join(done_jobs)}")
        c.commit()
    then = "runs the suite itself" if verdict["event"] == "land-suite-red" else "parks failed-ci"
    text = (f"ork loop {ref}: CI failed on {head[:12]} ({', '.join(names)}). Reran the failed jobs once (runs {ids}). "
            f"If they pass, this was a flaky failure; if they fail again, the loop {then}.")
    ORK["gh"]("pr", "comment", str(n), "--body", text, repo=job["repo"], check=False)
    return {"event": "merge-pending", "detail": f"ci-rerun: PR #{n} {', '.join(names)} failed on {head[:12]}; "
                                                 f"reran runs {ids} once"}


def _unread(verdict):
    """Whether a land verdict says nothing about the checks on the PR: a trial is due, or the forge could not be
    read."""
    detail = str(verdict.get("detail"))
    return verdict.get("event") == "trial-due" or detail.startswith("network: ") or "did not answer" in detail \
        or "PR head ? is not" in detail


def _ci_missing(c, ctx, at, pending, detail):
    """The verdict of a land step that waits for checks. With no name of loop.ci.expect missing it is merge-pending
    with detail alone. Else it also holds the head and the missing names, or it is land-ci-missing once a name has
    been missing from that head over this loop's land steps for more than loop.ci.missing_min minutes without the
    time the runner was off."""
    verdict = {"event": "merge-pending", "detail": detail}
    missing = [name for name in expected_checks(ctx["cfg"]) if not_posted(name) in pending]
    if not missing:
        return verdict
    u = ctx["unit"]
    rows = c.execute("SELECT dir, ended FROM loop_units WHERE loop=? AND kind='step' AND role='land' AND"
                     " outcome='ok' AND seq<? ORDER BY seq DESC", (u["loop"], u["seq"])).fetchall()
    earlier = [(units.loop_json(units.loop_read(r["dir"], "out.json") or "") or {}, r["ended"]) for r in rows]
    limit = int(ctx["cfg"].get("loop.ci.missing_min", LOOP_KEYS["loop.ci.missing_min"][0]))
    late = []
    for name in missing:
        since = None
        for old, ended in earlier:
            if "missing" not in old and _unread(old):
                continue
            if old.get("event") != "merge-pending" or old.get("head") != at["head"] \
                    or name not in old.get("missing", ()):
                break
            since = units.loop_epoch(ended)
        if since is not None and alive.waited(c, since) > limit * 60:
            late.append(name)
    if late:
        return {"event": "land-ci-missing",
                "detail": f"PR #{at['pr']}: expected check not posted within {limit} min: {', '.join(late)}"}
    return {**verdict, "head": at["head"], "missing": missing}


def _github(c, ctx, job, at, seen):
    """design §14, GitHub pr_open (settled, still open): pr_merge again (D15: merged only once every check on the
    verified head passed), the newest base re-read under the repo lock right before gh pr merge: a base that moved
    since the trial step leaves the PR open (merge-pending) and the next land step gives trial-due. After a trial that
    left the suite to the PR's checks (#342) these are read before the base: when they do not prove the merge the
    verdict is trial-due, and merge-pending when GitHub did not answer."""
    def before_merge():
        ci = _left_to_ci(c, ctx)
        unproven = _ci_unproven(ctx, job, at) if ci else None
        if unproven:
            seen.update(kind="ci-unproven" if unproven[1] else "ci-unread", info=unproven[0])
            return unproven[0]
        seen["ci"] = ci
        base = ORK["fresh_base"](job)
        why = _moved(c, ctx, job, at["head"], base)
        if why:
            seen.update(kind="base-moved", info=why)
        return why

    try:
        with core.locked(job["repo"]):
            with core.locked():
                how, pending = ORK["pr_merge"](c, job, at, "--squash" if ctx["cfg"].get("loop.merge_method", "merge") == "squash"
                                               else "--merge", before_merge=before_merge, auto=False,
                                               expect=expected_checks(ctx["cfg"]))
    except core.ChecksFailed as e:
        failed = _ci_failed(c, ctx, e)
        return failed if job["landing"] == "gitea" else _ci_rerun(c, ctx, job, at, failed)
    except core.Failed as e:
        return _network_verdict(str(e)) or _refusal(c, ctx["unit"], core.tail(str(e), 1))
    if seen.get("kind") == "ci-unproven":
        return {"event": "trial-due", "detail": f"the PR's checks do not prove the merge: {seen['info']}"}
    if seen.get("kind") in ("base-moved", "ci-unread"):
        return {"event": "merge-pending", "detail": seen["info"]}
    if how == "merged":
        return _merged(c, ctx["loop"], at, f"PR #{at['pr']} merged" + (
            "; its checks ran the suite on the merge" if seen.get("ci") else ""))
    if how == "waiting":
        return _ci_missing(c, ctx, at, pending, ORK["pr_waiting"](at, how, pending))
    return {"event": "merge-pending", "detail": f"PR #{at['pr']} set to auto-merge"}


def _land(c, ctx):
    loop, u = ctx["loop"], ctx["unit"]
    at = core.get_attempt(c, loop["attempt"])
    job = core.get_job(c, loop["job"])
    if at["state"] in ("merged", "cleaned"):
        return _merged(c, loop, at, f"attempt already {at['state']}")
    if at["state"] == "pr_open":
        state = _settle(c, job, at)
        if state == "merged":
            return _merged(c, loop, at, f"PR #{at['pr']} merged")
        if state != "pr_open":
            raise core.Refused(f"PR #{at['pr']} of {at['id']} is closed without merge (attempt {state})")
    elif at["state"] != "approved":
        raise core.Refused(f"{at['id']} is {at['state']}; the land step lands an approved attempt")
    seen = {}
    github = at["state"] == "pr_open" and job["landing"] != "gitea"
    gated = at["state"] == "pr_open" and job["landing"] == "gitea" and any(
        ORK["gitea_gates"](ORK["Gitea"](job["repo"]), at["pr"], at["head"], expected_checks(ctx["cfg"]))[3:])
    if not gated:
        with core.locked(job["repo"]):
            base = ORK["fresh_base"](job)
        why = _moved(c, ctx, job, at["head"], base)
        if why is not None:
            return {"event": "trial-due", "detail": why if why == UNTRIED else
                    f"no passed trial of {at['head'][:12]} on {base[:12]} (gates None)"}
    if github:
        return _github(c, ctx, job, at, seen)
    err, printed = _cmd_land(c, ctx, at, seen)
    if seen.get("kind") == "base-moved":
        return {"event": "merge-pending", "detail": seen["info"]}
    at = core.get_attempt(c, at["id"])
    if at["state"] == "merged":
        return _merged(c, loop, at, f"PR #{at['pr']} merged" if at["pr"] else "local merge")
    if err is None and at["state"] == "pr_open":
        return {"event": "merge-pending", "detail": core.tail(printed, 1)}
    if err is None or at["state"] != "pr_open":
        raise err or core.Failed(f"{at['id']} is {at['state']} after landing:\n{printed}")
    if job["landing"] == "gitea":
        pending, failed, missing = ORK["gitea_gates"](ORK["Gitea"](job["repo"]), at["pr"], at["head"],
                                                      expected_checks(ctx["cfg"]))[3:]
        if failed:
            return {"event": "land-ci-failed", "detail": f"PR #{at['pr']}: CI failed: {', '.join(failed)}"}
        if pending or missing:
            return _ci_missing(c, ctx, at, pending, core.tail(str(err), 1))
    if isinstance(err, core.ChecksFailed):
        failed = _ci_failed(c, ctx, err)
        return failed if job["landing"] == "gitea" else _ci_rerun(c, ctx, job, at, failed)
    return _network_verdict(str(err)) or _refusal(c, u, core.tail(str(err), 1))


def _transient(e):
    """The network merge-pending verdict for an exception out of _land or _trial, else None: never for a failed
    trial merge (a SETUP failure, whatever it printed) or an exception marked no_network."""
    if getattr(e, "no_network", False):
        return None
    text = str(e)
    if isinstance(e, subprocess.CalledProcessError):
        extra = [x.decode("utf-8", "replace") if isinstance(x, bytes) else x for x in (e.output, e.stderr) if x]
        text = "\n".join([text, *extra])
    if text.startswith("TRIAL MERGE FAILED"):
        return None
    return _network_verdict(text)


def _verdict(run, c, ctx):
    """run(c, ctx) for a land or trial step: a transient network error out of it is a merge-pending verdict
    (`network: <line>`), any other core.Failed or CalledProcessError is raised."""
    try:
        return run(c, ctx)
    except (core.Failed, subprocess.CalledProcessError) as e:
        v = _transient(e)
        if v is None:
            raise
        return v


def _took_job(c, ctx):
    """Whether the loop's SUITE or SETUP is no longer the one this step runs with (`--take-job-suite`, #368)."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (ctx["loop"]["id"],)).fetchone()
    now = units.loop_cfg(c, loop)
    return any(now[key] != ctx["cfg"][key] for key in units.JOB_KEYS)


def _trial(c, ctx):
    loop = ctx["loop"]
    at = core.get_attempt(c, loop["attempt"])
    job = core.get_job(c, loop["job"])
    state = _settle(c, job, at) if at["state"] == "pr_open" else at["state"]
    if state not in ("approved", "pr_open"):
        return {"event": "trial-pass", "detail": f"attempt {at['id']} is {state}: the land step settles it"}
    at = core.get_attempt(c, at["id"])
    head, lid = at["head"], loop["id"]
    with core.locked(job["repo"]):
        base = ORK["fresh_base"](job)
    unproven = at["state"] == "pr_open" and _left_to_ci(c, ctx)
    if not unproven and _moved(c, ctx, job, head, base) is None:
        return {"event": "trial-pass", "detail": f"trial of {head[:12]} on {base[:12]} passed before"}
    ci = _ci_can_prove(ctx, job, at, base)
    ok, info, blame, kind = loop_trial(c, ctx, job, head, base, ci)
    with core.locked():
        result = kind or "passed"
        if ok and ci:
            result += " without the suite, which the PR's checks run"
        took = kind != "conflict" and _took_job(c, ctx)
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
    ORK["trial_gate"](c, job, at, lambda j, h: (ok, info, blame))
    raise core.Failed("TRIAL MERGE FAILED: " + info)


def step_trial(c, ctx):
    """Design §14: the trial step, the only step that runs the trial merge, SETUP and the suite (loop_trial). It
    settles a pr_open attempt first: one merged or closed by hand while the trial waited gets trial-pass without a
    trial, and the land step settles it. Else the newest base is read under the repo lock and a trial runs only
    when (head, base, SUITE, SETUP) differ from loops.merge_probe, which a passed trial stores unless the loop
    took another SUITE or SETUP while it ran (#368: the land step then asks for a new trial). With
    loop.trial_suite=moved or ci the trial of an approved attempt can leave the suite to the PR's checks (_ci_can_prove);
    on a pr_open attempt with the probe of such a trial the full trial always runs (#342). Verdicts: trial-pass,
    land-conflict and land-suite-red (these two end the merge wait). A SETUP failure fails the step. A trial that
    failed on a SUITE or SETUP the loop no longer has is trial-pass too, with nothing stored (#415). A transient
    network error is a merge-pending verdict (`network: <line>`)."""
    v = _verdict(_trial, c, ctx)
    if v["event"] in ("land-conflict", "land-suite-red"):
        with core.locked():
            units.end_merge_wait(c, ctx["loop"]["id"])
            c.commit()
    return v


def step_land(c, ctx):
    """Design §14: the land step (see the module doc); it runs no trial. Its verdict trial-due starts the merge
    wait (when the loop has none) and the next step is the trial step. merge-pending leaves the wait, any other
    verdict ends it. A transient network error out of the land is a merge-pending verdict (`network: <line>`),
    anything else is raised."""
    v = _verdict(_land, c, ctx)
    if v["event"] == "merge-pending":
        return v
    lid = ctx["loop"]["id"]
    if v["event"] == "trial-due":
        with core.locked():
            if c.execute("SELECT wait_kind FROM loops WHERE id=?", (lid,)).fetchone()[0] != "merge":
                tick = int(float(ctx["cfg"].get("loop.tick_s", LOOP_KEYS["loop.tick_s"][0])))
                c.execute("UPDATE loops SET wait_since=?, wait_kind='merge', backoff_s=? WHERE id=?",
                          (units.loop_ts(units.loop_clock()), tick, lid))
            c.commit()
    else:
        with core.locked():
            units.end_merge_wait(c, lid)
            c.commit()
    return v


def sync_due(c, loop):
    """steps.step_due in phase sync: a retry of a lost, timed-out or failed step, only when that step was started
    in phase sync (steps.step_retry), else a sync step."""
    last = c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq DESC LIMIT 1", (loop["id"],)).fetchone()
    if steps.step_retry(loop, last):
        return last["role"], last
    return "sync", None


def _sync_git(wt, *args):
    return subprocess.run(["git", *git_safe_args(), "-C", wt, *args], capture_output=True, encoding="utf-8",
                          errors="replace")


def _synced(c, ctx, at, base, sha, detail):
    loop, u = ctx["loop"], ctx["unit"]
    lid = loop["id"]
    with core.locked():
        if sha:
            c.execute("INSERT OR IGNORE INTO loop_commits(loop, unit, sha, role) VALUES(?,?,?,?)",
                      (lid, u["id"], sha, "sync"))
        c.execute("UPDATE attempts SET base_sha=?, head=? WHERE id=?", (base, sha or at["head"], at["id"]))
        if sha and loop["red_head"]:
            c.execute("UPDATE loops SET red_head=? WHERE id=?", (sha, lid))
        if at["state"] != "live":
            ORK["move"](c, core.get_attempt(c, at["id"]), "live", f"synced on {base[:12]} (L{lid} u{u['seq']})")
        core.event(c, loop["job"], f"L{lid}", "synced", f"u{u['seq']} {base[:12]}: {detail}")
        c.commit()
    return {"event": "synced", "detail": detail}


def step_sync(c, ctx):
    """Merge the newest base into the attempt worktree (a --no-ff merge commit, recorded as an ork commit): the
    attempt goes back to live with the new base_sha and head, and the loop on to verify. A conflict leaves the merge
    in progress in the worktree: the attempt goes live with the new base_sha and sync-conflict sends the loop to a
    green round that resolves the markers. A worktree head that is neither the attempt head nor a sync merge of it
    (two parents: the attempt head, then an ancestor of the newest base not already in the attempt head) returns
    git-tamper. A merge that fails with no conflicted files is aborted and fails the step (core.Failed)."""
    loop, u, wt = ctx["loop"], ctx["unit"], ctx["wt"]
    lid = loop["id"]
    at = core.get_attempt(c, loop["attempt"])
    job = core.get_job(c, loop["job"])
    with core.locked(job["repo"]):
        base = ORK["fresh_base"](job)
        if not worktree_pointer_ok(wt, ctx["common"]):
            return {"event": "git-tamper", "detail": f"{wt}/.git does not point to {ctx['common']}/worktrees/<name>"}
        head = _sync_git(wt, "rev-parse", "HEAD").stdout.strip()
        if head != at["head"]:
            parents = _sync_git(wt, "rev-list", "--parents", "-n1", "HEAD").stdout.split()
            if (len(parents) != 3 or parents[:2] != [head, at["head"]]
                    or _sync_git(wt, "merge-base", "--is-ancestor", parents[2], base).returncode
                    or not _sync_git(wt, "merge-base", "--is-ancestor", parents[2], at["head"]).returncode):
                return {"event": "git-tamper",
                        "detail": f"worktree head moved: HEAD {head[:12]} is not the attempt head "
                                  f"{at['head'][:12]} nor a sync merge of it"}
            return _synced(c, ctx, at, parents[2], head,
                           f"merged {parents[2][:12]} into {at['head'][:12]}: {head}")
        if _sync_git(wt, "merge-base", "--is-ancestor", base, head).returncode == 0:
            return _synced(c, ctx, at, base, None, f"{base[:12]} is already in {head[:12]}")
        p = _sync_git(wt, "merge", "--no-ff", "--no-edit", "--no-log", "-m", f"Merge {job['base']} {base[:12]}",
                      "-m", f"L{lid} u{u['seq']} sync", base)
        if p.returncode:
            files = _sync_git(wt, "diff", "--name-only", "--diff-filter=U").stdout.split()
            if not files:
                _sync_git(wt, "merge", "--abort")
                out = "; ".join(x.strip() for x in (p.stdout + p.stderr).splitlines() if x.strip())
                raise core.Failed(f"sync of {base[:12]}: git merge failed with no conflicted files: {out[:500]}")
            with core.locked():
                c.execute("UPDATE attempts SET base_sha=? WHERE id=?", (base, at["id"]))
                if at["state"] != "live":
                    ORK["move"](c, core.get_attempt(c, at["id"]), "live",
                                f"sync conflict on {base[:12]} (L{lid} u{u['seq']})")
                core.event(c, loop["job"], f"L{lid}", "sync-conflict",
                           f"u{u['seq']} {base[:12]}: conflict in {', '.join(files)}")
                c.commit()
            return {"event": "sync-conflict", "detail": "conflict in " + ", ".join(files), "files": files}
        sha = _sync_git(wt, "rev-parse", "HEAD").stdout.strip()
    return _synced(c, ctx, at, base, sha, f"merged {base[:12]} into {head[:12]}: {sha}")


steps.STEP_KINDS.update(land=step_land, trial=step_trial, sync=step_sync)
