"""The land step.

ork loop: the land step and the end of a loop (design §3, §9, §14; S1, M7, Q3, B4).

The land step branches on the attempt state (design §14): `approved` and a Gitea `pr_open` go through
landing.cmd_land (the Gitea one through its re-entry path); a GitHub
`pr_open` is settled with settle_pr and, still open, goes through pull.pr_merge again, which merges with
--match-head-commit only once every check on the verified head passed (D15); `merged`
is success, so a re-run after a kill finds a merge that already happened (Q3). The land step runs no trial and no
suite. When the PR head, the newest base sha or the loop's SUITE and SETUP differ from
loops.merge_probe, the probe of the last trial that passed, its verdict is `trial-due` and the next step is a trial
step (step_trial): the trial merge, SETUP and suite run there in the step sandbox, its verdict `trial-pass` leads back
to a land step, a red suite or a conflict to the sync phase. The merge wait starts at the first trial-due and runs on
over trials.
The land step never waits: its verdict `merge-pending` puts the loop in waiting:merge and the runner re-runs it after
a backoff (waits.merge_wait). A merge refusal ork cannot classify is a merge-pending verdict carrying the refusal
text; the 5th identical one in a row parks the loop (land-refused). A transient network or forge error (a failed
fetch, push or gh call) is a merge-pending verdict with the detail `network: <first matching line>`: the attempt is
left as it is and the merge wait re-runs the step. So is a local merge while the user's checkout is not on the base
branch or not clean (tree.not_ready). On a GitHub PR, failed checks of a head are rerun once
(`gh run rerun --failed`, a ci-rerun event) and the step waits; the same head red again gives land-ci-red with the
excerpt of the failed jobs' logs (#463): the attempt is live again and a green round gets it, as a blocked round; with
none left the loop parks failed-ci. A head that this green round left unchanged comes back without a review and parks
failed-ci while its checks are red. When the rerun passes and a failed job has a log, the verdict land-ci-went-away puts
that log before one review of the same head (#484); its pass leads back here. When no failed job has a log, the head
parks failed-ci, except while proofrun.suite_waits is true (below).

With loop.trial_suite=ci (#344) the trials are as with moved (below), and verify leaves the suite to the PR's checks
too (proofrun.suite_waits). While it does, checks that stay red after the one rerun and have no log give land-suite-red:
the loop syncs, and from then on its verify runs the suite here, and checks that are red again park failed-ci.

With loop.trial_suite=moved (#342) the trial before the push of a new head to a GitHub PR makes the trial merge and
runs the promise proofs, but neither SETUP nor the suite, and its probe holds `"ci": true`. The land step then only
pushes, and the checks named in loop.ci.expect are the proof of the merged tree: GitHub tests the merge of the head
with the tip the base has when the run is created, the run is created after the push, and the base is still the one of
the trial right before the merge. The suite still runs locally, in a trial step before the merge, when
- the base moved after the light trial;
- a check of the list is skipped or missing, or comes from another event, branch or head;
- the branch has a pull request, open or closed, into another base (#506);
- the PR changes .github/;
- the head was on GitHub or had a run before the trial;
- gh did not answer before the push (right before the merge the step waits until gh answers);
- the job no longer lands with pull requests;
- loop.ci.expect names no check.

With loop.merge_by=person nothing is merged: where the merge would be, the pull request is ready, which is told once.
From then on the step only reads it (_person): no trial, no rerun, no push; one reminder after notify.wait_hours. A
merge by a person counts when it went into the job's base and its head holds the verified head; else the loop parks
merge-not-counted, and pr-closed after a close. The same holds for a merge or a close before it is ready.

The dossier moves to the project's ork/archive/ (M7) in the post step's render once the loop is done
(post.render_loop)."""
import subprocess

from . import pullrequest, trial
from ..attempt import settle, states, tree
from ..forge import gitea, pull
from ..loop import post, store
from ..state import core
from ..state.config import LOOP_KEYS, expected_checks


UNTRIED = "no passed trial with the loop's SUITE and SETUP is recorded"


def _remind(c, ctx, at, ready):
    """The one reminder for a pull request that was just read as open notify.wait_hours after it became ready."""
    loop, hours = ctx["loop"], float(ctx["cfg"]["notify.wait_hours"])
    if store.loop_clock() < ready + hours * 3600:
        return
    ref = f"L{loop['id']}"
    with core.locked():
        if not store.reminded(c, loop):
            core.event(c, loop["job"], ref, store.REMINDED, store.ready_mark(c, loop))
            post.outbox_add(c, "notify", loop["id"], {
                "loop": loop["id"], "reason": store.REMINDED,
                "text": f"{ref} {loop['job']} T{loop['n']}: PR #{at['pr']} is still open {hours:g} h after it was ready"})
        c.commit()


def _person(c, ctx, job, at):
    """The verdict for a pull request whose merge is left to a person, as far as the person or the readiness decides it:
    None while it is not ready and was neither merged nor closed, so that the land step goes on as always."""
    ready, n = store.ready_since(c, ctx["loop"]), at["pr"]
    closed = at["state"] == "kept" and (at["note"] or "").endswith(settle.CLOSED)

    def wait(why):
        return {"event": "merge-pending", "detail": f"PR #{n} {why}"}
    found = settle.read_pr(job, at)
    if found is None:
        return wait("could not be read") if ready is not None or at["state"] == "kept" else None
    state, base, head, commit = found
    if state == "OPEN" and not closed:
        if ready is None:
            return None
        _remind(c, ctx, at, ready)
        return wait("is ready and waits for a person")
    if state != "MERGED":
        with core.locked():
            now = core.get_attempt(c, at["id"])
            if now["state"] in ("approved", "pr_open"):
                states.move(c, now, "kept", f"pr #{n} {settle.CLOSED}")
            c.commit()
        return {"event": "pr-closed", "detail": f"PR #{n} was closed without a merge; the attempt is kept"}
    away = settle.elsewhere(job, at, base, commit)
    holds = None if away else settle.contains(job, at, head)
    if not away and holds is None:
        return wait("was merged, but the merged head cannot be fetched")
    if settle.record(c, job, at, state, base, head, commit) == "merged":
        return pullrequest._merged(c, ctx["loop"], core.get_attempt(c, at["id"]), f"PR #{n} merged")
    if away:
        return {"event": "merge-not-counted", "detail": f"PR #{n}: {pull.merged_elsewhere(job, base)}"}
    if holds:
        if settle.changed(c, job, at):
            return wait("changed while it was read")
        return {"event": "merge-not-counted",
                "detail": f"PR #{n} was merged, but its attempt was {at['state']} by then, "
                          "so it does not count and no task after this one starts"}
    return {"event": "merge-not-counted",
            "detail": f"PR #{n} was merged at {(head or '?')[:12]}, which lacks the verified commits at {at['head'][:12]}, "
                      "so it does not count and no task after this one starts"}


def _land(c, ctx):
    loop, u = ctx["loop"], ctx["unit"]
    at = core.get_attempt(c, loop["attempt"])
    job = core.get_job(c, loop["job"])
    if at["state"] in ("merged", "cleaned"):
        return pullrequest._merged(c, loop, at, f"attempt already {at['state']}")
    if at["pr"] and job["landing"] in ("pr", "gitea") and store.person_merges(ctx["cfg"]) and (
            at["state"] in ("approved", "pr_open", "kept") or store.ready_since(c, loop) is not None):
        verdict = _person(c, ctx, job, at)
        if verdict:
            return verdict
    if at["state"] == "pr_open":
        settle.settle_pr(c, job, at)
        at = core.get_attempt(c, at["id"])
        if at["state"] == "merged":
            return pullrequest._merged(c, loop, at, f"PR #{at['pr']} merged")
        if at["state"] == "kept" and (at["note"] or "").endswith(settle.CLOSED):
            raise core.Refused(f"PR #{at['pr']} of {at['id']} is closed without merge (attempt kept)")
        if at["state"] != "pr_open":
            raise core.Refused(f"{at['id']} is {at['state']} now, changed while PR #{at['pr']} was read: {at['note'] or '-'}")
    elif at["state"] != "approved":
        why = states.way_on(at)
        raise core.Refused(f"{at['id']} is {at['state']}; the land step lands an approved attempt" + (f"; {why}" if why else ""))
    seen = {}
    github = at["state"] == "pr_open" and job["landing"] != "gitea"
    gated = at["state"] == "pr_open" and job["landing"] == "gitea" and any(
        gitea.gitea_gates(gitea.Gitea(job["repo"]), at["pr"], at["head"], expected_checks(ctx["cfg"]))[3:])
    busy = tree.not_ready(job, at["head"]) if job["landing"] == "local" else ""
    if not gated:
        with core.locked(job["repo"]):
            base = tree.fresh_base(job)
        why = trial._moved(c, ctx, job, at["head"], base)
        if why is not None and not (busy and loop["merge_probe"]):
            return {"event": "trial-due", "detail": why if why == UNTRIED else
                    f"no passed trial of {at['head'][:12]} on {base[:12]} (gates None)"}
    if github:
        return pullrequest._github(c, ctx, job, at, seen)
    if busy:
        return _busy(c, loop, busy)
    err, printed = pullrequest._cmd_land(c, ctx, at, seen)
    if seen.get("kind") == "base-moved":
        return {"event": "merge-pending", "detail": seen["info"]}
    at = core.get_attempt(c, at["id"])
    if seen.get("ready"):
        return pullrequest._ready(c, loop, at)
    if at["state"] == "merged":
        return pullrequest._merged(c, loop, at, f"PR #{at['pr']} merged" if at["pr"] else "local merge")
    if err is None and at["state"] == "pr_open":
        return {"event": "merge-pending", "detail": core.tail(printed, 1)}
    if err is None or at["state"] != "pr_open":
        raise err or core.Failed(f"{at['id']} is {at['state']} after landing:\n{printed}")
    if job["landing"] == "gitea":
        pending, failed, missing = gitea.gitea_gates(gitea.Gitea(job["repo"]), at["pr"], at["head"],
                                                      expected_checks(ctx["cfg"]))[3:]
        if failed:
            return {"event": "land-ci-failed", "detail": f"PR #{at['pr']}: CI failed: {', '.join(failed)}"}
        if pending or missing:
            return pullrequest._ci_missing(c, ctx, at, pending, core.tail(str(err), 1))
    if isinstance(err, core.ChecksFailed):
        failed = pullrequest._ci_failed(c, ctx, err)
        return failed if job["landing"] == "gitea" else pullrequest._ci_rerun(c, ctx, job, at, failed)
    return pullrequest._network_verdict(str(err)) or pullrequest._refusal(c, u, core.tail(str(err), 1))


def _busy(c, loop, why):
    """The merge-pending verdict of a local merge that waits for the user's own checkout. The user is told at once, and
    once until the loop parks, because nobody else can end this wait."""
    text = f"L{loop['id']} {loop['job']} T{loop['n']} waits with its merge: {why}; the loop then goes on by itself"
    with core.locked():
        last = c.execute("SELECT kind FROM events WHERE kind IN ('checkout-busy', 'parked') AND ref=? ORDER BY rowid DESC"
                         " LIMIT 1", (f"L{loop['id']}",)).fetchone()
        if not last or last["kind"] == "parked":
            core.event(c, loop["job"], f"L{loop['id']}", "checkout-busy", why)
            post.outbox_add(c, "notify", loop["id"], {"loop": loop["id"], "reason": "checkout-busy", "text": text})
        c.commit()
    return {"event": "merge-pending", "detail": why}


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
    return pullrequest._network_verdict(text)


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
    now = store.loop_cfg(c, loop)
    return any(now[key] != ctx["cfg"][key] for key in store.JOB_KEYS)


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
                          (store.loop_ts(store.loop_clock()), tick, lid))
            c.commit()
    else:
        with core.locked():
            store.end_merge_wait(c, lid)
            c.commit()
    return v
