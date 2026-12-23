"""The outbox and its post steps: dossier, memory, notifications (ork loop say, event, ork memory).

ork loop: the outbox and its post steps (design §2 outbox, §9, §15; requirements M1-M4, M6, M7, M9, O4, Q5),
and the `ork loop say|event` and `ork memory list|accept|reject` commands.

Every dossier write is a `dossier` row plus an outbox `render` row; a memory-file change is a `memory_entries`
change plus a `render` row for its project; a notification is a `notify` row. Files are written only by post
steps. The runner starts a post step whenever an outbox row is due (next_at passed) and no post step is open,
exempt from admission, loop.parallel and max_starts_per_tick (Q5). A post step belongs to no loop: its
loop_units row has loop NULL (kind step, role post, its own seq) and runs as `ORK loop step L0 post --unit <seq>`
in orksteps.slice like any step, so the per-loop code (steps.step_due, collect.loop_collect, loop_start_next)
never sees it. The step renders the due rows, sends the due notifications, then runs memory.sync_cmd once for
everything rendered so far, holding flock on STATE/sync.lock: syncs never overlap, and writes made while one
runs are synced by the next post step (M9).

An attempt is counted when a row is handed to a post step (attempts + 1, next_at = now + 1, 2, 4, 8 min), so a
step that dies or is killed still backs off. A failed row (in the step, or left pending by a step whose unit
ended without rc 0) is retried at its next_at; after the 5th attempt it is failed, with one outbox-failed
notification (for a sync row: memory.sync_cmd failed 5 times in a row). A step that systemd never started is no
attempt (never_started, #541): its rows wait, with a try at least every UNSTARTED_S, until systemd starts units.
A notify row waits while notify.cmd fails, without an end (retry_s). It is failed only after 5 steps that died with
it, or 5 failures of its own since a later message was sent. Its payload's `tries` has both numbers and why it waits."""
import fcntl
import hmac
import json
import os
import re
import subprocess

from . import listing, queue, store
from ..round import collect as collect_mod
from ..state import core, schema
from ..step import steps
from .admission import step_peak
from ..round.dossier import SECTIONS, entry_line, note_allowed, render_dossier, update_memory_file, write_render
from ..state.config import LOOP_KEYS
from ..state.core import Refused, Usage


def args_loop_say(ls):
    y = ls.add_parser("say", help="add a note to a loop's dossier")
    y.add_argument("loop", help="L<id>"); y.add_argument("text")
    y.add_argument("--by", choices=NOTE_AUTHORS, default=ORCHESTRATOR,
                   help=f"user: the user said it (default: {ORCHESTRATOR})")
    y.set_defaults(f=cmd_loop_say)


def args_loop_event(ls):
    y = ls.add_parser("event", help="a round's hook reports an event (PreCompact: compacted); needs its token")
    y.add_argument("unit", help="the round's unit name, ork-L<id>-u<seq>")
    y.add_argument("kind", choices=["compacted"])
    y.add_argument("--token", required=True); y.set_defaults(f=cmd_loop_event)


def args_memory_list(ms):
    y = ms.add_parser("list", help="every memory entry with its state"); y.add_argument("--project")
    y.set_defaults(f=cmd_memory_list)


def args_memory_accept(ms):
    y = ms.add_parser("accept", help="accept proposed entries")
    y.add_argument("ids", nargs="+", type=int); y.set_defaults(f=cmd_memory_accept)


def args_memory_reject(ms):
    y = ms.add_parser("reject", help="reject proposed entries, or take accepted ones back")
    y.add_argument("ids", nargs="+", type=int); y.set_defaults(f=cmd_memory_reject)


MAX_ATTEMPTS = 5
NOTIFY_S = 60
UNSTARTED_S = 1800
RESULT_HOOKS = []
OUTBOX_KINDS = {}
OUTBOX_FAILED = {}
MEMORY_FILES = ("lessons", "reviewer")
USER_SECTION = "Decisions"
USER = "user"
ORCHESTRATOR = "orkestra"
NOTE_AUTHORS = (USER, ORCHESTRATOR)
_FOOTER = re.compile(r"> \(entry \d+(; [^)]*)?\)")


def clock():
    return store.loop_ts(store.loop_clock())


def profile_cfg(c):
    """The profile's loop and memory keys (post steps belong to no loop): key -> value, defaults filled in."""
    prof = store.loop_profile(c)
    cfg = {k: prof.get(k, row[0]) for k, row in LOOP_KEYS.items() if "<" not in k}
    cfg.update({k: v for k, v in prof.items() if k.startswith("memory.project.")})
    return cfg


def outbox_add(c, kind, loop, payload):
    """A pending outbox row, due now (the caller commits)."""
    return c.execute("INSERT INTO outbox(kind, loop, payload, state, attempts, next_at, ts)"
                     " VALUES(?,?,?,'pending',0,?,?)", (kind, loop, json.dumps(payload), clock(), core.now())).lastrowid


def dossier_add(c, lid, section, author, text, *, unit=None, replaces=None, external=0, payload=None, once=False):
    """M3: append an entry to loop L<id>'s dossier and queue its render (the caller commits). The render row
    carries payload (default {"what": "dossier"}); with once, none is added while one for the loop is pending."""
    if section not in SECTIONS:
        raise Usage(f"unknown dossier section {section!r}")
    eid = c.execute("INSERT INTO dossier(loop, section, author, text, replaces, unit, external, ts)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (lid, section, author, text, replaces, unit, external, core.now())).lastrowid
    render_row(c, lid, payload or {"what": "dossier"}, once)
    return eid


def render_row(c, lid, payload, once=False):
    """A render outbox row for loop L<id>; with once, none when one for the loop is already pending."""
    if once and c.execute("SELECT 1 FROM outbox WHERE loop=? AND kind='render' AND state='pending'",
                          (lid,)).fetchone():
        return
    outbox_add(c, "render", lid, payload)


def record_results(c, lid, rounds):
    """Write what the rounds just collected as ok carry (design §9, M3, M7): their notes[] to the dossier (only
    the sections note_allowed gives the role, as `<role>@<model>` entries of the unit), what RESULT_HOOKS take
    (claims[], design §10), and a distill round's lessons[] and reviewer_patterns[] as memory entries, proposed
    (memory.auto_accept=on: lessons accepted)."""
    for u in rounds:
        r = collect_mod.loop_json(store.loop_read(u["dir"], "out.json") or "") or {}
        out = r.get("structured_output") if isinstance(r.get("structured_output"), dict) else {}
        for n in out.get("notes") or ():
            if isinstance(n, dict) and note_allowed(u["role"], n.get("section")) and str(n.get("text") or "").strip():
                dossier_add(c, lid, n["section"], f"{u['role']}@{u['model']}", n["text"], unit=u["id"])
        for hook in RESULT_HOOKS:
            hook(c, lid, u, out)
        if u["role"] != "distill":
            continue
        loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        project = listing.project_name(c, loop["job"])[0]
        auto = profile_cfg(c)["memory.auto_accept"] == "on"
        n = 0
        waiting = 0
        for file, key in (("lessons", "lessons"), ("reviewer", "reviewer_patterns")):
            for text in out.get(key) or ():
                state = "accepted" if auto and file == "lessons" else "proposed"
                c.execute("INSERT INTO memory_entries(project, file, loop, text, state, ts) VALUES(?,?,?,?,?,?)",
                          (project, file, lid, text, state, core.now()))
                n += 1
                waiting += state == "proposed"
        if n:
            core.event(c, loop["job"], f"L{lid}", "memory-proposed", f"u{u['seq']}: {n} entries for {project}")
            outbox_add(c, "render", None, {"what": "memory", "project": project})
        if waiting:
            outbox_add(c, "notify", lid, {
                "loop": lid, "reason": "memory-proposed",
                "text": f"L{lid} {loop['job']} T{loop['n']}: {waiting} memory entries proposed for {project}"
                        " (ork memory list)"})


def collect_recording(collect):
    """collect(c, lid, prof) followed, in the same transaction, by record_results for the rounds it collected
    as ok."""
    def run(c, lid, prof):
        open_ = [r["id"] for r in c.execute("SELECT id FROM loop_units WHERE loop=? AND kind='round'"
                                            " AND outcome IS NULL", (lid,))]
        collect(c, lid, prof)
        record_results(c, lid, [u for u in (c.execute("SELECT * FROM loop_units WHERE id=?", (i,)).fetchone()
                                            for i in open_) if u["outcome"] == "ok"])
    return run


def post_open(c):
    return c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND role='post' AND outcome IS NULL").fetchall()


def retry_s(kind, n):
    """The seconds from attempt n to the next: 1, 2, 4, 8, 16 min; for a notify row then 30 min, and a day from 150 on."""
    return 60 * 2 ** (n - 1) if kind != "notify" or n <= 5 else 1800 if n < 150 else 86400


def claim(c, ids):
    """Count an attempt on each row and set its next try now (design §2: retry_s after this one)."""
    t = store.loop_clock()
    for i in ids:
        kind, n = c.execute("SELECT kind, COALESCE(attempts, 0) + 1 FROM outbox WHERE id=?", (i,)).fetchone()
        c.execute("UPDATE outbox SET attempts=?, next_at=? WHERE id=?", (n, store.loop_ts(t + retry_s(kind, n)), i))


def post_start(c, prof, closed=False, restored=None):
    """Design §15: start a post step when an outbox row is due and none is open. Run under core.locked(); it
    commits before the launch, as steps.step_launch does. With the runner gate closed only due notify rows are
    handed over and the step runs no sync rows; with restored (queue.restored) too, and only rows after that id."""
    if post_open(c):
        return
    closed = closed or restored is not None
    only = " AND kind='notify'" if closed else ""
    due = [r["id"] for r in c.execute(f"SELECT id FROM outbox WHERE state='pending' AND next_at<=? AND id>?{only}"
                                      " ORDER BY id", (clock(), restored or 0))]
    if due:
        post_launch(c, due, closed)


def post_launch(c, due, closed=False):
    """Start a post step for the outbox rows due. It may have none (resume.probe): its end still shows that systemd starts
    units."""
    cfg = profile_cfg(c)
    seq = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM loop_units WHERE loop IS NULL AND role='post'"
                    ).fetchone()[0]

    def record(D, unit):
        with open(os.path.join(D, "rows.json"), "w") as f:
            json.dump(due, f)
        if closed:
            open(os.path.join(D, "gate_closed"), "w").close()
        claim(c, due)
        c.execute("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started, runner_build)"
                  " VALUES(NULL,?,'step','post',?,?,?,?)", (seq, unit, D, clock(), core.runner_build()))
        core.event(c, None, "post", "unit-start", f"u{seq} step post: outbox {', '.join(map(str, due)) or '-'}")
        c.commit()
    steps.unit_launch(cfg, 0, seq, "post", record)


def notify_counted(c, r, detail, count="dead"):
    """row_failed for a notify row, whose `dead` steps count apart from how often it was `refused`."""
    n = listing.tries(r).get(count, 0) + 1
    c.execute("UPDATE outbox SET payload=? WHERE id=?", (listing.noted(r, {count: n}), r["id"]))
    row_failed(c, r, detail, n)


def row_failed(c, r, detail, n=None):
    """A failed attempt on outbox row r (its next_at was set when it was claimed); the 5th (n, else its attempts) fails the
    row with one notification and runs the row kind's OUTBOX_FAILED hook (in the caller's transaction). A sync failure is
    a sync-failed event."""
    if r["kind"] == "sync":
        core.event(c, None, "outbox", "sync-failed", f"attempt {r['attempts']}: {core.tail(detail, 3)}")
    if (n or r["attempts"] or 0) < MAX_ATTEMPTS:
        return
    c.execute("UPDATE outbox SET state='failed' WHERE id=?", (r["id"],))
    if r["kind"] in OUTBOX_FAILED:
        OUTBOX_FAILED[r["kind"]](c, r, detail)
    if r["kind"] == "sync":
        prev = c.execute("SELECT state FROM outbox WHERE kind='sync' AND id<? ORDER BY id DESC LIMIT 1",
                         (r["id"],)).fetchone()
        if prev is not None and prev["state"] == "failed":
            return
        reason = f"memory.sync_cmd failed {MAX_ATTEMPTS} times in a row: {core.tail(detail, 3)}"
    elif json.loads(r["payload"] or "{}").get("outbox_failed"):
        return
    else:
        text = f"\nIts text: {listing.message(r)[:listing.SHOWN_CHARS]}" if r["kind"] == "notify" else ""
        reason = f"outbox-failed: row {r['id']} ({r['kind']}) failed {MAX_ATTEMPTS} times: {core.tail(detail, 3)}{text}"
    outbox_add(c, "notify", r["loop"], {"reason": reason, "outbox_failed": r["id"]})


def never_started(D, outcome):
    """Whether the command of a collected unit never ran: the wrapper opens D/out.json before it starts the command."""
    return outcome == "lost" and not os.path.exists(os.path.join(D, "out.json"))


def give_back(c, u, ids):
    """Take back the attempt that claim counted on the rows of post step u, which never started. Their next try is 1, 2,
    4, ... min after u's start, at most UNSTARTED_S, by the number of post steps lost in a row."""
    lost = c.execute("SELECT COUNT(*) FROM loop_units WHERE loop IS NULL AND role='post' AND outcome='lost' AND id>"
                     "(SELECT COALESCE(MAX(id), 0) FROM loop_units WHERE loop IS NULL AND role='post'"
                     " AND outcome<>'lost')").fetchone()[0]
    at = store.loop_ts(store.loop_epoch(u["started"]) + min(UNSTARTED_S, 60 * 2 ** min(lost - 1, 10)))
    for i in ids:
        c.execute("UPDATE outbox SET attempts=attempts-1, next_at=? WHERE id=? AND state='pending'", (at, i))


def post_collect(c, prof):
    """Collect the open post step (design §15), as after.step_collect_unit does for a loop's step. A step that
    did not end with rc 0 fails each row it was handed and did not finish, unless it never started (give_back)."""
    for u in post_open(c):
        D, rc = u["dir"], (store.loop_read(u["dir"], "rc") or "").strip()
        if not rc:
            gone = collect_mod.loop_unit_gone(u, prof)
            if gone is None:
                continue
            outcome, err = gone
        else:
            outcome, err = steps.unit_outcome(D, rc, False)
        c.execute("UPDATE loop_units SET outcome=?, ended=?, peak_bytes=?, error=? WHERE id=?",
                  (outcome, clock(), step_peak(D) or None, err, u["id"]))
        kind = {"lost": "unit-lost", "timeout": "timeout"}.get(outcome, "unit-end")
        core.event(c, None, "post", kind, f"u{u['seq']} step post {outcome}" + (f": {err}" if err else ""))
        if outcome == "ok":
            continue
        handed = json.loads(store.loop_read(D, "rows.json") or "[]")
        if never_started(D, outcome):
            give_back(c, u, handed)
            continue
        handled = set((store.loop_read(D, "handled") or "").split())
        for i in handed:
            r = c.execute("SELECT * FROM outbox WHERE id=?", (i,)).fetchone()
            if r is not None and r["state"] == "pending" and str(i) not in handled:
                (notify_counted if r["kind"] == "notify" else row_failed)(c, r, f"post step u{u['seq']} {outcome}: {err}")


def _handled(u, ids):
    with open(os.path.join(u["dir"], "handled"), "a") as f:
        f.write("".join(f"{i}\n" for i in ids))


def _finish(c, u, rows, err=None, after=None):
    """Mark rows done (or count err against each) in one short transaction; after(c) runs in it too."""
    with core.locked():
        for r in rows:
            r = c.execute("SELECT * FROM outbox WHERE id=?", (r["id"],)).fetchone()
            if err is None:
                c.execute("UPDATE outbox SET state='done' WHERE id=?", (r["id"],))
            else:
                row_failed(c, r, err)
        if after is not None:
            after(c)
        c.commit()
    _handled(u, [r["id"] for r in rows])


def _archive_dossier(c, loop, src, dst):
    """M7: a done loop's dossier moves from tasks/ to ork/archive/ with its renders row (so the move is not read as
    a hand edit); the "distilled" event is written once per loop, and a loop that has one moves nothing again."""
    lid = loop["id"]
    if c.execute("SELECT 1 FROM events WHERE kind='distilled' AND ref=?", (f"L{lid}",)).fetchone():
        return
    if os.path.exists(src):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.replace(src, dst)
        with core.locked():
            row = c.execute("SELECT hash FROM renders WHERE path=?", (src,)).fetchone()
            if row:
                c.execute("INSERT OR REPLACE INTO renders(path, hash, ts) VALUES(?,?,?)",
                          (dst, row["hash"], core.now()))
                c.execute("DELETE FROM renders WHERE path=?", (src,))
            c.commit()
    with core.locked():
        core.event(c, loop["job"], f"L{lid}", "distilled", f"{listing.ARCHIVED}{dst}")
        c.commit()


def render_loop(c, lid):
    """Render loop L<id>'s dossier (§9, M2-M4): rows -> text, hash check against the last render, atomic write,
    renders updated. A hand edit is kept as .edited-<ts>.md and its added lines become an external user entry
    (no prompt includes it until `ork loop say` repeats it), then the file is rendered again."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop is None:
        return f"L{lid}: no such loop"
    path = listing.dossier_path(c, loop)
    if loop["phase"] == "done":
        _archive_dossier(c, loop, listing.dossier_path(c, loop, done=False), path)
    title = c.execute("SELECT title FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()["title"]
    meta = {"id": lid, "job": loop["job"], "n": loop["n"], "title": title, "phase": loop["phase"],
            "state": loop["state"], "total_rounds": loop["total_rounds"] or 0,
            "blocked_rounds": loop["blocked_rounds"] or 0, "usd": loop["usd"] or 0.0, "updated": loop["updated"]}

    def text():
        rows = c.execute("SELECT d.*, u.seq AS seq FROM dossier d LEFT JOIN loop_units u ON u.id=d.unit"
                         " WHERE d.loop=? ORDER BY d.id", (lid,))
        return render_dossier(meta, [dict(r) for r in rows])
    last = c.execute("SELECT hash FROM renders WHERE path=?", (path,)).fetchone()
    new = text()
    res = write_render(path, new, last and last["hash"])
    if res["edited_copy"]:
        ours = set(new.splitlines())
        added = [ln for ln in res["external_text"].splitlines()
                 if ln.strip() and ln not in ours and not ln.startswith("State: ") and not _FOOTER.fullmatch(ln)]
        note = (f"hand edit kept as {os.path.basename(res['edited_copy'])}:\n"
                + ("\n".join(added) if added else "(no added lines)"))
        with core.locked():
            c.execute("INSERT INTO dossier(loop, section, author, text, external, ts) VALUES(?,?,'user',?,1,?)",
                      (lid, USER_SECTION, note, core.now()))
            core.event(c, loop["job"], f"L{lid}", "render-conflict", f"{path} kept as {res['edited_copy']}")
            c.commit()
        res = write_render(path, text(), res["hash"])
    with core.locked():
        c.execute("INSERT OR REPLACE INTO renders(path, hash, ts) VALUES(?,?,?)", (path, res["hash"], core.now()))
        core.event(c, loop["job"], f"L{lid}", "render", path)
        c.commit()
    return path


def render_memory(c, project, cfg):
    """M7: rewrite the ## Proposed and ## Accepted sections of the project's lessons.md and reviewer.md from
    memory_entries (`[L<loop>] <text>` per entry). Over memory.max_lines the files show the newest entries of each
    section plus a not-shown line; no entry changes state and nothing is archived."""
    rows = c.execute("SELECT * FROM memory_entries WHERE project=? AND state IN ('proposed', 'accepted')"
                     " ORDER BY id", (project,)).fetchall()
    owner = c.execute("SELECT l.job FROM memory_entries m JOIN loops l ON l.id=m.loop WHERE m.project=?"
                      " ORDER BY m.id DESC LIMIT 1", (project,)).fetchone()
    repo = core.get_job(c, owner["job"])["repo"] if owner else None
    paths = listing.project_paths(cfg, project, repo)
    for name in MEMORY_FILES:
        mine = {s: [entry_line(r["loop"], r["text"])[2:] for r in rows if r["file"] == name and r["state"] == s]
                for s in ("proposed", "accepted")}
        update_memory_file(paths[name], mine["proposed"], mine["accepted"],
                           max_lines=int(cfg["memory.max_lines"]), lock_path=paths["lock"])
    return paths["dir"]


def sync_request(c, handed):
    """M9: one pending sync row; a write while one is pending (failed and backing off) makes it due now, unless
    it was handed to this step (it runs here anyway, and keeps the next try its claim set)."""
    r = c.execute("SELECT id FROM outbox WHERE kind='sync' AND state='pending' ORDER BY id LIMIT 1").fetchone()
    if r:
        if r["id"] not in handed:
            c.execute("UPDATE outbox SET next_at=? WHERE id=?", (clock(), r["id"]))
    else:
        outbox_add(c, "sync", None, {})


def run_shell(cmd):
    p = subprocess.run(["sh", "-c", cmd], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
    return p.returncode, (p.stdout + p.stderr)


def notify_again(c, last):
    """Notify row last went out: all that wait after a failure are due now, and the failures of an older one count from now on."""
    for r in c.execute("SELECT * FROM outbox WHERE kind='notify' AND state='pending'").fetchall():
        t, at = listing.tries(r), clock() if "why" in listing.tries(r) else r["next_at"]
        new = {"refused": t.get("refused", 0)} if r["id"] < last else {}
        c.execute("UPDATE outbox SET payload=?, next_at=? WHERE id=?", (listing.noted(r, new), at, r["id"]))


def notify_failed(c, u, rows, why, tried=True):
    """Note why the notify rows wait. tried: a call with them failed; only a row that was alone in it can be the reason."""
    with core.locked():
        for i in [r["id"] for r in rows]:
            r = c.execute("SELECT * FROM outbox WHERE id=?", (i,)).fetchone()
            new = {"why": why, "at": clock(), "since": listing.tries(r).get("since") or clock()}
            new.update({"alone": u["seq"]} if tried and len(rows) == 1 else {})
            at = store.loop_ts(store.loop_clock() + retry_s("notify", r["attempts"])) if tried else r["next_at"]
            c.execute("UPDATE outbox SET payload=?, next_at=? WHERE id=?", (listing.noted(r, new), at, i))
            if "alone" in new and "refused" in listing.tries(r):
                notify_counted(c, dict(r, payload=listing.noted(r, new)), why, "refused")
        c.commit()
    _handled(u, [r["id"] for r in rows])


def send_notifications(c, u, rows, cmd):
    """Send the notify rows, call by call (listing.notify_call). Two failures in a row, or one at the time limit, end it."""
    left, failures, broken, why, late, done = list(rows), 0, 0, None, False, []
    while left and failures < 2 and not late:
        call = listing.notify_call(left, failures, broken)
        why, late = listing.notify_run(cmd, listing.notify_text(call), NOTIFY_S)
        done.append(f"notify {', '.join(str(r['id']) for r in call)}" + (f" failed: {why}" if why else ""))
        if why:
            notify_failed(c, u, call, why)
        else:
            _finish(c, u, call, after=lambda c, last=max(r["id"] for r in call): notify_again(c, last))
        failures = failures + 1 if why else 0
        broken += bool(why) and len(call) > 1
        left = [r for r in left if r not in call or why and len(call) > 1]
    notify_failed(c, u, left, why, tried=False)
    return done


def step_post(c, ctx):
    """The post step: render the rows it was handed (one render per dossier or project), run the OUTBOX_KINDS
    rows (forge calls), send notifications, then run memory.sync_cmd once under flock on STATE/sync.lock. Each row
    is done, or failed per row_failed."""
    u, cfg = ctx["unit"], ctx["cfg"]
    sync_cmd = cfg["memory.sync_cmd"].strip()
    sync_cmd = "" if sync_cmd == "unset" else sync_cmd
    rows = [r for r in (c.execute("SELECT * FROM outbox WHERE id=?", (i,)).fetchone()
                        for i in json.loads(store.loop_read(u["dir"], "rows.json") or "[]"))
            if r is not None and r["state"] == "pending"]
    targets = {}
    for r in rows:
        if r["kind"] == "render":
            p = json.loads(r["payload"] or "{}")
            key = ("memory", p.get("project")) if p.get("what") == "memory" else ("dossier", r["loop"])
            targets.setdefault(key, []).append(r)
    handed = {r["id"] for r in rows if r["kind"] == "sync"}
    done = []
    for (what, ref), rs in targets.items():
        try:
            done.append(render_memory(c, ref, cfg) if what == "memory" else render_loop(c, ref))
        except Exception as e:
            _finish(c, u, rs, err=f"{type(e).__name__}: {e}")
            continue
        _finish(c, u, rs, after=(lambda c: sync_request(c, handed)) if sync_cmd else None)
    for r in (r for r in rows if r["kind"] in OUTBOX_KINDS):
        try:
            detail, after = OUTBOX_KINDS[r["kind"]](c, r)
        except Exception as e:
            _finish(c, u, [r], err=f"{type(e).__name__}: {e}")
            done.append(f"{r['kind']} {r['id']} failed: {core.tail(str(e), 3)}")
            continue
        _finish(c, u, [r], after=after)
        done.append(detail)
    notify_cmd = cfg["notify.cmd"].strip()
    notes = [r for r in rows if r["kind"] == "notify"]
    if notify_cmd in ("", "unset"):
        _finish(c, u, notes)
    else:
        done += send_notifications(c, u, notes, notify_cmd)
    with core.locked():
        syncs = [] if store.loop_read(u["dir"], "gate_closed") is not None else [
            r for r in c.execute("SELECT * FROM outbox WHERE kind='sync' AND state='pending' ORDER BY id")
            if r["id"] in handed or r["next_at"] <= clock()]
        claim(c, [r["id"] for r in syncs if r["id"] not in handed])
        c.commit()
    if syncs:
        with open(os.path.join(u["dir"], "rows.json"), "w") as f:
            json.dump(sorted({r["id"] for r in rows} | {r["id"] for r in syncs}), f)
        if not sync_cmd:
            _finish(c, u, syncs)
        else:
            with open(os.path.join(core.STATE, "sync.lock"), "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    rc, out = None, "another sync holds STATE/sync.lock"
                else:
                    rc, out = run_shell(sync_cmd)
            err = None if rc == 0 else (out if rc is None else f"memory.sync_cmd exit {rc}; {core.tail(out, 3)}")
            _finish(c, u, syncs, err=err)
            done.append("sync" + ("" if rc == 0 else " failed"))
    return {"event": "pass", "detail": "; ".join(map(str, done)) or "nothing due"}


def cmd_loop_say(a):
    """O4: a note in the loop's dossier (non-external) by a.by, the user or the orchestrator, for the next round
    whose role takes such notes."""
    text = a.text.strip()
    if not text:
        raise Usage("ork loop say needs a non-empty note")
    with core.locked():
        c = schema.db()
        loop = queue.get_loop(c, a.loop)
        eid = dossier_add(c, loop["id"], USER_SECTION, a.by, text)
        c.commit()
    print(f"L{loop['id']} note {eid}")


def cmd_loop_event(a):
    """M6, S2: the round's PreCompact hook reports a compaction; only that round's own token is accepted."""
    with core.locked():
        c = schema.db()
        u = c.execute("SELECT * FROM loop_units WHERE unit=? AND kind='round'", (a.unit,)).fetchone()
        if u is None or not hmac.compare_digest((u["token"] or "").encode(), a.token.encode()):
            raise Refused(f"no round {a.unit} with that token")
        claim_round = u["loop"] is None and u["role"] == "claim_verify"
        lid = u["loop"]
        if claim_round:
            cl = c.execute("SELECT loop FROM claims WHERE id=?", (u["seq"],)).fetchone()
            if cl is None:
                raise Refused(f"no claim {u['seq']} for round {a.unit}")
            lid = cl["loop"]
        c.execute("UPDATE loop_units SET compacted=1 WHERE id=?", (u["id"],))
        job = c.execute("SELECT job FROM loops WHERE id=?", (lid,)).fetchone()["job"]
        what = f"claim{u['seq']} claim_verify" if claim_round else f"u{u['seq']} {u['role']}"
        core.event(c, job, f"L{lid}", "compacted", what)
        c.commit()
    print(f"L{lid} {what.split()[0]} compacted")


def cmd_memory_list(a):
    c = schema.db()
    q, args = "SELECT * FROM memory_entries", ()
    if a.project:
        q, args = q + " WHERE project=?", (a.project,)
    rows = c.execute(q + " ORDER BY id", args).fetchall()
    for r in rows:
        print(f"{r['id']} {r['project']} {r['file']} L{r['loop']} {r['state']}: {' '.join(str(r['text']).split())}")
    if not rows:
        print("no memory entries")


def memory_move(a, state):
    """M7: move proposed entries to accepted or rejected, or accepted ones to rejected (all or none), and queue their
    projects' renders. A rejected entry stays rejected."""
    with core.locked():
        c = schema.db()
        rows = []
        for i in a.ids:
            r = c.execute("SELECT * FROM memory_entries WHERE id=?", (i,)).fetchone()
            if r is None:
                raise Usage(f"no memory entry {i}")
            if r["state"] != "proposed" and (r["state"], state) != ("accepted", "rejected"):
                raise Refused(f"memory entry {i} is {r['state']}; only a proposed entry is accepted, and only a proposed "
                              "or accepted one is rejected")
            rows.append(r)
        for r in rows:
            c.execute("UPDATE memory_entries SET state=? WHERE id=?", (state, r["id"]))
            if "accepted" in (state, r["state"]):
                job = c.execute("SELECT job FROM loops WHERE id=?", (r["loop"],)).fetchone()
                core.event(c, job and job["job"], f"L{r['loop']}", f"memory-{state}",
                           f"{r['id']} {r['project']} {r['file']}")
        for p in sorted({r["project"] for r in rows}):
            outbox_add(c, "render", None, {"what": "memory", "project": p})
        c.commit()
    print(f"{state}: {', '.join(str(r['id']) for r in rows)}")


def cmd_memory_accept(a):
    memory_move(a, "accepted")


def cmd_memory_reject(a):
    memory_move(a, "rejected")
