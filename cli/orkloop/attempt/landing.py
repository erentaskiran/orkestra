"""Ork land: trial, then PR and merge, Gitea merge or local merge."""
import os
import re

from . import gate, mergeproof, settle, states, tree, trial as trial_mod, verify
from ..forge import gitea, issue_claim, pull
from ..loop import store
from ..loop.issue import run_of
from ..plan import recheck
from ..state import core, schema
from .prepare import in_fresh_worktree
from ..forge.gitea import gate_problem, gitea_gates, message
from ..state.config import expected_checks, loop_config
from ..state.core import Failed, Refused, Usage, get_attempt, get_job, git, sh


def land_body(job, at, t, run):
    """The body of the pull request of task t. run is its issue_runs row or None: the ACCEPT of a task made by ork issue is
    not shown, because no person wrote it and it can hold private values."""
    accept = f"ACCEPT: `{t['accept']}`\n" if not run and (t["accept"] or "").strip() else ""
    body = (f"Task T{at['n']} of {job['id']}.\n\n{accept}"
            f"Verified and reviewed by orkestra at {at['head']}.")
    m = re.match(r"#(\d+):", t["title"] or "")
    return body + f"\n\nFixes #{m.group(1)}" if m else body


def expect_now(c, at, loop=None):
    """The names of loop.ci.expect for a merge of attempt at, read from the database now: `ork loop resume --set` can
    change them while a land runs (#424). They are those of loop, a row, also when it was cancelled since; without it
    those of the attempt's hand_loop, else the settings of its task."""
    loop = loop or verify.hand_loop(c, at["id"])[0]
    if loop:
        return expected_checks(store.loop_cfg(c, c.execute("SELECT * FROM loops WHERE id=?", (loop["id"],)).fetchone()))
    return expected_checks({k: v for k, (v, _level) in loop_config(c, at["job"], at["n"]).items()})


def suite_now(c, at, loop=None):
    """(SUITE, SETUP) for a merge of attempt at, read now: those of loop, a row, that lands it, also when it was cancelled
    since; without it verify.settings."""
    if not loop:
        return verify.settings(c, get_job(c, at["job"]), at["id"])
    cfg = store.loop_cfg(c, c.execute("SELECT * FROM loops WHERE id=?", (loop["id"],)).fetchone())
    return cfg["job.suite"], cfg["job.setup"]


def cmd_land(a):
    """Land the attempt (try_land); once every lock is free, run the proofs its merge still owes (#385). With a trial
    hook the caller is a loop, which looks at them itself (pullrequest._merged)."""
    try_land(a)
    if getattr(a, "trial", None):
        return
    c = schema.db()
    at = get_attempt(c, a.id)
    job = get_job(c, at["job"])
    mergeproof.print_proven(c, job, at["n"])
    line = recheck.reminder(c, job["repo"])
    if line:
        print(line)


def one_line(out):
    """The end of a command's output in one line: the error of a failed step keeps only the last 3 lines."""
    return " | ".join(line.strip() for line in core.tail(out).splitlines() if line.strip()) or "nothing"


def not_merged(text):
    """Failed(text) that no loop takes for a network error, whatever a hook printed into text."""
    e = Failed(text)
    e.no_network = True
    return e


def merge_apart(job, at, base, message):
    """The commit that merges the head of attempt at into base, made in a throwaway worktree with the hooks that git uses
    in the user's checkout, which stays as it is (#614); base itself when it holds the head already. The hooks folder is
    given as an absolute path: a relative core.hooksPath is not found from the worktree when git ignores that folder. The
    caller holds the job's repo lock."""
    repo = job["repo"]
    hooks = os.path.join(repo, git(repo, "rev-parse", "--git-path", "hooks"))

    def go(wt):
        code, out = sh(["git", "-C", wt, "-c", f"core.hooksPath={hooks}", "merge", "--no-ff", "-m", message, at["head"]],
                       check=False)
        if code:
            raise not_merged(
                f"{at['id']} not merged: git or a hook refused the merge (exit {code}). It ran in a temporary worktree; the "
                f"checkout {repo} is as it was, and the attempt stays approved.\nTo merge by hand, run git merge --no-ff "
                f"{at['branch']} in the checkout, then ork loop resume <L-id>, or ork land {at['id']} when no loop has it.\n"
                f"git and the hook said: {one_line(out)}")
        return git(wt, "rev-parse", "HEAD")

    return in_fresh_worktree(job, base, go, held=True)


def try_land(a):
    c0 = schema.db()
    job0 = get_job(c0, get_attempt(c0, a.id)["job"])
    with core.locked(job0["repo"]):
        c = schema.db()
        loop = getattr(a, "loop", None) or verify.hand_loop(c, a.id)[0]
        at = get_attempt(c, a.id)
        job = get_job(c, at["job"])
        t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
        reenter = at["state"] == "pr_open" and job["landing"] == "gitea" and at["pr"]
        if at["state"] != "approved" and not reenter:
            why = states.way_on(at)
            raise Refused(f"{a.id} is {at['state']}; only an approved attempt lands" + (f"; {why}" if why else ""))
        if git(at["wt"], "rev-parse", "HEAD") != at["head"]:
            raise Refused("the worktree head moved after verification; run ork verify and review again")
        if at["collapsed"] == "0" and not c.execute("SELECT 1 FROM dispatches WHERE attempt=? AND role='implement'",
                                                 (a.id,)).fetchone():
            raise Refused(f"no worker was dispatched for {a.id} (ork dispatch {a.id}); a small change you make "
                          "yourself is a collapsed attempt (ork attempt-new <job> <n> --collapse)")
        if job["landing"] == "gitea":
            if a.squash:
                raise Usage("--squash is not used with gitea landing: it merges with do=merge")
            api = gitea.Gitea(job["repo"])

        def expect():
            return expect_now(c, at, loop)

        def checked_merge():
            trial = getattr(a, "trial", None)
            return trial_mod.trial_gate(c, job if trial else verify.attempt_job(c, job, at["id"]), at, trial)
        if reenter:
            gitea_land(c, job, at, api, None, None, a.no_merge, before_merge=checked_merge, expect=expect,
                       loop=getattr(a, "loop", None), hold=getattr(a, "hold", None))
            return
        tried = checked_merge()
        title = f"{job['id']}: T{at['n']} {t['title']}"
        if job["landing"] == "local":
            repo = job["repo"]
            busy = tree.not_ready(job, at["head"])
            if busy:
                raise Refused(busy)
            base = tree.fresh_base(job)
            why = tried(base)
            if not why:
                merge = merge_apart(job, at, base, f"Merge {title}")
                busy = tree.not_ready(job, at["head"])
                if busy:
                    raise Refused(busy)
                why = gate.last_look(c, job, at, tried)
            if why:
                raise Failed(f"{a.id} not merged: {why}; it stays approved")
            code, out = sh(["git", "-C", repo, "merge", "--ff-only", merge], check=False)
            if code or sh(["git", "-C", repo, "merge-base", "--is-ancestor", merge, f"refs/heads/{job['base']}"], check=False)[0]:
                raise not_merged(f"{a.id} not merged: {job['base']} in {repo} did not move to the merge commit {merge}; "
                                 f"it stays approved. git said: {one_line(out)}")
            c.execute("UPDATE attempts SET head=? WHERE id=?", (at["head"], a.id))
            states.move(c, at, "merged", f"local merge {merge}")
            c.commit()
            print(f"MERGED {a.id} into {job['base']}")
            return
        run = run_of(c, at["job"], at["n"])
        taken = issue_claim.elsewhere(job["repo"], run["number"]) if run else None
        if taken:
            raise Failed(f"{a.id} not pushed: {taken}")
        git(job["repo"], "push", "-q", "origin", f"{at['head']}:refs/heads/{at['branch']}", limit=core.PUSH_LIMIT_S)
        at = get_attempt(c, a.id)
        body = a.body or land_body(job, at, t, run)
        if job["landing"] == "gitea":
            gitea_land(c, job, at, api, title, body, a.no_merge, before_merge=lambda: tried, expect=expect,
                       loop=getattr(a, "loop", None), hold=getattr(a, "hold", None))
            return
        if not at["pr"]:
            code, out = pull.gh("pr", "create", "--base", job["base"], "--head", at["branch"],
                                "--title", title, "--body", body, repo=job["repo"], check=False)
            m = re.search(r"^https?://\S+/pull/(\d+)\s*$", out, re.M)
            if not m or code and "already exists" not in out:
                raise Failed(f"gh pr create gave no PR url (exit {code}):\n{out}")
            c.execute("UPDATE attempts SET pr=? WHERE id=?", (int(m.group(1)), a.id))
            c.commit()
            at = get_attempt(c, a.id)
        states.move(c, at, "pr_open", f"pr #{at['pr']}")
        c.commit()
        if a.no_merge:
            print(f"PR #{at['pr']} open, not merged (--no-merge)")
            return
        method = "--squash" if a.squash else "--merge"
        core.event(c, job["id"], a.id, "merge-asked", method)
        c.commit()
        names, still = gate.compared(c, job, at, expect, getattr(a, "loop", None))
        how, pending = pull.pr_merge(c, job, at, method, expect=names, still=still,
                                     before_merge=lambda: gate.last_look(c, job, at, tried, expect))
        if how == "stopped" and not getattr(a, "trial", None):
            raise Failed(pull.pr_waiting(at, how, pending))
        if how != "merged":
            print(pull.pr_waiting(at, how, pending))
            return
    print(f"MERGED {a.id} as PR #{at['pr']}")


def gitea_same(c, job, at, api):
    """Failed, logged as merge-refused, unless the PR has the verified head and goes into the base of job: every trial
    ran on that one (#507)."""
    status, pr = api.call("GET", f"/pulls/{at['pr']}")
    pr = pr if status == 200 and isinstance(pr, dict) else {}
    sha, base = (pr.get("head") or {}).get("sha") or "", (pr.get("base") or {}).get("ref")
    if sha != at["head"]:
        why = f"PR head {sha[:12] or '?'} (HTTP {status}) is not the verified head {at['head'][:12]}"
    elif base != job["base"]:
        why = pull.other_base(job, at, base, bool(pr.get("merged")))
    else:
        return
    core.event(c, job["id"], at["id"], "merge-refused", why)
    c.commit()
    raise Failed(f"PR #{at['pr']} not merged: {why}")


def gitea_land(c, job, at, api, title, body, no_merge, before_merge, expect=list, loop=None, hold=None):
    """Open the PR (once), then merge it only if its head is the verified commit and the
    CI and review gates hold on that commit (gitea_gates); otherwise exit 1 naming what blocks. before_merge returns
    tried of gate.last_look. expect() gives the names of the expected statuses; it is called once the PR is open. loop is
    that of a land step. Gitea answers last_look in the middle, so ork.db is compared once more after it, without the
    state lock: that would be held while Gitea merges (#645). With hold nothing is merged: hold() is called where the
    merge would be."""
    if not at["pr"]:
        status, pr = api.call("POST", "/pulls", {"base": job["base"], "head": at["branch"],
                                                 "title": title, "body": body})
        if status != 201 or not isinstance(pr, dict) or not pr.get("number"):
            raise Failed(f"Gitea gave no PR (HTTP {status}): {message(pr)}")
        c.execute("UPDATE attempts SET pr=? WHERE id=?", (int(pr["number"]), at["id"]))
        c.commit()
        at = get_attempt(c, at["id"])
    states.move(c, at, "pr_open", f"pr #{at['pr']}")
    c.commit()
    if no_merge:
        print(f"PR #{at['pr']} open, not merged (--no-merge)")
        return
    gitea_same(c, job, at, api)
    why = gate_problem(*gitea_gates(api, at["pr"], at["head"], expect())[3:])
    if not why:
        tried = before_merge()
        _names, still = gate.compared(c, job, at, expect, loop)
        why = gate.last_look(c, job, at, tried, expect) or still()
    if why:
        core.event(c, job["id"], at["id"], "merge-waiting", why)
        c.commit()
        raise Failed(f"PR #{at['pr']} not merged: {why}")
    if hold:
        hold()
        return
    status, out = api.call("POST", f"/pulls/{at['pr']}/merge", {"do": "merge", "head_commit_id": at["head"]})
    if status != 200:
        why = f"HTTP {status} {message(out)}".strip()
        core.event(c, job["id"], at["id"], "merge-refused", why)
        c.commit()
        raise Failed(f"PR #{at['pr']} not merged: {why}")
    state = settle.settle_pr(c, job, get_attempt(c, at["id"]))
    c.commit()
    print(f"MERGED {at['id']} as PR #{at['pr']}" if state == "merged" else
          f"Gitea took the merge of PR #{at['pr']}, but {at['id']} is {state}; ork reconcile {job['id']} asks again")


def args_land(s):
    x = s.add_parser("land", help="trial merge on newest base, then PR + merge or local merge")
    x.add_argument("id"); x.add_argument("--squash", action="store_true")
    x.add_argument("--no-merge", action="store_true"); x.add_argument("--body")
    x.set_defaults(f=cmd_land)
