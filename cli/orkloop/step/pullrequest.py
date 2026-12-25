"""A loop's GitHub pull request: checks, reruns, missing checks."""
import argparse
import contextlib
import io
import json
import os
import re

from . import failure, proofrun, trial
from ..attempt import gate, landing, mergeproof, tree
from ..claims import claims
from ..forge import pull
from ..loop import alive, post, store
from ..round import collect, launch
from ..state import core
from ..state.config import LOOP_KEYS, expected_checks, not_posted


REFUSALS = 5
LOGS = 3
NETWORK = (
    "Could not resolve host", "Failed to connect", "Connection timed out", "Connection reset",
    "Connection refused", "Operation timed out", "The requested URL returned error: 5", "TLS handshake",
    "Temporary failure in name resolution", "Name or service not known", "Network is unreachable",
    "No route to host", "error connecting to", "no such host", "Bad Gateway", "Service Unavailable",
    "Gateway Timeout", "HTTP 502", "HTTP 503", "HTTP 504", "rate limit", "i/o timeout",
    "HTTP 500", "Bad credentials", "gh auth login", "Authentication failed for", "could not read Username",
    "could not read Password", "HTTP 429", "The requested URL returned error: 429", "gave no answer in",
)
CUT = (
    "RPC failed", "Empty reply from server", "unexpected disconnect", "hung up unexpectedly", "Operation too slow",
    "unexpected eof while reading", "unexpected eof\n", "unexpected eof)", '": EOF', "Send failure", "Recv failure", "Connection closed by",
    "end of response with", "Remote end closed connection", "IncompleteRead", ": timed out",
    "unexpected_eof_while_reading", "urlopen error timed out", "broken pipe", "SSL_ERROR_SYSCALL", "non-properly terminated",
    "invalid character '<' looking for beginning of value",
)
REFUSED = re.compile(r"returned error: 4(?!08|29)|HTTP 4(?!08|29)\d\d|remote rejected|(?<=\s)denied(?![-/\w])|No space left"
                     r"|Disk quota exceeded|Read-only file system|Out of memory|Cannot allocate memory", re.I)


def _check(c, ctx, seen):
    """The trial hook handed to cmd_land, running under its repo lock: it never runs a suite, it only re-reads the
    newest base and compares the probe the trial step recorded. A moved base is seen kind base-moved."""
    def check(job, head, base=None):
        base = base or tree.fresh_base(job)
        why = trial._moved(c, ctx, job, head, base)
        if why is None:
            seen["probe"] = "unchanged"
            return True, base, None
        seen.update(kind="base-moved", info=why)
        return False, why, "env"
    return check


def _cmd_land(c, ctx, at, seen):
    """landing.cmd_land on the attempt with the loop's trial hook: (Failed or None, what it printed). It only pushes
    and opens the PR when the trial left the suite to the PR's checks (#342), or on GitHub when a person merges; on
    Gitea it then ends where it would merge, with seen ready."""
    landing_way = core.get_job(c, ctx["loop"]["job"])["landing"]
    person = store.person_merges(ctx["cfg"])
    no_merge = trial._left_to_ci(c, ctx) or person and landing_way == "pr"
    c.commit()
    out = io.StringIO()
    squash = ctx["cfg"].get("loop.merge_method", "merge") == "squash" and landing_way != "gitea"
    args = argparse.Namespace(id=at["id"], squash=squash, no_merge=no_merge, body=None,
                              trial=_check(c, ctx, seen), loop=ctx["loop"],
                              hold=(lambda: seen.update(ready=True)) if person else None)
    try:
        with contextlib.redirect_stdout(out):
            landing.cmd_land(args)
    except core.Failed as e:
        return e, out.getvalue()
    return None, out.getvalue()


def _network(text):
    """The first line of text that holds a transient network or forge error pattern or says that the login at the forge
    ended (NETWORK), else None. The words of a connection that ended early (CUT) count only while no line names a refusal
    (REFUSED): git says "RPC failed" and "hung up" after a 403 or a 413 too, and a local fault, such as a full disk
    or no memory, also cuts a fetch."""
    patterns = [p.lower() for p in (NETWORK if REFUSED.search(text) else NETWORK + CUT)]
    for line in text.splitlines():
        low = line.lower() + "\n"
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
        verdict = collect.loop_json(store.loop_read(r["dir"], "out.json") or "") or {}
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
    from ..loop import comment
    how = "; ".join([how, *mergeproof.prove_merges(c, core.get_job(c, loop["job"]), loop["n"], run=False)])
    with core.locked():
        core.event(c, loop["job"], f"L{loop['id']}", "landed", f"attempt {at['id']}: {how}")
        comment.add(c, loop["id"], "merged")
        if not c.execute("SELECT 1 FROM outbox WHERE kind='notify' AND loop=? AND json_extract(payload, '$.reason')="
                         "'landed'", (loop["id"],)).fetchone():
            post.outbox_add(c, "notify", loop["id"], {
                "loop": loop["id"], "reason": "landed",
                "text": f"L{loop['id']} {loop['job']} T{loop['n']} landed: {how}"})
        c.commit()
    return {"event": "merged", "detail": how}


def _ready(c, loop, at):
    """The verdict for a pull request that a person can merge now, told once. The caller holds no lock."""
    ref, n = f"L{loop['id']}", at["pr"]
    with core.locked():
        if store.ready_since(c, loop) is None:
            core.event(c, loop["job"], ref, store.READY,
                       f"{store.ready_mark(c, loop)} {store.loop_ts(store.loop_clock())}")
            post.outbox_add(c, "notify", loop["id"], {
                "loop": loop["id"], "reason": store.READY,
                "text": f"{ref} {loop['job']} T{loop['n']}: PR #{n} is ready; merge or close it, ork waits for you"})
        c.commit()
    return {"event": "merge-pending", "detail": f"PR #{n} is ready and waits for a person"}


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
    """The verdict for failed checks of a PR: land-suite-red while verify leaves the SUITE to them (proofrun.suite_waits),
    so that the loop syncs and runs it, else land-ci-failed."""
    event = "land-suite-red" if proofrun.suite_waits(c, ctx["loop"], ctx["cfg"]) else "land-ci-failed"
    return {"event": event, "detail": str(err)}


def log_given(c, lid, head):
    """Whether a green round of the loop ran after a land step had read the log of the red checks of head (#463)."""
    for r in c.execute("SELECT dir FROM loop_units AS land WHERE loop=? AND role='land' AND outcome='ok' AND EXISTS("
                       "SELECT 1 FROM loop_units WHERE loop=land.loop AND role='green' AND outcome='ok'"
                       " AND seq>land.seq)", (lid,)):
        old = collect.loop_json(store.loop_read(r["dir"], "out.json") or "") or {}
        if old.get("event") == "land-ci-red" and old.get("head") == head:
            return True
    return False


def _redacted(cfg, text):
    """text without the agent token, token-shaped strings and home paths, as claims.redact removes them."""
    try:
        token = launch.loop_auth_token(cfg)
    except (core.Refused, OSError):
        token = None
    return claims.redact(text, home=os.path.expanduser("~"), memory_root=None, secrets=[token], user_note_lines=())


def _ci_logs(ctx, job, at, jobs):
    """(verdict, headlines, excerpts) of the logs of the first LOGS of jobs, (name, job id) each, redacted: verdict is
    merge-pending while gh cannot be reached or the run has not ended, else None. A job without a log is left out."""
    heads, parts = [], []
    for name, jid in jobs[:LOGS]:
        log, error = pull.failed_log(job["repo"], jid)
        if "still in progress" in error:
            return {"event": "merge-pending", "detail": f"PR #{at['pr']} CI failed; {core.tail(error, 1)}"}, [], []
        if _network(error):
            return _network_verdict(error), [], []
        text = _redacted(ctx["cfg"], failure.log_text(log))
        if text.strip():
            headline, excerpt = failure.log_excerpt(text)
            heads.append(f"{name}: {headline}")
            parts.append(f"{name}:\n{excerpt}")
    return None, heads, parts


def _rerun(c, lid, head):
    """(checks, run ids, job ids) of the one rerun of head's failed jobs, out of its ci-rerun event, else None."""
    for (d,) in c.execute("SELECT detail FROM events WHERE ref=? AND kind='ci-rerun' ORDER BY rowid DESC", (f"L{lid}",)):
        if d.startswith(head + " "):
            m = re.search(r" (.*): runs ([\d, ]*) jobs ([\d, ]*)$", d)
            return (m.group(1), m.group(2).split(", "), m.group(3).split(", ")) if m else ("", [], [])
    return None


def _sent_back(c, lid, head):
    """The seq of the land step that sent head to a review because its failed checks passed on the rerun, else None."""
    for r in c.execute("SELECT seq, dir FROM loop_units WHERE loop=? AND role='land' AND outcome='ok'", (lid,)):
        old = collect.loop_json(store.loop_read(r["dir"], "out.json") or "") or {}
        if old.get("event") == "land-ci-went-away" and old.get("head") == head:
            return r["seq"]
    return None


def _went_away_due(c, lid, head):
    """Whether the failed checks of head were rerun and no land step of the loop sent it back to a review for that."""
    return _rerun(c, lid, head) is not None and _sent_back(c, lid, head) is None


def review_owed(c, lid, head):
    """The names of the checks of head that loop L<lid> reran and no review has read about since, None when it owes no
    review (#558). Unlike _went_away_due it also counts the time until the verdict of the review that a land step asked for
    is recorded: the loop holds an ok review until its proofs ran, and only then does a block take the approval back."""
    rerun, asked = _rerun(c, lid, head), _sent_back(c, lid, head)
    if rerun is None or asked is not None and c.execute(
            "SELECT 1 FROM loop_units u JOIN reviews r ON r.thread='L' || u.loop || ' u' || u.seq WHERE u.loop=? AND u.seq>?",
            (lid, asked)).fetchone():
        return None
    return rerun[0] or "?"


def _ci_went_away(c, ctx, job, at):
    """The verdict for a head whose failed checks passed after the rerun (#484): land-ci-went-away with the logs of the
    failed jobs under "output", which leads to a review; under "log" a green round that changes nothing would skip it
    (verify._only_green_since_log). merge-pending while gh cannot be reached; None when no failed job has a log: there
    is nothing to ask then."""
    names, _, jobs = _rerun(c, ctx["loop"]["id"], at["head"])
    wait, heads, parts = _ci_logs(ctx, job, at, [(f"job {j}", j) for j in jobs if j])
    if wait or not parts:
        return wait
    what = f"PR #{at['pr']} checks failed at {at['head'][:12]} and passed after one rerun: {names}: " + " | ".join(heads)
    return {"event": "land-ci-went-away", "head": at["head"], "detail": what, "output": "\n".join([what, *parts])}


def _ci_red(c, ctx, job, at, failed, verdict):
    """The verdict for a head whose checks are red again after the rerun (#463): land-ci-red with the excerpt of the
    logs of the first LOGS failed jobs, redacted, under "log", which leads to a green round; land-ci-failed when a
    green round had the log of this head already; merge-pending while gh cannot be reached or the run has not ended;
    verdict itself when none of these jobs has a log."""
    jobs = [(x.get("name"), _ids(r"/job/(\d+)", x.get("link"))) for x in failed if x.get("bucket") == "fail"]
    wait, heads, parts = _ci_logs(ctx, job, at, [x for x in jobs if x[1]])
    if wait or not parts:
        return wait or verdict
    given = log_given(c, ctx["loop"]["id"], at["head"])
    why = "; the green round that had this log changed nothing" if given else ""
    return {"event": "land-ci-failed" if given else "land-ci-red", "head": at["head"], "log": "\n\n".join(parts),
            "detail": f"{verdict['detail']}{why}: " + " | ".join(heads)}


def _ci_rerun(c, ctx, job, at, verdict):
    """One rerun of the failed jobs per head: the verdict is one of _ci_failed, the result is that verdict, or
    merge-pending after `gh run rerun <run id> --failed` (a ci-rerun event, a PR comment). The same head red again
    gives _ci_red's verdict: a green round gets the log. Without a log it is the verdict: land-ci-failed parks
    failed-ci, land-suite-red (loop.trial_suite=ci) leads to a sync and a verify that runs the SUITE. No gh call runs
    under a lock."""
    loop, n, head = ctx["loop"], at["pr"], at["head"]
    ref = f"L{loop['id']}"
    code, out = pull.gh("pr", "checks", str(n), "--json", "name,state,bucket,link", repo=job["repo"], check=False)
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
    earlier = _rerun(c, loop["id"], head)
    if earlier:
        _, old_runs, old_jobs = earlier
        seen_before = all(run_of[id(x)] in old_runs and _ids(r"/job/(\d+)", x.get("link")) in old_jobs
                          for x in failed)
        if seen_before:
            return {"event": "merge-pending", "detail": f"PR #{n} rerun not visible yet"}
        again = {**verdict, "detail": verdict["detail"] + " (red again after one rerun)"}
        return _ci_red(c, ctx, job, at, failed, again)
    waiting = [x for x in checks if x.get("bucket") == "pending" and run_of[id(x)] in runs]
    if waiting:
        return {"event": "merge-pending", "detail": f"PR #{n} CI failed ({', '.join(names)}); waiting for run "
                                                    f"{', '.join(runs)} to finish before one rerun"}
    accepted = []
    for rid in runs:
        code, out = pull.gh("run", "rerun", rid, "--failed", repo=job["repo"], check=False)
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
    text = (f"ork loop {ref}: CI failed on {head[:12]} ({', '.join(names)}). Reran the failed jobs once (runs {ids}). "
            "If they pass, a review reads their log before the merge; if they fail again, the loop reads their log.")
    pull.gh("pr", "comment", str(n), "--body", text, repo=job["repo"], check=False)
    return {"event": "merge-pending", "detail": f"ci-rerun: PR #{n} {', '.join(names)} failed on {head[:12]}; "
                                                 f"reran runs {ids} once"}


def _unread(verdict):
    """Whether a land verdict says nothing about the checks on the PR: a trial is due, or the forge could not be
    read."""
    detail = str(verdict.get("detail"))
    return verdict.get("event") == "trial-due" or detail.startswith("network: ") or "did not answer" in detail \
        or "PR head ? " in detail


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
    earlier = [(collect.loop_json(store.loop_read(r["dir"], "out.json") or "") or {}, r["ended"]) for r in rows]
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
            since = store.loop_epoch(ended)
        if since is not None and alive.waited(c, since) > limit * 60:
            late.append(name)
    if late:
        return {"event": "land-ci-missing",
                "detail": f"PR #{at['pr']}: expected check not posted within {limit} min: {', '.join(late)}"}
    return {**verdict, "head": at["head"], "missing": missing}


def _github(c, ctx, job, at, seen, asked=False):
    """design §14, GitHub pr_open (settled, still open): pr_merge again (D15: merged only once every check on the
    verified head passed), the newest base re-read under the repo lock shortly before gh pr merge: a base that moved
    since the trial step leaves the PR open (merge-pending) and the next land step gives trial-due. After a trial that
    left the suite to the PR's checks (#342) these are read before the base: when they do not prove the merge the
    verdict is trial-due, and merge-pending when GitHub did not answer. The expected names are those the loop has under
    the repo lock, also when it was cancelled meanwhile (#424); a change after that stops the merge (gate.compared). Checks that passed only after a rerun lead to one review
    first (_ci_went_away); asked is True once that found no log to ask about."""
    def tried(base):
        why = trial._moved(c, ctx, job, at["head"], base)
        if why:
            seen.update(kind="base-moved", info=why)
        return why

    def expect():
        return landing.expect_now(c, at, ctx["loop"])

    def before_merge():
        ci = trial._left_to_ci(c, ctx)
        unproven = trial._ci_unproven(names, job, at) if ci else None
        if unproven:
            seen.update(kind="ci-unproven" if unproven[1] else "ci-unread", info=unproven[0])
            return unproven[0]
        seen["ci"] = ci
        why = tried(tree.fresh_base(job))
        if not why and not asked and _went_away_due(c, ctx["loop"]["id"], at["head"]):
            why = "a review of the checks that passed only after a rerun"
            seen.update(kind="ci-went-away", info=why)
        return why or gate.last_look(c, job, at, tried, expect)

    try:
        with core.locked(job["repo"]):
            names, still = gate.compared(c, job, at, expect, ctx["loop"])
            how, pending = pull.pr_merge(c, job, at, "--squash" if ctx["cfg"].get("loop.merge_method", "merge") == "squash"
                                         else "--merge", before_merge=before_merge, expect=names, still=still,
                                         hold=store.person_merges(ctx["cfg"]))
    except core.ChecksFailed as e:
        failed = _ci_failed(c, ctx, e)
        return failed if job["landing"] == "gitea" else _ci_rerun(c, ctx, job, at, failed)
    except core.Failed as e:
        return _network_verdict(str(e)) or _refusal(c, ctx["unit"], core.tail(str(e), 1))
    if seen.get("kind") == "ci-unproven":
        return {"event": "trial-due", "detail": f"the PR's checks do not prove the merge: {seen['info']}"}
    if seen.get("kind") in ("base-moved", "ci-unread"):
        return {"event": "merge-pending", "detail": seen["info"]}
    if seen.get("kind") == "ci-went-away":
        return _ci_went_away(c, ctx, job, at) or _github(c, ctx, job, at, {}, asked=True)
    if how == "merged":
        return _merged(c, ctx["loop"], at, f"PR #{at['pr']} merged" + (
            "; its checks ran the suite on the merge" if seen.get("ci") else ""))
    if how == "ready":
        return _ready(c, ctx["loop"], at)
    return _ci_missing(c, ctx, at, pending, pull.pr_waiting(at, how, pending))
