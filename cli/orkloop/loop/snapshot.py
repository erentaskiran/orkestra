"""ork snapshot: what a program shows of the loops, or one loop in detail, as one line of JSON.

It reads ork.db over one read-only connection inside one read transaction and writes nothing to it. FORMAT goes up
when a key goes away or changes its meaning, not when a key is added."""
import json
import math
import os
import re
import sqlite3
import time
import urllib.parse
from datetime import date, timedelta

from . import admission, alive, notify, outcome, queue, stops, store, timeline
from .phase import STAGES
from ..claims import claims
from ..forge import gitea
from ..round import asked, collect, launch
from ..sandbox import check
from ..state import core, integrity
from ..step import steps


FORMAT = 1
GROUP = 500
BUSY_S = 5
MOST_DAYS = 3650
SPEND_DAYS = 14
ENDED = ("done", "cancelled")
HEX32 = re.compile(r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])")
MIN_SECRET = 8
HIDDEN_MARK = "[redacted]"
GITEA_ENV_WRITTEN = "~/.config/orkestra/gitea.env"
STAMP_GLOB = "[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z"


def args_snapshot(s):
    x = s.add_parser("snapshot", help="the loops, or one loop in detail, as one line of JSON; reads only")
    x.add_argument("loop", nargs="?", help="L<id>")
    x.add_argument("--days", default="1", help=f"recent holds the loops that ended in this many days (1 to {MOST_DAYS})")
    x.set_defaults(f=cmd_snapshot)


def cmd_snapshot(a):
    if not re.fullmatch(r"[0-9]{1,4}", a.days) or not 1 <= int(a.days) <= MOST_DAYS:
        raise core.Usage(f"--days takes a whole number from 1 to {MOST_DAYS}, got {a.days!r}")
    lid = None if a.loop is None else queue.loop_id(a.loop)
    path = os.path.abspath(os.path.join(core.STATE, "ork.db"))
    try:
        line = json.dumps(answer(path, lid, int(a.days)), separators=(",", ":"), allow_nan=False)
    except (core.Usage, core.Failed):
        raise
    except (sqlite3.Error, UnicodeDecodeError) as e:
        raise core.Failed(unreadable(path, e)) from None
    except Exception as e:
        raise core.Failed(f"ork snapshot could not read the loops: {type(e).__name__}: {one_line(e)}") from None
    print(line)


def one_line(e):
    return " ".join(str(e).split())


def unreadable(path, e):
    """The sentence for an ork.db that gave an error, with what to do."""
    text = one_line(e)
    if text.startswith(("no such table", "no such column")):
        return f"{path} lacks a table or column ({text}); run `ork loops` once, which adds it"
    if (type(e) is sqlite3.DatabaseError or isinstance(e, (UnicodeDecodeError, sqlite3.DataError))
            or "unsupported file format" in text or "Could not decode to UTF-8" in text):
        return f"{path} is damaged ({text}); run `ork loops` and follow its steps"
    return f"cannot read {path}: {text}"


def connect():
    """The read-only connection to STATE/ork.db; the caller begins the transaction and closes it."""
    path = os.path.abspath(os.path.join(core.STATE, "ork.db"))
    c = sqlite3.connect("file:" + urllib.parse.quote(path) + "?mode=ro", uri=True, timeout=BUSY_S,
                        isolation_level=None)
    c.row_factory = sqlite3.Row
    c.text_factory = lambda raw: raw.decode("utf-8", "replace")
    return c


def refuse_emptied(path):
    if integrity.is_empty(path) and integrity.has_daily_copy():
        raise core.Failed(f"{path} is empty although a daily copy exists; run no ork command and see section 9 of the "
                          "protocol (skills/orkestra/references/protocol.md)")


def answer(path, lid, days):
    if not os.path.lexists(path):
        raise core.Failed(f"there is no {path}; set ORK_STATE to the state folder of your loops, or make a job first "
                          "with `ork plan-new`")
    refuse_emptied(path)
    c = connect()
    try:
        c.execute("BEGIN")
        prof = profile(c)
        now = store.loop_clock()
        out = overview(c, prof, now, days) if lid is None else detail(c, now, lid)
    finally:
        c.close()
    hidden = secrets(prof)
    return hide({"format": FORMAT, "now": now, "held": held(), "paused": queue.held_all(), **out}, hidden)


def profile(c):
    return {k: str(v) for k, v in store.loop_profile(c).items() if v is not None}


def would_hide(c, *texts):
    """Whether ork snapshot would hide anything in one of the texts."""
    hidden = secrets(profile(c))
    return any(hide_text(text, hidden) != text for text in texts)


def held():
    """Why the last tick refused a start (queue.refusal), None when it refused none."""
    refused = queue.refusal()
    return None if refused is None else {"since": refused[0], "why": refused[1]}


def groups(values):
    for i in range(0, len(values), GROUP):
        yield values[i:i + GROUP]


def marks(values):
    return ",".join("?" * len(values))


def number(value):
    return value if isinstance(value, (int, float)) and math.isfinite(value) else None


def overview(c, prof, now, days):
    ends = {r[0]: r[1] for r in c.execute(
        "SELECT loop, MAX(CASE WHEN ended GLOB ? THEN ended END) FROM loop_units GROUP BY loop", (STAMP_GLOB,))}
    midnight = time.mktime((date.fromtimestamp(now) - timedelta(days=days - 1)).timetuple())
    shown = []
    for r in c.execute("SELECT id, state, updated FROM loops ORDER BY id").fetchall():
        if r["state"] not in ENDED:
            shown.append(r["id"])
            continue
        ended = store.since(r["updated"], [ends.get(r["id"])])
        if ended is not None and ended >= midnight:
            shown.append(r["id"])
    made = loops(c, shown, now)
    recent = sorted((x for x in made if x["state"] in ENDED), key=lambda x: (x["ended"] or 0, x["id"]), reverse=True)
    spent = spend(c, now)
    return {"version": version(), "health": health(c, prof, now), "limits": limits(prof), "spend": spent,
            "today_usd": spent[-1]["usd"], "loops": [x for x in made if x["state"] not in ENDED], "recent": recent,
            "claims": open_claims(c),
            "lessons": c.execute("SELECT COUNT(*) FROM memory_entries WHERE state='proposed'").fetchone()[0],
            "promises": [{"id": r["id"], "text": r["text"], "ask": r["ask"], "why": r["ask_why"]} for r in c.execute(
                "SELECT id, text, ask, ask_why FROM promises WHERE ask IS NOT NULL AND ask<>'' ORDER BY id")]}


def detail(c, now, lid):
    row = None
    if lid < 2 ** 63:
        row = c.execute("SELECT l.job, l.n, t.brief_text, i.text AS issue_text FROM loops l"
                        " LEFT JOIN tasks t ON t.job=l.job AND t.n=l.n"
                        " LEFT JOIN issue_runs i ON i.job=l.job AND i.n=l.n WHERE l.id=?", (lid,)).fetchone()
    if row is None:
        raise core.Usage(f"no loop L{lid}")
    units = []
    [loop] = loops(c, [lid], now, units)
    entries = c.execute("SELECT id, section, author, text, replaces FROM dossier WHERE loop=? ORDER BY id",
                        (lid,)).fetchall()
    replaced = {e["replaces"] for e in entries if e["replaces"]}
    return {**loop,
            "units": [{"seq": u["seq"], "kind": u["kind"], "role": u["role"], "stage": STAGES.get(u["phase"]),
                       "model": u["model"], "started": store.epoch(u["started"]), "ended": store.epoch(u["ended"]),
                       "outcome": u["outcome"], "usd": number(u["usd"]), "error": u["error"]} for u in units],
            "notes": [{"section": e["section"], "author": e["author"], "text": e["text"]}
                      for e in entries if e["id"] not in replaced],
            "request": row["issue_text"] if row["issue_text"] is not None else row["brief_text"]}


def loops(c, ids, now, keep=None):
    """The Loop objects of ids, in the order of ids; keep, when given, gets their unit rows."""
    rows, units, parked, events, newest = {}, {}, {}, {}, {}
    for group in groups(ids):
        for x in c.execute(f"SELECT loop, sha FROM loop_commits WHERE loop IN ({marks(group)}) ORDER BY rowid", group):
            newest[x["loop"]] = x["sha"]
        for r in c.execute(
                "SELECT l.id, l.job, l.n, l.phase, l.state, l.usd, l.total_rounds, l.park_reason, l.created,"
                " l.updated, t.title, i.number AS issue, a.pr, j.repo, j.landing, l.blocked_rounds, l.attempt, l.config, l.short,"
                " l.failing, l.findings"
                " FROM loops l"
                " LEFT JOIN tasks t ON t.job=l.job AND t.n=l.n"
                " LEFT JOIN issue_runs i ON i.job=l.job AND i.n=l.n"
                " LEFT JOIN attempts a ON a.id=l.attempt"
                f" LEFT JOIN jobs j ON j.id=l.job WHERE l.id IN ({marks(group)})", group):
            rows[r["id"]] = r
        for u in c.execute(
                "SELECT loop, seq, kind, role, phase, model, dir, started, ended, outcome, usd, error FROM loop_units"
                f" WHERE loop IN ({marks(group)}) ORDER BY loop, seq, id", group):
            units.setdefault(u["loop"], []).append(u)
            if keep is not None:
                keep.append(u)
        for e in c.execute(
                f"SELECT ref, kind, detail, ts FROM events WHERE kind IN ({marks(timeline.KINDS)})"
                f" AND ref IN ({marks(group)}) ORDER BY rowid", [*timeline.KINDS, *(f"L{lid}" for lid in group)]):
            events.setdefault(e["ref"], []).append(e)
            if e["kind"] == "parked":
                parked[e["ref"]] = e["detail"]
    link = linker()
    return [loop_object(c, rows[lid], units.get(lid, []), events.get(f"L{lid}", []), parked.get(f"L{lid}"), link, now,
                        newest.get(lid))
            for lid in ids]


def loop_object(c, r, units, events, parked, link, now, newest):
    ended_loop = r["state"] in ENDED
    since = store.since(r["updated"], [u["ended"] for u in units])
    opened = [u for u in units if u["ended"] is None]
    step = None
    if opened and not ended_loop:
        u = opened[-1]
        step = {"role": u["role"], "model": u["model"], "since": store.epoch(u["started"]),
                "can_end": steps.may_cut(u["kind"], u["role"])}
    issue, title = issue_of(r["issue"], r["title"])
    state = r["state"] if isinstance(r["state"], str) else ""
    repo = r["repo"] if isinstance(r["repo"], str) and r["repo"] else None
    web = link(repo, r["landing"])
    pr = r["pr"]
    out = {"id": r["id"], "job": r["job"],
           "repo": os.path.basename(os.path.normpath(repo)) if repo else r["job"],
           "title": title, "short": r["short"], "issue": issue,
           "issue_url": f"{web[0]}/issues/{issue}" if web and issue is not None else None,
           "state": r["state"], "phase": r["phase"], "stage": STAGES.get(r["phase"]),
           "stages": stage_sums(units, now), "step": step, "created": store.epoch(r["created"]),
           "started": store.epoch(units[0]["started"]) if units else None,
           "ended": since if ended_loop else None, "since": since, "usd": number(r["usd"]) or 0.0,
           "rounds": number(r["total_rounds"]) or 0,
           "wait": state[len("waiting:"):] if state.startswith("waiting:") else None,
           "pr": pr, "pr_url": f"{web[0]}/{web[1]}/{pr}" if web and pr is not None else None,
           "spans": timeline.spans(r, units, events, since if ended_loop else None)}
    failing, more = outcome.failing_of(r["failing"], newest)
    out.update(failing=failing, failing_more=more, ended_why=outcome.ended_why(r, failing, more),
               findings=outcome.findings_of(r["findings"], units))
    if not ended_loop:
        cfg = stops.frozen(r["config"])
        out["limits"] = None if cfg is None else stops.rows(r, cfg, units, out["rounds"],
                                                            number(r["blocked_rounds"]) or 0, out["usd"])
        if state == "parked":
            out["stop"] = {**stop(r["park_reason"], parked, units),
                           **stops.stop_data(c, r, cfg, units, out["limits"])}
    return out


def issue_of(stored, title):
    """(issue number or None, title): the number of issue_runs, else `#n:` at the start of the title, which the title
    then loses, else `(part of #n)` in it."""
    title = title if isinstance(title, str) else None
    if stored is not None:
        return stored, title
    start = re.match(r"#([0-9]{1,18}):\s*", title or "")
    if start:
        return int(start.group(1)), title[start.end():]
    part = re.search(r"\(part of #([0-9]{1,18})\)", title or "")
    return (int(part.group(1)) if part else None), title


def stage_sums(units, now):
    out = {}
    for u in units:
        stage = STAGES.get(u["phase"])
        if not stage:
            continue
        s = out.setdefault(stage, {"work_s": 0, "usd": 0.0, "from": None, "to": None})
        start = store.epoch(u["started"])
        end = now if u["ended"] is None else store.epoch(u["ended"])
        s["usd"] += number(u["usd"]) or 0.0
        if start is not None:
            s["from"] = start if s["from"] is None else min(s["from"], start)
        if end is not None:
            s["to"] = end if s["to"] is None else max(s["to"], end)
        if start is not None and end is not None:
            s["work_s"] += max(0, end - start)
    return out


def stop(reason, parked, units):
    text = parked if isinstance(parked, str) else ""
    if reason and text == reason:
        text = ""
    elif reason:
        text = text.removeprefix(f"{reason}: ")
    pairs = questions(units) if reason == "question" else []
    return {"reason": reason, "detail": text, "questions": [q for q, _ in pairs], "choices": [x for _, x in pairs]}


def questions(units):
    """asked.pairs of the result of the loop's last round, [] when that result is gone or unreadable."""
    rounds = [u for u in units if u["kind"] == "round"]
    if not rounds:
        return []
    try:
        result = collect.loop_json(store.loop_read(rounds[-1]["dir"], "out.json") or "") or {}
        return asked.pairs(result.get("structured_output") or {})
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return []


def linker():
    """link(repo, landing) -> (web address of origin's repository, the word of its pull requests) or None. It asks git
    once per repository and reads the Gitea file at most once."""
    origins, env = {}, []

    def origin(repo):
        if repo not in origins:
            origins[repo] = None
            if os.path.isdir(repo) and os.access(repo, os.X_OK):
                try:
                    parts = gitea.origin_parts(repo)
                except (OSError, ValueError):
                    parts = None
                if parts and parts[0] not in ("fatal", "error", "warning"):
                    origins[repo] = parts
        return origins[repo]

    def link(repo, landing):
        parts = origin(repo) if repo else None
        if not parts:
            return None
        host = parts[0]
        tail = "/".join(urllib.parse.quote(x, safe="") for x in parts[1:])
        if host == "github.com":
            return f"https://github.com/{tail}", "pull"
        if landing != "gitea":
            return None
        if not env:
            env.append(gitea_file())
        return f"{gitea_base(host, env[0])}/{tail}", "pulls"

    return link


def gitea_file():
    """gitea.gitea_env(), {} for a file that is refused or cannot be read."""
    try:
        return gitea.gitea_env()
    except (core.Refused, OSError, ValueError):
        return {}


def gitea_base(host, env):
    """The web address of the Gitea instance at host, without a user or password."""
    try:
        base = gitea.gitea_target(host, env)[0]
        u = urllib.parse.urlsplit(base)
        return f"{u.scheme}://{u.netloc.rpartition('@')[2]}{u.path.rstrip('/')}"
    except ValueError:
        return f"https://{host}"


def version():
    try:
        with open(os.path.join(core.CHECKOUT, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, ValueError):
        return None


def health(c, prof, now):
    since = runner_since(c, prof, now)
    try:
        st = check.load()
    except OSError:
        st = None
    st = st if isinstance(st, dict) else {}
    failed = st.get("failed")
    try:
        failing = bool(notify.outage(c))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        failing = False
    cmd = store.loop_live(prof, "notify.cmd").strip()
    return {"runner": since is not None, "runner_since": since or 0, "check": bool(st.get("ok")),
            "check_failed": [str(x) for x in failed] if isinstance(failed, list) else [],
            "drain": queue.draining(), "notify": "failing" if failing else "off" if cmd in ("", "unset") else "on"}


def runner_since(c, prof, now):
    """When the runner that is on started (0 when that time cannot be read), None when no runner is on."""
    event = c.execute("SELECT ts, detail FROM events WHERE kind='runner-start' ORDER BY rowid DESC LIMIT 1").fetchone()
    pid = re.search(r"\bpid ([1-9][0-9]{0,8})\b", str(event["detail"])) if event else None
    last = alive.last_tick()
    if not pid or last is None or not core.process_lives(int(pid.group(1))):
        return None
    try:
        tick_s = float(store.loop_live(prof, "loop.tick_s"))
    except ValueError:
        tick_s = 0.0
    if now - last > max(alive.MAX_TICK_S, 2 * tick_s) + alive.MARK_EVERY_S:
        return None
    return store.epoch(event["ts"]) or 0


def limit_value(text):
    """A limit as a number; None for "none", "unset" and what is no number."""
    try:
        value = float(text)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return int(value) if value.is_integer() else value


def limits(prof):
    keys = {"parallel": "loop.parallel", "heavy": "loop.max_heavy", "daily_usd": "budget.daily_usd"}
    out = {name: limit_value(store.loop_live(prof, key)) for name, key in keys.items()}
    for name in ("min_mem_gb", "min_disk_gb"):
        out[name] = limit_value(admission.effective(prof, f"admission.{name}"))
    return out


def spend(c, now):
    today = date.fromtimestamp(now)
    days = [(today - timedelta(days=back)).isoformat() for back in reversed(range(SPEND_DAYS))]
    found = {r["day"]: number(r["usd"]) for r in c.execute("SELECT day, usd FROM spend WHERE day>=? AND day<=?",
                                                           (days[0], days[-1]))}
    return [{"day": day, "usd": found.get(day) or 0} for day in days]


def open_claims(c):
    rows = c.execute("SELECT id, kind, state, title, body, evidence, loop, ts FROM claims WHERE"
                     " (kind='issue' AND state='confirmed-pending') OR (kind='task' AND state='proposed')"
                     " ORDER BY id DESC")
    return [{"id": r["id"], "kind": r["kind"], "state": r["state"], "title": r["title"], "body": r["body"],
             "evidence": r["evidence"], "loop": r["loop"], "at": store.epoch(r["ts"])} for r in rows]


def secrets(prof):
    """The strings that no answer may hold, the longest first: notify.cmd, the paths of the two token files and their
    tokens. A file that is missing or refused gives no token."""
    found = set()
    cmd = store.loop_live(prof, "notify.cmd")
    if len(cmd) >= MIN_SECRET:
        found.update((cmd, cmd.strip(), " ".join(cmd.split())))
    token_file = store.loop_live(prof, "loop.auth_token_file")
    home = os.path.expanduser("~").rstrip("/")
    for written in (token_file, os.environ.get("ORK_GITEA_ENV", GITEA_ENV_WRITTEN), core.GITEA_ENV):
        if written in ("", "unset"):
            continue
        full = os.path.expanduser(written)
        found.update((written, full))
        if home and full.startswith(home + os.sep):
            found.add("~" + full[len(home):])
    tokens = [gitea_file().get("GITEA_TOKEN")]
    try:
        tokens.append(launch.loop_auth_token({"loop.auth_token_file": token_file}))
    except (core.Refused, OSError, ValueError):
        pass
    found.update(t for t in tokens if t and len(t) >= MIN_SECRET)
    return sorted((s for s in found if s), key=len, reverse=True)


def hide_text(text, hidden):
    for secret in hidden:
        text = text.replace(secret, HIDDEN_MARK)
    return claims.hide_tokens(HEX32.sub(HIDDEN_MARK, text))


def hide(value, hidden):
    """value with every string in it passed through hide_text: the one place that hides secrets."""
    if isinstance(value, str):
        return hide_text(value, hidden)
    if isinstance(value, bytes):
        return hide_text(value.decode("utf-8", "replace"), hidden)
    if isinstance(value, dict):
        return {k: hide(v, hidden) for k, v in value.items()}
    if isinstance(value, list):
        return [hide(v, hidden) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value
