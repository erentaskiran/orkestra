"""Ork plan-new, plan-set, plan-move, plans."""
import json
import os

from . import spec
from ..forge import pull
from ..loop import store
from ..state import core, schema
from ..attempt.tree import merge_count
from ..forge.gitea import install_credential_helper, is_gitea
from ..state.config import loop_sets
from ..state.core import Failed, Refused, Usage, get_job, git, now, sh, slug


def detect_landing(repo):
    url = git(repo, "remote", "get-url", "origin", check=False)
    if "github.com" in url:
        code, out = pull.gh("auth", "status", check=False)
        if code == core.NO_ANSWER:
            raise Failed(f"{out}, so the landing is not known: give --landing pr or --landing local")
        return "pr" if code == 0 else "local"
    return "gitea" if is_gitea(repo) else "local"


def cmd_plan_new(a):
    jid = a.id or slug(a.title)
    if a.repo:
        code, out = sh(["git", "-C", os.path.abspath(a.repo), "rev-parse", "--git-dir"], check=False)
        if code:
            raise Usage(f"--repo {os.path.abspath(a.repo)} is not a git repository that git can use; job {jid} is not made\n{out.strip()}")
    with core.locked():
        c = schema.db()
        if c.execute("SELECT 1 FROM jobs WHERE id=?", (jid,)).fetchone():
            raise Usage(f"job {jid} exists")
        if c.execute("SELECT 1 FROM programs WHERE id=?", (jid,)).fetchone():
            raise Usage(f"{jid} is a program; pick another job id")
        c.execute("INSERT INTO jobs(id, title, state, goal, created) VALUES(?,?,?,?,?)",
                  (jid, a.title, "draft", a.goal, now()))
        core.event(c, jid, jid, "draft", a.title)
        c.commit()
    print(jid)
    if a.repo or a.suite:
        a.job = jid
        for k in ("title", "cause", "change", "done_cond", "base", "done", "setup", "program", "after_jobs"):
            setattr(a, k, getattr(a, k, None))
        a.landing = "auto"
        a.title = None
        cmd_plan_set(a)


def cmd_plan_set(a):
    sets = loop_sets(getattr(a, "loop", None), "J")
    detected = None
    if a.repo and a.landing in (None, "auto"):
        repo = os.path.abspath(a.repo)
        if not sh(["git", "-C", repo, "rev-parse", "--git-dir"], check=False)[0]:
            detected = detect_landing(repo)
    with core.locked():
        c = schema.db()
        job = get_job(c, a.job)
        fields = {"title": a.title, "goal": a.goal, "cause": a.cause, "change": a.change,
                  "done_cond": a.done_cond, "suite": a.suite, "done_cmd": a.done, "setup": getattr(a, "setup", None)}
        if getattr(a, "program", None):
            if not c.execute("SELECT 1 FROM programs WHERE id=?", (a.program,)).fetchone():
                raise Usage(f"no program {a.program} (ork program-new)")
            fields["program"] = a.program
        if getattr(a, "after_jobs", None) is not None:
            deps = [x.strip() for x in a.after_jobs.split(",") if x.strip()]
            for d in deps:
                get_job(c, d)
                if d == a.job:
                    raise Usage("a job cannot come after itself")
            fields["after_jobs"] = ",".join(deps)
        if a.repo:
            repo = os.path.abspath(a.repo)
            git(repo, "rev-parse", "--git-dir")
            fields["repo"] = repo
            fields["base"] = a.base or job["base"] or git(repo, "branch", "--show-current")
            fields["landing"] = detected if a.landing in (None, "auto") else a.landing
            spec.check_repo(c, a.job, repo)
        elif a.base:
            fields["base"] = a.base
        if sets:
            cur = json.loads(job["loop_config"] or "{}")
            cur.update(sets)
            fields["loop_config"] = json.dumps(cur, sort_keys=True)
        if a.landing and a.landing != "auto" and not a.repo:
            fields["landing"] = a.landing
        where = fields.get("repo") or job["repo"]
        if (a.repo or a.landing) and where and (fields.get("landing") or job["landing"]) == "gitea":
            install_credential_helper(where)
        changed = {k: v for k, v in fields.items() if v is not None}
        if any(k in changed and changed[k] != (job[k] or "") for k in ("suite", "setup")):
            store.store_job_all(c, a.job)
        for k, v in changed.items():
            c.execute(f"UPDATE jobs SET {k}=? WHERE id=?", (v, a.job))
        core.event(c, a.job, a.job, "set", ", ".join(sorted(changed)))
        c.commit()
        job = get_job(c, a.job)
    print(json.dumps({k: job[k] for k in ("id", "state", "repo", "base", "landing")}))


def cmd_plan_move(a):
    with core.locked():
        c = schema.db()
        job = get_job(c, a.job)
        if a.state == "next":
            missing = [k for k in ("done_cond", "repo", "suite") if not job[k]]
            if missing:
                raise Refused(f"{a.job} cannot go to next: missing {', '.join(missing)} (ork plan-set)")
        if job["state"] not in ("draft", "next") or a.state not in ("draft", "next"):
            raise Refused(f"{job['state']} -> {a.state}: open comes with the first attempt, done with "
                          "ork close, discarded with ork discard")
        c.execute("UPDATE jobs SET state=? WHERE id=?", (a.state, a.job))
        core.event(c, a.job, a.job, a.state)
        c.commit()
    print(f"{a.job} {a.state}")


def cmd_plans(a):
    c = schema.db()
    states = [a.state] if a.state else ["draft", "next", "open"]
    for j in c.execute(f"SELECT * FROM jobs WHERE state IN ({','.join('?' * len(states))}) ORDER BY state, created",
                       states):
        merged, total = merge_count(c, j["id"])
        qs = c.execute("SELECT COUNT(*) FROM notes WHERE job=? AND kind='question' AND state='open'",
                       (j["id"],)).fetchone()[0]
        print(f"{j['state']:6} {j['id']} | {j['title']} | {merged}/{total} merged"
              + (f" | {qs} open questions" if qs else ""))


def args_plan_new(s):
    x = s.add_parser("plan-new", help="new job as a draft plan")
    x.add_argument("title"); x.add_argument("--id"); x.add_argument("--goal")
    x.add_argument("--repo"); x.add_argument("--suite"); x.set_defaults(f=cmd_plan_new)


def args_plan_set(s):
    x = s.add_parser("plan-set", help="set plan fields; --repo also detects PR, Gitea or local landing")
    x.add_argument("job")
    for k in ("title", "goal", "cause", "change", "done-cond", "repo", "base", "suite", "done", "setup"):
        x.add_argument(f"--{k}")
    x.add_argument("--program", help="put the job in a program (its P<n> decisions bind this job)")
    x.add_argument("--after-jobs", help="jobs that must be closed before this job's tasks start, comma separated")
    x.add_argument("--loop", action="append", metavar="K=V", help="job-level loop config (repeatable)")
    x.add_argument("--landing", choices=["auto", "pr", "gitea", "local"]); x.set_defaults(f=cmd_plan_set)


def args_plan_move(s):
    x = s.add_parser("plan-move", help="draft <-> next (next needs done-cond, repo, suite)")
    x.add_argument("job"); x.add_argument("state", choices=["draft", "next"]); x.set_defaults(f=cmd_plan_move)


def args_plans(s):
    x = s.add_parser("plans", help="list plans"); x.add_argument("--state")
    x.set_defaults(f=cmd_plans)
