"""Ork pr: statuses and reviews of a Gitea pull request."""
import os
import time

from ..state import schema
from ..attempt.landing import hand_expect
from .gitea import Gitea, gate_problem, gitea_gates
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
    api = Gitea(job["repo"])
    expect = hand_expect(c, at)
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


def args_pr(s):
    x = s.add_parser("pr", help="CI statuses and reviews of a Gitea PR; --wait until they settle")
    x.add_argument("id"); x.add_argument("--wait", action="store_true")
    x.add_argument("--timeout", type=float, default=3600, help="seconds --wait polls (default 3600)")
    x.set_defaults(f=cmd_pr)
