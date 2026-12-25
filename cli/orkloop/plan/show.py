"""Ork plan-show: the whole plan as Markdown."""
from ..state import schema
from .status import task_line
from ..state.core import get_job


def cmd_plan_show(a):
    c = schema.db()
    j = get_job(c, a.job)
    out = [f"# {j['title']}  ({j['id']} · {j['state']})", ""]
    for label, key in (("Goal", "goal"), ("Cause", "cause"), ("Change", "change"), ("Done when", "done_cond")):
        if j[key]:
            out += [f"## {label}", j[key], ""]
    out += ["## Proof", f"- repo: {j['repo'] or '-'} | base: {j['base'] or '-'} | landing: {j['landing'] or '-'}",
            f"- setup: `{j['setup'] or '-'}`", f"- suite: `{j['suite'] or '-'}`",
            f"- done check: `{j['done_cmd'] or '-'}`"]
    if j["program"] or j["after_jobs"]:
        out.append(f"- program: {j['program'] or '-'} | after jobs: {j['after_jobs'] or 'none'}")
    out.append("")
    if j["program"]:
        ps = c.execute("SELECT * FROM decisions WHERE job=? ORDER BY n", (j["program"],)).fetchall()
        pn = c.execute("SELECT * FROM notes WHERE job=? AND state='open' AND kind IN ('pitfall','context','ruled-out')"
                       " ORDER BY id", (j["program"],)).fetchall()
        if ps or pn:
            out += [f"## Program {j['program']} (binds every job in it)"]
            out += [f"- P{d['n']} {d['text']} | by: {d['by']} | {d['date']}" for d in ps]
            out += [f"- N{n['id']} {n['kind']}: {n['text']}" for n in pn] + [""]
    ds = c.execute("SELECT * FROM decisions WHERE job=? ORDER BY n", (a.job,)).fetchall()
    if ds:
        out += ["## Decisions"] + [f"- D{d['n']} {d['text']} | by: {d['by']} | {d['date']}" for d in ds] + [""]
    titles = {"ruled-out": "Ruled out", "question": "Open questions", "context": "Context",
              "pitfall": "Pitfalls", "followup": "Follow-ups"}
    for kind, title in titles.items():
        ns = c.execute("SELECT * FROM notes WHERE job=? AND kind=? AND state='open' ORDER BY id",
                       (a.job, kind)).fetchall()
        if ns:
            out += [f"## {title}"] + [f"- N{n['id']} {n['text']}" + (f" | source: {n['source']}" if n['source'] else "")
                                      for n in ns] + [""]
    ts = c.execute("SELECT * FROM tasks WHERE job=? ORDER BY n", (a.job,)).fetchall()
    if ts:
        out += ["## Tasks"] + ["- " + task_line(c, t) for t in ts] + [""]
        out += ["## Workers"]
        for at in c.execute("SELECT * FROM attempts WHERE job=? ORDER BY n, a", (a.job,)):
            out.append(f"- {at['id'].split('/')[-1]} | thread: {at['thread'] or '-'} | wt: {at['wt']}"
                       f" | pr: {('#' + str(at['pr'])) if at['pr'] else '-'} | head: {(at['head'] or '-')[:12]}"
                       f" | {at['state']}")
        for rv in c.execute("SELECT * FROM reviews WHERE attempt LIKE ? ORDER BY attempt, round", (a.job + "/%",)):
            out.append(f"- {rv['attempt'].split('/')[-1]} review r{rv['round']} | {rv['verdict']}: "
                       f"{rv['blockers']} blockers, {rv['followups']} follow-ups, {rv['dismissed']} dismissed")
        out.append("")
    out += ["## Log"]
    for e in c.execute("SELECT * FROM events WHERE job=? ORDER BY rowid DESC LIMIT ?", (a.job, a.n)).fetchall()[::-1]:
        out.append(f"- {e['ts']} {e['ref']} {e['kind']} {e['detail']}")
    print("\n".join(out))


def args_plan_show(s):
    x = s.add_parser("plan-show", help="the whole plan as Markdown")
    x.add_argument("job"); x.add_argument("-n", type=int, default=20, help="log lines")
    x.set_defaults(f=cmd_plan_show)
