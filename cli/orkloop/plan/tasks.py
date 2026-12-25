"""Ork task-add, task-set, ready, uses."""
import json
import os

from . import notes, spec
from ..state import core, schema
from ..state.briefs import brief_file
from ..state.config import loop_sets
from ..state.core import Refused, Usage, get_job, task_merged


OPEN_STATES = {"planned", "live", "verified", "review_block", "approved", "pr_open"}


def refuse_proposed(c, job, n):
    """Refused while task <job> T<n> is the proposal of an open claim (#398): a loop took the number, and the claim
    would point at another task."""
    cl = c.execute("SELECT cl.id, cl.loop, cl.title FROM tasks t JOIN claims cl ON cl.task_n=t.n AND cl.title=t.title"
                   " JOIN loops l ON l.id=cl.loop AND (cl.target<>'project' OR l.job=t.job)"
                   " WHERE t.job=? AND t.n=? AND t.state='proposed' AND cl.kind='task' AND cl.state='proposed'",
                   (job, n)).fetchone()
    if cl:
        free = c.execute("SELECT MAX(n) + 1 FROM tasks WHERE job=?", (job,)).fetchone()[0]
        raise Refused(f"{job} T{n} is the task that claim {cl['id']} of L{cl['loop']} proposed ({cl['title']}): take a "
                      f"free number (T{free}), or give the proposal up first with ork claim refuse {cl['id']}")


def cmd_task_add(a):
    covers = spec.parse_covers(getattr(a, "covers", None))
    with core.locked():
        c = schema.db()
        get_job(c, a.job)
        refuse_proposed(c, a.job, a.n)
        after = ",".join(str(int(x)) for x in a.after.split(",") if x.strip()) if a.after else ""
        uses = ",".join(u.strip() for u in a.uses.split(",") if u.strip())
        if a.brief is not None and not os.path.isfile(a.brief):
            raise Usage(f"--brief takes a brief file; {a.brief!r} is not a file")
        text = open(a.brief).read() if a.brief is not None else None
        if text is not None and not text.strip():
            raise Usage(f"--brief takes a brief file; {a.brief!r} is empty")
        old = c.execute("SELECT accept, brief, brief_text, loop_config FROM tasks WHERE job=? AND n=?",
                        (a.job, a.n)).fetchone()
        if old and (old["accept"] or "") != (a.accept or ""):
            work = live_work(c, a.job, a.n)
            if work:
                end = f"ork attempt-set {work} --state failed" if "/" in work else f"ork loop cancel {work}"
                raise Refused(f"{a.job} T{a.n} has live work {work}, so its ACCEPT cannot change: end it "
                              f"first ({end})")
        let_go = spec.set_covers(c, a.job, a.n, covers)
        path = brief_file(a.job, a.n, text) if text is not None else None
        stored = (old["brief"], old["brief_text"]) if text is None and old else (path, text)
        c.execute("INSERT OR REPLACE INTO tasks(job, n, title, role, model, after, accept, brief, state, uses,"
                  " brief_text, loop_config) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (a.job, a.n, a.title, a.role, a.model, after, a.accept, stored[0], "queued", uses, stored[1],
                   old["loop_config"] if old else None))
        core.event(c, a.job, f"T{a.n}", "task", a.title)
        c.commit()
    for line in let_go:
        print(line)
    print(f"{a.job} T{a.n} queued" + (f" | brief {path}" if text is not None else "")
          + f" | next: ork {'brief-check' if stored[1] else 'loop start'} {a.job} {a.n}")


def live_work(c, job, n):
    """What still runs on task <job> T<n>: its live loop as L<id>, else its open implement attempt's id, else
    None."""
    loop = c.execute("SELECT id FROM loops WHERE job=? AND n=? AND state NOT IN ('done', 'cancelled')",
                     (job, n)).fetchone()
    if loop:
        return f"L{loop['id']}"
    at = c.execute("SELECT id FROM attempts WHERE job=? AND n=? AND role='implement' AND state IN"
                   f" ({','.join('?' * len(OPEN_STATES))}) ORDER BY a DESC", (job, n, *OPEN_STATES)).fetchone()
    return at["id"] if at else None


def jobs_waited_on(c, job):
    """The jobs this job comes --after-jobs that are not done yet."""
    j = c.execute("SELECT after_jobs FROM jobs WHERE id=?", (job,)).fetchone()
    deps = [x for x in ((j["after_jobs"] if j else "") or "").split(",") if x]
    return [d for d in deps if (c.execute("SELECT state FROM jobs WHERE id=?", (d,)).fetchone()
                                or {"state": "-"})["state"] not in ("done", "discarded")]


def ready_tasks(c, job):
    out = []
    if jobs_waited_on(c, job):
        return out
    for t in c.execute("SELECT * FROM tasks WHERE job=? ORDER BY n", (job,)):
        if task_merged(c, job, t["n"]) or t["state"] in ("cancelled", "parked", "proposed"):
            continue
        busy = c.execute("SELECT 1 FROM attempts WHERE job=? AND n=? AND role='implement' AND state IN"
                         f" ({','.join('?' * len(OPEN_STATES))})", (job, t["n"], *OPEN_STATES)).fetchone()
        if busy:
            continue
        deps = [int(x) for x in t["after"].split(",") if x]
        if all(task_merged(c, job, d) for d in deps):
            out.append(t)
    return out


def cmd_task_set(a):
    sets = loop_sets(getattr(a, "loop", None), "T")
    if a.state is None and not sets:
        raise Usage("task-set needs a state, or --loop k=v")
    with core.locked():
        c = schema.db()
        t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone()
        if not t:
            raise Usage(f"no task T{a.n} in {a.job}")
        if task_merged(c, a.job, a.n):
            raise Refused(f"T{a.n} is merged")
        if a.state in ("queued", "parked"):
            spec.check_revive(c, a.job, a.n)
        if a.state:
            c.execute("UPDATE tasks SET state=? WHERE job=? AND n=?", (a.state, a.job, a.n))
            core.event(c, a.job, f"T{a.n}", f"task-{a.state}", a.note or "")
        if sets:
            cur = json.loads(t["loop_config"] or "{}")
            cur.update(sets)
            c.execute("UPDATE tasks SET loop_config=? WHERE job=? AND n=?",
                      (json.dumps(cur, sort_keys=True), a.job, a.n))
            core.event(c, a.job, f"T{a.n}", "task-loop", ", ".join(f"{k}={v}" for k, v in sets.items()))
        c.commit()
    if a.state:
        print(f"{a.job} T{a.n} {a.state}")
    for k, v in sets.items():
        print(f"{a.job} T{a.n} {k} = {v}")


def cmd_uses(a):
    """Which tasks carried a decision, and what to do with each when it changes. For a
    program, every job in it is searched (its decisions are P<n>)."""
    c = schema.db()
    if notes.scope_of(c, a.job) == "program":
        jobs = [r["id"] for r in c.execute("SELECT id FROM jobs WHERE program=? ORDER BY created", (a.job,))]
    else:
        jobs = [a.job]
    for job in jobs:
        for t in c.execute("SELECT * FROM tasks WHERE job=? ORDER BY n", (job,)):
            if a.decision not in (t["uses"] or "").split(","):
                continue
            label = f"{job} T{t['n']}" if len(jobs) > 1 or job != a.job else f"T{t['n']}"
            if task_merged(c, job, t["n"]):
                print(f"{label} merged: ask the user whether it needs rework")
                continue
            running = c.execute("SELECT * FROM attempts WHERE job=? AND n=? AND state IN "
                                f"({','.join('?' * len(OPEN_STATES))})", (job, t["n"], *OPEN_STATES)).fetchall()
            for at in running:
                print(f"{label} {at['id']} {at['state']} thread {at['thread'] or '-'}: cancel the worker, "
                      f"then ork attempt-set {at['id']} --state kept --note 'stale: {a.decision} changed'")
            if not running and t["state"] != "cancelled":
                print(f"{label} {t['state']}: rewrite its brief (ork task-add) before it is dispatched")


def cmd_ready(a):
    c = schema.db()
    jobs = [a.job] if a.job else [r["id"] for r in c.execute("SELECT id FROM jobs WHERE state IN ('next','open')")]
    for j in jobs:
        for t in ready_tasks(c, j):
            print(f"{j} T{t['n']} | {t['title']} | {t['role']} | {t['model']}")


def args_task_add(s):
    x = s.add_parser("task-add", help="add or replace a task")
    x.add_argument("job"); x.add_argument("n", type=int); x.add_argument("--title", required=True)
    x.add_argument("--role", default="implement"); x.add_argument("--model", default="sonnet")
    x.add_argument("--after", default=""); x.add_argument("--accept", required=True); x.add_argument("--brief")
    x.add_argument("--uses", default="", help="decisions the brief carries, e.g. D1,D3")
    x.add_argument("--covers", action="append", metavar="ID=PROOF",
                   help="a promise the task covers, with its proof command, part or manual (repeatable); none alone "
                        "clears them")
    x.set_defaults(f=cmd_task_add)


def args_task_set(s):
    x = s.add_parser("task-set", help="cancel (drop), park or re-queue a task; --loop sets its loop config")
    x.add_argument("job"); x.add_argument("n", type=int)
    x.add_argument("state", nargs="?", choices=["cancelled", "parked", "queued"],
                   help="required unless --loop is given"); x.add_argument("--note")
    x.add_argument("--loop", action="append", metavar="K=V", help="task-level loop config (repeatable)")
    x.set_defaults(f=cmd_task_set)


def args_uses(s):
    x = s.add_parser("uses", help="tasks that carried a decision (when the user changes it)")
    x.add_argument("job"); x.add_argument("decision"); x.set_defaults(f=cmd_uses)


def args_ready(s):
    x = s.add_parser("ready", help="tasks that can start now"); x.add_argument("job", nargs="?")
    x.set_defaults(f=cmd_ready)
