"""The end of a job: ork close, discard, followups."""
from ..attempt import tree
from ..state import core, schema
from ..attempt.clean import clean_now
from ..attempt.prepare import in_fresh_worktree, run_setup
from ..attempt.tree import record_tip
from .status import print_promises
from .tasks import OPEN_STATES
from ..state.core import Failed, Refused, Usage, get_attempt, get_job, now, repo_locks, sh, tail, task_merged


PROVEN = (("repo", "repo"), ("base", "base"), ("landing", "landing"), ("SETUP", "setup"), ("SUITE", "suite"),
          ("done check", "done_cmd"))


def cmd_discard(a):
    with repo_locks(schema.db(), a.job):
        with core.locked():
            c = schema.db()
            job = get_job(c, a.job)
            rows = c.execute("SELECT * FROM attempts WHERE job=? AND state NOT IN ('merged','cleaned')",
                             (a.job,)).fetchall()
            for at in rows:
                print(f"{'discard' if a.yes else 'would discard'} {at['id']} | {at['state']} | head {at['head']}"
                      f" | branch {at['branch']} | pr {at['pr']} | {at['wt']}")
            if not a.yes:
                print("Nothing done. Ask the user, then rerun with --yes.")
                raise Refused("discard needs --yes after the user confirmed")
            for at in rows:
                record_tip(c, job, at)
                if at["state"] != "discarded":
                    c.execute("UPDATE attempts SET state='discarded', updated=? WHERE id=?", (now(), at["id"]))
                    core.event(c, a.job, at["id"], "discarded",
                               f"head {at['head']} branch {at['branch']} pr {at['pr']}")
            c.execute("UPDATE jobs SET state='discarded', closed=? WHERE id=?", (now(), a.job))
            core.event(c, a.job, a.job, "job-discarded", a.reason or "")
            c.commit()
        for at in rows:
            print(clean_now(c, get_attempt(c, at["id"])))


def check_final(c, jid):
    """Refused while job jid has an open task, a live attempt or an open follow-up."""
    open_tasks = [t for t in c.execute("SELECT * FROM tasks WHERE job=?", (jid,)).fetchall()
                  if not task_merged(c, jid, t["n"]) and t["state"] != "cancelled"]
    if open_tasks:
        raise Refused("not final: " + ", ".join(f"T{t['n']} {t['state']}" for t in open_tasks))
    live = c.execute(f"SELECT id FROM attempts WHERE job=? AND state IN ({','.join('?' * len(OPEN_STATES))})",
                     (jid, *OPEN_STATES)).fetchall()
    if live:
        raise Refused("live attempts: " + ", ".join(r["id"] for r in live))
    fus = c.execute("SELECT id, text FROM notes WHERE job=? AND kind='followup' AND state='open' ORDER BY id",
                    (jid,)).fetchall()
    if fus:
        raise Refused(f"{len(fus)} open follow-ups; triage each before closing: ork followups {jid} --promote "
                      f"<draft job> moves them into a draft plan, ork note-close {jid} N<id> --reason '<why "
                      "not>' drops one\n" + "\n".join(f"- N{f['id']} {f['text']}" for f in fus))


def check_proven(c, job):
    """Refused when the job is not what the proof ran with, or is not final any more. job is the row from before it."""
    current = get_job(c, job["id"])
    changed = [name for name, key in PROVEN if current[key] != job[key]]
    if changed:
        raise Refused(f"{', '.join(changed)} of {job['id']} changed while the proof ran; the job stays open: "
                      f"run ork close {job['id']} again")
    check_final(c, job["id"])


def cmd_close(a):
    with repo_locks(schema.db(), a.job):
        with core.locked():
            c = schema.db()
            job = get_job(c, a.job)
            check_final(c, a.job)
        base = tree.fresh_base(job)
        results = []

        def proof(wt):
            err = run_setup(job, wt)
            if err:
                raise Failed(err)
            for name, cmd in (("SUITE", job["suite"]), ("DONE", job["done_cmd"])):
                if cmd:
                    code, out = sh(cmd, cwd=wt, check=False)
                    results.append(f"$ {cmd}\n{tail(out)}\nexit: {code}")
                    if code:
                        print("\n".join(results))
                        raise Failed(f"{name} fails on {job['base']} at {base[:12]}: the job is not done")

        in_fresh_worktree(job, base, proof, held=True)
        with core.locked():
            check_proven(c, job)
            rows = c.execute("SELECT * FROM attempts WHERE job=? AND state IN ('merged','superseded','discarded')",
                             (a.job,)).fetchall()
        cleaned = [clean_now(c, at) for at in rows]
        with core.locked():
            check_proven(c, job)
            kept = c.execute("SELECT id, state, note FROM attempts WHERE job=? AND state='kept'", (a.job,)).fetchall()
            prs = c.execute(f"SELECT a.pr FROM attempts a WHERE a.job=? AND a.pr IS NOT NULL AND {core.MERGED_ATTEMPT}",
                            (a.job,)).fetchall()
            skipped = c.execute("SELECT r.attempt, r.thread FROM reviews r JOIN attempts t ON t.id = r.attempt "
                                "WHERE t.job=? AND r.verdict='skipped' ORDER BY r.rowid", (a.job,)).fetchall()
            for t in c.execute("SELECT n FROM tasks WHERE job=?", (a.job,)).fetchall():
                if task_merged(c, a.job, t["n"]):
                    c.execute("UPDATE tasks SET state='merged' WHERE job=? AND n=?", (a.job, t["n"]))
            c.execute("UPDATE jobs SET state='done', closed=? WHERE id=?", (now(), a.job))
            core.event(c, a.job, a.job, "job-closed", f"proof {base[:12]}")
            c.commit()
    print("\n".join(results))
    print(f"Closed: {a.job} · done")
    print(f"Proof: {job['base']} at {base[:12]} | suite and done check passed")
    if prs:
        print("PRs merged: " + ", ".join(f"#{r['pr']}" for r in prs))
    print(f"Cleaned: {sum(1 for x in cleaned if x.startswith('remove'))} attempts")
    for k in kept:
        print(f"Kept for you: {k['id']} | {k['note']}")
    for r in skipped:
        print(f"Review skipped: {r['attempt']} | {r['thread']}")
    print_promises(schema.db(), job)


def cmd_followups(a):
    """List a job's open follow-ups; --promote moves them into a draft plan (created when
    missing, in the same program) and closes them here."""
    with core.locked():
        c = schema.db()
        job = get_job(c, a.job)
        fus = c.execute("SELECT * FROM notes WHERE job=? AND kind='followup' AND state='open' ORDER BY id",
                        (a.job,)).fetchall()
        if not a.promote:
            for f in fus:
                print(f"N{f['id']} {f['text']}" + (f" | source: {f['source']}" if f["source"] else ""))
            if not fus:
                print("no open follow-ups")
            return
        if not fus:
            print("no open follow-ups")
            return
        target = c.execute("SELECT * FROM jobs WHERE id=?", (a.promote,)).fetchone()
        if target and target["state"] not in ("draft", "next"):
            raise Refused(f"{a.promote} is {target['state']}; follow-ups go into a draft or next plan")
        if not target:
            if c.execute("SELECT 1 FROM programs WHERE id=?", (a.promote,)).fetchone():
                raise Usage(f"{a.promote} is a program")
            c.execute("INSERT INTO jobs(id, title, state, created, program) VALUES(?,?,?,?,?)",
                      (a.promote, a.title or f"Follow-ups from {a.job}", "draft", now(), job["program"]))
            core.event(c, a.promote, a.promote, "draft", a.title or f"Follow-ups from {a.job}")
        for f in fus:
            cur = c.execute("INSERT INTO notes(job, kind, text, source, state, ts) VALUES(?,?,?,?,?,?)",
                            (a.promote, "followup", f["text"], f"{a.job} N{f['id']}" + (f" | {f['source']}" if f["source"] else ""),
                             "open", now()))
            c.execute("UPDATE notes SET state='closed' WHERE id=?", (f["id"],))
            core.event(c, a.job, f"N{f['id']}", "closed", f"promoted to {a.promote} N{cur.lastrowid}")
        c.commit()
    print(f"{len(fus)} follow-ups moved to draft {a.promote}")


def args_discard(s):
    x = s.add_parser("discard", help="throw a job away (needs --yes after the user confirmed)")
    x.add_argument("job"); x.add_argument("--yes", action="store_true"); x.add_argument("--reason")
    x.set_defaults(f=cmd_discard)


def args_followups(s):
    x = s.add_parser("followups", help="a job's open follow-ups; --promote <job> moves them into a draft plan")
    x.add_argument("job"); x.add_argument("--promote"); x.add_argument("--title")
    x.set_defaults(f=cmd_followups)


def args_close(s):
    x = s.add_parser("close", help="final proof on the base, sweep, close the job (follow-ups triaged first)")
    x.add_argument("job"); x.set_defaults(f=cmd_close)
