"""Reads the PR of an attempt and moves the attempt (ork reconcile)."""
import json
import os

from . import clean, landing, mergeproof, states, trial, verify
from ..forge import pull
from ..guards import proof
from ..state import core, schema
from ..forge.gitea import Gitea, install_credential_helper
from ..state.core import Failed, Refused, get_attempt, get_job, repo_locks


def settle_gitea(c, job, at):
    try:
        status, info = Gitea(job["repo"]).call("GET", f"/pulls/{at['pr']}")
    except Failed:
        return at["state"]
    if status != 200 or not isinstance(info, dict):
        return at["state"]
    if info.get("merged"):
        sha = (info.get("head") or {}).get("sha", "")
        if sha != at["head"]:
            states.move(c, at, "kept", f"merged head {sha[:12]} is not the verified head")
            return "kept"
        states.move(c, at, "merged", f"pr #{at['pr']} merge {info.get('merge_commit_sha') or proof.UNKNOWN}")
        return "merged"
    if info.get("state") == "closed" and at["state"] == "pr_open":
        states.move(c, at, "kept", f"pr #{at['pr']} closed without merge")
        return "kept"
    return at["state"]


def settle_pr(c, job, at):
    """Read the PR state from GitHub or Gitea and move the attempt. Returns the new state."""
    if job["landing"] == "gitea":
        return settle_gitea(c, job, at)
    code, out = pull.gh("pr", "view", str(at["pr"]), "--json", "state,headRefOid,mergeCommit",
                   repo=job["repo"], check=False)
    if code:
        return at["state"]
    info = json.loads(out)
    if info["state"] == "MERGED":
        if info["headRefOid"] != at["head"]:
            states.move(c, at, "kept", f"merged head {info['headRefOid'][:12]} is not the verified head")
            return "kept"
        mc = (info.get("mergeCommit") or {}).get("oid") or proof.UNKNOWN
        states.move(c, at, "merged", f"pr #{at['pr']} merge {mc}")
        return "merged"
    if info["state"] == "CLOSED" and at["state"] == "pr_open":
        states.move(c, at, "kept", f"pr #{at['pr']} closed without merge")
        return "kept"
    return at["state"]


def cmd_reconcile(a):
    """Settle every job (settle_jobs), then run the proofs owed at merge commits (#418): a proof can take long and
    must keep no job from being settled. A failed settle is raised only after the proofs."""
    with core.locked():
        c = schema.db()
        jobs = [get_job(c, a.job)] if a.job else c.execute("SELECT * FROM jobs WHERE state IN ('next','open')").fetchall()
    error = None
    try:
        settle_jobs(c, jobs)
    except (Failed, Refused) as e:
        c.rollback()
        error = e
    for job in jobs:
        mergeproof.print_proven(c, get_job(c, job["id"]))
    if error:
        raise error


def settle_jobs(c, jobs):
    """Per job: settle its PRs and crashed attempts, merge what was asked for and clean up."""
    for job in jobs:
        to_merge = []
        with core.locked():
            if job["landing"] == "gitea" and job["repo"]:
                install_credential_helper(job["repo"])
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND pr IS NOT NULL AND state IN "
                                "('pr_open','approved')", (job["id"],)).fetchall():
                state = settle_pr(c, job, at)
                print(f"{at['id']}: {at['state']} -> {state}")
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
                try:
                    how, pending = pull.pr_merge(c, job, at, method, expect=landing.hand_expect(c, at),
                                            before_merge=lambda: trial.trial_gate(c, verify.attempt_job(c, job, aid), at))
                except (Failed, Refused) as e:
                    print(e)
                    continue
                print(f"MERGED {aid} as PR #{at['pr']}" if how == "merged" else pull.pr_waiting(at, how, pending))
        with repo_locks(c, job["id"]), core.locked():
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND state IN "
                                "('merged','superseded','discarded')", (job["id"],)).fetchall():
                print(clean.clean_one(c, at, False))
            c.commit()


def args_reconcile(s):
    x = s.add_parser("reconcile", help="settle PRs, crashed attempts, pending cleanup")
    x.add_argument("job", nargs="?"); x.set_defaults(f=cmd_reconcile)
