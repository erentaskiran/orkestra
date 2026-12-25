"""Reads the PR of an attempt and moves the attempt (ork reconcile)."""
import contextlib
import json
import os
import sys

from . import clean, gate, landing, mergeproof, states, tree, trial, verify
from ..forge import gitea, gitea_pr, pull
from ..loop import store
from ..plan import recheck
from ..state import core, schema
from ..forge.gitea import install_credential_helper
from ..state.core import Failed, Refused, Usage, get_attempt, get_job, repo_locks, sh
from ..step import pullrequest


CLOSED = "closed without merge"


def elsewhere(job, at, base, commit):
    """Whether merged PR at['pr'] went into base, another branch than that of job, and its merge commit is not on the
    job's base either, as this repository knows it: the work is not where the next task starts, so the attempt is not
    merged."""
    return base != job["base"] and not (commit and sh(["git", "-C", job["repo"], "merge-base", "--is-ancestor", commit,
                                                       tree.base_ref(job)], check=False)[0] == 0)


def read_pr(job, at):
    """(state, base, head, merge commit) of PR at['pr'], None when the forge gave no answer that can be read."""
    if job["landing"] == "gitea":
        try:
            status, info = gitea.Gitea(job["repo"]).call("GET", f"/pulls/{at['pr']}")
        except (Failed, Refused, Usage):
            return None
        if status != 200 or not isinstance(info, dict) or info.get("state") not in ("open", "closed"):
            return None
        state = "MERGED" if info.get("merged") else "CLOSED" if info["state"] == "closed" else "OPEN"
        return state, (info.get("base") or {}).get("ref"), (info.get("head") or {}).get("sha", ""), \
            info.get("merge_commit_sha")
    code, out = pull.gh("pr", "view", str(at["pr"]), "--json", "state,headRefOid,mergeCommit,baseRefName",
                        repo=job["repo"], check=False)
    try:
        info = None if code else json.loads(out)
    except ValueError:
        return None
    if not isinstance(info, dict) or info.get("state") not in ("OPEN", "CLOSED", "MERGED"):
        return None
    return info["state"], info.get("baseRefName"), info.get("headRefOid"), (info.get("mergeCommit") or {}).get("oid")


def contains(job, at, head):
    """Whether the merged head holds the verified head of the attempt, None when that cannot be told now: a commit that
    a person added is fetched from the pull request, which stays when the branch is deleted."""
    if head == at["head"]:
        return True
    if not head:
        return None
    repo = job["repo"]
    if sh(["git", "-C", repo, "cat-file", "-e", f"{head}^{{commit}}"], check=False)[0] and \
            sh(["git", "-C", repo, "fetch", "-q", "origin", f"refs/pull/{at['pr']}/head"], check=False,
               limit=core.REMOTE_LIMIT_S)[0]:
        return None
    code = sh(["git", "-C", repo, "merge-base", "--is-ancestor", at["head"], head], check=False)[0]
    return {0: True, 1: False}.get(code)


def settle_gitea(c, job, at):
    """settle_pr for Gitea."""
    try:
        status, info = gitea.Gitea(job["repo"]).call("GET", f"/pulls/{at['pr']}")
    except Failed:
        status, info = 0, None
    info = info if status == 200 and isinstance(info, dict) else {}
    state = "MERGED" if info.get("merged") else "CLOSED" if info.get("state") == "closed" else "OPEN"
    return record(c, job, at, state, (info.get("base") or {}).get("ref"), (info.get("head") or {}).get("sha", ""),
                  info.get("merge_commit_sha"))


def settle_pr(c, job, at, held=False):
    """Read the PR state from GitHub or Gitea and move the attempt, except when the PR was merged elsewhere. Returns the
    state the attempt then has. The forge is asked without the state lock, and the caller has no write open; held: the
    caller holds the state lock, which only pull.pr_merge does, for the one reading after its merge."""
    if job["landing"] == "gitea":
        return settle_gitea(c, job, at)
    code, out = pull.gh("pr", "view", str(at["pr"]), "--json", "state,headRefOid,mergeCommit,baseRefName",
                        repo=job["repo"], check=False)
    info = {"state": "OPEN"} if code else json.loads(out)
    return record(c, job, at, info["state"], info.get("baseRefName"), info.get("headRefOid"),
                  (info.get("mergeCommit") or {}).get("oid"), held)


def changed(c, job, at):
    """Whether the attempt or its job is another one by now than when at and job were read."""
    now, its = get_attempt(c, at["id"]), get_job(c, job["id"])
    return any(now[key] != at[key] for key in ("state", "head", "pr")) or \
        any(its[key] != job[key] for key in ("base", "landing"))


def record(c, job, at, state, base, head, commit, held=False):
    """Move attempt at as its PR says and commit, under the state lock. The answer counts only for what was asked about:
    when the attempt or the job is another one by now, nothing is written. Returns the state the attempt then has."""
    away = state == "MERGED" and elsewhere(job, at, base, commit)
    holds = False
    if state == "MERGED" and not away and head != at["head"] and store.person_attempt(c, at["id"]):
        holds = contains(job, at, head)
        if holds is None:
            return at["state"]
    with contextlib.nullcontext() if held else core.locked():
        if changed(c, job, at):
            return get_attempt(c, at["id"])["state"]
        if away:
            print(f"{at['id']}: PR #{at['pr']}: {pull.merged_elsewhere(job, base)}", file=sys.stderr)
        elif state == "MERGED":
            gitea_pr.settle_merged(c, at, head, commit, holds)
        elif state == "CLOSED" and at["state"] == "pr_open":
            states.move(c, at, "kept", f"pr #{at['pr']} {CLOSED}")
        c.commit()
        return get_attempt(c, at["id"])["state"]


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
            open_prs = c.execute("SELECT * FROM attempts WHERE job=? AND pr IS NOT NULL AND state IN "
                                 "('pr_open','approved','live','verified','review_block')", (job["id"],)).fetchall()
        for at in open_prs:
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
            if state == "pr_open" and job["landing"] != "gitea" and asked and not store.person_attempt(c, at["id"]):
                to_merge.append((at["id"], asked["detail"]))
        with core.locked():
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
                    skipped_review(c, at)
                    return gate.last_look(c, job, at, trial.trial_gate(c, verify.attempt_job(c, job, aid), at),
                                          lambda: landing.expect_now(c, at))

                def still():
                    nonlocal skipped
                    why = same()
                    skipped = None if why else skipped_review(c, at)
                    return why

                try:
                    names, same = gate.compared(c, job, at, lambda: landing.expect_now(c, at))
                    how, pending = pull.pr_merge(c, job, at, method, expect=names, before_merge=before_merge, still=still)
                except (Failed, Refused) as e:
                    print(*filter(None, (skipped, e)), sep="\n")
                    continue
                if skipped and how != "stopped":
                    print(skipped)
                    if not c.execute("SELECT 1 FROM events WHERE ref=? AND kind='review-skipped' AND detail=?",
                                     (aid, skipped)).fetchone():
                        core.event(c, job["id"], aid, "review-skipped", skipped)
                        c.commit()
                print(f"MERGED {aid} as PR #{at['pr']}" if how == "merged" else pull.pr_waiting(at, how, pending))
        with repo_locks(c, job["id"]):
            with core.locked():
                rows = c.execute("SELECT * FROM attempts WHERE job=? AND state IN ('merged','superseded','discarded')",
                                 (job["id"],)).fetchall()
            for at in rows:
                print(clean.clean_now(c, at))


def args_reconcile(s):
    x = s.add_parser("reconcile", help="settle PRs, crashed attempts, pending cleanup")
    x.add_argument("job", nargs="?"); x.set_defaults(f=cmd_reconcile)
