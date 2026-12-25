"""Ork watchdog and ork handoff."""
import os
import shlex
import sys

from ..state import core, schema
from ..attempt.tree import merge_count
from .runs import current_run, run_end, run_over
from .tasks import OPEN_STATES, ready_tasks
from ..state.core import Failed, SKILL_DIR, limit, minutes_between, now, sh, tail


PROTOCOL = "orkestra-v4"
WAKE_LIMIT_S = 21600


def stall_report(c, stale):
    """(lines, stalled) for the current run: end time, minutes since the last ork event, open
    attempts that have not moved for a long time."""
    run = current_run(c)
    if not run:
        return ["no active run"], False
    lines, stalled = [f"run {run['id']} · {run['mode']} · until {run['until'] or 'queue done'}"], False
    t = now()
    if run_over(run):
        stalled = True
        lines.append(f"PAST END: the run ended at {run_end(run)}; dispatch nothing new, close what can close, "
                     "write the brief (ork run-end)")
    last = c.execute("SELECT MAX(ts) FROM events WHERE kind != 'watchdog-wake'").fetchone()[0] or run["started"]
    idle = minutes_between(max(last, run["started"]), t)
    opened = c.execute(f"SELECT * FROM attempts WHERE state IN ({','.join('?' * len(OPEN_STATES))}) ORDER BY updated",
                       tuple(OPEN_STATES)).fetchall()
    ready = sum(len(ready_tasks(c, j["id"])) for j in c.execute("SELECT id FROM jobs WHERE state IN ('next','open')"))
    if idle >= stale:
        stalled = True
        lines.append(f"STALLED: no ork event for {idle} min (limit {stale}); {len(opened)} open attempts, "
                     f"{ready} tasks ready")
    for at in opened:
        age = minutes_between(at["updated"], t)
        if age >= 4 * stale:
            lines.append(f"stuck? {at['id']} {at['state']} for {age} min (thread {at['thread'] or '-'})")
    return lines, stalled


def cmd_watchdog(a):
    """Run from a timer (ork watchdog --units prints a systemd user timer). Exit 1 when the
    current run is stalled; with the profile key watchdog.wake set, run that command (once per
    stale period) with ORK_WATCHDOG_REASON in its environment, to wake the orchestrator or
    notify the user."""
    if a.units:
        me = f"{shlex.quote(sys.executable)} {shlex.quote(core.lasting_script())}"
        env = "".join(f"Environment={k}={shlex.quote(os.environ[k])}\n" for k in ("ORK_STATE", "ORK_WORKTREES")
                      if k in os.environ)
        print(f"# ~/.config/systemd/user/orkestra-watchdog.service\n[Unit]\nDescription=orkestra watchdog\n\n"
              f"[Service]\nType=oneshot\n{env}ExecStart={me} watchdog\n\n"
              f"# ~/.config/systemd/user/orkestra-watchdog.timer\n[Unit]\nDescription=orkestra watchdog every 5 min\n\n"
              f"[Timer]\nOnBootSec=5min\nOnUnitActiveSec=5min\n\n[Install]\nWantedBy=timers.target\n\n"
              "# then: systemctl --user daemon-reload && systemctl --user enable --now orkestra-watchdog.timer")
        return
    wake_cmd, woke = None, None
    with core.locked():
        c = schema.db()
        stale = a.stale or limit(c, "watchdog.stale_minutes")
        lines, stalled = stall_report(c, stale)
        wake = c.execute("SELECT value FROM config WHERE key='watchdog.wake'").fetchone()
        if stalled and wake and wake["value"].strip():
            last = c.execute("SELECT MAX(ts) FROM events WHERE kind='watchdog-wake'").fetchone()[0]
            if not last or minutes_between(last, now()) >= stale:
                wake_cmd = wake["value"]
                core.event(c, None, "watchdog", "watchdog-wake", "; ".join(lines)[:300])
                c.commit()
    if wake_cmd:
        code, out = sh(wake_cmd, check=False, env=dict(os.environ, ORK_WATCHDOG_REASON="; ".join(lines)),
                       limit=WAKE_LIMIT_S)
        woke = f"wake command exit {code}" + (f": {tail(out, 3)}" if code else "")
    print("\n".join(lines))
    if woke:
        print(woke)
    if stalled:
        raise Failed("orkestra run stalled")


def cmd_handoff(a):
    """A short, complete state block for a fresh or compacted orchestrator session: read it
    instead of trusting a summary."""
    c = schema.db()
    cfg = {r["key"]: r["value"] for r in c.execute("SELECT * FROM config")}
    out = [f"== orkestra handoff {now()} · protocol {PROTOCOL} ==",
           f"Before the next dispatch, re-read {os.path.join(SKILL_DIR, 'SKILL.md')}, "
           f"{os.path.join(SKILL_DIR, 'references', 'protocol.md')} (section 3) and "
           f"{os.path.join(SKILL_DIR, 'references', 'modes.md')}. Every worker starts with the text "
           "`ork dispatch` prints; never write a dispatch by hand."]
    prof = [f"{k}={v}" for k, v in cfg.items() if k.startswith(("model.", "limit.", "parallel", "language", "watchdog"))]
    if prof:
        out.append("profile: " + " | ".join(prof))
    run = current_run(c)
    if run:
        out.append(f"run {run['id']}: {run['mode']} since {run['started']} until {run['until'] or 'queue done'} | "
                   f"authorized: {run['authorized']} | end action: {run['end_action']} | when dry: {run['when_dry']}")
        notes = c.execute("SELECT * FROM run_notes WHERE run=? ORDER BY rowid", (run["id"],)).fetchall()
        said = [n for n in notes if n["kind"] == "user"][-10:]
        if said:
            out.append("the user said (newest last, verbatim):")
            out += [f"  {n['ts']} {n['text']}" for n in said]
        out += [f"parked: {n['text']}" for n in notes if n["kind"] == "parked"]
        out += [f"service: {n['text']}" for n in notes if n["kind"] == "service"]
    else:
        out.append("run: none (cowork)")
    jobs = c.execute("SELECT * FROM jobs WHERE state IN ('draft','next','open') ORDER BY created").fetchall()
    for pid in sorted({j["program"] for j in jobs if j["program"]}):
        out.append(f"program {pid}:")
        out += [f"  P{d['n']} {d['text']}" for d in c.execute("SELECT * FROM decisions WHERE job=? ORDER BY n", (pid,))]
    for j in jobs:
        merged, total = merge_count(c, j["id"])
        out.append(f"job {j['id']} ({j['state']}) {j['title']} | {merged}/{total} merged | base {j['base'] or '-'} | "
                   f"landing {j['landing'] or '-'}" + (f" | after {j['after_jobs']}" if j["after_jobs"] else ""))
        for d in c.execute("SELECT * FROM decisions WHERE job=? AND by LIKE 'orkestra%' ORDER BY n", (j["id"],)):
            out.append(f"  decided for the user: D{d['n']} {d['text']}")
        for q in c.execute("SELECT * FROM notes WHERE job=? AND kind='question' AND state='open'", (j["id"],)):
            out.append(f"  waiting on the user: N{q['id']} {q['text']}")
        for at in c.execute(f"SELECT * FROM attempts WHERE job=? AND state IN ({','.join('?' * len(OPEN_STATES))})"
                            " OR (job=? AND state='kept') ORDER BY n, a", (j["id"], *OPEN_STATES, j["id"])):
            out.append(f"  {at['id']} {at['state']} | thread {at['thread'] or '-'} | pr {at['pr'] or '-'}"
                       f" | {at['note'] or ''}")
        for t in ready_tasks(c, j["id"]):
            out.append(f"  ready: T{t['n']} {t['title']} ({t['model']})")
        fu = c.execute("SELECT COUNT(*) FROM notes WHERE job=? AND kind='followup' AND state='open'",
                       (j["id"],)).fetchone()[0]
        if fu:
            out.append(f"  {fu} open follow-ups (ork followups {j['id']})")
    lines, _ = stall_report(c, limit(c, "watchdog.stale_minutes"))
    out += ["watchdog: " + l for l in lines]
    print("\n".join(out))


def args_watchdog(s):
    x = s.add_parser("watchdog", help="is the current run stalled or past its end? (--units: a systemd timer)")
    x.add_argument("--stale", type=int, help="minutes (default: watchdog.stale_minutes or 15)")
    x.add_argument("--units", action="store_true"); x.set_defaults(f=cmd_watchdog)


def args_handoff(s):
    x = s.add_parser("handoff", help="compact state for a fresh or compacted orchestrator session")
    x.set_defaults(f=cmd_handoff)
