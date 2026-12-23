"""What a loop looks like from outside (ork loops, ork loop show) and its paths; what a notification says and why one waits."""
import json
import os
import re
import signal
import subprocess
import tempfile
import time

from . import admission, queue, store, systemd
from ..round import collect, dirs, launch
from ..state import core, schema
from ..round.dossier import memory_paths


def args_loop_show(ls):
    y = ls.add_parser("show", help="a loop and its units (sessions, config dirs, outcomes)")
    y.add_argument("loop", help="L<id>"); y.add_argument("--json", action="store_true")
    y.set_defaults(f=cmd_loop_show)


def args_loops(s):
    x = s.add_parser("loops", help="every loop: phase, state, rounds, models, elapsed, spend, last event")
    x.add_argument("--json", action="store_true"); x.set_defaults(f=cmd_loops)


MEMORY_DEFAULT_ROOT = "~/.local/share/orkestra/memory"


def unmanaged_claude(c):
    """O1: `claude` processes outside the admission slice (ORK_PROC_ROOT stands in for /proc in tests)."""
    proc = os.environ.get("ORK_PROC_ROOT", "/proc")
    row = c.execute("SELECT value FROM config WHERE key='admission.slice'").fetchone()
    slice_ = row["value"] if row else "ork.slice"
    n = 0
    for pid in os.listdir(proc) if os.path.isdir(proc) else ():
        if not pid.isdigit():
            continue
        try:
            with open(os.path.join(proc, pid, "comm")) as f:
                comm = f.read().strip()
            with open(os.path.join(proc, pid, "cgroup")) as f:
                cgroup = f.read()
        except OSError:
            continue
        if comm == "claude" and f"/{slice_}/" not in cgroup:
            n += 1
    return n


def spend_day(t):
    """The spend table's day (design §2): the local date of epoch t."""
    return time.strftime("%Y-%m-%d", time.localtime(t))


def budget_today(c):
    """admission.budget_state of today's spend row against the live budget.daily_* keys (B1)."""
    today = spend_day(store.loop_clock())
    rows = [dict(r) for r in c.execute("SELECT day, usd, tokens FROM spend WHERE day=?", (today,))]
    return dict(admission.budget_state(rows, today, store.loop_profile(c)), day=today)


def loop_summary(c, loop):
    """One loop of `ork loops --json` (design §12); `ork loop show --json` adds to it."""
    lid = loop["id"]
    cfg = queue.frozen(loop)
    ev = c.execute("SELECT ts, kind FROM events WHERE ref=? ORDER BY rowid DESC LIMIT 1", (f"L{lid}",)).fetchone()
    end = time.mktime(time.strptime(loop["updated"], "%Y-%m-%d %H:%M")) if loop["state"] in ("done", "cancelled") \
        else time.time()
    baseline = c.execute("SELECT 1 FROM baseline WHERE loop=?", (lid,)).fetchone() is not None
    flags = [] if cfg is None else (["mutation:off"] if cfg["loop.mutation.cmd"] in ("", "unset") else []) + \
        ([] if store.loop_tdd(cfg, baseline) else ["tdd:off"])
    if loop["state"] == "waiting:admission":
        flags.append("waiting:admission")
    waits = queue.start_waits(c, loop["job"], loop["n"]) if loop["state"] == "queued" else None
    if waits:
        flags.append(f"waiting:{waits}")
    if loop["state"] == "queued" and budget_today(c)["hit"]:
        flags.append("budget-stop")
    refusal = queue.refusal() if loop["state"] in ("queued", "waiting:admission") else None
    if loop["state"] == "queued" and refusal:
        flags.append("waiting:admission")
    if refusal and refusal[1]:
        flags.append(f"({refusal[1]})")
    if loop["heavy_since"]:
        flags.append(f"heavy-wait {max(0, store.loop_clock() - store.loop_epoch(loop['heavy_since'])) // 60} min")
    return {"id": lid, "job": loop["job"], "n": loop["n"], "phase": loop["phase"], "state": loop["state"],
            "total_rounds": loop["total_rounds"] or 0, "blocked_rounds": loop["blocked_rounds"] or 0,
            "models": {r: cfg[f"loop.{r}.model"] for r in sorted(set(launch.LOOP_PHASE_ROLE.values()))} if cfg else {},
            "started": loop["created"],
            "elapsed_s": max(0.0, end - time.mktime(time.strptime(loop["created"], "%Y-%m-%d %H:%M"))),
            "usd": loop["usd"] or 0.0, "tokens": loop["tokens"] or 0, "flags": flags,
            "last_event": {"ts": ev["ts"], "kind": ev["kind"]}}


def project_name(c, job):
    """The memory project of a job (M1): its repo's directory name, else the job id."""
    repo = core.get_job(c, job)["repo"]
    return (os.path.basename(os.path.normpath(repo)) if repo else job), repo


def project_paths(cfg, name, repo):
    """M1: dossier.memory_paths of project name with cfg's memory.root and memory.project.<repo name or path>."""
    mapping = {name: v for k, v in cfg.items() if k.startswith("memory.project.") and v not in ("", "unset")
               and k[len("memory.project."):] in (name, repo)}
    root = cfg.get("memory.root", "unset")
    return memory_paths(name, memory_root=None if root in ("", "unset") else root, mapping=mapping,
                        default_root=MEMORY_DEFAULT_ROOT if dirs.state_is_default()
                        else os.path.join(os.path.abspath(core.STATE), "memory"))


ARCHIVED = "dossier archived to "


def dossier_path(c, loop, done=None):
    """M1, M2: <project memory dir>/ork/tasks/<job> T<n> <title>.md, and under ork/archive/ as
    <job> T<n> L<id> <title>.md once the loop's phase is done (done=False gives the tasks/ path regardless). A loop
    that already has a "distilled" event keeps the path that event names."""
    paths = project_paths(queue.frozen(loop) or {}, *project_name(c, loop["job"]))
    title = c.execute("SELECT title FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()["title"]
    done = loop["phase"] == "done" if done is None else done
    if not done:
        return os.path.join(paths["tasks_dir"], f"{loop['job']} T{loop['n']} {title}.md".replace("/", "-"))
    row = c.execute("SELECT detail FROM events WHERE kind='distilled' AND ref=? ORDER BY rowid LIMIT 1",
                    (f"L{loop['id']}",)).fetchone()
    if row and row["detail"].startswith(ARCHIVED):
        return row["detail"][len(ARCHIVED):]
    return os.path.join(paths["archive"], f"{loop['job']} T{loop['n']} L{loop['id']} {title}.md".replace("/", "-"))


def merge_why(c, lid):
    """What the loop's last land or trial step says it waits for: the last line of its detail, or ""."""
    last = c.execute("SELECT dir FROM loop_units WHERE loop=? AND kind='step' AND role IN ('land', 'trial') AND"
                     " ended IS NOT NULL ORDER BY seq DESC LIMIT 1", (lid,)).fetchone()
    verdict = collect.loop_json(store.loop_read(last["dir"], "out.json") or "") if last else None
    return core.tail(str((verdict or {}).get("detail") or ""), 1)


def park_why(text):
    """A parked event's `<reason>: <detail>` for a person's eyes. WHY_CHARS limits the detail alone, as when it was stored."""
    reason, sep, detail = (text or "").partition(": ")
    return f"{reason}: {store.why_line(detail)}" if sep else store.why_line(reason)


def why_lines(c, loop):
    """What keeps a loop that is parked or waits for its merge, as the lines of `ork loop show`: the reason with its
    detail, as the last parked event has it. For a loop that ended without its lessons, why (the lessons-lost event)."""
    lid = loop["id"]
    if loop["state"] == "done":
        lost = c.execute("SELECT detail FROM events WHERE ref=? AND kind='lessons-lost'", (f"L{lid}",)).fetchone()
        return [f"  merged, but its lessons are lost: {park_why(lost['detail'])}"] if lost else []
    if loop["state"] == "parked":
        last = c.execute("SELECT detail FROM events WHERE ref=? AND kind='parked' ORDER BY rowid DESC LIMIT 1", (f"L{lid}",)).fetchone()
        why = park_why(last["detail"]) if last else ""
        return [f"  parked: {why}"] if why and why != loop["park_reason"] else []
    why = store.why_line(merge_why(c, lid)) if loop["state"] == "waiting:merge" else ""
    return [f"  waits: {why}"] if why else []


SHOWN_CHARS, JOINT_CHARS, OUTPUT_CHARS = 300, 3000, 200


def tries(r):
    """What the payload of notify row r says about its tries. `why` is there once notify.cmd failed for it."""
    return json.loads(r["payload"] or "{}").get("tries") or {}


def noted(r, new):
    """The payload of notify row r with new in its tries."""
    return json.dumps(dict(json.loads(r["payload"] or "{}"), tries=dict(tries(r), **new)))


def message(r):
    p = json.loads(r["payload"] or "{}")
    return p.get("text") or p.get("reason", "")


def notify_call(left, failures, broken):
    """The rows of the next call of notify.cmd: all that wait after a failure, else a single one. After a failed joint call
    (broken counts them) the row that was last alone the longest ago goes by itself, so a refused one holds back none. When
    that works, one of the others is refused: they go once more together, without the one refused most often or last."""
    waited = [r for r in left if "why" in tries(r)]
    if broken and waited:
        waited.remove(max(waited, key=lambda r: (tries(r).get("refused", 0), tries(r).get("alone", 0))))
    if len(waited) > 1 and not failures and broken < 2:
        return waited
    return [min(left, key=lambda r: (tries(r).get("alone", 0), r["id"]))]


def notify_text(rows):
    """What one call says: the text of a single row; of more, the oldest first, and in the last line how many are left out."""
    if len(rows) == 1:
        return message(rows[0])
    out, shown = f"{len(rows)} notifications waited while notify.cmd failed:", 0
    for r in sorted(rows, key=lambda r: r["id"]):
        line = f"\n{r['ts']} {message(r)[:SHOWN_CHARS]}"
        if len(out) + len(line) > JOINT_CHARS - 50:
            break
        out, shown = out + line, shown + 1
    return out + (f"\nnot shown: {len(rows) - shown}" if shown < len(rows) else "")


def hide_command(cmd, out):
    """The last line of notify.cmd's output without the command, its lines and its long words: one can be a token."""
    line = core.tail(out, 1)
    words = re.findall(r"[^\s'\"]{16,}", cmd) + re.findall(r"[\w.~:+%@-]{16,}", cmd)
    lines = [x.strip() for x in cmd.splitlines() if len(x.strip()) >= 8]
    for part in sorted({cmd, *words, *lines}, key=len, reverse=True):
        line = line.replace(part, "[command]")
    return store.why_line(line)[:OUTPUT_CHARS]


def notify_run(cmd, text, limit):
    """Run notify.cmd: (why it failed or None, whether it reached limit). Then it is ended with the processes of its session.
    Its output goes to a file, because a child that goes on would hold a pipe open."""
    with tempfile.TemporaryFile() as f:
        try:
            p = subprocess.Popen(["sh", "-c", cmd], stdin=subprocess.DEVNULL, stdout=f, stderr=f, start_new_session=True,
                                 env=dict(os.environ, ORK_NOTIFY_REASON=text))
            rc = p.wait(limit)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            return f"notify.cmd was ended at its time limit of {limit} s", True
        except (OSError, ValueError) as e:
            return f"notify.cmd did not start: {type(e).__name__}", False
        f.seek(0)
        return f"notify.cmd exit {rc}; {hide_command(cmd, f.read().decode(errors='replace'))}" if rc else None, False


def outage(c):
    """The line that notifications do not work, while one waits after a failure of notify.cmd, else None."""
    rows = c.execute("SELECT payload FROM outbox WHERE kind='notify' AND state='pending'").fetchall()
    found = [t for t in map(tries, rows) if "why" in t]
    if not found or store.loop_live(store.loop_profile(c), "notify.cmd").strip() in ("", "unset"):
        return None
    since = time.strftime(SHOW_TIME, time.localtime(store.loop_epoch(min(t["since"] for t in found))))
    why = max(found, key=lambda t: t["at"])["why"]
    return f"notifications do not work: {len(found)} waiting since {since}; last failure: {why}"


def cmd_loops(a):
    c = schema.db()
    rows = c.execute("SELECT * FROM loops ORDER BY id").fetchall()
    loops = [loop_summary(c, r) for r in rows]
    out = {"unmanaged_claude": unmanaged_claude(c), "loops": loops, "notifications": outage(c)}
    if a.json:
        print(json.dumps(out, indent=1))
        return
    for x, row in zip(loops, rows):
        flags = f"  [{' '.join(x['flags'])}]" if x["flags"] else ""
        park = f" ({row['park_reason']})" if row["state"] == "parked" else ""
        print(f"L{x['id']} {x['job']} T{x['n']}  {x['phase']}/{x['state']}{park}  rounds {x['total_rounds']} "
              f"(blocked {x['blocked_rounds']})  {x['models'].get('green')}/{x['models'].get('review')}  "
              f"{int(x['elapsed_s'] // 60)} min  ${x['usd']:.2f}  {x['tokens']} tokens  last "
              f"{x['last_event']['kind']} {x['last_event']['ts']}{flags}")
    if not loops:
        print("no loops")
    print(f"unmanaged claude processes: {out['unmanaged_claude']}")
    if out["notifications"]:
        print(out["notifications"])


SHOW_TIME = "%Y-%m-%d %H:%M"


def job_lines(c, loop, config):
    """The suite and setup lines of `ork loop show` (#368): the values the loop has and, while it is not done or
    cancelled, the job's where they differ."""
    job, lines = store.job_values(core.get_job(c, loop["job"])), []
    for key, name in store.JOB_KEYS.items():
        line = f"  {name.lower()} "
        if not store.job_stored(config):
            lines.append(line + "not stored, read from the job")
            continue
        value, new = config[key]["value"], job[key]["value"]
        line += repr(value) if value else "-"
        if new != value and loop["state"] not in ("done", "cancelled"):
            line += f"  (the job has {new!r}: {store.take_command(loop)})"
        lines.append(line)
    return lines


def cmd_loop_show(a):
    c = schema.db()
    loop = queue.get_loop(c, a.loop)
    lid = loop["id"]
    units = [{"seq": u["seq"], "kind": u["kind"], "role": u["role"], "model": u["model"], "session": u["session"],
              "config_dir": os.path.join(store.loop_sess(), f"L{lid}", f"u{u['seq']}") if u["kind"] == "round" else None,
              "outcome": u["outcome"], "usd": u["usd"], "tokens": u["tokens"], "peak_bytes": u["peak_bytes"],
              "started": u["started"], "ended": u["ended"], "compacted": u["compacted"] or 0,
              "runner_build": u["runner_build"]}
             for u in c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq", (lid,))]
    claim_rounds, tries = [], {}
    for u in c.execute("SELECT u.* FROM loop_units u JOIN claims cl ON cl.id=u.seq WHERE u.loop IS NULL AND"
                       " u.role='claim_verify' AND cl.loop=? ORDER BY u.id", (lid,)):
        tries[u["seq"]] = tries.get(u["seq"], 0) + 1
        claim_rounds.append({"claim": u["seq"], "try": tries[u["seq"]], "model": u["model"], "session": u["session"],
                             "config_dir": os.path.join(store.loop_sess(), f"L{lid}", f"claim{u['seq']}-{tries[u['seq']]}"),
                             "outcome": u["outcome"], "usd": u["usd"], "tokens": u["tokens"],
                             "peak_bytes": u["peak_bytes"], "started": u["started"], "ended": u["ended"],
                             "compacted": u["compacted"] or 0})
    claims = [{k: r[k] for k in ("id", "kind", "target", "title", "body", "evidence", "state", "verdict", "ref",
                                 "task_n", "ts")} for r in c.execute("SELECT * FROM claims WHERE loop=? ORDER BY id",
                                                                     (lid,))]
    out = dict(loop_summary(c, loop), units=units, claim_rounds=claim_rounds, dossier_path=dossier_path(c, loop),
               claims=claims, config=queue.frozen(loop, levels=True) or {})
    if a.json:
        print(json.dumps(out, indent=1))
        return
    park = f" ({loop['park_reason']})" if loop["park_reason"] else ""
    flags = f"  [{' '.join(out['flags'])}]" if out["flags"] else ""
    print(f"L{lid} {out['job']} T{out['n']}  {out['phase']}/{out['state']}{park}  rounds {out['total_rounds']} "
          f"(blocked {out['blocked_rounds']})  ${out['usd']:.2f}  {out['tokens']} tokens  started {out['started']}  "
          f"updated {loop['updated']}{flags}\n  dossier {out['dossier_path']}")
    for line in why_lines(c, loop) + job_lines(c, loop, out["config"]):
        print(line)
    def local(ts):
        return time.strftime(SHOW_TIME, time.localtime(store.loop_epoch(ts))) if ts else "-"
    if loop["heavy_since"]:
        print(f"  waits for a place since {local(loop['heavy_since'])}")
    dirs_by_seq = dict(c.execute("SELECT seq, dir FROM loop_units WHERE loop=?", (lid,)).fetchall())
    for u in units:
        head = f"  u{u['seq']} {u['kind']} {u['role']}"
        if u["kind"] == "round":
            head += f" {u['model']}"
        head += f" {u['outcome'] or 'running'}"
        if u["kind"] == "round":
            head += f"  session {u['session']}"
        print(f"{head}  {local(u['started'])} -> {local(u['ended'])}  build {u['runner_build'] or '-'}")
        if u["kind"] == "round":
            print(f"      config dir {u['config_dir']}")
        for line in systemd.memory_kills(dirs_by_seq[u["seq"]]):
            print(f"      {line}")
    for r in claim_rounds:
        print(f"  claim{r['claim']}-{r['try']} claim_verify {r['model']} {r['outcome'] or 'running'}  session "
              f"{r['session']}  {local(r['started'])} -> {local(r['ended'])}\n      config dir {r['config_dir']}")
