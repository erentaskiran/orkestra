"""A new attempt and its worktree (ork attempt-new, attempt-set, attempt-show)."""
import json
import os

from . import states, tree
from ..plan import spec, tasks
from ..state import core, schema
from .tree import parent_dirty, record_tip
from ..plan.runs import current_run, run_over
from ..state.core import Refused, Usage, check_passed, get_attempt, get_job, git, now, task_merged


FLOW = {
    "planned": {"live", "failed"},
    "live": {"verified", "failed", "superseded", "discarded", "kept", "merged"},
    "verified": {"approved", "review_block", "kept", "failed", "superseded", "discarded", "verified", "live", "merged"},
    "review_block": {"verified", "failed", "superseded", "discarded", "kept", "merged"},
    "approved": {"pr_open", "merged", "failed", "kept", "discarded", "verified", "superseded", "live"},
    "pr_open": {"verified", "merged", "failed", "kept", "discarded", "pr_open", "superseded", "live"},
    "merged": {"cleaned"},
    "failed": {"superseded", "discarded", "kept", "cleaned"},
    "kept": {"superseded", "discarded", "verified", "cleaned"},
    "superseded": {"cleaned", "kept"},
    "discarded": {"cleaned", "kept"},
    "cleaned": set(),
}
OWNED_STATES = {"planned": "attempt-new", "live": "attempt-new", "verified": "verify",
                "review_block": "review", "approved": "review", "pr_open": "land",
                "merged": "land or reconcile", "superseded": "attempt-new", "cleaned": "clean"}
LIVE_JOBS = ("next", "open")


def cmd_attempt_show(a):
    c = schema.db()
    at = get_attempt(c, a.id)
    if a.brief:
        t = c.execute("SELECT brief_text FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
        print(t["brief_text"] or "(no brief stored)")
        return
    print(json.dumps({k: at[k] for k in at.keys() if k != "parent_tree"}, indent=1))


def cmd_attempt_new(a):
    with core.locked(get_job(schema.db(), a.job)["repo"] or "state"):
        c = schema.db()
        job = get_job(c, a.job)
        if job["state"] not in LIVE_JOBS:
            raise Refused(f"{a.job} is {job['state']}; a job needs to be in next (ork plan-move) to start work")
        waiting = tasks.jobs_waited_on(c, a.job)
        if waiting:
            raise Refused(f"{a.job} comes after {', '.join(waiting)}, which is not done (ork close) yet")
        first = not c.execute("SELECT 1 FROM attempts WHERE job=?", (a.job,)).fetchone()
        if first and not check_passed(c, a.job, None, "preflight"):
            raise Refused(f"{a.job} has no passed preflight (its newest one failed, or ran with --no-run): "
                          f"run ork preflight {a.job} first")
        run = current_run(c)
        if run and run_over(run):
            raise Refused(f"the {run['mode']} run ended at {run['until']}: dispatch nothing new; "
                          "close what can close and write the brief (ork run-end), or start a new run")
        t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone()
        if not t:
            raise Usage(f"no task T{a.n} in {a.job}")
        spec.check_revive(c, a.job, a.n)
        if job["state"] == "next":
            c.execute("UPDATE jobs SET state='open' WHERE id=?", (a.job,))
            core.event(c, a.job, a.job, "open")
        if task_merged(c, a.job, a.n):
            raise Refused(f"T{a.n} is already merged")
        prev = c.execute("SELECT * FROM attempts WHERE job=? AND n=? AND role='implement' ORDER BY a",
                         (a.job, a.n)).fetchall()
        for p in prev:
            if p["state"] in tasks.OPEN_STATES - {"planned"} | {"failed", "kept"}:
                tip = record_tip(c, job, p)
                states.move(c, p, "superseded", f"head {tip} branch {p['branch']} pr {p['pr']}")
        n_a = (prev[-1]["a"] + 1) if prev else 1
        aid = f"{a.job}/T{a.n}.{n_a}"
        branch = f"ork/{a.job}/T{a.n}.{n_a}"
        wt = os.path.join(core.WT_ROOT, os.path.basename(job["repo"]), a.job, f"T{a.n}.{n_a}")
        c.execute("INSERT INTO attempts(id, job, n, a, role, wt, branch, state, created, updated, collapsed)"
                  " VALUES(?,?,?,?,?,?,?,'planned',?,?,?)",
                  (aid, a.job, a.n, n_a, "implement", wt, branch, now(), now(),
                   "loop" if a.collapse == "loop" else "1" if a.collapse else "0"))
        if getattr(a, "loop", None):
            c.execute("UPDATE loops SET attempt=? WHERE id=?", (aid, a.loop))
        c.commit()
        base = tree.fresh_base(job)
        parent_tree = json.dumps(parent_dirty(job["repo"]))
        os.makedirs(os.path.dirname(wt), exist_ok=True)
        git(job["repo"], "worktree", "add", "-q", "-b", branch, wt, base)
        c.execute("UPDATE attempts SET base_sha=?, parent_tree=? WHERE id=?", (base, parent_tree, aid))
        states.move(c, get_attempt(c, aid), "live", f"base {base[:12]}")
        c.execute("UPDATE tasks SET state='running' WHERE job=? AND n=?", (a.job, a.n))
        c.commit()
    print(json.dumps({"attempt": aid, "wt": wt, "branch": branch, "base": base}))


def cmd_attempt_set(a):
    with core.locked():
        c = schema.db()
        at = get_attempt(c, a.id)
        if a.state in OWNED_STATES:
            raise Refused(f"{a.state} is set only by ork {OWNED_STATES[a.state]}; by hand you may move an "
                          "attempt to kept, failed or discarded (to approve without a review: "
                          "ork review --dangerously-skip-review --reason '<why>')")
        if a.thread:
            c.execute("UPDATE attempts SET thread=? WHERE id=?", (a.thread, a.id))
        if a.state:
            states.move(c, at, a.state, a.note)
        c.commit()
    print(f"{a.id} updated")


def args_attempt_show(s):
    x = s.add_parser("attempt-show", help="every field of an attempt (base, head, wt, pr ...)")
    x.add_argument("id"); x.add_argument("--brief", action="store_true", help="print the stored brief")
    x.set_defaults(f=cmd_attempt_show)


def args_attempt_new(s):
    x = s.add_parser("attempt-new", help="record an attempt and make its worktree")
    x.add_argument("job"); x.add_argument("n", type=int)
    x.add_argument("--collapse", action="store_true",
                   help="you make this small change yourself (no worker); verify caps it at limit.collapse_lines")
    x.set_defaults(f=cmd_attempt_new)


def args_attempt_set(s):
    x = s.add_parser("attempt-set", help="record the worker's thread id, or move to kept, failed or discarded")
    x.add_argument("id"); x.add_argument("--thread"); x.add_argument("--state", choices=list(FLOW))
    x.add_argument("--note"); x.set_defaults(f=cmd_attempt_set)
