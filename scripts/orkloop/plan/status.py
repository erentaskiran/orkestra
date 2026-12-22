"""Ork status and ork log."""
from . import spec
from ..state import schema
from ..attempt.tree import merge_count
from .tasks import jobs_waited_on, ready_tasks
from ..state.core import get_job, task_merged


def task_line(c, t):
    ats = c.execute("SELECT * FROM attempts WHERE job=? AND n=? AND role='implement' ORDER BY a",
                    (t["job"], t["n"])).fetchall()
    last = ats[-1] if ats else None
    state = "merged" if task_merged(c, t["job"], t["n"]) else (last["state"] if last else t["state"])
    extra = f" | {last['id'].split('/')[-1]}" if last else ""
    if last and last["pr"]:
        extra += f" | pr #{last['pr']}"
    return f"T{t['n']} {t['title']} | {t['model']} | after: {t['after'] or 'none'} | {state}{extra}"


def cmd_status(a):
    c = schema.db()
    jobs = [get_job(c, a.job)] if a.job else c.execute("SELECT * FROM jobs WHERE state IN ('next','open')").fetchall()
    groups = {"Decided for you": [], "Waiting on you": [], "Kept for you": [], "Running": [], "Review": [], "Landing": [],
              "Next": [], "Done": []}
    for job in jobs:
        owned = set()
        for lp in c.execute("SELECT * FROM loops WHERE job=? AND state NOT IN ('done','cancelled') ORDER BY id",
                            (job["id"],)):
            if lp["attempt"]:
                owned.add(lp["attempt"])
            line = f"L{lp['id']} {lp['job']} T{lp['n']} {lp['phase']}/{lp['state']}"
            if lp["state"] == "parked":
                groups["Waiting on you"].append(f"{line} ({lp['park_reason']})")
            else:
                groups["Running"].append(line)
        for at in c.execute("SELECT * FROM attempts WHERE job=? AND state NOT IN ('cleaned','superseded')",
                            (job["id"],)):
            if at["id"] in owned:
                continue
            line = f"{at['id']} | {at['note'] or ''}"
            g = {"live": "Running", "planned": "Running", "verified": "Review", "review_block": "Review",
                 "approved": "Landing", "pr_open": "Landing", "kept": "Kept for you",
                 "failed": "Waiting on you"}.get(at["state"])
            if g:
                groups[g].append(f"{line} [{at['state']}]")
        for d in c.execute("SELECT * FROM decisions WHERE job=? AND by LIKE 'orkestra%'", (job["id"],)):
            groups["Decided for you"].append(f"{job['id']} D{d['n']} {d['text']}")
        for q in c.execute("SELECT * FROM notes WHERE job=? AND kind='question' AND state='open'", (job["id"],)):
            groups["Waiting on you"].append(f"{job['id']} N{q['id']} {q['text']}")
        for t in ready_tasks(c, job["id"]):
            groups["Next"].append(f"{job['id']} T{t['n']} {t['title']}")
        done, total = merge_count(c, job["id"])
        groups["Done"].append(f"{job['id']} | {done}/{total} tasks merged | landing {job['landing']}")
    for pid in sorted({j["program"] for j in jobs if j["program"]}):
        for d in c.execute("SELECT * FROM decisions WHERE job=? AND by LIKE 'orkestra%'", (pid,)):
            groups["Decided for you"].insert(0, f"{pid} P{d['n']} {d['text']}")
    for job in jobs:
        for r in c.execute("SELECT r.attempt, r.thread FROM reviews r JOIN attempts t ON t.id = r.attempt "
                           "WHERE t.job=? AND r.verdict='skipped'", (job["id"],)):
            groups["Decided for you"].append(f"{r['attempt']} review skipped: {r['thread']}")
        waiting = jobs_waited_on(c, job["id"])
        if waiting:
            groups["Next"].append(f"{job['id']} waits for {', '.join(waiting)} to close")
    for g, lines in groups.items():
        for l in lines:
            print(f"{g}: {l}")
    print_promises(c, jobs[0] if a.job else None)


def print_promises(c, job=None):
    """A `Promises:` line for each repository with specs, or for the job's only. Without specs no git runs."""
    repos = spec.repos(c)
    if job and repos:
        repos = [spec.repo_key(job["repo"])]
    for repo in repos:
        line = spec.repo_line(c, repo)
        if line:
            print(f"Promises: {line}")


def cmd_log(a):
    c = schema.db()
    q = "SELECT * FROM events" + (" WHERE job=?" if a.job else "") + " ORDER BY rowid DESC LIMIT ?"
    for e in reversed(c.execute(q, ((a.job,) if a.job else ()) + (a.n,)).fetchall()):
        print(f"{e['ts']} {e['ref']} {e['kind']} {e['detail']}")


def args_status(s):
    x = s.add_parser("status", help="status card"); x.add_argument("job", nargs="?")
    x.set_defaults(f=cmd_status)


def args_log(s):
    x = s.add_parser("log", help="recent events"); x.add_argument("job", nargs="?")
    x.add_argument("-n", type=int, default=30); x.set_defaults(f=cmd_log)
