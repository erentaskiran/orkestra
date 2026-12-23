"""Decisions, notes and programs."""
import re

from ..loop import post
from ..state import core, schema
from ..attempt.tree import merge_count
from ..state.core import Usage, now


NOTE_KINDS = ["ruled-out", "followup", "question", "context", "pitfall"]


def scope_of(c, sid):
    """"job" or "program" for an id that names one; Usage otherwise. Decisions and notes
    of a program bind every job in it; theirs are numbered P<n> instead of D<n>."""
    if c.execute("SELECT 1 FROM jobs WHERE id=?", (sid,)).fetchone():
        return "job"
    if c.execute("SELECT 1 FROM programs WHERE id=?", (sid,)).fetchone():
        return "program"
    raise Usage(f"no job or program {sid}")


def program_of(c, job):
    j = c.execute("SELECT program FROM jobs WHERE id=?", (job,)).fetchone()
    return j["program"] if j and j["program"] else None


def check_author(by):
    """--by takes the user or the orchestrator, with its mode behind it ("orkestra (night)"): ork status and ork handoff
    tell the user only about decisions whose author begins with post.ORCHESTRATOR."""
    if by is not None and by != "user" and not re.fullmatch(rf"{post.ORCHESTRATOR}( \(.+\))?", by):
        raise Usage(f"--by {by!r}: user when the user decided it, else {post.ORCHESTRATOR} or \"{post.ORCHESTRATOR} (<mode>)\"")


def cmd_decide(a):
    check_author(a.by)
    with core.locked():
        c = schema.db()
        p = "P" if scope_of(c, a.job) == "program" else "D"
        if a.replace:
            m = re.match(r"^([DdPp]?)(\d+)$", str(a.replace).strip())
            if not m or (m.group(1) and m.group(1).upper() != p):
                raise Usage(f"--replace {a.replace}: {a.job} numbers its decisions {p}<n>")
            a.replace = int(m.group(2))
            old = c.execute("SELECT * FROM decisions WHERE job=? AND n=?", (a.job, a.replace)).fetchone()
            if not old:
                raise Usage(f"no {p}{a.replace} in {a.job}")
            new_text = old["text"] != a.text
            if not new_text and a.by in (None, old["by"]):
                print(f"{p}{a.replace} unchanged")
                return
            core.event(c, a.job, f"{p}{a.replace}", "decision-replaced", f"was: {old['text']} | by {old['by']} {old['date']}")
            c.execute("UPDATE decisions SET text=?, by=?, date=? WHERE job=? AND n=?",
                      (a.text, a.by or post.ORCHESTRATOR, now(), a.job, a.replace))
            n = a.replace
        else:
            same = c.execute("SELECT n, by FROM decisions WHERE job=? AND text=?", (a.job, a.text)).fetchone()
            if same:
                print(f"{p}{same['n']} (already recorded by {same['by']})")
                return
            n = (c.execute("SELECT MAX(n) FROM decisions WHERE job=?", (a.job,)).fetchone()[0] or 0) + 1
            c.execute("INSERT INTO decisions VALUES(?,?,?,?,?)", (a.job, n, a.text, a.by or post.ORCHESTRATOR, now()))
            core.event(c, a.job, f"{p}{n}", "decision", a.text)
        c.commit()
    if not a.replace:
        print(f"{p}{n}")
    elif new_text:
        print(f"{p}{n} (replaced; ork uses {a.job} {p}{n} lists what to cancel)")
    else:
        print(f"{p}{n} now by {a.by}")


def cmd_note(a):
    with core.locked():
        c = schema.db()
        scope_of(c, a.job)
        if a.kind == "pitfall" or a.kind == "context":
            same = c.execute("SELECT id FROM notes WHERE job=? AND kind=? AND text=? AND state='open'",
                             (a.job, a.kind, a.text)).fetchone()
            if same:
                print(f"N{same['id']} (already recorded)")
                return
        cur = c.execute("INSERT INTO notes(job, kind, text, source, state, ts) VALUES(?,?,?,?,?,?)",
                        (a.job, a.kind, a.text, a.source, "open", now()))
        core.event(c, a.job, f"N{cur.lastrowid}", a.kind, a.text)
        c.commit()
    print(f"N{cur.lastrowid}")


def cmd_note_close(a):
    with core.locked():
        c = schema.db()
        nid = int(str(a.id).lstrip("N"))
        if not c.execute("SELECT 1 FROM notes WHERE id=? AND job=?", (nid, a.job)).fetchone():
            raise Usage(f"no note N{nid} in {a.job}")
        c.execute("UPDATE notes SET state='closed' WHERE id=?", (nid,))
        core.event(c, a.job, f"N{nid}", "closed", a.reason or "")
        c.commit()
    print(f"N{nid} closed")


def cmd_program_new(a):
    with core.locked():
        c = schema.db()
        if c.execute("SELECT 1 FROM programs WHERE id=?", (a.id,)).fetchone():
            raise Usage(f"program {a.id} exists")
        if c.execute("SELECT 1 FROM jobs WHERE id=?", (a.id,)).fetchone():
            raise Usage(f"{a.id} is a job; pick another program id")
        c.execute("INSERT INTO programs VALUES(?,?,?)", (a.id, a.title, now()))
        core.event(c, a.id, a.id, "program", a.title)
        c.commit()
    print(f"{a.id} | decisions here are P<n> and bind every job you put in it (ork plan-set <job> --program {a.id})")


def cmd_program_show(a):
    c = schema.db()
    p = c.execute("SELECT * FROM programs WHERE id=?", (a.id,)).fetchone()
    if not p:
        raise Usage(f"no program {a.id}")
    out = [f"# {p['title']}  (program {p['id']})", "", "## Decisions"]
    out += [f"- P{d['n']} {d['text']} | by: {d['by']} | {d['date']}"
            for d in c.execute("SELECT * FROM decisions WHERE job=? ORDER BY n", (a.id,))] or ["- none"]
    notes = c.execute("SELECT * FROM notes WHERE job=? AND state='open' ORDER BY id", (a.id,)).fetchall()
    if notes:
        out += ["", "## Notes"] + [f"- N{n['id']} {n['kind']}: {n['text']}" for n in notes]
    out += ["", "## Jobs (in order)"]
    for j in c.execute("SELECT * FROM jobs WHERE program=? ORDER BY created", (a.id,)):
        merged, total = merge_count(c, j["id"])
        out.append(f"- {j['id']} | {j['state']} | {merged}/{total} merged | after: {j['after_jobs'] or 'none'}")
    print("\n".join(out))


def args_program_new(s):
    x = s.add_parser("program-new", help="a program: decisions and notes that bind several jobs")
    x.add_argument("id"); x.add_argument("--title", required=True); x.set_defaults(f=cmd_program_new)


def args_program_show(s):
    x = s.add_parser("program-show", help="a program's decisions, notes and jobs")
    x.add_argument("id"); x.set_defaults(f=cmd_program_show)


def args_decide(s):
    x = s.add_parser("decide", help="record a decision in a job (D<n>) or a program (P<n>); --replace <n> changes one")
    x.add_argument("job"); x.add_argument("text")
    x.add_argument("--by", help=f"user: the user said it (default: {post.ORCHESTRATOR})")
    x.add_argument("--replace", help="D<n> (job) or P<n> (program), or just n"); x.set_defaults(f=cmd_decide)


def args_note(s):
    x = s.add_parser("note", help="ruled-out, followup, question, context or pitfall (job or program)")
    x.add_argument("job"); x.add_argument("kind", choices=NOTE_KINDS); x.add_argument("text")
    x.add_argument("--source"); x.set_defaults(f=cmd_note)


def args_note_close(s):
    x = s.add_parser("note-close", help="close a note (answered question, done follow-up)")
    x.add_argument("job"); x.add_argument("id"); x.add_argument("--reason"); x.set_defaults(f=cmd_note_close)
