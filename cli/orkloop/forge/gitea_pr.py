"""Ork pr: statuses and reviews of a Gitea pull request."""
import os
import time

from . import gitea
from ..attempt import landing, states
from ..guards import proof
from ..state import schema
from .gitea import gate_problem, gitea_gates
from ..state.core import Failed, Usage, get_attempt, get_job


def cmd_pr(a):
    """Statuses and reviews of an attempt's Gitea PR at its verified head; --wait polls
    until nothing is pending and the reviews are posted. Reads only; never merges."""
    c = schema.db()
    at = get_attempt(c, a.id)
    job = get_job(c, at["job"])
    if job["landing"] != "gitea":
        raise Usage(f"ork pr reads Gitea PRs; {job['id']} lands with {job['landing']}")
    if not at["pr"]:
        raise Usage(f"{a.id} has no PR yet; ork land opens it")
    api = gitea.Gitea(job["repo"])
    expect = landing.expect_now(c, at)
    pause = float(os.environ.get("ORK_POLL_SECONDS", "30"))
    end = time.monotonic() + a.timeout
    while True:
        statuses, reviews, ignored, pending, failed, missing = gitea_gates(api, at["pr"], at["head"], expect)
        if not a.wait or (not pending and not missing) or time.monotonic() + pause > end:
            break
        time.sleep(pause)
    print(f"PR #{at['pr']} of {a.id}, verified head {at['head'][:12]}")
    for x in statuses:
        if isinstance(x, dict):
            print(f"status {x.get('context')}: {x.get('status')}" + (" (ignored)" if x.get("context") in ignored else ""))
    for r in reviews:
        if isinstance(r, dict):
            sha = r.get("commit_id") or ""
            print(f"review {(r.get('user') or {}).get('login')} {r.get('state')} on {sha[:12]}"
                  + ("" if sha == at["head"] else " (older head, does not count)"))
            print(r.get("body") or "")
    why = gate_problem(pending, failed, missing)
    print(f"GATES: {why}" if why else "GATES: green, ready to merge")
    if a.wait and (pending or missing):
        raise Failed(f"timed out after {a.timeout:g} s: {gate_problem(pending, [], missing)}")


def settle_merged(c, at, head, commit, contains=False):
    """Move an attempt whose PR a person merged at head; returns the new state. A pr_open or approved attempt is
    merged at its recorded head and kept at any other; one whose approval a review took back is merged at its recorded
    head too (#487). An attempt in repair is merged when the newest review at head approved it, and head becomes its
    recorded head; else it stays as it is (#375). contains: head is not the recorded head of a pr_open or approved
    attempt but holds it, and the loop counts that (loop.merge_by=person)."""
    if at["state"] in ("pr_open", "approved") or states.taken_back(at) and head == at["head"]:
        if head != at["head"] and not contains:
            states.move(c, at, "kept", f"merged head {head[:12]} is not the verified head")
            return "kept"
    else:
        review = c.execute("SELECT verdict FROM reviews WHERE attempt=? AND head=? ORDER BY rowid DESC",
                           (at["id"], head)).fetchone()
        if not review or review["verdict"] not in ("pass", "skipped"):
            print(f"{at['id']}: PR #{at['pr']}: merged head {head[:12]} is not the verified head; "
                  f"the attempt stays {at['state']}")
            return at["state"]
        c.execute("UPDATE attempts SET head=? WHERE id=?", (head, at["id"]))
    states.move(c, at, "merged", f"pr #{at['pr']} merge {commit or proof.UNKNOWN}")
    return "merged"


def args_pr(s):
    x = s.add_parser("pr", help="CI statuses and reviews of a Gitea PR; --wait until they settle")
    x.add_argument("id"); x.add_argument("--wait", action="store_true")
    x.add_argument("--timeout", type=float, default=3600, help="seconds --wait polls (default 3600)")
    x.set_defaults(f=cmd_pr)
