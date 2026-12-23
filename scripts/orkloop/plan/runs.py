"""Mode runs: ork run-start, run-note, run-show, run-end."""
import re
import time

from ..state import core, schema
from ..state.core import TIME, Usage, now


def current_run(c):
    return c.execute("SELECT * FROM runs WHERE ended IS NULL ORDER BY id DESC LIMIT 1").fetchone()


def run_end(run):
    """The run's end as a TIME string: the first <until> (HH:MM) at or after its start; None if open."""
    m = re.match(r"^(\d{1,2}):(\d{2})$", (run["until"] or "").strip())
    if not m:
        return None
    start = time.strptime(run["started"], TIME)
    end = time.mktime(start[:3] + (int(m.group(1)), int(m.group(2)), 0) + start[6:])
    if end < time.mktime(start):
        end += 24 * 3600
    return time.strftime(TIME, time.localtime(end))


def run_over(run):
    end = run_end(run)
    return bool(end) and now() >= end


def cmd_run_start(a):
    with core.locked():
        c = schema.db()
        old = current_run(c)
        if old:
            c.execute("UPDATE runs SET ended=? WHERE id=?", (now(), old["id"]))
        cur = c.execute("INSERT INTO runs(mode, started, until, end_action, when_dry, authorized) VALUES(?,?,?,?,?,?)",
                        (a.mode, now(), a.until, a.end_action, a.when_dry, a.authorized))
        c.commit()
    print(f"run {cur.lastrowid} {a.mode} until {a.until or 'open'} | authorized: {a.authorized}")


def cmd_run_note(a):
    with core.locked():
        c = schema.db()
        run = current_run(c)
        if not run:
            raise Usage("no run; ork run-start first")
        c.execute("INSERT INTO run_notes VALUES(?,?,?,?)", (run["id"], a.kind, a.text, now()))
        c.commit()
    print("noted")


def cmd_run_show(a):
    c = schema.db()
    run = current_run(c) or c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    if not run:
        print("no run")
        return
    print(f"run {run['id']} · {run['mode']} · {run['started']} -> {run['until'] or 'open'}"
          f" · ended: {run['ended'] or '-'}")
    print(f"authorized: {run['authorized']} | end action: {run['end_action']} | when dry: {run['when_dry']}")
    for n in c.execute("SELECT * FROM run_notes WHERE run=? ORDER BY rowid", (run["id"],)):
        print(f"{n['kind']}: {n['text']} ({n['ts']})")
    if run["brief"]:
        print("brief:\n" + run["brief"])


def cmd_run_end(a):
    with core.locked():
        c = schema.db()
        run = current_run(c)
        if not run:
            raise Usage("no open run")
        c.execute("UPDATE runs SET ended=?, brief=? WHERE id=?", (now(), a.brief, run["id"]))
        c.commit()
    print(f"run {run['id']} ended")


def args_run_start(s):
    x = s.add_parser("run-start", help="start a mode run")
    x.add_argument("--mode", required=True, choices=["cowork", "plan", "full send", "night"])
    x.add_argument("--until"); x.add_argument("--end-action", default="none",
                                              choices=["none", "stop services", "shutdown"])
    x.add_argument("--when-dry", default="plan more", choices=["stop", "plan more", "next jobs"])
    x.add_argument("--authorized", default="commit,push,pr,merge,parallel,opus")
    x.set_defaults(f=cmd_run_start)


def args_run_note(s):
    x = s.add_parser("run-note", help="service (what show started), parked, or log")
    x.add_argument("kind", choices=["service", "parked", "log", "user"],
                   help="user: an instruction the user gave, verbatim (ork handoff shows the last 10)")
    x.add_argument("text")
    x.set_defaults(f=cmd_run_note)


def args_run_show(s):
    x = s.add_parser("run-show", help="the current run"); x.set_defaults(f=cmd_run_show)


def args_run_end(s):
    x = s.add_parser("run-end", help="end the run, store its brief")
    x.add_argument("--brief", default=""); x.set_defaults(f=cmd_run_end)
