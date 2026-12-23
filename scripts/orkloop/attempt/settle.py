"""Reads the PR of an attempt and moves the attempt (ork reconcile)."""
import json
import os
import sys

from . import clean, gate, landing, mergeproof, states, tree, trial, verify
from ..forge import gitea, gitea_pr, pull
from ..plan import recheck
from ..state import core, schema
from ..forge.gitea import install_credential_helper
from ..state.core import Failed, Refused, get_attempt, get_job, repo_locks, sh
from ..step import pullrequest


def elsewhere(job, at, base, commit):
    """Whether merged PR at['pr'] went into base, another branch than that of job, and its merge commit is not on the
    job's base either, as this repository knows it: the work is not where the next task starts, so the attempt is not
    merged. Says so on stderr."""
    if base == job["base"] or commit and sh(["git", "-C", job["repo"], "merge-base", "--is-ancestor", commit,
                                             tree.base_ref(job)], check=False)[0] == 0:
        return False
    print(f"{at['id']}: PR #{at['pr']}: {pull.merged_elsewhere(job, base)}", file=sys.stderr)
    return True


def settle_gitea(c, job, at):
    try:
        status, info = gitea.Gitea(job["repo"]).call("GET", f"/pulls/{at['pr']}")
    except Failed:
        return at["state"]
    if status != 200 or not isinstance(info, dict):
        return at["state"]
    if info.get("merged"):
        if elsewhere(job, at, (info.get("base") or {}).get("ref"), info.get("merge_commit_sha")):
            return at["state"]
        return gitea_pr.settle_merged(c, at, (info.get("head") or {}).get("sha", ""), info.get("merge_commit_sha"))
    if info.get("state") == "closed" and at["state"] == "pr_open":
        states.move(c, at, "kept", f"pr #{at['pr']} closed without merge")
        return "kept"
    return at["state"]


def settle_pr(c, job, at):
    """Read the PR state from GitHub or Gitea and move the attempt, except when the PR was merged elsewhere. Returns the
    new state."""
    if job["landing"] == "gitea":
        return settle_gitea(c, job, at)
    code, out = pull.gh("pr", "view", str(at["pr"]), "--json", "state,headRefOid,mergeCommit,baseRefName",
                   repo=job["repo"], check=False)
    if code:
        return at["state"]
    info = json.loads(out)
    if info["state"] == "MERGED":
        commit = (info.get("mergeCommit") or {}).get("oid")
        if elsewhere(job, at, info.get("baseRefName"), commit):
            return at["state"]
        return gitea_pr.settle_merged(c, at, info["headRefOid"], commit)
    if info["state"] == "CLOSED" and at["state"] == "pr_open":
        states.move(c, at, "kept", f"pr #{at['pr']} closed without merge")
        return "kept"
    return at["state"]


def cmd_reconcile(a):
    """Settle every job (settle_jobs), then run the proofs owed at merge commits (#418): a proof can take long and
    must keep no job from being settled. A failed settle is named before the proofs and raised only after them."""
    with core.locked():
        c = schema.db()
        jobs = [get_job(c, a.job)] if a.job else c.execute("SELECT * FROM jobs WHERE state IN ('next','open')").fetchall()
    error = None
    try:
        settle_jobs(c, jobs)
    except (Failed, Refused) as e:
        c.rollback()
        print("a job could not be settled, the proofs run first: " + str(e).partition("\n")[0], file=sys.stderr)
        error = e
    for job in jobs:
        mergeproof.print_proven(c, get_job(c, job["id"]))
    for line in dict.fromkeys(recheck.reminder(c, path) for path in dict.fromkeys(job["repo"] for job in jobs)):
        if line:
            print(line)
    if error:
        raise error


def skipped_review(c, at):
    """What ork reconcile says when it merges PR at['pr'] without the review that the parked loop of the attempt owes: that
    of checks that failed and passed on the loop's rerun (#484), None when no review is owed. A loop that is not parked
    does the review and the merge itself, so the merge is Refused (#558)."""
    loop = verify.hand_loop(c, at["id"])[0]
    names = loop and pullrequest.review_owed(c, loop["id"], at["head"])
    if not names:
        return None
    ref = f"L{loop['id']}"
    review = f"the review of the checks that failed and passed on the rerun ({names}) at {at['head'][:12]}"
    if loop["state"] == "parked":
        return f"PR #{at['pr']}: merging without {review}, because {ref} is parked in {loop['phase']} and has not done it"
    raise Refused(f"PR #{at['pr']} left to {ref}, which is {loop['state']} in {loop['phase']}: {review} has not ended"
                  + (f"; ork loop resume {ref} lets it go on" if loop["state"] == "paused" else ""))


def settle_jobs(c, jobs):
    """Per job: settle its PRs and crashed attempts, merge what was asked for and clean up."""
    for job in jobs:
        to_merge = []
        with core.locked():
            if job["landing"] == "gitea" and job["repo"]:
                install_credential_helper(job["repo"])
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND pr IS NOT NULL AND state IN "
                                "('pr_open','approved','live','verified','review_block')", (job["id"],)).fetchall():
                state = settle_pr(c, job, at)
                if state != at["state"] or at["state"] in ("pr_open", "approved"):
                    print(f"{at['id']}: {at['state']} -> {state}")
                elif states.taken_back(at):
                    print(f"{at['id']}: {state}, PR #{at['pr']}: {states.taken_back(at)}")
                if state not in ("merged", "kept") and c.execute(
                        "SELECT 1 FROM events WHERE ref=? AND kind='auto-merge'", (at["id"],)).fetchone():
                    print(f"PR #{at['pr']}: an older ork queued an auto-merge, so GitHub may merge it without ork's checks; "
                          f"gh pr merge {at['pr']} --disable-auto takes it back")
                asked = c.execute("SELECT detail FROM events WHERE ref=? AND kind='merge-asked' ORDER BY rowid DESC",
                                  (at["id"],)).fetchone()
                if state == "pr_open" and job["landing"] != "gitea" and asked:
                    to_merge.append((at["id"], asked["detail"]))
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND state='planned'",
                                (job["id"],)).fetchall():
                if at["wt"] and os.path.isdir(at["wt"]):
                    states.move(c, at, "live", "worktree found after crash")
                else:
                    states.move(c, at, "failed", "crashed before its worktree was made")
                print(f"{at['id']}: planned -> {get_attempt(c, at['id'])['state']}")
            c.commit()
        for aid, method in to_merge:
            with core.locked(job["repo"]):
                at = get_attempt(c, aid)
                if at["state"] != "pr_open":
                    continue
                skipped = None

                def before_merge():
                    nonlocal skipped
                    skipped_review(c, at)
                    why = gate.last_look(c, job, at, trial.trial_gate(c, verify.attempt_job(c, job, aid), at),
                                         lambda: landing.expect_now(c, at))
                    skipped = None if why else skipped_review(c, at)
                    if skipped:
                        print(skipped)
                    return why

                try:
                    how, pending = pull.pr_merge(c, job, at, method, expect=landing.expect_now(c, at), before_merge=before_merge)
                except (Failed, Refused) as e:
                    print(e)
                    continue
                if skipped and not c.execute("SELECT 1 FROM events WHERE ref=? AND kind='review-skipped' AND detail=?",
                                             (aid, skipped)).fetchone():
                    core.event(c, job["id"], aid, "review-skipped", skipped)
                    c.commit()
                print(f"MERGED {aid} as PR #{at['pr']}" if how == "merged" else pull.pr_waiting(at, how, pending))
        with repo_locks(c, job["id"]), core.locked():
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND state IN "
                                "('merged','superseded','discarded')", (job["id"],)).fetchall():
                print(clean.clean_one(c, at, False))
            c.commit()


def args_reconcile(s):
    x = s.add_parser("reconcile", help="settle PRs, crashed attempts, pending cleanup")
    x.add_argument("job", nargs="?"); x.set_defaults(f=cmd_reconcile)
