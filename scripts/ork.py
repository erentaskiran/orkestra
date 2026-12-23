#!/usr/bin/env python3
"""ork: orkestra's state and git tool.

Orkestra (the main agent) starts workers and talks with the user. Everything else
that is mechanical lives here: jobs, tasks, attempts (one per worker run),
worktrees, verification, the review round limit, landing (PR or local merge),
cleanup and reconciliation, and the plans themselves (goal, decisions, notes,
tasks) and mode runs. One SQLite file on this machine is the only source.

Not tied to any agent harness: ork never starts a worker. It makes the
worktree, orkestra starts a worker in it however it likes, and records the
worker's thread id with `ork attempt-set`.

Environment (for tests and other machines):
  ORK_STATE      state dir   (default ~/.local/state/orkestra)
  ORK_WORKTREES  worktrees   (default ~/.local/share/orkestra/worktrees)
  ORK_BRIEFS     briefs      (default ~/.local/share/orkestra/briefs, or ORK_STATE/briefs when ORK_STATE
                 is set; ork writes every brief here from the database, so a reboot or a lost /tmp
                 loses nothing)
  ORK_NOW        "YYYY-MM-DD HH:MM" to pretend the clock says that (tests)
  ORK_GH         gh binary   (default gh)
  ORK_GITEA_ENV  Gitea token file (default ~/.config/orkestra/gitea.env; KEY=VALUE lines
                 GITEA_URL, GITEA_USER, GITEA_TOKEN; read only when mode 0600 and yours;
                 optional GITEA_IGNORE_CHECKS and GITEA_REVIEWERS, comma lists, both
                 empty by default)
  ORK_POLL_SECONDS  sleep between polls of `ork pr --wait` (default 30)

Exit codes: 0 ok, 1 check failed (the output says why), 2 bad usage or state,
3 refused by a rule (round limit, unsafe delete, ...), 65 ork.db is damaged
(`ork loop runner`; its unit is not restarted).
"""
import argparse
import contextlib
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shlex
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import http.client
import urllib.error
import urllib.parse
import urllib.request

if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from orkloop import claimflow, core, flow, landing, proof, queue, runner, spec, units
from orkloop.config import (LOOP_KEYS, check_value, cmd_loop_config, expected_checks, loop_config, loop_key,
                            loop_sets, not_posted)
from orkloop.guards import match_globs
from orkloop.impact import brief_changes, pinned_tests
from orkloop.core import Failed, Refused, Usage
from orkloop.steps import STEP_KINDS, cmd_loop_step
from orkloop.phase import LOOP_PARK_ANYWHERE, LOOP_PHASES, PHASE_EDGES, loop_transition
from orkloop.prompt import (LOOP_NOTE_SECTIONS, build_prompt, load_schema, loop_brief_check, role_text,
                            schema_errors, validate_result)
from orkloop.runner import cmd_loop_runner, cmd_loop_show, cmd_loop_start, loop_tick
from orkloop.units import ORK_BASH_DENY, classify_round, loop_start_next
from orkloop.queue import (cmd_loop_cancel, cmd_loop_drain, cmd_loop_enqueue, cmd_loop_pause,
                           cmd_loop_resume, cmd_loops)
from orkloop.post import (NOTE_AUTHORS, ORCHESTRATOR, cmd_loop_event, cmd_loop_say, cmd_memory_accept,
                          cmd_memory_list, cmd_memory_reject, cmd_step)

STATE = os.path.expanduser(os.environ.get("ORK_STATE", "~/.local/state/orkestra"))
WT_ROOT = os.path.expanduser(os.environ.get("ORK_WORKTREES", "~/.local/share/orkestra/worktrees"))
BRIEFS = os.path.expanduser(os.environ.get("ORK_BRIEFS") or (os.path.join(STATE, "briefs") if "ORK_STATE" in os.environ
                                                               else "~/.local/share/orkestra/briefs"))
SKILL_DIR = core.SKILL_DIR
PROTOCOL = "orkestra-v4"
TIME = "%Y-%m-%d %H:%M"
GH = os.environ.get("ORK_GH", "gh")
GITEA_ENV = os.path.expanduser(os.environ.get("ORK_GITEA_ENV", "~/.config/orkestra/gitea.env"))

FLOW = {
    "planned": {"live", "failed"},
    "live": {"verified", "failed", "superseded", "discarded", "kept", "merged"},
    "verified": {"approved", "review_block", "kept", "failed", "superseded", "discarded", "verified", "live", "merged"},
    "review_block": {"verified", "failed", "superseded", "discarded", "kept", "merged"},
    "approved": {"pr_open", "merged", "failed", "kept", "discarded", "verified", "superseded", "live"},
    "pr_open": {"merged", "failed", "kept", "discarded", "pr_open", "superseded", "live"},
    "merged": {"cleaned"},
    "failed": {"superseded", "discarded", "kept", "cleaned"},
    "kept": {"superseded", "discarded", "verified", "cleaned"},
    "superseded": {"cleaned", "kept"},
    "discarded": {"cleaned", "kept"},
    "cleaned": set(),
}
OPEN_STATES = {"planned", "live", "verified", "review_block", "approved", "pr_open"}
VERIFY_STATES = ("live", "review_block", "verified", "kept", "approved")
OWNED_STATES = {"planned": "attempt-new", "live": "attempt-new", "verified": "verify",
                "review_block": "review", "approved": "review", "pr_open": "land",
                "merged": "land or reconcile", "superseded": "attempt-new", "cleaned": "clean"}
LIMIT_DEFAULTS = {"limit.collapse_lines": 40, "limit.fix_lines": 10, "watchdog.stale_minutes": 15}
MERGE_PROOF_LIMIT_S = 1800


def now():
    return os.environ.get("ORK_NOW") or time.strftime(TIME)


def minutes_between(a, b):
    """Whole minutes from timestamp a to timestamp b (both TIME strings)."""
    return int((time.mktime(time.strptime(b, TIME)) - time.mktime(time.strptime(a, TIME))) // 60)


def sh(cmd, cwd=None, check=True, env=None):
    """Run a command (list or shell string). Returns (code, stdout+stderr)."""
    p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if check and p.returncode != 0:
        shown = cmd if isinstance(cmd, str) else " ".join(shlex.quote(c) for c in cmd)
        raise Failed(f"command failed ({p.returncode}): {shown}\n{tail(p.stdout)}")
    return p.returncode, p.stdout


def git(repo, *args, check=True):
    return sh(["git", "-C", repo, *args], check=check)[1].strip()


def tail(text, n=15):
    return "\n".join(text.rstrip().splitlines()[-n:])


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "job"


def lock_name(key="state"):
    return "ork.lock" if key == "state" else "repo-" + re.sub(r"[^A-Za-z0-9]+", "_", key)[-80:] + ".lock"


@contextlib.contextmanager
def locked(key="state"):
    """"state" guards short database updates; a repo path guards git changes in that
    repo (worktrees, merges, pushes, cleanup). Lock order: a repo lock before the state lock,
    never a repo lock while the state lock is held. Most long checks (ACCEPT, suite) run unlocked;
    cmd_land and cmd_close hold locks across them."""
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, lock_name(key)), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def repo_locks(c, job=None):
    """Hold the repo lock of every job's repo (or of job `job` only), sorted by lock file name, one per
    lock file. Lock order: take this before the state lock, never a repo lock while the state lock is held."""
    sql = "SELECT DISTINCT repo FROM jobs WHERE repo IS NOT NULL"
    rows = c.execute(sql + " AND id=?", (job,)) if job is not None else c.execute(sql)
    names = {}
    for r in rows.fetchall():
        names.setdefault(lock_name(r[0]), r[0])
    with contextlib.ExitStack() as stack:
        for name in sorted(names):
            stack.enter_context(locked(names[name]))
        yield


def db():
    os.makedirs(STATE, exist_ok=True)
    c = sqlite3.connect(os.path.join(STATE, "ork.db"), timeout=60)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
    CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, title TEXT, state TEXT, repo TEXT, base TEXT,
      landing TEXT, suite TEXT, done_cmd TEXT, done_cond TEXT, goal TEXT, cause TEXT, change TEXT,
      created TEXT, closed TEXT, setup TEXT);
    CREATE TABLE IF NOT EXISTS decisions(job TEXT, n INTEGER, text TEXT, by TEXT, date TEXT,
      PRIMARY KEY(job, n));
    CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, job TEXT, kind TEXT, text TEXT, source TEXT,
      state TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, mode TEXT, started TEXT, until TEXT,
      end_action TEXT, when_dry TEXT, authorized TEXT, ended TEXT, brief TEXT);
    CREATE TABLE IF NOT EXISTS run_notes(run INTEGER, kind TEXT, text TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS tasks(job TEXT, n INTEGER, title TEXT, role TEXT, model TEXT,
      after TEXT, accept TEXT, brief TEXT, state TEXT, uses TEXT, brief_text TEXT, PRIMARY KEY(job, n));
    CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, job TEXT, n INTEGER, a INTEGER,
      role TEXT, thread TEXT, wt TEXT, branch TEXT, base_sha TEXT, head TEXT, pr INTEGER,
      parent_tree TEXT, state TEXT, note TEXT, created TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS reviews(attempt TEXT, round INTEGER, verdict TEXT, blockers INTEGER,
      followups INTEGER, dismissed INTEGER, thread TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS events(ts TEXT, job TEXT, ref TEXT, kind TEXT, detail TEXT);
    CREATE TABLE IF NOT EXISTS programs(id TEXT PRIMARY KEY, title TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS dispatches(id INTEGER PRIMARY KEY, attempt TEXT, role TEXT, round INTEGER,
      head TEXT, hash TEXT, path TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS checks(job TEXT, n INTEGER, kind TEXT, key TEXT, ok INTEGER, detail TEXT,
      ts TEXT);
    CREATE TABLE IF NOT EXISTS loops(id INTEGER PRIMARY KEY, job TEXT, n INTEGER, attempt TEXT, phase TEXT,
      state TEXT, seq INTEGER, blocked_rounds INTEGER, total_rounds INTEGER, usd REAL, tokens INTEGER,
      depth INTEGER, config TEXT, red_head TEXT, verified_head TEXT, open_blockers TEXT,
      judged_at_max INTEGER DEFAULT 0, created TEXT, updated TEXT, park_reason TEXT, wait_since TEXT,
      wait_kind TEXT, backoff_s INTEGER, merge_probe TEXT);
    CREATE TABLE IF NOT EXISTS loop_units(id INTEGER PRIMARY KEY, loop INTEGER, seq INTEGER, kind TEXT,
      role TEXT, phase TEXT, model TEXT, session TEXT, unit TEXT, dir TEXT, token TEXT, started TEXT,
      ended TEXT, outcome TEXT, usd REAL, tokens INTEGER, peak_bytes INTEGER, compacted INTEGER DEFAULT 0,
      retry_of INTEGER, error TEXT);
    CREATE TABLE IF NOT EXISTS loop_commits(loop INTEGER, unit INTEGER, sha TEXT PRIMARY KEY, role TEXT);
    CREATE TABLE IF NOT EXISTS dossier(id INTEGER PRIMARY KEY, loop INTEGER, section TEXT, author TEXT,
      text TEXT, replaces INTEGER, unit INTEGER, external INTEGER DEFAULT 0, ts TEXT);
    CREATE TABLE IF NOT EXISTS claims(id INTEGER PRIMARY KEY, loop INTEGER, kind TEXT, target TEXT,
      title TEXT, body TEXT, evidence TEXT, state TEXT, verdict TEXT, ref TEXT, task_n INTEGER, ts TEXT);
    CREATE TABLE IF NOT EXISTS memory_entries(id INTEGER PRIMARY KEY, project TEXT, file TEXT, loop INTEGER,
      text TEXT, state TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS hidden(loop INTEGER, path TEXT, sha TEXT, test_ids TEXT,
      PRIMARY KEY(loop, path));
    CREATE TABLE IF NOT EXISTS baseline(loop INTEGER PRIMARY KEY, base TEXT, test_ids TEXT, failing TEXT,
      count INTEGER);
    CREATE TABLE IF NOT EXISTS loop_queue(job TEXT, n INTEGER, prio INTEGER, ts TEXT, PRIMARY KEY(job, n));
    CREATE TABLE IF NOT EXISTS renders(path TEXT PRIMARY KEY, hash TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY, kind TEXT, loop INTEGER, payload TEXT,
      state TEXT, attempts INTEGER DEFAULT 0, next_at TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS spend(day TEXT PRIMARY KEY, usd REAL, tokens INTEGER);
    CREATE TABLE IF NOT EXISTS specs(id TEXT PRIMARY KEY, repo TEXT NOT NULL, title TEXT NOT NULL, doc TEXT,
      created TEXT);
    CREATE TABLE IF NOT EXISTS promises(id TEXT PRIMARY KEY, spec TEXT NOT NULL REFERENCES specs(id),
      n INTEGER NOT NULL, text TEXT NOT NULL, why TEXT,
      state TEXT NOT NULL CHECK(state IN ('new','active','accepted','dropped')), state_why TEXT,
      ask TEXT CHECK(ask IN ('add','drop','accept')), ask_why TEXT, replaces TEXT);
    CREATE TABLE IF NOT EXISTS task_promises(job TEXT NOT NULL, n INTEGER NOT NULL,
      promise TEXT NOT NULL REFERENCES promises(id), proof TEXT NOT NULL, PRIMARY KEY(job, n, promise));
    """)
    for table, col in (("jobs", "program"), ("jobs", "after_jobs"), ("reviews", "head"),
                       ("attempts", "collapsed"), ("jobs", "loop_config"), ("tasks", "loop_config"),
                       ("loop_units", "runner_build"), ("loops", "heavy_since")):
        if col not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
    return c


def limit(c, key):
    r = c.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
    try:
        return int(r["value"]) if r else LIMIT_DEFAULTS[key]
    except ValueError:
        return LIMIT_DEFAULTS[key]


def brief_hash(text):
    return hashlib.sha256((text or "").encode()).hexdigest()[:16]


def brief_key(text, accept):
    """The key of a brief-check: it counts only for the brief and the ACCEPT it ran."""
    return brief_hash(f"{text or ''}\0{accept or ''}")


def brief_file(job, n, text):
    """Write the task's brief from the database to the persistent briefs dir; its path."""
    path = os.path.join(BRIEFS, job, f"T{n}.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path) or open(path).read() != text:
        with open(path, "w") as f:
            f.write(text)
    return path


def setup_cmd(job):
    """The job's SETUP, or None. "none", "-" and blanks mean no setup."""
    s = (job["setup"] or "").strip()
    return None if s.lower() in ("", "none", "-", "n/a") else s


def changed_lines(wt, old, new):
    """Lines added plus removed between two commits (binary files count 0)."""
    total = 0
    for line in git(wt, "diff", "--numstat", old, new).splitlines():
        a, d = line.split("\t")[:2]
        total += (int(a) if a.isdigit() else 0) + (int(d) if d.isdigit() else 0)
    return total


def event(c, job, ref, kind, detail=""):
    c.execute("INSERT INTO events VALUES(?,?,?,?,?)", (now(), job, ref, kind, detail))


def get_job(c, job):
    r = c.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
    if not r:
        raise Usage(f"no job {job}")
    return r


def get_attempt(c, aid):
    r = c.execute("SELECT * FROM attempts WHERE id=?", (aid,)).fetchone()
    if not r:
        raise Usage(f"no attempt {aid}")
    return r


def move(c, a, new, note=None):
    old = a["state"]
    if new != old and new not in FLOW[old]:
        raise Refused(f"{a['id']}: {old} -> {new} is not allowed")
    c.execute("UPDATE attempts SET state=?, note=COALESCE(?, note), updated=? WHERE id=?",
              (new, note, now(), a["id"]))
    event(c, a["job"], a["id"], new, note or "")


core.bind(STATE=STATE, ORK_SCRIPT=os.path.abspath(__file__), db=db, locked=locked, event=event, now=now, git=git,
          tail=tail, get_job=get_job, get_attempt=get_attempt)


def snap(repo):
    """Tree id of the working tree as it is (tracked + untracked, .gitignore respected)."""
    with tempfile.TemporaryDirectory() as d:
        idx = git(repo, "rev-parse", "--git-path", "index")
        if not os.path.isabs(idx):
            idx = os.path.join(repo, idx)
        tmp = os.path.join(d, "index")
        if os.path.exists(idx):
            with open(idx, "rb") as s, open(tmp, "wb") as t:
                t.write(s.read())
        env = dict(os.environ, GIT_INDEX_FILE=tmp)
        sh(["git", "-C", repo, "add", "-A"], env=env)
        return sh(["git", "-C", repo, "write-tree"], env=env)[1].strip()


def parent_dirty(repo):
    """Uncommitted changes of the parent checkout as {path: blob}. A worker that writes
    into the parent shows up here; merges and pulls (new commits) do not."""
    head = git(repo, "rev-parse", "-q", "--verify", "HEAD^{tree}", check=False)
    if not head:
        head = git(repo, "hash-object", "-t", "tree", "/dev/null")
    out = {}
    for line in git(repo, "diff", "--raw", "--no-renames", head, snap(repo)).splitlines():
        meta, path = line.split("\t", 1)
        out[path] = meta.split()[3]
    return out


def base_ref(job):
    return f"origin/{job['base']}" if job["landing"] in ("pr", "gitea") else job["base"]


def fresh_base(job):
    if job["landing"] in ("pr", "gitea"):
        git(job["repo"], "fetch", "-q", "origin", job["base"])
    return git(job["repo"], "rev-parse", base_ref(job))


def brief_paths(text):
    out = []
    for line in text.splitlines():
        m = re.match(r"^(EDIT|CREATE):\s*(.*)$", line)
        if m:
            for e in m.group(2).split(","):
                e = re.sub(r":\d+(-\d+)?$", "", e.strip().strip("`").strip())
                if e and e != "none":
                    out.append(e)
    return out


def in_scope(path, entries):
    for e in entries:
        if any(ch in e for ch in "*?["):
            if match_globs(path, [e]):
                return True
        elif path == e or path.startswith(e.rstrip("/") + "/"):
            return True
    return False


def record_tip(c, job, at):
    """Write the branch tip as the attempt's head before it is superseded or discarded,
    so the Log holds what is thrown away. Returns the tip."""
    tip = git(job["repo"], "rev-parse", "--verify", "-q", f"refs/heads/{at['branch']}", check=False) \
        if at["branch"] else ""
    if tip and tip != at["head"]:
        c.execute("UPDATE attempts SET head=? WHERE id=?", (tip, at["id"]))
        event(c, at["job"], at["id"], "tip", f"recorded head {tip} (was {at['head']})")
    return tip or at["head"]


task_merged = core.task_merged


def merge_count(c, job):
    """(merged, total) for progress lines. A cancelled task that never merged is out of
    scope, so it counts in neither number (close treats it the same way)."""
    merged = total = 0
    for t in c.execute("SELECT n, state FROM tasks WHERE job=?", (job,)).fetchall():
        done = task_merged(c, job, t["n"])
        if done or t["state"] != "cancelled":
            total += 1
            merged += done
    return merged, total


def gh(*args, repo=None, check=True):
    return sh([GH, *args], cwd=repo, check=check)


def gitea_env():
    """KEY=VALUE pairs of the Gitea token file, {} when there is none.
    Refused unless the file is mode 0600 and owned by this user."""
    try:
        st = os.stat(GITEA_ENV)
    except FileNotFoundError:
        return {}
    if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
        raise Refused(f"{GITEA_ENV} must be mode 0600 and owned by you; not reading it")
    out = {}
    with open(GITEA_ENV) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def origin_parts(repo):
    """(host, owner, name) from origin's configured URL, or None (local path, no host)."""
    url = git(repo, "config", "--get", "remote.origin.url", check=False)
    if "://" in url:
        u = urllib.parse.urlsplit(url)
        host, path = u.hostname, u.path
    else:
        m = re.match(r"^(?:[^@/]+@)?([^/:]+):(.+)$", url)
        if not m:
            return None
        host, path = m.groups()
    parts = [x for x in path.split("/") if x]
    if not host or len(parts) < 2:
        return None
    name = parts[-1][:-4] if parts[-1].endswith(".git") else parts[-1]
    return host, parts[-2], name


def gitea_target(host, env):
    """(API base, token). GITEA_URL and its token are used only when GITEA_URL names
    origin's host; otherwise https://<host> without a token."""
    url = env.get("GITEA_URL", "").rstrip("/")
    if url and urllib.parse.urlsplit(url).hostname == host:
        return url, env.get("GITEA_TOKEN") or None
    return f"https://{host}", None


def http_json(method, url, token=None, data=None, timeout=30):
    """(HTTP status, parsed JSON body or None). Network errors raise OSError."""
    req = urllib.request.Request(url, method=method, headers={"Accept": "application/json"},
                                 data=None if data is None else json.dumps(data).encode())
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_unredirected_header("Authorization", f"token {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        return status, (json.loads(raw) if raw else None)
    except ValueError:
        return status, None


def is_gitea(repo):
    """Origin is not github.com and GET <base>/api/v1/version answers as Gitea."""
    parts = origin_parts(repo)
    if not parts or parts[0] == "github.com":
        return False
    base, token = gitea_target(parts[0], gitea_env())
    try:
        status, body = http_json("GET", base + "/api/v1/version", token, timeout=5)
    except (OSError, ValueError, http.client.HTTPException):
        return False
    body = body if isinstance(body, dict) else {}
    return (status == 200 and "version" in body) or (status in (401, 403) and "message" in body)


class Gitea:
    """Origin's repository on its Gitea instance; base and token come from the token file."""

    def __init__(self, repo):
        parts = origin_parts(repo)
        if not parts:
            raise Usage(f"origin of {repo} has no host; gitea landing needs a remote")
        env = gitea_env()
        if not env.get("GITEA_URL") or not env.get("GITEA_TOKEN"):
            raise Usage(f"gitea landing needs GITEA_URL and GITEA_TOKEN in {GITEA_ENV}")
        self.env = env
        base, self.token = gitea_target(parts[0], env)
        if not self.token:
            raise Usage(f"GITEA_URL in {GITEA_ENV} does not name origin's host {parts[0]}")
        owner, name = (urllib.parse.quote(x, safe="") for x in parts[1:])
        self.api = f"{base}/api/v1/repos/{owner}/{name}"

    def call(self, method, path, data=None):
        try:
            return http_json(method, self.api + path, self.token, data)
        except (OSError, http.client.HTTPException) as e:
            raise Failed(f"Gitea {method} {path}: {e}")


def gitea_cred_url(env):
    """scheme://host[:port] of GITEA_URL, the URL git matches credentials on, or None."""
    u = urllib.parse.urlsplit(env.get("GITEA_URL", ""))
    if not u.scheme or not u.hostname:
        return None
    return f"{u.scheme.lower()}://{u.hostname}" + (f":{u.port}" if u.port else "")


def cmd_git_credential(a):
    """git credential helper, get only: GITEA_USER and GITEA_TOKEN for GITEA_URL's protocol
    and host, nothing for any other. store, erase and unknown operations do nothing."""
    asked = {}
    for line in sys.stdin.read().splitlines():
        k, eq, v = line.partition("=")
        if eq:
            asked.setdefault(k, v)
    if a.op != "get":
        return
    env = gitea_env()
    want = gitea_cred_url(env)
    if not want or not env.get("GITEA_USER") or not env.get("GITEA_TOKEN"):
        return
    if f"{asked.get('protocol', '')}://{asked.get('host', '')}".lower() != want:
        return
    sys.stdout.write(f"username={env['GITEA_USER']}\npassword={env['GITEA_TOKEN']}\n")


def install_credential_helper(repo):
    """credential.<GITEA_URL>.helper in repo's local config: an empty entry (drops inherited
    helpers for that URL), then ork's git-credential. Skipped when GITEA_URL is not origin's host."""
    url = gitea_cred_url(gitea_env())
    parts = origin_parts(repo)
    if not url or not parts or urllib.parse.urlsplit(url).hostname != parts[0].lower():
        return
    key = f"credential.{url}.helper"
    helper = f"!{shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(__file__))} git-credential"
    git(repo, "config", "--local", "--unset-all", key, check=False)
    git(repo, "config", "--local", "--add", key, "")
    git(repo, "config", "--local", "--add", key, helper)


def message(body):
    return body.get("message", "") if isinstance(body, dict) else ""


def comma_list(env, key, default):
    return [x.strip() for x in env.get(key, default).split(",") if x.strip()]


def gitea_gates(api, n, head, expect=()):
    """The merge gates of PR n at the verified head: every commit status not in
    GITEA_IGNORE_CHECKS is success (none yet is pending), each name of expect has a status
    (ignored or not), and each user in GITEA_REVIEWERS has a review whose commit_id is head.
    An unreadable answer is never green.
    Returns (statuses, reviews, ignored, pending, failed, missing)."""
    ignored = set(comma_list(api.env, "GITEA_IGNORE_CHECKS", ""))
    status, combined = api.call("GET", f"/commits/{head}/status")
    statuses = combined.get("statuses") if status == 200 and isinstance(combined, dict) else None
    status, reviews = api.call("GET", f"/pulls/{n}/reviews")
    reviews = reviews if status == 200 and isinstance(reviews, list) else None
    pending, failed = [], []
    absent = []
    if isinstance(statuses, list):
        posted = {x.get("context") for x in statuses if isinstance(x, dict)}
        absent = [not_posted(name) for name in expect if name not in posted]
    else:
        pending.append("CI statuses (Gitea did not answer)")
        statuses = []
    checked = [x for x in statuses if isinstance(x, dict) and x.get("context") not in ignored]
    if not checked and not pending:
        pending.append("CI statuses (none posted yet)")
    for x in checked:
        st = x.get("status")
        if st == "pending":
            pending.append(f"{x.get('context')} pending")
        elif st != "success":
            failed.append(f"{x.get('context')} {st}")
    pending += absent
    if reviews is None:
        missing = ["reviews (Gitea did not answer)"]
        reviews = []
    else:
        done = {((r.get("user") or {}).get("login")) for r in reviews
                if isinstance(r, dict) and r.get("commit_id") == head}
        missing = [u for u in comma_list(api.env, "GITEA_REVIEWERS", "") if u not in done]
    return statuses, reviews, ignored, pending, failed, missing


def gate_problem(pending, failed, missing):
    """One line naming what blocks the merge, or "" when every gate holds."""
    parts = ([f"CI failed: {', '.join(failed)}"] if failed else []) + \
            ([f"waiting for CI: {', '.join(pending)}"] if pending else []) + \
            ([f"waiting for a review from {', '.join(missing)} on the verified head"] if missing else [])
    return "; ".join(parts)


LIVE_JOBS = ("next", "open")
NOTE_KINDS = ["ruled-out", "followup", "question", "context", "pitfall"]


def detect_landing(repo):
    url = git(repo, "remote", "get-url", "origin", check=False)
    if "github.com" in url:
        return "pr" if gh("auth", "status", check=False)[0] == 0 else "local"
    return "gitea" if is_gitea(repo) else "local"


def cmd_plan_new(a):
    jid = a.id or slug(a.title)
    with locked():
        c = db()
        if c.execute("SELECT 1 FROM jobs WHERE id=?", (jid,)).fetchone():
            raise Usage(f"job {jid} exists")
        if c.execute("SELECT 1 FROM programs WHERE id=?", (jid,)).fetchone():
            raise Usage(f"{jid} is a program; pick another job id")
        c.execute("INSERT INTO jobs(id, title, state, goal, created) VALUES(?,?,?,?,?)",
                  (jid, a.title, "draft", a.goal, now()))
        event(c, jid, jid, "draft", a.title)
        c.commit()
    print(jid)
    if a.repo or a.suite:
        a.job = jid
        for k in ("title", "cause", "change", "done_cond", "base", "done", "setup", "program", "after_jobs"):
            setattr(a, k, getattr(a, k, None))
        a.landing = "auto"
        a.title = None
        cmd_plan_set(a)


def cmd_plan_set(a):
    sets = loop_sets(getattr(a, "loop", None), "J")
    with locked():
        c = db()
        job = get_job(c, a.job)
        fields = {"title": a.title, "goal": a.goal, "cause": a.cause, "change": a.change,
                  "done_cond": a.done_cond, "suite": a.suite, "done_cmd": a.done, "setup": getattr(a, "setup", None)}
        if getattr(a, "program", None):
            if not c.execute("SELECT 1 FROM programs WHERE id=?", (a.program,)).fetchone():
                raise Usage(f"no program {a.program} (ork program-new)")
            fields["program"] = a.program
        if getattr(a, "after_jobs", None) is not None:
            deps = [x.strip() for x in a.after_jobs.split(",") if x.strip()]
            for d in deps:
                get_job(c, d)
                if d == a.job:
                    raise Usage("a job cannot come after itself")
            fields["after_jobs"] = ",".join(deps)
        if a.repo:
            repo = os.path.abspath(a.repo)
            git(repo, "rev-parse", "--git-dir")
            fields["repo"] = repo
            fields["base"] = a.base or job["base"] or git(repo, "branch", "--show-current")
            fields["landing"] = detect_landing(repo) if a.landing in (None, "auto") else a.landing
            spec.check_repo(c, a.job, repo)
        elif a.base:
            fields["base"] = a.base
        if sets:
            cur = json.loads(job["loop_config"] or "{}")
            cur.update(sets)
            fields["loop_config"] = json.dumps(cur, sort_keys=True)
        if a.landing and a.landing != "auto" and not a.repo:
            fields["landing"] = a.landing
        where = fields.get("repo") or job["repo"]
        if (a.repo or a.landing) and where and (fields.get("landing") or job["landing"]) == "gitea":
            install_credential_helper(where)
        changed = {k: v for k, v in fields.items() if v is not None}
        if any(k in changed and changed[k] != (job[k] or "") for k in ("suite", "setup")):
            units.store_job_all(c, a.job)
        for k, v in changed.items():
            c.execute(f"UPDATE jobs SET {k}=? WHERE id=?", (v, a.job))
        event(c, a.job, a.job, "set", ", ".join(sorted(changed)))
        c.commit()
        job = get_job(c, a.job)
    print(json.dumps({k: job[k] for k in ("id", "state", "repo", "base", "landing")}))


def cmd_plan_move(a):
    with locked():
        c = db()
        job = get_job(c, a.job)
        if a.state == "next":
            missing = [k for k in ("done_cond", "repo", "suite") if not job[k]]
            if missing:
                raise Refused(f"{a.job} cannot go to next: missing {', '.join(missing)} (ork plan-set)")
        if job["state"] not in ("draft", "next") or a.state not in ("draft", "next"):
            raise Refused(f"{job['state']} -> {a.state}: open comes with the first attempt, done with "
                          "ork close, discarded with ork discard")
        c.execute("UPDATE jobs SET state=? WHERE id=?", (a.state, a.job))
        event(c, a.job, a.job, a.state)
        c.commit()
    print(f"{a.job} {a.state}")


def cmd_plans(a):
    c = db()
    states = [a.state] if a.state else ["draft", "next", "open"]
    for j in c.execute(f"SELECT * FROM jobs WHERE state IN ({','.join('?' * len(states))}) ORDER BY state, created",
                       states):
        merged, total = merge_count(c, j["id"])
        qs = c.execute("SELECT COUNT(*) FROM notes WHERE job=? AND kind='question' AND state='open'",
                       (j["id"],)).fetchone()[0]
        print(f"{j['state']:6} {j['id']} | {j['title']} | {merged}/{total} merged"
              + (f" | {qs} open questions" if qs else ""))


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


def cmd_decide(a):
    with locked():
        c = db()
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
            event(c, a.job, f"{p}{a.replace}", "decision-replaced", f"was: {old['text']} | by {old['by']} {old['date']}")
            c.execute("UPDATE decisions SET text=?, by=?, date=? WHERE job=? AND n=?",
                      (a.text, a.by or ORCHESTRATOR, now(), a.job, a.replace))
            n = a.replace
        else:
            same = c.execute("SELECT n, by FROM decisions WHERE job=? AND text=?", (a.job, a.text)).fetchone()
            if same:
                print(f"{p}{same['n']} (already recorded by {same['by']})")
                return
            n = (c.execute("SELECT MAX(n) FROM decisions WHERE job=?", (a.job,)).fetchone()[0] or 0) + 1
            c.execute("INSERT INTO decisions VALUES(?,?,?,?,?)", (a.job, n, a.text, a.by or ORCHESTRATOR, now()))
            event(c, a.job, f"{p}{n}", "decision", a.text)
        c.commit()
    if not a.replace:
        print(f"{p}{n}")
    elif new_text:
        print(f"{p}{n} (replaced; ork uses {a.job} {p}{n} lists what to cancel)")
    else:
        print(f"{p}{n} now by {a.by}")


def cmd_note(a):
    with locked():
        c = db()
        scope_of(c, a.job)
        if a.kind == "pitfall" or a.kind == "context":
            same = c.execute("SELECT id FROM notes WHERE job=? AND kind=? AND text=? AND state='open'",
                             (a.job, a.kind, a.text)).fetchone()
            if same:
                print(f"N{same['id']} (already recorded)")
                return
        cur = c.execute("INSERT INTO notes(job, kind, text, source, state, ts) VALUES(?,?,?,?,?,?)",
                        (a.job, a.kind, a.text, a.source, "open", now()))
        event(c, a.job, f"N{cur.lastrowid}", a.kind, a.text)
        c.commit()
    print(f"N{cur.lastrowid}")


def cmd_note_close(a):
    with locked():
        c = db()
        nid = int(str(a.id).lstrip("N"))
        if not c.execute("SELECT 1 FROM notes WHERE id=? AND job=?", (nid, a.job)).fetchone():
            raise Usage(f"no note N{nid} in {a.job}")
        c.execute("UPDATE notes SET state='closed' WHERE id=?", (nid,))
        event(c, a.job, f"N{nid}", "closed", a.reason or "")
        c.commit()
    print(f"N{nid} closed")


def cmd_plan_show(a):
    c = db()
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
    with locked():
        c = db()
        old = current_run(c)
        if old:
            c.execute("UPDATE runs SET ended=? WHERE id=?", (now(), old["id"]))
        cur = c.execute("INSERT INTO runs(mode, started, until, end_action, when_dry, authorized) VALUES(?,?,?,?,?,?)",
                        (a.mode, now(), a.until, a.end_action, a.when_dry, a.authorized))
        c.commit()
    print(f"run {cur.lastrowid} {a.mode} until {a.until or 'open'} | authorized: {a.authorized}")


def cmd_run_note(a):
    with locked():
        c = db()
        run = current_run(c)
        if not run:
            raise Usage("no run; ork run-start first")
        c.execute("INSERT INTO run_notes VALUES(?,?,?,?)", (run["id"], a.kind, a.text, now()))
        c.commit()
    print("noted")


def cmd_run_show(a):
    c = db()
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
    with locked():
        c = db()
        run = current_run(c)
        if not run:
            raise Usage("no open run")
        c.execute("UPDATE runs SET ended=?, brief=? WHERE id=?", (now(), a.brief, run["id"]))
        c.commit()
    print(f"run {run['id']} ended")


def cmd_task_add(a):
    covers = spec.parse_covers(getattr(a, "covers", None))
    with locked():
        c = db()
        get_job(c, a.job)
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
        event(c, a.job, f"T{a.n}", "task", a.title)
        c.commit()
    for line in let_go:
        print(line)
    print(f"{a.job} T{a.n} queued" + (f" | brief {path}" if text is not None else "")
          + " | next: ork brief-check " + f"{a.job} {a.n}")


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


spec.bind(OPEN_STATES=OPEN_STATES, live_work=live_work, draining=queue.draining)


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
    with locked():
        c = db()
        t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone()
        if not t:
            raise Usage(f"no task T{a.n} in {a.job}")
        if task_merged(c, a.job, a.n):
            raise Refused(f"T{a.n} is merged")
        if a.state in ("queued", "parked"):
            spec.check_revive(c, a.job, a.n)
        if a.state:
            c.execute("UPDATE tasks SET state=? WHERE job=? AND n=?", (a.state, a.job, a.n))
            event(c, a.job, f"T{a.n}", f"task-{a.state}", a.note or "")
        if sets:
            cur = json.loads(t["loop_config"] or "{}")
            cur.update(sets)
            c.execute("UPDATE tasks SET loop_config=? WHERE job=? AND n=?",
                      (json.dumps(cur, sort_keys=True), a.job, a.n))
            event(c, a.job, f"T{a.n}", "task-loop", ", ".join(f"{k}={v}" for k, v in sets.items()))
        c.commit()
    if a.state:
        print(f"{a.job} T{a.n} {a.state}")
    for k, v in sets.items():
        print(f"{a.job} T{a.n} {k} = {v}")


def cmd_attempt_show(a):
    c = db()
    at = get_attempt(c, a.id)
    if a.brief:
        t = c.execute("SELECT brief_text FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
        print(t["brief_text"] or "(no brief stored)")
        return
    print(json.dumps({k: at[k] for k in at.keys() if k != "parent_tree"}, indent=1))


def cmd_uses(a):
    """Which tasks carried a decision, and what to do with each when it changes. For a
    program, every job in it is searched (its decisions are P<n>)."""
    c = db()
    if scope_of(c, a.job) == "program":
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
    c = db()
    jobs = [a.job] if a.job else [r["id"] for r in c.execute("SELECT id FROM jobs WHERE state IN ('next','open')")]
    for j in jobs:
        for t in ready_tasks(c, j):
            print(f"{j} T{t['n']} | {t['title']} | {t['role']} | {t['model']}")


def cmd_attempt_new(a):
    with locked(get_job(db(), a.job)["repo"] or "state"):
        c = db()
        job = get_job(c, a.job)
        if job["state"] not in LIVE_JOBS:
            raise Refused(f"{a.job} is {job['state']}; a job needs to be in next (ork plan-move) to start work")
        waiting = jobs_waited_on(c, a.job)
        if waiting:
            raise Refused(f"{a.job} comes after {', '.join(waiting)}, which is not done (ork close) yet")
        first = not c.execute("SELECT 1 FROM attempts WHERE job=?", (a.job,)).fetchone()
        if first and not check_passed(c, a.job, None, "preflight"):
            raise Refused(f"{a.job} has no passed preflight (its newest one failed, or ran with --no-run): "
                          f"run ork preflight {a.job} first")
        run = current_run(c)
        if run and run_over(run):
            raise Refused(f"the {run['mode']} run ended at {run['until']}: dispatch nothing new; "
                          "close what can close and write the brief (ork run-end), or start a new run")
        t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone()
        if not t:
            raise Usage(f"no task T{a.n} in {a.job}")
        spec.check_revive(c, a.job, a.n)
        if job["state"] == "next":
            c.execute("UPDATE jobs SET state='open' WHERE id=?", (a.job,))
            event(c, a.job, a.job, "open")
        if task_merged(c, a.job, a.n):
            raise Refused(f"T{a.n} is already merged")
        prev = c.execute("SELECT * FROM attempts WHERE job=? AND n=? AND role='implement' ORDER BY a",
                         (a.job, a.n)).fetchall()
        for p in prev:
            if p["state"] in OPEN_STATES - {"planned"} | {"failed", "kept"}:
                tip = record_tip(c, job, p)
                move(c, p, "superseded", f"head {tip} branch {p['branch']} pr {p['pr']}")
        n_a = (prev[-1]["a"] + 1) if prev else 1
        aid = f"{a.job}/T{a.n}.{n_a}"
        branch = f"ork/{a.job}/T{a.n}.{n_a}"
        wt = os.path.join(WT_ROOT, os.path.basename(job["repo"]), a.job, f"T{a.n}.{n_a}")
        c.execute("INSERT INTO attempts(id, job, n, a, role, wt, branch, state, created, updated, collapsed)"
                  " VALUES(?,?,?,?,?,?,?,'planned',?,?,?)",
                  (aid, a.job, a.n, n_a, "implement", wt, branch, now(), now(),
                   "loop" if a.collapse == "loop" else "1" if a.collapse else "0"))
        if getattr(a, "loop", None):
            c.execute("UPDATE loops SET attempt=? WHERE id=?", (aid, a.loop))
        c.commit()
        base = fresh_base(job)
        parent_tree = json.dumps(parent_dirty(job["repo"]))
        os.makedirs(os.path.dirname(wt), exist_ok=True)
        git(job["repo"], "worktree", "add", "-q", "-b", branch, wt, base)
        c.execute("UPDATE attempts SET base_sha=?, parent_tree=? WHERE id=?", (base, parent_tree, aid))
        move(c, get_attempt(c, aid), "live", f"base {base[:12]}")
        c.execute("UPDATE tasks SET state='running' WHERE job=? AND n=?", (a.job, a.n))
        c.commit()
    print(json.dumps({"attempt": aid, "wt": wt, "branch": branch, "base": base}))


core.bind_late(attempt_new=cmd_attempt_new)


def cmd_attempt_set(a):
    with locked():
        c = db()
        at = get_attempt(c, a.id)
        if a.state in OWNED_STATES:
            raise Refused(f"{a.state} is set only by ork {OWNED_STATES[a.state]}; by hand you may move an "
                          "attempt to kept, failed or discarded (to approve without a review: "
                          "ork review --dangerously-skip-review --reason '<why>')")
        if a.thread:
            c.execute("UPDATE attempts SET thread=? WHERE id=?", (a.thread, a.id))
        if a.state:
            move(c, at, a.state, a.note)
        c.commit()
    print(f"{a.id} updated")


def unverify(c, aid, head):
    """A failed verify of head takes an earlier pass back (#361): a verified, approved or pr_open attempt is live
    again, so it needs a passing verify and a new review before it can land."""
    at = get_attempt(c, aid)
    if at["state"] in ("verified", "approved", "pr_open"):
        move(c, at, "live", f"verify failed at {head[:12]}")


PROOF_FAULTS = {"failed": "failed", "skipped": "has only skipped tests", "no test": "ran no test"}


def proof_base_problem(c, job, at, pid, cmd):
    """Why this proof does not count as seen failing on the attempt's base_sha, or None. Seen failing only on other
    bases, it runs again at base_sha and that run is recorded."""
    task, base = (at["job"], at["n"]), at["base_sha"]
    where = f"on the attempt's base {base[:12]}"
    end = (f"; end the attempt (ork attempt-set {at['id']} --state failed), then change --covers or start a new "
           "attempt")
    was_red = proof.seen(c, *task, "proof-red", pid, cmd, base)
    if was_red is not None:
        return None if was_red else f"the proof of {pid} was not seen failing {where}{end}"
    if not proof.recorded(c, *task, "proof-red", pid, cmd):
        return f"the proof of {pid} was never seen failing: run ork brief-check {at['job']} {at['n']}"
    err, code, out = proof_run(job, base, cmd)
    if err:
        return f"the proof of {pid} did not run {where}: {err}"
    word = proof.result(code, out)
    red = word in ("failed", "no test")
    with locked():
        record_check(c, *task, "proof-red", proof.key(pid, cmd), red, base)
        c.commit()
    if red:
        return None
    fault = f"passes {where} before any change" if word == "passed" else f"has only skipped tests {where}"
    return f"the proof of {pid} {fault}{end}\n$ {cmd}\n{tail(out)}"


def proof_head_problems(job, head, proofs, results):
    """Run every proof in its own fresh worktree at head and add each run to results; what did not pass."""
    problems = []
    for pid, cmd in proofs:
        err, code, out = proof_run(job, head, cmd)
        if err:
            problems.append(f"the proof of {pid} did not run at the head: {err}")
            continue
        results.append(f"PROOF {pid} at {head[:12]}: $ {cmd} -> exit {code}\n{tail(out)}".rstrip())
        word = proof.result(code, out)
        if word != "passed":
            problems.append(f"the proof of {pid} {PROOF_FAULTS[word]} at the head" + (
                " (it runs in a fresh worktree after SETUP; git-ignored files are not there)"
                if word == "failed" else ""))
    return problems


def hand_loop(c, aid):
    """(row, units.loop_cfg) of the newest loop of attempt aid that is not done or cancelled, whose settings work by
    hand on the attempt uses (#415), or (None, None). Refused when its config cannot be read. Takes no lock."""
    loop = c.execute("SELECT * FROM loops WHERE attempt=? AND state NOT IN ('done','cancelled')"
                     " ORDER BY id DESC LIMIT 1", (aid,)).fetchone()
    if not loop:
        return None, None
    try:
        return loop, units.loop_cfg(c, loop)
    except units.CORRUPT_CONFIG:
        raise Refused(f"the config of L{loop['id']}, the loop of {aid}, cannot be read; cancel the loop to work on "
                      f"its attempt by hand: ork loop cancel L{loop['id']}")


def attempt_job(c, job, aid):
    """The job row for work by hand on attempt aid: with the SUITE and SETUP of its hand_loop, named in a printed
    line when the job has others, or as it is without such a loop (#415)."""
    loop, cfg = hand_loop(c, aid)
    if not loop:
        return job
    if any(cfg[key] != entry["value"] for key, entry in units.job_values(job).items()):
        print(f"{aid}: SUITE and SETUP of L{loop['id']}, the job has others ({units.take_command(loop)})")
    return dict(job, suite=cfg["job.suite"], setup=cfg["job.setup"])


def cmd_verify(a):
    """Check an attempt's head: the tree, the scope, ACCEPT and the suite in its worktree, then each promise proof
    alone in a fresh worktree, with the SUITE and SETUP of attempt_job. The proofs count (proof-green) only when all
    of it passed and neither the attempt's state nor what the task covers changed meanwhile."""
    c = db()
    at = get_attempt(c, a.id)
    job = get_job(c, at["job"])
    t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
    if at["state"] not in VERIFY_STATES:
        raise Refused(f"{a.id} is {at['state']}; verify needs live, review_block, verified, kept or approved")
    job = attempt_job(c, job, a.id)
    if at["state"] == "kept" \
            and c.execute("SELECT 1 FROM checks WHERE job=? AND n=? AND kind='brief'", (at["job"], at["n"])).fetchone() \
            and not check_passed(c, at["job"], at["n"], "brief", brief_key(t["brief_text"], t["accept"])):
        raise Refused(f"{a.id} is kept and its task's current brief and ACCEPT have no passing brief-check: run "
                      f"ork brief-check {at['job']} {at['n']}")
    given = None
    if a.brief:
        with open(a.brief) as f:
            given = f.read()
        if t["brief_text"] and given.rstrip("\n") != t["brief_text"].rstrip("\n"):
            raise Refused(f"{at['job']} T{at['n']} has a stored brief and {a.brief} differs from it: change the "
                          f"brief with ork task-add and check it again (ork brief-check {at['job']} {at['n']})")
    wt = at["wt"]
    head = git(wt, "rev-parse", "HEAD")
    problems = tree_problems(lambda *args: sh(["git", "-C", wt, *args], check=False), at, head)
    changed = git(wt, "diff", "--name-only", at["base_sha"], head).splitlines()
    if a.brief:
        text = given
    elif t["brief_text"]:
        text = t["brief_text"]
    else:
        text = open(t["brief"]).read() if t["brief"] and os.path.exists(t["brief"]) else None
    if not problems and at["collapsed"] == "1":
        n_lines, cap = changed_lines(wt, at["base_sha"], head), limit(c, "limit.collapse_lines")
        if n_lines > cap:
            problems.append(f"collapsed attempt changed {n_lines} lines (limit.collapse_lines {cap}): "
                            "this is worker work; start a new attempt and ork dispatch it")
    last_rv = c.execute("SELECT * FROM reviews WHERE attempt=? ORDER BY rowid DESC LIMIT 1", (a.id,)).fetchone()
    if not problems and last_rv and last_rv["verdict"] == "block" and last_rv["head"] and last_rv["head"] != head:
        n_lines, cap = changed_lines(wt, last_rv["head"], head), limit(c, "limit.fix_lines")
        if n_lines > cap:
            problems.append(f"the fix after the round-{last_rv['round']} block changed {n_lines} lines "
                            f"(limit.fix_lines {cap}): a larger fix is a new attempt (ork attempt-new)")
    if text:
        problems += scope_problems(changed, text)
    if not a.allow_parent_change:
        then = json.loads(at["parent_tree"] or "{}")
        new = sorted(p for p, b in parent_dirty(job["repo"]).items() if then.get(p) != b)
        if new:
            problems.append("the parent checkout has new uncommitted changes since dispatch (a worker wrote "
                            "there, or you did): " + ", ".join(new) + "; check them, then rerun with "
                            "--allow-parent-change")
    results, proofs = [], proof.proofs(c, at["job"], at["n"])
    if not problems:
        for name, cmd in (("ACCEPT", t["accept"]), ("SUITE", job["suite"])):
            if not cmd:
                continue
            code, out = sh(cmd, cwd=wt, check=False)
            results.append(f"$ {cmd}\n{tail(out)}\nexit: {code}")
            if code:
                problems.append(f"{name} failed")
        if git(wt, "status", "--porcelain"):
            problems.append("ACCEPT or the suite left files behind; add them to .gitignore:\n"
                            + git(wt, "status", "--porcelain"))
    if not problems:
        problems = [p for p in (proof_base_problem(c, job, at, *x) for x in proofs) if p]
    if not problems:
        problems = proof_head_problems(job, head, proofs, results)
    print("\n".join(results))
    with locked():
        c = db()
        c.execute("BEGIN IMMEDIATE")
        state, refusal = get_attempt(c, a.id)["state"], None
        if state not in VERIFY_STATES and not (problems and state == "pr_open"):
            refusal = f"{a.id} is {state} now; this verify is not recorded"
        elif not problems and proof.proofs(c, at["job"], at["n"]) != proofs:
            refusal = f"what T{at['n']} covers changed while verify ran; run it again"
        if refusal:
            c.rollback()
            raise Refused(refusal)
        c.execute("UPDATE attempts SET head=? WHERE id=?", (head, a.id))
        if problems:
            event(c, at["job"], a.id, "verify-failed", "; ".join(p.splitlines()[0] for p in problems))
            unverify(c, a.id, head)
            c.commit()
            raise Failed("VERIFY FAILED\n- " + "\n- ".join(problems))
        for pid, cmd in proofs:
            record_check(c, at["job"], at["n"], "proof-green", proof.key(pid, cmd), True, head)
        move(c, get_attempt(c, a.id), "verified", f"head {head[:12]}")
        c.commit()
    print(f"VERIFIED {a.id} head {head} | {len(changed)} files")


def tree_problems(run, at, head):
    """ork verify's clean-tree checks, shared with the loop verify step (design §14). run(*git args) runs git in
    the attempt's worktree and returns (exit code, output)."""
    problems = []
    dirty = run("status", "--porcelain")[1].strip()
    if dirty:
        problems.append("uncommitted files in the worktree:\n" + dirty)
    if run("branch", "--show-current")[1].strip() != at["branch"]:
        problems.append(f"worktree is not on {at['branch']}")
    if run("merge-base", "--is-ancestor", at["base_sha"], head)[0]:
        problems.append("head does not descend from base")
    if head == at["base_sha"]:
        problems.append("no commit on top of base")
    return problems


def scope_problems(changed, text):
    """ork verify's scope check, shared with the loop verify step (design §14): changed paths outside the
    brief's EDIT/CREATE lines."""
    out = [p for p in changed if not in_scope(p, brief_paths(text))]
    return ["files outside EDIT/CREATE: " + ", ".join(out)] if out else []


def record_check(c, job, n, kind, key, ok, detail):
    c.execute("INSERT INTO checks VALUES(?,?,?,?,?,?,?)", (job, n, kind, key, 1 if ok else 0, detail, now()))
    event(c, job, f"T{n}" if n else job, f"{kind}-{'passed' if ok else 'failed'}", detail[:300])


flow.bind(tree_problems=tree_problems, scope_problems=scope_problems, move=move, brief_paths=brief_paths,
          in_scope=in_scope, unverify=unverify, record_check=record_check)


def review_round(c, at):
    """(round number the next review of this attempt gets, the previous review row or None).
    Rounds count from the last pass: a pass on an older head (work committed after an
    approval) needs a new review of the new head, and that starts again at round 1."""
    rows = c.execute("SELECT * FROM reviews WHERE attempt=? ORDER BY rowid", (at["id"],)).fetchall()
    since = []
    for r in rows:
        since = [] if r["verdict"] in ("pass", "skipped") else since + [r]
    return len(since) + 1, (rows[-1] if rows else None)


def cmd_review(a):
    with locked():
        c = db()
        at = get_attempt(c, a.id)
        expected, _ = review_round(c, at)
        if expected > 2 and not a.dangerously_skip_review:
            raise Refused("round limit: this attempt already had 2 review rounds. "
                          "Cowork: ask the user (merge + follow-up / fix yourself / drop). Night: park it.")
        if at["state"] != "verified":
            raise Refused(f"{a.id} is {at['state']}; run ork verify first (after any fix)")
        if a.dangerously_skip_review:
            if not (a.reason or "").strip():
                raise Usage("--dangerously-skip-review needs --reason '<why no reviewer>'")
            c.execute("INSERT INTO reviews(attempt, round, verdict, blockers, followups, dismissed, thread, ts, head)"
                      " VALUES(?,?,?,?,?,?,?,?,?)", (a.id, 0, "skipped", 0, 0, 0, a.reason, now(), at["head"]))
            event(c, at["job"], a.id, "review-skipped", a.reason)
            move(c, at, "approved", f"REVIEW SKIPPED: {a.reason}")
            c.commit()
            print("APPROVED WITHOUT REVIEW (logged; the closing card lists it): land it (ork land)")
            return
        if not a.verdict:
            raise Usage("--verdict pass|block (or --dangerously-skip-review --reason)")
        if a.round and a.round != expected:
            raise Usage(f"next round is {expected}, not {a.round}")
        if at["collapsed"] is not None and not c.execute(
                "SELECT 1 FROM dispatches WHERE attempt=? AND role='review' AND round=? AND head=?",
                (a.id, expected, at["head"])).fetchone():
            raise Refused(f"no review worker was dispatched for {a.id} round {expected} at head {at['head'][:12]}: "
                          f"ork dispatch {a.id} --role review prints its dispatch; start the reviewer with it "
                          "(or, only when the user agreed, --dangerously-skip-review --reason '<why>')")
        c.execute("INSERT INTO reviews(attempt, round, verdict, blockers, followups, dismissed, thread, ts, head)"
                  " VALUES(?,?,?,?,?,?,?,?,?)",
                  (a.id, expected, a.verdict, a.blockers, a.followups, a.dismissed, a.thread, now(), at["head"]))
        detail = f"r{expected} {a.verdict}: {a.blockers} blockers, {a.followups} follow-ups, {a.dismissed} dismissed"
        if a.verdict == "pass":
            move(c, at, "approved", detail)
            msg = "APPROVED: land it (ork land)"
        elif expected == 1:
            move(c, at, "review_block", detail)
            msg = "BLOCKED r1: fix once (small fix in the worktree, or a new attempt), ork verify, then round 2"
        else:
            move(c, at, "kept", detail + " | parked after round 2")
            c.execute("UPDATE tasks SET state='parked' WHERE job=? AND n=?", (at["job"], at["n"]))
            msg = "BLOCKED r2: no round 3. Parked; ask the user"
        c.commit()
    print(msg)


def in_fresh_worktree(job, base, fn, held=False):
    """Run fn(wt) in a throwaway detached worktree at base, after the job's SETUP. It lives under STATE/trial/
    (B4: never under $TMPDIR), named after this process so the loop runner removes it only once that is gone.
    Unless held, the add and the remove+prune each run under the job's repo lock and fn(wt) runs unlocked;
    held means the caller already holds that repo lock."""
    root = os.path.join(os.path.abspath(STATE), "trial")
    os.makedirs(root, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"p{os.getpid()}-", dir=root) as d:
        wt = os.path.join(d, "wt")
        with contextlib.nullcontext() if held else locked(job["repo"]):
            git(job["repo"], "worktree", "add", "-q", "--detach", wt, base)
        try:
            return fn(wt)
        finally:
            with contextlib.nullcontext() if held else locked(job["repo"]):
                git(job["repo"], "worktree", "remove", "--force", wt, check=False)
                git(job["repo"], "worktree", "prune", check=False)


def run_setup(job, wt):
    cmd = setup_cmd(job)
    if not cmd:
        return None
    code, out = sh(cmd, cwd=wt, check=False)
    return None if code == 0 else f"SETUP failed in a fresh worktree:\n$ {cmd}\n{tail(out)}"


def sh_limited(cmd, cwd, limit):
    """sh(cmd, cwd=cwd, check=False) for a shell string, stopped after limit seconds (#418): Failed then.

    The command gets its own session, so that all its processes can be killed. A signal for ork does not reach it
    there: while it runs, SIGTERM and SIGHUP that would end ork at once raise SystemExit instead, Ctrl-C still raises
    KeyboardInterrupt, and whatever ends the wait early kills the command. A signal that arrives while Popen still
    starts the command is only recorded, and raised once the command can be killed. Only the first signal raises;
    later ones are only recorded, so that none keeps the command from being killed (#430). Its output is not read
    after the kill: a process that left the session may keep the pipe open."""
    got, ready = [], False

    def interrupt(number):
        return KeyboardInterrupt() if number == signal.SIGINT else SystemExit(128 + number)

    def stop(number, frame):
        nonlocal ready
        got.append(number)
        if ready:
            ready = False
            raise interrupt(number)

    usual = ((signal.SIGTERM, signal.SIG_DFL), (signal.SIGHUP, signal.SIG_DFL),
             (signal.SIGINT, signal.default_int_handler))
    ours = [(number, handler) for number, handler in usual if signal.getsignal(number) == handler]
    try:
        for number, _ in ours:
            signal.signal(number, stop)
        p = subprocess.Popen(cmd, cwd=cwd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             start_new_session=True)
        try:
            try:
                ready = True
                if got:
                    raise interrupt(got[0])
                out = p.communicate(timeout=limit)[0]
            finally:
                ready = False
        except BaseException as e:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(p.pid, signal.SIGKILL)
            p.stdout.close()
            p.wait()
            if isinstance(e, subprocess.TimeoutExpired):
                raise Failed(f"the proof ran longer than {limit / 60:g} minutes and was stopped")
            raise
        return p.returncode, out
    finally:
        ready = False
        for number, handler in ours:
            signal.signal(number, handler)
        if got:
            raise interrupt(got[0])


def proof_run(job, sha, cmd, held=False, limit=None):
    """Run one proof after SETUP in its own fresh worktree at sha: (None, exit code, output), or
    (error text, None, "") when SETUP fails. held is in_fresh_worktree's. With a limit in seconds the proof command,
    not SETUP, is stopped after it (sh_limited)."""
    def go(wt):
        err = run_setup(job, wt)
        if err:
            return err, None, ""
        code, out = sh(cmd, cwd=wt, check=False) if limit is None else sh_limited(cmd, wt, limit)
        return None, code, out

    return in_fresh_worktree(job, sha, go, held=held)


def trial_merge(job, head, proofs=()):
    """Merge head onto the newest base in a throwaway worktree and run SETUP and the suite, then each of proofs
    ((promise, command) pairs) in its own fresh worktree at the merge commit.
    Returns (ok, info, blame): info is the tree id of the merge commit when it passed, else what failed; blame is
    "attempt" (conflict, red suite, a proof that does not pass) or "env" (SETUP). The caller holds the job's repo
    lock."""
    base = fresh_base(job)

    def go(wt):
        code, out = sh(["git", "-C", wt, "-c", "user.name=ork", "-c", "user.email=ork@localhost",
                        "merge", "--no-ff", "--no-edit", head], check=False)
        if code:
            return False, "conflict with the newest base:\n" + tail(out), "attempt"
        merged, tree = git(wt, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
        err = run_setup(job, wt)
        if err:
            return False, err, "env"
        if job["suite"]:
            code, out = sh(job["suite"], cwd=wt, check=False)
            if code:
                return False, f"suite fails on the newest base:\n$ {job['suite']}\n{tail(out)}", "attempt"
        for pid, cmd in proofs:
            err, code, out = proof_run(job, merged, cmd, held=True)
            if err:
                return False, err, "env"
            word = proof.result(code, out)
            if word != "passed":
                return False, (f"the proof of {pid} {PROOF_FAULTS[word]} on the newest base:\n$ {cmd}\n"
                               f"{tail(out)}"), "attempt"
        return True, tree, None

    return in_fresh_worktree(job, base, go, held=True)


def trial_gate(c, job, at, trial=None):
    """Run the trial merge of the verified head; a failed one is Failed("TRIAL MERGE FAILED ..."). An attempt-blamed
    failure also moves the attempt to failed, an env-blamed one (SETUP) leaves its state alone. After a passed one
    the attempt must still have the state and head of at, else Refused: what the trial showed is not about it. Then
    each proof is recorded as proof-trial with the tree that was tried (#385), but not for a trial hook, which runs
    no proof. The caller does not hold the state lock."""
    proofs = [] if trial else proof.proofs(c, at["job"], at["n"])
    ok, info, blame = trial(job, at["head"]) if trial else trial_merge(job, at["head"], proofs)
    if not ok:
        if blame == "attempt":
            move(c, get_attempt(c, at["id"]), "failed", info.splitlines()[0])
            c.commit()
        raise Failed("TRIAL MERGE FAILED" + (f" (not the attempt's fault; it stays {at['state']})"
                                              if blame == "env" else "") + "\n" + info)
    after = get_attempt(c, at["id"])
    if (after["state"], after["head"]) != (at["state"], at["head"]):
        raise Refused(f"{at['id']} changed while the trial merge ran: {after['state']} {(after['head'] or '-')[:12]}")
    if proofs:
        with locked():
            for pid, cmd in proofs:
                record_check(c, at["job"], at["n"], "proof-trial", proof.key(pid, cmd), True, info)
            c.commit()


def land_body(job, at, t):
    body = (f"Task T{at['n']} of {job['id']}.\n\nACCEPT: `{t['accept']}`\n"
            f"Verified and reviewed by orkestra at {at['head']}.")
    m = re.match(r"#(\d+):", t["title"] or "")
    return body + f"\n\nFixes #{m.group(1)}" if m else body


def hand_expect(c, at):
    """The names of loop.ci.expect for work by hand on attempt at: from the frozen config of its hand_loop, else from
    the settings of its task."""
    loop, cfg = hand_loop(c, at["id"])
    if loop:
        return expected_checks(cfg)
    return expected_checks({k: v for k, (v, _level) in loop_config(c, at["job"], at["n"]).items()})


def cmd_land(a):
    """Land the attempt (try_land); once every lock is free, run the proofs its merge still owes (#385). With a trial
    hook the caller is a loop, which looks at them itself (landing._merged)."""
    try_land(a)
    if getattr(a, "trial", None):
        return
    c = db()
    at = get_attempt(c, a.id)
    print_proven(c, get_job(c, at["job"]), at["n"])


def try_land(a):
    c0 = db()
    job0 = get_job(c0, get_attempt(c0, a.id)["job"])
    with locked(job0["repo"]):
        c = db()
        at = get_attempt(c, a.id)
        job = get_job(c, at["job"])
        t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
        reenter = at["state"] == "pr_open" and job["landing"] == "gitea" and at["pr"]
        if at["state"] != "approved" and not reenter:
            raise Refused(f"{a.id} is {at['state']}; only an approved attempt lands")
        if git(at["wt"], "rev-parse", "HEAD") != at["head"]:
            raise Refused("the worktree head moved after verification; run ork verify and review again")
        if at["collapsed"] == "0" and not c.execute("SELECT 1 FROM dispatches WHERE attempt=? AND role='implement'",
                                                 (a.id,)).fetchone():
            raise Refused(f"no worker was dispatched for {a.id} (ork dispatch {a.id}); a small change you make "
                          "yourself is a collapsed attempt (ork attempt-new <job> <n> --collapse)")
        if job["landing"] == "gitea":
            if a.squash:
                raise Usage("--squash is not used with gitea landing: it merges with do=merge")
            api = Gitea(job["repo"])
        expect = getattr(a, "expect", None)
        if expect is None:
            expect = hand_expect(c, at)
        def checked_merge():
            trial = getattr(a, "trial", None)
            trial_gate(c, job if trial else attempt_job(c, job, at["id"]), at, trial)
        if reenter:
            gitea_land(c, job, at, api, None, None, a.no_merge, before_merge=checked_merge, expect=expect)
            return
        checked_merge()
        title = f"{job['id']}: T{at['n']} {t['title']}"
        if job["landing"] == "local":
            repo = job["repo"]
            if git(repo, "branch", "--show-current") != job["base"]:
                raise Refused(f"parent checkout is not on {job['base']}")
            if snap(repo) != git(repo, "rev-parse", "HEAD^{tree}"):
                raise Refused("parent checkout has uncommitted changes")
            git(repo, "merge", "--no-ff", "-m", f"Merge {title}", at["head"])
            merge = git(repo, "rev-parse", "HEAD")
            c.execute("UPDATE attempts SET head=? WHERE id=?", (at["head"], a.id))
            move(c, at, "merged", f"local merge {merge}")
            c.commit()
            print(f"MERGED {a.id} into {job['base']}")
            return
        git(job["repo"], "push", "-q", "origin", f"{at['head']}:refs/heads/{at['branch']}")
        body = a.body or land_body(job, at, t)
        if job["landing"] == "gitea":
            gitea_land(c, job, at, api, title, body, a.no_merge, expect=expect)
            return
        if not at["pr"]:
            out = gh("pr", "create", "--base", job["base"], "--head", at["branch"],
                     "--title", title, "--body", body, repo=job["repo"])[1]
            m = re.search(r"/pull/(\d+)", out)
            if not m:
                raise Failed("gh pr create gave no PR url:\n" + out)
            c.execute("UPDATE attempts SET pr=? WHERE id=?", (int(m.group(1)), a.id))
            c.commit()
            at = get_attempt(c, a.id)
        move(c, at, "pr_open", f"pr #{at['pr']}")
        c.commit()
        if a.no_merge:
            print(f"PR #{at['pr']} open, not merged (--no-merge)")
            return
        method = "--squash" if a.squash else "--merge"
        event(c, job["id"], a.id, "merge-asked", method)
        c.commit()
        how, pending = pr_merge(c, job, at, method, auto=getattr(a, "auto", True), expect=expect)
        if how != "merged":
            print(pr_waiting(at, how, pending))
            return
    print(f"MERGED {a.id} as PR #{at['pr']}")


def gitea_land(c, job, at, api, title, body, no_merge, before_merge=None, expect=()):
    """Open the PR (once), then merge it only if its head is the verified commit and the
    CI and review gates hold on that commit (gitea_gates); otherwise exit 1 naming what blocks."""
    if not at["pr"]:
        status, pr = api.call("POST", "/pulls", {"base": job["base"], "head": at["branch"],
                                                 "title": title, "body": body})
        if status != 201 or not isinstance(pr, dict) or not pr.get("number"):
            raise Failed(f"Gitea gave no PR (HTTP {status}): {message(pr)}")
        c.execute("UPDATE attempts SET pr=? WHERE id=?", (int(pr["number"]), at["id"]))
        c.commit()
        at = get_attempt(c, at["id"])
    move(c, at, "pr_open", f"pr #{at['pr']}")
    c.commit()
    if no_merge:
        print(f"PR #{at['pr']} open, not merged (--no-merge)")
        return
    status, pr = api.call("GET", f"/pulls/{at['pr']}")
    sha = ((pr or {}).get("head") or {}).get("sha", "") if isinstance(pr, dict) else ""
    if status != 200 or sha != at["head"]:
        why = f"PR head {sha[:12] or '?'} (HTTP {status}) is not the verified head {at['head'][:12]}"
        event(c, job["id"], at["id"], "merge-refused", why)
        c.commit()
        raise Failed(f"PR #{at['pr']} not merged: {why}")
    why = gate_problem(*gitea_gates(api, at["pr"], at["head"], expect)[3:])
    if why:
        event(c, job["id"], at["id"], "merge-waiting", why)
        c.commit()
        raise Failed(f"PR #{at['pr']} not merged: {why}")
    if before_merge:
        before_merge()
    status, out = api.call("POST", f"/pulls/{at['pr']}/merge", {"do": "merge", "head_commit_id": at["head"]})
    if status != 200:
        why = f"HTTP {status} {message(out)}".strip()
        event(c, job["id"], at["id"], "merge-refused", why)
        c.commit()
        raise Failed(f"PR #{at['pr']} not merged: {why}")
    settle_pr(c, job, get_attempt(c, at["id"]))
    c.commit()
    print(f"MERGED {at['id']} as PR #{at['pr']}")


def cmd_pr(a):
    """Statuses and reviews of an attempt's Gitea PR at its verified head; --wait polls
    until nothing is pending and the reviews are posted. Reads only; never merges."""
    c = db()
    at = get_attempt(c, a.id)
    job = get_job(c, at["job"])
    if job["landing"] != "gitea":
        raise Usage(f"ork pr reads Gitea PRs; {job['id']} lands with {job['landing']}")
    if not at["pr"]:
        raise Usage(f"{a.id} has no PR yet; ork land opens it")
    api = Gitea(job["repo"])
    expect = hand_expect(c, at)
    pause = float(os.environ.get("ORK_POLL_SECONDS", "30"))
    end = time.monotonic() + a.timeout
    while True:
        statuses, reviews, ignored, pending, failed, missing = gitea_gates(api, at["pr"], at["head"], expect)
        if not a.wait or (not pending and not missing) or time.monotonic() + pause > end:
            break
        time.sleep(pause)
    print(f"PR #{at['pr']} of {a.id}, verified head {at['head'][:12]}")
    for x in statuses:
        if isinstance(x, dict):
            print(f"status {x.get('context')}: {x.get('status')}" + (" (ignored)" if x.get("context") in ignored else ""))
    for r in reviews:
        if isinstance(r, dict):
            sha = r.get("commit_id") or ""
            print(f"review {(r.get('user') or {}).get('login')} {r.get('state')} on {sha[:12]}"
                  + ("" if sha == at["head"] else " (older head, does not count)"))
            print(r.get("body") or "")
    why = gate_problem(pending, failed, missing)
    print(f"GATES: {why}" if why else "GATES: green, ready to merge")
    if a.wait and (pending or missing):
        raise Failed(f"timed out after {a.timeout:g} s: {gate_problem(pending, [], missing)}")


def settle_merged(c, at, head, commit):
    """Move an attempt whose PR a person merged at head; returns the new state. A pr_open or approved attempt is
    merged at its recorded head and kept at any other. An attempt in repair is merged when the newest review at head
    approved it, and head becomes its recorded head; else it stays as it is (#375)."""
    if at["state"] in ("pr_open", "approved"):
        if head != at["head"]:
            move(c, at, "kept", f"merged head {head[:12]} is not the verified head")
            return "kept"
    else:
        review = c.execute("SELECT verdict FROM reviews WHERE attempt=? AND head=? ORDER BY rowid DESC",
                           (at["id"], head)).fetchone()
        if not review or review["verdict"] not in ("pass", "skipped"):
            print(f"{at['id']}: PR #{at['pr']}: merged head {head[:12]} is not the verified head; "
                  f"the attempt stays {at['state']}")
            return at["state"]
        c.execute("UPDATE attempts SET head=? WHERE id=?", (head, at["id"]))
    move(c, at, "merged", f"pr #{at['pr']} merge {commit or proof.UNKNOWN}")
    return "merged"


def settle_gitea(c, job, at):
    try:
        status, info = Gitea(job["repo"]).call("GET", f"/pulls/{at['pr']}")
    except Failed:
        return at["state"]
    if status != 200 or not isinstance(info, dict):
        return at["state"]
    if info.get("merged"):
        return settle_merged(c, at, (info.get("head") or {}).get("sha", ""), info.get("merge_commit_sha"))
    if info.get("state") == "closed" and at["state"] == "pr_open":
        move(c, at, "kept", f"pr #{at['pr']} closed without merge")
        return "kept"
    return at["state"]


def settle_pr(c, job, at):
    """Read the PR state from GitHub or Gitea and move the attempt. Returns the new state."""
    if job["landing"] == "gitea":
        return settle_gitea(c, job, at)
    code, out = gh("pr", "view", str(at["pr"]), "--json", "state,headRefOid,mergeCommit",
                   repo=job["repo"], check=False)
    if code:
        return at["state"]
    info = json.loads(out)
    if info["state"] == "MERGED":
        return settle_merged(c, at, info["headRefOid"], (info.get("mergeCommit") or {}).get("oid"))
    if info["state"] == "CLOSED" and at["state"] == "pr_open":
        move(c, at, "kept", f"pr #{at['pr']} closed without merge")
        return "kept"
    return at["state"]


def pr_checks(job, at, expect=()):
    """D15: (pending, failed) names of the checks GitHub reports on PR at['pr'], read only while the PR head is
    the verified commit (a moved head is Failed). Buckets pass and skipping count as passed, fail and cancel as
    failed, anything else waits; an unreadable answer waits, and so does none posted yet while the head has files
    in .github/workflows (a head without them has no CI to wait for). A name of expect that no check has waits
    too, after the others."""
    n = at["pr"]
    code, out = gh("pr", "view", str(n), "--json", "headRefOid", repo=job["repo"], check=False)
    try:
        sha = "" if code else (json.loads(out).get("headRefOid") or "")
    except (ValueError, AttributeError):
        sha = ""
    if sha != at["head"]:
        raise Failed(f"PR #{n} not merged: PR head {sha[:12] or '?'} is not the verified head {at['head'][:12]}")
    code, out = gh("pr", "checks", str(n), "--json", "name,state,bucket", repo=job["repo"], check=False)
    try:
        checks = json.loads(out)
    except ValueError:
        checks = [] if "no checks reported" in out else None
    if not isinstance(checks, list):
        return ["GitHub did not answer"], []
    pending, failed = [], []
    for x in checks:
        x = x if isinstance(x, dict) else {}
        bucket, name = x.get("bucket"), x.get("name") or "?"
        if bucket in ("fail", "cancel"):
            failed.append(name)
        elif bucket not in ("pass", "skipping"):
            pending.append(name)
    if not checks and git(job["repo"], "ls-tree", "-r", "--name-only", at["head"], ".github/workflows", check=False):
        pending.append("none posted yet")
    posted = {x.get("name") for x in checks if isinstance(x, dict)}
    pending += [not_posted(name) for name in expect if name not in posted]
    return pending, failed


def pr_merge(c, job, at, method, before_merge=None, auto=True, expect=()):
    """D15: merge GitHub PR at['pr'] with --match-head-commit only once every check on the verified head passed
    and each name of expect is among them (pr_checks). Returns (how, pending): "waiting" with the pending check
    names, "auto" when GitHub only queued the merge, "merged". Failed checks, a moved head or a refused merge are
    Failed, logged as merge-refused.
    before_merge, when given, runs once no check is pending or failed, right before gh pr merge; a non-empty str it
    returns is a reason to wait: merge-waiting, ("waiting", [reason]), no gh pr merge. auto=False never queues
    --auto: a refused direct merge is Failed."""
    try:
        pending, failed = pr_checks(job, at, expect)
        if failed:
            raise core.ChecksFailed(f"PR #{at['pr']} checks failed: {', '.join(failed)}")
    except Failed as e:
        event(c, job["id"], at["id"], "merge-refused", str(e))
        c.commit()
        raise
    if pending:
        event(c, job["id"], at["id"], "merge-waiting", f"waiting for checks: {', '.join(pending)}")
        c.commit()
        return "waiting", pending
    wait = before_merge() if before_merge else None
    if isinstance(wait, str) and wait:
        event(c, job["id"], at["id"], "merge-waiting", wait)
        c.commit()
        return "waiting", [wait]
    args = ["pr", "merge", str(at["pr"]), method, "--match-head-commit", at["head"]]
    code, out = gh(*args, repo=job["repo"], check=False)
    if code and not auto:
        event(c, job["id"], at["id"], "merge-refused", tail(out, 3))
        c.commit()
        raise Failed(f"PR #{at['pr']} not merged:\n{tail(out)}")
    if code:
        code2, out2 = gh(*args, "--auto", repo=job["repo"], check=False)
        if code2:
            event(c, job["id"], at["id"], "merge-refused", tail(out2, 3))
            c.commit()
            raise Failed(f"PR #{at['pr']} not merged:\n{tail(out)}\n{tail(out2)}")
        event(c, job["id"], at["id"], "auto-merge", f"pr #{at['pr']}")
        c.commit()
        return "auto", []
    settle_pr(c, job, get_attempt(c, at["id"]))
    c.commit()
    return "merged", []


def pr_waiting(at, how, pending):
    """The line ork land and ork reconcile print for a PR pr_merge left open."""
    if how == "waiting":
        return f"PR #{at['pr']} open, waiting for checks: {', '.join(pending)}"
    return f"PR #{at['pr']} set to auto-merge; ork reconcile settles it"


def merged_tree(job, commit):
    """(tree id of the merge commit, whether it is on the newest base), read under the job's repo lock. A commit that
    is still missing after a fetch of the base may be on another branch of origin, so then every branch is fetched.
    Failed when git cannot read it."""
    repo, tree = job["repo"], f"{commit}^{{tree}}"
    with locked(repo):
        base = fresh_base(job)
        code, out = sh(["git", "-C", repo, "rev-parse", "-q", "--verify", tree], check=False)
        if code:
            if job["landing"] in ("pr", "gitea"):
                git(repo, "fetch", "-q", "origin")
            out = git(repo, "rev-parse", "--verify", tree)
        on_base = sh(["git", "-C", repo, "merge-base", "--is-ancestor", commit, base], check=False)[0] == 0
    return out.strip(), on_base


def prove_merges(c, job, n=None, run=True):
    """The proofs of the job (of its task T<n> only) that must still pass at their merge commit (spec.owed_runs,
    #385): one with the tree of a passed trial counts at once, any other runs there in a fresh worktree after the
    SETUP of attempt_job, or is only named when run is False. Each result is recorded as proof-merged; a merge commit
    that cannot be read, is not on the base or whose SETUP fails gives no record. Returns the lines to print. The
    caller holds no lock."""
    lines = []
    for task, pid, cmd, commit in spec.owed_runs(c, job["id"]):
        if n not in (None, task):
            continue
        at, key, out = f"the merge commit {commit[:12]}", proof.key(pid, cmd), ""
        try:
            tree, on_base = merged_tree(job, commit)
        except (Failed, OSError) as e:
            lines.append(f"{pid} is unproven: {at} cannot be read: {spec.one_line(str(e))}")
            continue
        if not on_base:
            lines.append(f"{pid} is unproven: {at} is not on {job['base']}")
            continue
        tried = proof.seen(c, job["id"], task, "proof-trial", pid, cmd, tree)
        if tried:
            word = "passed"
        elif not run:
            lines.append(f"{pid} is unproven: no passed trial of {at} is recorded; run ork reconcile {job['id']}")
            continue
        else:
            try:
                merged = spec.merge_of(c, job["id"], task)["attempt"]
                err, code, out = proof_run(attempt_job(c, job, merged), commit, cmd, limit=MERGE_PROOF_LIMIT_S)
            except (Failed, Refused, OSError, UnicodeDecodeError) as e:
                err = spec.one_line(str(e))
            if err:
                lines.append(f"{pid} is unproven: its proof could not run at {at}: {err}")
                continue
            word = proof.result(code, out)
        with locked():
            record_check(c, job["id"], task, "proof-merged", key, word == "passed", commit)
            c.commit()
        if word != "passed":
            lines.append(f"{pid} is unproven: its proof {PROOF_FAULTS[word]} at {at} ({job['id']} T{task}):\n"
                         f"$ {cmd}\n{tail(out)}".rstrip())
        elif not tried:
            lines.append(f"the proof of {pid} passed at {at} ({job['id']} T{task})")
    return lines


def print_proven(c, job, n=None):
    """prove_merges and its lines, after what is printed so far: a proof can take minutes, and a command stopped
    meanwhile must still have shown the merge."""
    sys.stdout.flush()
    for line in prove_merges(c, job, n):
        print(line)


landing.bind(cmd_land=cmd_land, settle_pr=settle_pr, Gitea=Gitea, gitea_gates=gitea_gates, fresh_base=fresh_base,
             setup_cmd=setup_cmd, move=move, gh=gh, pr_merge=pr_merge, pr_waiting=pr_waiting, trial_gate=trial_gate,
             prove_merges=prove_merges, record_check=record_check)
claimflow.bind(gh=gh, Gitea=Gitea, is_gitea=is_gitea, origin_parts=origin_parts, gitea_env=gitea_env,
               brief_file=brief_file, brief_paths=brief_paths)


def removable(c, at):
    """(yes/no, why). The only place that decides what may be deleted. An attempt whose loop is not done or
    cancelled is never removable, whatever its state."""
    lp = c.execute("SELECT id, phase, state FROM loops WHERE attempt=? AND state NOT IN ('done','cancelled') "
                   "ORDER BY id LIMIT 1", (at["id"],)).fetchone()
    if lp:
        return False, f"loop live: L{lp['id']} {lp['phase']}/{lp['state']}"
    s = at["state"]
    if s == "merged":
        return True, "merged"
    if s == "superseded":
        return (True, "superseded, task merged") if task_merged(c, at["job"], at["n"]) \
            else (False, "superseded, but its task is not merged yet")
    if s == "discarded":
        return True, "discarded by the user"
    return False, s


def clean_one(c, at, dry):
    """Clean one attempt, or only describe it when dry. Without dry the caller holds the repo lock of the
    attempt's job, taken before the state lock; clean_one takes no lock itself."""
    job = get_job(c, at["job"])
    repo = job["repo"]
    ok, why = removable(c, at)
    if not ok:
        return f"keep   {at['id']} ({why})"
    steps = []
    def keep(why):
        if not dry:
            if at["state"] == "merged":
                c.execute("UPDATE attempts SET note=?, updated=? WHERE id=?", (f"leftover kept: {why}", now(), at["id"]))
            else:
                move(c, at, "kept", why)
        return f"keep   {at['id']} ({why})"

    if at["wt"] and os.path.isdir(at["wt"]):
        if git(at["wt"], "status", "--porcelain", check=False):
            return keep(f"uncommitted files in {at['wt']}")
        steps.append(("worktree", ["git", "-C", repo, "worktree", "remove", at["wt"]]))
    local = git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{at['branch']}", check=False)
    if local:
        if at["state"] == "merged" and sh(["git", "-C", repo, "merge-base", "--is-ancestor", local,
                                           base_ref(job)], check=False)[0] == 0:
            steps.append(("branch", ["git", "-C", repo, "branch", "-D", at["branch"]]))
        elif local == at["head"]:
            steps.append(("branch", ["git", "-C", repo, "branch", "-D", at["branch"]]))
        else:
            return keep(f"branch tip {local[:12]} != recorded head; unreviewed commits")
    if job["landing"] in ("pr", "gitea"):
        remote = sh(["git", "-C", repo, "ls-remote", "--heads", "origin", at["branch"]], check=False)[1].strip()
        if remote:
            if at["pr"] and at["state"] != "merged":
                steps.append(("close pr", (lambda: gitea_close(repo, at["pr"])) if job["landing"] == "gitea"
                              else [GH, "pr", "close", str(at["pr"])]))
            steps.append(("remote", ["git", "-C", repo, "push", "-q", "origin", "--delete", at["branch"]]))
    label = f"remove {at['id']} ({why}): " + (", ".join(s for s, _ in steps) or "nothing left")
    if dry:
        return label
    if at["state"] != "merged":
        event(c, at["job"], at["id"], "removed", f"head {at['head']} branch {at['branch']} pr {at['pr']}")
    for name, cmd in steps:
        cmd() if callable(cmd) else sh(cmd, cwd=repo)
    move(c, at, "cleaned")
    git(repo, "worktree", "prune", check=False)
    parent = os.path.dirname(at["wt"] or "")
    for d in (parent, os.path.dirname(parent)):
        with contextlib.suppress(OSError):
            os.rmdir(d)
    return label


def gitea_close(repo, n):
    status, body = Gitea(repo).call("PATCH", f"/pulls/{n}", {"state": "closed"})
    if status not in (200, 201):
        raise Failed(f"Gitea did not close PR #{n} (HTTP {status}): {message(body)}")


def cmd_clean(a):
    c0 = db()
    with repo_locks(c0, get_attempt(c0, a.id)["job"] if a.id else a.job), locked():
        c = db()
        rows = [get_attempt(c, a.id)] if a.id else c.execute(
            "SELECT * FROM attempts WHERE state IN ('merged','superseded','discarded')"
            + (" AND job=?" if a.job else ""), ((a.job,) if a.job else ())).fetchall()
        for at in rows:
            print(clean_one(c, at, a.dry_run))
        c.commit()


def cmd_reconcile(a):
    """Settle every job (settle_jobs), then run the proofs owed at merge commits (#418): a proof can take long and
    must keep no job from being settled. A failed settle is named before the proofs and raised only after them."""
    with locked():
        c = db()
        jobs = [get_job(c, a.job)] if a.job else c.execute("SELECT * FROM jobs WHERE state IN ('next','open')").fetchall()
    error = None
    try:
        settle_jobs(c, jobs)
    except (Failed, Refused) as e:
        c.rollback()
        print("a job could not be settled, the proofs run first: " + str(e).partition("\n")[0], file=sys.stderr)
        error = e
    for job in jobs:
        print_proven(c, get_job(c, job["id"]))
    if error:
        raise error


def settle_jobs(c, jobs):
    """Per job: settle its PRs and crashed attempts, merge what was asked for and clean up."""
    for job in jobs:
        to_merge = []
        with locked():
            if job["landing"] == "gitea" and job["repo"]:
                install_credential_helper(job["repo"])
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND pr IS NOT NULL AND state IN "
                                "('pr_open','approved','live','verified','review_block')", (job["id"],)).fetchall():
                state = settle_pr(c, job, at)
                if state != at["state"] or at["state"] in ("pr_open", "approved"):
                    print(f"{at['id']}: {at['state']} -> {state}")
                asked = c.execute("SELECT detail FROM events WHERE ref=? AND kind='merge-asked' ORDER BY rowid DESC",
                                  (at["id"],)).fetchone()
                if state == "pr_open" and job["landing"] != "gitea" and asked:
                    to_merge.append((at["id"], asked["detail"]))
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND state='planned'",
                                (job["id"],)).fetchall():
                if at["wt"] and os.path.isdir(at["wt"]):
                    move(c, at, "live", "worktree found after crash")
                else:
                    move(c, at, "failed", "crashed before its worktree was made")
                print(f"{at['id']}: planned -> {get_attempt(c, at['id'])['state']}")
            c.commit()
        for aid, method in to_merge:
            with locked(job["repo"]):
                at = get_attempt(c, aid)
                if at["state"] != "pr_open":
                    continue
                try:
                    how, pending = pr_merge(c, job, at, method, expect=hand_expect(c, at),
                                            before_merge=lambda: trial_gate(c, attempt_job(c, job, aid), at))
                except (Failed, Refused) as e:
                    print(e)
                    continue
                print(f"MERGED {aid} as PR #{at['pr']}" if how == "merged" else pr_waiting(at, how, pending))
        with repo_locks(c, job["id"]), locked():
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND state IN "
                                "('merged','superseded','discarded')", (job["id"],)).fetchall():
                print(clean_one(c, at, False))
            c.commit()


def cmd_discard(a):
    with repo_locks(db(), a.job), locked():
        c = db()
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
                event(c, a.job, at["id"], "discarded", f"head {at['head']} branch {at['branch']} pr {at['pr']}")
            print(clean_one(c, get_attempt(c, at["id"]), False))
        c.execute("UPDATE jobs SET state='discarded', closed=? WHERE id=?", (now(), a.job))
        event(c, a.job, a.job, "job-discarded", a.reason or "")
        c.commit()


def cmd_cleanup(a):
    c = db()
    print("== from the ledger ==")
    for at in c.execute("SELECT * FROM attempts WHERE state != 'cleaned' ORDER BY job, n, a").fetchall():
        print(clean_one(c, at, True))
    print("== not mine (never touched) ==")
    known_wt = {r["wt"] for r in c.execute("SELECT wt FROM attempts")}
    for repo in {r["repo"] for r in c.execute("SELECT repo FROM jobs WHERE repo IS NOT NULL")}:
        for line in git(repo, "worktree", "list", "--porcelain", check=False).splitlines():
            if line.startswith("worktree "):
                p = line[9:]
                if p != repo and p not in known_wt:
                    print(f"{repo}: worktree {p}")
    if not a.dry_run:
        print("== cleaning ==")
        with repo_locks(db()), locked():
            c = db()
            for at in c.execute("SELECT * FROM attempts WHERE state IN ('merged','superseded','discarded')"):
                print(clean_one(c, at, False))
            c.commit()


def cmd_close(a):
    with repo_locks(db(), a.job), locked():
        c = db()
        job = get_job(c, a.job)
        open_tasks = [t for t in c.execute("SELECT * FROM tasks WHERE job=?", (a.job,))
                      if not task_merged(c, a.job, t["n"]) and t["state"] != "cancelled"]
        if open_tasks:
            raise Refused("not final: " + ", ".join(f"T{t['n']} {t['state']}" for t in open_tasks))
        live = c.execute(f"SELECT id FROM attempts WHERE job=? AND state IN ({','.join('?' * len(OPEN_STATES))})",
                         (a.job, *OPEN_STATES)).fetchall()
        if live:
            raise Refused("live attempts: " + ", ".join(r["id"] for r in live))
        fus = c.execute("SELECT id, text FROM notes WHERE job=? AND kind='followup' AND state='open' ORDER BY id",
                        (a.job,)).fetchall()
        if fus:
            raise Refused(f"{len(fus)} open follow-ups; triage each before closing: ork followups {a.job} --promote "
                          f"<draft job> moves them into a draft plan, ork note-close {a.job} N<id> --reason '<why "
                          "not>' drops one\n" + "\n".join(f"- N{f['id']} {f['text']}" for f in fus))
        base = fresh_base(job)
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
        cleaned = [clean_one(c, at, False) for at in c.execute(
            "SELECT * FROM attempts WHERE job=? AND state IN ('merged','superseded','discarded')", (a.job,)).fetchall()]
        kept = c.execute("SELECT id, state, note FROM attempts WHERE job=? AND state='kept'", (a.job,)).fetchall()
        prs = c.execute(f"SELECT a.pr FROM attempts a WHERE a.job=? AND a.pr IS NOT NULL AND {core.MERGED_ATTEMPT}",
                        (a.job,)).fetchall()
        skipped = c.execute("SELECT r.attempt, r.thread FROM reviews r JOIN attempts t ON t.id = r.attempt "
                            "WHERE t.job=? AND r.verdict='skipped' ORDER BY r.rowid", (a.job,)).fetchall()
        for t in c.execute("SELECT n FROM tasks WHERE job=?", (a.job,)).fetchall():
            if task_merged(c, a.job, t["n"]):
                c.execute("UPDATE tasks SET state='merged' WHERE job=? AND n=?", (a.job, t["n"]))
        c.execute("UPDATE jobs SET state='done', closed=? WHERE id=?", (now(), a.job))
        event(c, a.job, a.job, "job-closed", f"proof {base[:12]}")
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
    print_promises(db(), job)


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
    c = db()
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


CONFIG_KEYS = {
    "harness": "where orkestra runs: t3, claude-code, codex or other",
    "dispatch": "how to start a background worker in this harness (free text)",
    "model.lookup": "model for lookups (find, list)",
    "model.scout": "model for research and bug mechanisms",
    "model.implement": "model for normal implementation",
    "model.hard": "model for hard implementation (see the hard triggers)",
    "model.plan": "model for planning",
    "model.review": "model for every review",
    "model.design": "model for UI and UX design",
    "model.write": "model for prose (docs, READMEs, release notes) and for reviewing prose",
    "language": "language to talk to the user in",
    "authorized": "default authorizations, comma separated",
    "parallel": "max workers at once, or none for no cap",
    "limit.collapse_lines": "max changed lines of a collapsed attempt (default 40)",
    "limit.fix_lines": "max changed lines of a fix after a review block (default 10)",
    "watchdog.stale_minutes": "minutes without an ork event before a run counts as stalled (default 15)",
    "watchdog.wake": "shell command ork watchdog runs on a stall (gets ORK_WATCHDOG_REASON), e.g. notify-send",
}


def cmd_config_set(a):
    if a.key not in CONFIG_KEYS and loop_key(a.key) is None:
        raise Usage(f"unknown key {a.key}; known: {', '.join([*CONFIG_KEYS, *LOOP_KEYS])}")
    check_value(a.key, a.value)
    with locked():
        c = db()
        c.execute("INSERT OR REPLACE INTO config VALUES(?,?,?)", (a.key, a.value, now()))
        event(c, None, "config", a.key, a.value)
        c.commit()
    print(f"{a.key} = {a.value}")


def cmd_config_show(a):
    c = db()
    rows = {r["key"]: r["value"] for r in c.execute("SELECT * FROM config")}
    if not rows:
        print("no profile yet: run the orkestra-setup skill, or use the defaults in references/protocol.md and references/harnesses.md")
        return
    for k, why in CONFIG_KEYS.items():
        print(f"{k} = {rows.get(k, '(default)')}    # {why}")


def cmd_log(a):
    c = db()
    q = "SELECT * FROM events" + (" WHERE job=?" if a.job else "") + " ORDER BY rowid DESC LIMIT ?"
    for e in reversed(c.execute(q, ((a.job,) if a.job else ()) + (a.n,)).fetchall()):
        print(f"{e['ts']} {e['ref']} {e['kind']} {e['detail']}")


def cmd_program_new(a):
    with locked():
        c = db()
        if c.execute("SELECT 1 FROM programs WHERE id=?", (a.id,)).fetchone():
            raise Usage(f"program {a.id} exists")
        if c.execute("SELECT 1 FROM jobs WHERE id=?", (a.id,)).fetchone():
            raise Usage(f"{a.id} is a job; pick another program id")
        c.execute("INSERT INTO programs VALUES(?,?,?)", (a.id, a.title, now()))
        event(c, a.id, a.id, "program", a.title)
        c.commit()
    print(f"{a.id} | decisions here are P<n> and bind every job you put in it (ork plan-set <job> --program {a.id})")


def cmd_program_show(a):
    c = db()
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


def cmd_followups(a):
    """List a job's open follow-ups; --promote moves them into a draft plan (created when
    missing, in the same program) and closes them here."""
    with locked():
        c = db()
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
            event(c, a.promote, a.promote, "draft", a.title or f"Follow-ups from {a.job}")
        for f in fus:
            cur = c.execute("INSERT INTO notes(job, kind, text, source, state, ts) VALUES(?,?,?,?,?,?)",
                            (a.promote, "followup", f["text"], f"{a.job} N{f['id']}" + (f" | {f['source']}" if f["source"] else ""),
                             "open", now()))
            c.execute("UPDATE notes SET state='closed' WHERE id=?", (f["id"],))
            event(c, a.job, f"N{f['id']}", "closed", f"promoted to {a.promote} N{cur.lastrowid}")
        c.commit()
    print(f"{len(fus)} follow-ups moved to draft {a.promote}")


def check_passed(c, job, n, kind, key=None):
    """The newest check of this kind (and key) passed."""
    q = "SELECT ok FROM checks WHERE job=? AND kind=?" + (" AND n=?" if n is not None else "") \
        + (" AND key=?" if key is not None else "") + " ORDER BY rowid DESC LIMIT 1"
    r = c.execute(q, tuple(x for x in (job, kind, n, key) if x is not None)).fetchone()
    return bool(r and r["ok"])


queue.bind(brief_paths=brief_paths, brief_key=brief_key, check_passed=check_passed)


def report(problems, warnings, ok_line, fail_line):
    for w in warnings:
        print(f"warning: {w}")
    if problems:
        raise Failed(fail_line + "\n- " + "\n- ".join(problems))
    print(ok_line)


def cmd_preflight(a):
    """Before a job's first attempt: is the plan written against the world as it is?
    Fetches origin, shows how far the base moved since the plan was made (and which of
    those commits touch the tasks' paths), checks git identity and landing access, and
    runs SETUP and the suite on the newest base in a throwaway worktree."""
    c = db()
    job = get_job(c, a.job)
    if not job["repo"]:
        raise Usage(f"{a.job} has no repo (ork plan-set {a.job} --repo ...)")
    repo, problems, warnings, info = job["repo"], [], [], []
    has_origin = sh(["git", "-C", repo, "remote", "get-url", "origin"], check=False)[0] == 0
    if has_origin:
        code, out = sh(["git", "-C", repo, "fetch", "-q", "origin"], check=False)
        if code:
            problems.append("git fetch origin failed: " + tail(out, 3))
    if job["landing"] in ("pr", "gitea") or has_origin:
        local = git(repo, "rev-parse", "-q", "--verify", f"refs/heads/{job['base']}", check=False)
        remote = git(repo, "rev-parse", "-q", "--verify", f"refs/remotes/origin/{job['base']}", check=False)
        if local and remote and local != remote:
            behind = git(repo, "rev-list", "--count", f"{local}..{remote}", check=False) or "0"
            ahead = git(repo, "rev-list", "--count", f"{remote}..{local}", check=False) or "0"
            if behind != "0":
                warnings.append(f"local {job['base']} is {behind} commits behind origin/{job['base']} (ahead {ahead}): "
                                "plans and briefs written against the local checkout may be stale")
    base = git(repo, "rev-parse", base_ref(job), check=False)
    if not base:
        problems.append(f"base {base_ref(job)} does not exist")
    else:
        since = job["created"]
        paths = []
        for t in c.execute("SELECT brief_text FROM tasks WHERE job=? AND state != 'cancelled'", (a.job,)):
            paths += [(":(glob)" + p) if any(ch in p for ch in "*?[") else p for p in brief_paths(t["brief_text"] or "")]
        moved = git(repo, "log", "--format=%h %ad %s", "--date=format:%Y-%m-%d %H:%M",
                    f"--since={since}", base, check=False).splitlines() if since else []
        if moved:
            info.append(f"{len(moved)} commits on {base_ref(job)} since the plan was made ({since}); newest: "
                        + "; ".join(moved[:5]))
            if paths:
                touching = git(repo, "log", "--format=%h %s", f"--since={since}", base, "--", *sorted(set(paths)),
                               check=False).splitlines()
                if touching:
                    warnings.append(f"{len(touching)} of them touch task paths (re-read the briefs): "
                                    + "; ".join(touching[:10]))
    for key in ("user.name", "user.email"):
        if not git(repo, "config", key, check=False):
            problems.append(f"git {key} is not set for {repo}: commits by workers and ork will fail")
    if job["landing"] == "gitea":
        try:
            st, _ = Gitea(repo).call("GET", "")
            if st != 200:
                problems.append(f"Gitea API answered HTTP {st} for the repository")
        except (Usage, Refused, Failed) as e:
            problems.append(f"Gitea access: {e}")
    elif job["landing"] == "pr" and gh("auth", "status", check=False)[0] != 0:
        problems.append("gh auth status fails: PR landing needs it")
    if base and not problems and not a.no_run:
        def go(wt):
            err = run_setup(job, wt)
            if err:
                return [err]
            if job["suite"]:
                code, out = sh(job["suite"], cwd=wt, check=False)
                if code:
                    return [f"the suite fails on the base {base[:12]} before any change:\n$ {job['suite']}\n{tail(out)}"]
                if git(wt, "status", "--porcelain"):
                    return ["SETUP or the suite leave files behind on the base (add them to .gitignore, or "
                            "every verify fails):\n" + git(wt, "status", "--porcelain")]
            return []
        problems += in_fresh_worktree(job, base, go)
    for line in info:
        print(line)
    with locked():
        c = db()
        record_check(c, a.job, None, "preflight", base or "", not problems and not a.no_run,
                     "; ".join(p.splitlines()[0] for p in problems) or f"base {base[:12]}")
        c.commit()
    report(problems, warnings, f"PREFLIGHT OK {a.job} | base {base_ref(job)} at {base[:12]}"
           + (" | setup and suite not run (--no-run): this does not unlock attempt-new" if a.no_run
              else " | setup and suite pass"),
           "PREFLIGHT FAILED")


BRIEF_FIELDS = {"implement": ("ROLE", "TASK", "EDIT", "CREATE", "ACCEPT"),
                "design": ("ROLE", "TASK", "EDIT", "CREATE", "ACCEPT")}
TEST_NAME = re.compile(r"(^|[/_.-])(tests?|specs?)([/_.-]|$)|_test\.|\.test\.|_spec\.|\.spec\.")
ALLOW_PROTECTED = re.compile(r"^ALLOW-PROTECTED:[ \t]*(\S.*?)[ \t]*$", re.M)
LAND_TEXT_GIT = ("log", "show", "shortlog", "rev-list")
LAND_TEXT_OPTS = ("--format", "--pretty", "--oneline", "--grep")


def split_commands(text):
    parts, buf, quote, i, text = [], [], None, 0, text.strip()
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == "\\" and i + 1 < len(text):
            buf.append(text[i:i + 2])
            i += 1
        elif text[i:i + 2] in ("&&", "||") or ch in ";|\n":
            sep = text[i:i + 2] if text[i:i + 2] in ("&&", "||") else ch
            parts += [" ".join("".join(buf).split()), sep]
            buf = []
            i += len(sep)
            continue
        else:
            buf.append(ch)
        i += 1
    parts.append(" ".join("".join(buf).split()))
    return parts


def command_tokens(parts):
    out = []
    for cmd in parts[::2]:
        try:
            out.append(shlex.split(cmd))
        except ValueError:
            continue
    return out


def deny_hits(cmd, rules):
    cmd = (cmd or "").strip()
    if not cmd:
        return []
    parts = [" ".join(cmd.split())] + [p for p in split_commands(cmd)[::2] if p]
    hits = []
    for rule in rules:
        body = rule[len("Bash("):-1]
        if body.endswith(":*"):
            hit = any(p.startswith(body[:-2]) for p in parts)
        else:
            hit = any(fnmatch.fnmatchcase(p, body) for p in parts)
        if hit and rule not in hits:
            hits.append(rule)
    return hits


def land_text_part(cmd):
    for part in split_commands(cmd or "")[::2]:
        toks = command_tokens([part])
        if not toks:
            continue
        words = toks[0]
        names = [os.path.basename(w) for w in words]
        for i, name in enumerate(names):
            if name == "gh" and words[i + 1:i + 2] == ["pr"]:
                return part
            if name == "git" and any(w in LAND_TEXT_GIT for w in words[i + 1:]) \
                    and any(w.startswith(LAND_TEXT_OPTS) for w in words[i + 1:]):
                return part
    return None


def go_test_hides_skips(cmd):
    """True when cmd has a `go test` whose output does not show its skipped tests."""
    for words in command_tokens(split_commands(cmd)):
        for i, word in enumerate(words):
            if os.path.basename(word) != "go":
                continue
            at = i + 3 if words[i + 1:i + 2] == ["-C"] else i + 1
            if words[at:at + 1] == ["test"]:
                args = set(words[at + 1:])
                if not args & {"-v", "-v=true", "-test.v", "-test.v=true"} \
                        or args & {"-json", "--json", "-json=true", "--json=true"}:
                    return True
    return False


def accept_repeats(accept, suite):
    accept, suite = (accept or "").strip(), (suite or "").strip()
    if not accept or not suite:
        return []
    a_parts, s_parts = split_commands(accept), split_commands(suite)
    n = len(s_parts)
    for i in range(0, len(a_parts) - n + 1, 2):
        if a_parts[i:i + n] == s_parts:
            return [f"the SUITE command `{suite}`"]
    s_tokens = {t for toks in command_tokens(s_parts) for t in toks}
    a_cmds = command_tokens(a_parts)
    a_tokens = {t for toks in a_cmds for t in toks}
    is_glob = lambda t: len(t) > 1 and any(ch in t for ch in "*?[") and not t.startswith("-")
    globs = sorted(t for t in s_tokens if is_glob(t))
    found = [f"`{g}`" for g in globs if g in a_tokens]
    for toks in a_cmds:
        for i, tok in enumerate(toks):
            if tok.startswith("-") or ("/" not in tok and "." not in tok) or any(ch in tok for ch in "*?[") \
                    or not TEST_NAME.search(tok) or not all(x.startswith("-") for x in toks[i + 1:]):
                continue
            if (tok in s_tokens or any(fnmatch.fnmatch(tok, g) for g in globs)) and f"`{tok}`" not in found:
                found.append(f"`{tok}`")
    return found


def cmd_brief_check(a):
    """Lint one task's brief before dispatch: the fields the protocol needs, EDIT paths that
    exist on the base and CREATE paths that do not, every --uses decision present in the plan
    and named in the brief, test files beside EDIT paths that are out of scope (warning), tests
    outside the scope that pin the EDIT files' names or the CHANGES: tokens (warning), and
    ACCEPT failing on the newest base (a passing ACCEPT proves nothing). EDIT/CREATE paths that
    match loop.protected_globs are a problem unless the brief has an ALLOW-PROTECTED: <reason>
    line, an ACCEPT or SUITE that matches the round Bash deny is a warning, and an ACCEPT that
    reads commit or PR text is a problem. The brief carries the PROOF line of every promise the task
    covers and no other PROOF line of a promise, and each proof command runs alone on the base and
    must not pass or only skip there (recorded as proof-red)."""
    c = db()
    job = get_job(c, a.job)
    t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone()
    if not t:
        raise Usage(f"no task T{a.n} in {a.job}")
    cfg = loop_config(c, a.job, a.n)
    text, problems, warnings = t["brief_text"] or "", [], []
    if not text:
        problems.append("no brief stored: ork task-add ... --brief <file>")
    keys = {m.group(1) for m in re.finditer(r"^([A-Z][A-Z ]*[A-Z]):", text, re.M)}
    for k in BRIEF_FIELDS.get(t["role"], ()):
        if k not in keys:
            problems.append(f"the brief has no {k}: line")
    if re.search(r"co-authored-by|generated with", text, re.I):
        problems.append("the brief asks for an attribution line; worker-rules rule 11 forbids it")
    base = fresh_base(job) if job["repo"] else ""
    if base:
        tree = set(git(job["repo"], "ls-tree", "-r", "--name-only", base).splitlines())
        dirs = {os.path.dirname(p) for p in tree}
        scope = brief_paths(text)
        protected = [g.strip() for g in cfg["loop.protected_globs"][0].split(",") if g.strip()]
        allow = ALLOW_PROTECTED.search(text)
        for line in text.splitlines():
            m = re.match(r"^(EDIT|CREATE):\s*(.*)$", line)
            if not m:
                continue
            for e in (x for x in brief_paths(line) if x):
                globby = any(ch in e for ch in "*?[")
                hits = sorted(p for p in tree if match_globs(p, [e])) if globby else [e]
                for p in hits:
                    g = next((g for g in protected if match_globs(p, [g])), None)
                    if g:
                        hit = f"{m.group(1)} {p} matches loop.protected_globs ({g}): a loop round cannot edit it"
                        if allow:
                            warnings.append(f"{hit}; allowed by ALLOW-PROTECTED: {allow.group(1)}")
                        else:
                            problems.append(f"{hit}; do this change outside the loop, drop it, or add a line "
                                            "ALLOW-PROTECTED: <reason>")
                if m.group(1) == "EDIT":
                    if globby and not any(match_globs(p, [e]) for p in tree):
                        warnings.append(f"EDIT {e} matches nothing on the base")
                    elif not globby and e not in tree and e.rstrip("/") not in dirs:
                        problems.append(f"EDIT {e} does not exist on {base_ref(job)} {base[:12]} (stale brief, "
                                        "or it belongs under CREATE)")
                elif not globby and e in tree:
                    warnings.append(f"CREATE {e} already exists on the base")
        for e in scope:
            if any(ch in e for ch in "*?[") or e not in tree:
                continue
            d = os.path.dirname(e)
            for p in sorted(tree):
                if os.path.dirname(p) == d and p != e and TEST_NAME.search(os.path.basename(p)) \
                        and not in_scope(p, scope):
                    warnings.append(f"{p} sits beside EDIT {e} and is out of scope: if the change breaks or must "
                                    "cover it, add it to EDIT")
    plan_ds = {f"D{r['n']}" for r in c.execute("SELECT n FROM decisions WHERE job=?", (a.job,))}
    if job["program"]:
        plan_ds |= {f"P{r['n']}" for r in c.execute("SELECT n FROM decisions WHERE job=?", (job["program"],))}
    for u in [x for x in (t["uses"] or "").split(",") if x]:
        if u not in plan_ds:
            problems.append(f"--uses {u}: no such decision in {a.job}" + (f" or {job['program']}" if job["program"] else ""))
        elif not re.search(rf"\b{u}\b", text):
            warnings.append(f"the task uses {u} but the brief does not carry it under DECISIONS")
    repeats = accept_repeats(t["accept"], job["suite"])
    if repeats:
        warnings.append("ACCEPT repeats the SUITE: " + ", ".join(repeats) + "; keep only the new test class in ACCEPT")
    for label, cmd in (("ACCEPT", t["accept"]), ("SUITE", job["suite"])):
        hits = deny_hits(cmd, ORK_BASH_DENY)
        if hits:
            warnings.append(f"{label} matches the round Bash deny {', '.join(hits)}: green cannot run it in a "
                            "round (ork's verify step runs it outside the round); give green a command it can "
                            "run under PITFALLS")
    part = land_text_part(t["accept"])
    if part:
        problems.append(f"ACCEPT reads commit or PR text (`{part}`): ork writes that text when it lands, after "
                        "verify ran ACCEPT; test the code that writes it instead")
    problems += proof.problems(c, a.job, a.n, text)
    proofs = proof.proofs(c, a.job, a.n)
    for pid, cmd in proofs:
        part = land_text_part(cmd)
        if part:
            problems.append(f"the proof of {pid} reads commit or PR text (`{part}`): ork writes that text when it "
                            "lands, after the proof ran; test the code that writes it instead")
        if go_test_hides_skips(cmd):
            problems.append(f"the proof of {pid}: go test without -v does not show skipped tests (and -json hides "
                            "the summary)")
        hits = deny_hits(cmd, ORK_BASH_DENY)
        if hits:
            warnings.append(f"PROOF {pid} matches the round Bash deny {', '.join(hits)}: green cannot run it in a "
                            "round; give green a command it can run under PITFALLS")
    if t["role"] == "implement" and job["repo"] and not spec.stored_covers(c, a.job, a.n) \
            and c.execute("SELECT 1 FROM specs").fetchone() \
            and c.execute("SELECT 1 FROM specs WHERE repo=?", (spec.root_of(job["repo"]),)).fetchone():
        warnings.append(f"the task builds no promise, and {job['repo']} has specs: tie it with ork task-add --covers")
    changes = brief_changes(text)
    clean, setup_failed, red = not problems, [], []
    run_accept = bool(clean and t["accept"])
    scan = bool(base and (changes or any(e.endswith(".py") and not any(ch in e for ch in "*?[")
                                         for e in scope)))
    if base and (run_accept or scan):
        def go(wt):
            if scan:
                for p, n, why in pinned_tests(wt, scope, changes):
                    warnings.append(f"pinned: {p}:{n} ({why})")
            if not run_accept:
                return []
            err = run_setup(job, wt)
            if err:
                setup_failed.append(err)
                return [err]
            code, out = sh(t["accept"], cwd=wt, check=False)
            if code == 0:
                return [f"ACCEPT passes on the base {base[:12]} before any change, so it proves nothing:\n"
                        f"$ {t['accept']}\n{tail(out, 5)}"]
            print(f"BEFORE on {base[:12]}: $ {t['accept']} -> exit {code}\n{tail(out, 5)}")
            return []
        problems += in_fresh_worktree(job, base, go)
    if base and clean and not setup_failed:
        for pid, cmd in proofs:
            err, code, out = proof_run(job, base, cmd)
            if err:
                problems.append(f"the proof of {pid} did not run: {err}")
                break
            word = proof.result(code, out)
            red.append((proof.key(pid, cmd), word in ("failed", "no test")))
            shown = f"\n$ {cmd}\n{tail(out, 5)}"
            if word == "passed":
                problems.append(f"the proof of {pid} passes on the base {base[:12]} before any change, so it proves "
                                f"nothing:{shown}")
            elif word == "skipped":
                problems.append(f"the proof of {pid} has only skipped tests on the base {base[:12]}, so ork cannot "
                                f"tell whether it failed:{shown}")
            else:
                print(f"PROOF {pid} on {base[:12]}: $ {cmd} -> exit {code}"
                      + (", no test ran" if word == "no test" else ""))
                if code in (126, 127):
                    warnings.append(f"the proof of {pid} could not start (exit {code}): check the command")
    with locked():
        c = db()
        for key, ok in red:
            record_check(c, a.job, a.n, "proof-red", key, ok, base)
        record_check(c, a.job, a.n, "brief", brief_key(text, t["accept"]), not problems,
                     "; ".join(p.splitlines()[0] for p in problems) or "ok")
        if not problems:
            queue.record_seen(c, a.job, a.n, brief_key(text, t["accept"]), queue.gate_values(job, cfg))
        c.commit()
    report(problems, warnings, f"BRIEF OK {a.job} T{a.n} | hash {brief_hash(text)} | ork dispatch can use it",
           f"BRIEF CHECK FAILED {a.job} T{a.n}")


def rules_line():
    return (f"Read {os.path.join(SKILL_DIR, 'references', 'worker-rules.md')} completely before anything else. "
            "It is binding. A report that breaks it is rejected unread. A claim without a source is not accepted.")


def cmd_dispatch(a):
    """Print the dispatch for an attempt's worker, built from the database, and record it.
    Start the worker with exactly this text. implement: needs a passed brief-check of the
    stored brief. review: the attempt must be verified; the round and the DIFF come from ork."""
    with locked():
        c = db()
        at = get_attempt(c, a.id)
        job = get_job(c, at["job"])
        t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
        if t["state"] == "proposed":
            raise Refused(f"T{at['n']} is proposed; a proposed task is not dispatched until it is approved")
        text = t["brief_text"]
        if not text:
            raise Refused(f"T{at['n']} has no stored brief (ork task-add --brief)")
        h = brief_hash(text)
        path = brief_file(at["job"], at["n"], text)
        if a.role == "implement":
            if at["state"] != "live":
                raise Refused(f"{a.id} is {at['state']}; an implement worker starts on a live attempt")
            if not check_passed(c, at["job"], at["n"], "brief", brief_key(text, t["accept"])):
                raise Refused(f"the stored brief of T{at['n']} (hash {h}) has not passed a brief-check with its "
                              f"current ACCEPT: ork brief-check {at['job']} {at['n']}")
            lines = [rules_line(), f"Then read {path} completely. It is your task.",
                     f"REPO: {at['wt']}. Your shell may start elsewhere: run every command as `cd {at['wt']} && "
                     "<command>`, and never read or write outside REPO except the brief file.",
                     f"SETUP: {setup_cmd(job) or 'none'}",
                     f"COMMIT: yes, on your current branch, message \"{t['title']}\". No Co-Authored-By line and "
                     "no AI or tool attribution."]
            if a.previous_failure:
                lines += ["PREVIOUS ATTEMPT FAILED:", open(a.previous_failure).read().rstrip(),
                          "Fix this. Everything else in the brief still holds."]
            rnd, head = None, at["head"]
        else:
            if at["state"] != "verified":
                raise Refused(f"{a.id} is {at['state']}; a reviewer starts on a verified attempt (ork verify)")
            rnd, prev = review_round(c, at)
            if rnd > 2:
                raise Refused("round limit: this attempt already had 2 review rounds")
            head = at["head"]
            if rnd == 2 and prev and prev["head"]:
                diff = f"git diff {prev['head']} {head}   (the fix only)"
            else:
                diff = f"git diff {at['base_sha']} {head}"
            lines = [rules_line(), "ROLE: review",
                     f"REPO: {at['wt']}. Run every command as `cd {at['wt']} && <command>`. Do not edit, commit or "
                     "leave files behind.",
                     f"DIFF: {diff}",
                     f"ORIGINAL BRIEF: read {path} completely. Its ROLE line is the implementer's; your ROLE is "
                     "review. Its DECISIONS are binding on the change: a change that breaks one is a critical issue.",
                     f"ROUND: {rnd}"]
            if rnd == 2:
                if not a.previous_blockers:
                    raise Usage("round 2 needs --previous-blockers <file> with the round-1 blocking findings, verbatim")
                lines += ["PREVIOUS BLOCKERS (check each: fixed | not fixed, with proof):",
                          open(a.previous_blockers).read().rstrip()]
        out = "\n".join(lines) + "\n"
        c.execute("INSERT INTO dispatches(attempt, role, round, head, hash, path, ts) VALUES(?,?,?,?,?,?,?)",
                  (a.id, a.role, rnd, head, h, path, now()))
        event(c, at["job"], a.id, "dispatch", f"{a.role}" + (f" r{rnd}" if rnd else "") + f" brief {h}")
        c.commit()
    print(out, end="")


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
        me = f"{shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(__file__))}"
        env = "".join(f"Environment={k}={shlex.quote(os.environ[k])}\n" for k in ("ORK_STATE", "ORK_WORKTREES")
                      if k in os.environ)
        print(f"# ~/.config/systemd/user/orkestra-watchdog.service\n[Unit]\nDescription=orkestra watchdog\n\n"
              f"[Service]\nType=oneshot\n{env}ExecStart={me} watchdog\n\n"
              f"# ~/.config/systemd/user/orkestra-watchdog.timer\n[Unit]\nDescription=orkestra watchdog every 5 min\n\n"
              f"[Timer]\nOnBootSec=5min\nOnUnitActiveSec=5min\n\n[Install]\nWantedBy=timers.target\n\n"
              "# then: systemctl --user daemon-reload && systemctl --user enable --now orkestra-watchdog.timer")
        return
    wake_cmd, woke = None, None
    with locked():
        c = db()
        stale = a.stale or limit(c, "watchdog.stale_minutes")
        lines, stalled = stall_report(c, stale)
        wake = c.execute("SELECT value FROM config WHERE key='watchdog.wake'").fetchone()
        if stalled and wake and wake["value"].strip():
            last = c.execute("SELECT MAX(ts) FROM events WHERE kind='watchdog-wake'").fetchone()[0]
            if not last or minutes_between(last, now()) >= stale:
                wake_cmd = wake["value"]
                event(c, None, "watchdog", "watchdog-wake", "; ".join(lines)[:300])
                c.commit()
    if wake_cmd:
        code, out = sh(wake_cmd, check=False, env=dict(os.environ, ORK_WATCHDOG_REASON="; ".join(lines)))
        woke = f"wake command exit {code}" + (f": {tail(out, 3)}" if code else "")
    print("\n".join(lines))
    if woke:
        print(woke)
    if stalled:
        raise Failed("orkestra run stalled")


def cmd_handoff(a):
    """A short, complete state block for a fresh or compacted orchestrator session: read it
    instead of trusting a summary."""
    c = db()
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


ROUND_READ_ONLY = {"plans", "plan-show", "program-show", "run-show", "attempt-show", "uses", "ready", "status",
                   "log", "config-show", "handoff", "loops", "loop show", "loop config", "loop event",
                   "memory list", "spec show", "spec gaps"}


def round_guard(argv):
    """S2: with ORK_ROUND set and ORK_ROUND_STATE equal to the state dir this ork resolves, refuse every command
    not in ROUND_READ_ONLY (unknown ones too), before argparse sees it. Another state dir is not affected."""
    rs = os.environ.get("ORK_ROUND_STATE")
    if not os.environ.get("ORK_ROUND") or not rs or os.path.realpath(STATE) != os.path.realpath(
            os.path.expanduser(rs)):
        return
    words = [w for w in argv if not w.startswith("-")]
    name = " ".join(words[:2]) if words[:1] in (["loop"], ["memory"], ["spec"]) else " ".join(words[:1])
    if name not in ROUND_READ_ONLY:
        raise Refused(f"`ork {name}` from an agent round (ORK_ROUND) against its own state dir {STATE} (S2)")


class Later:
    """Stands in for a parser that is not made yet: it stores the calls made on it, and build() repeats them, in
    order, on the real object. What a call returns is a Later too, built on what the real call returned."""

    def __init__(self, **kwargs):
        self.kwargs, self.calls = kwargs, []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            later = Later()
            self.calls.append((name, args, kwargs, later))
            return later
        return call

    def build(self, real):
        for name, args, kwargs, later in self.calls:
            later.build(getattr(real, name)(*args, **kwargs))


class Subcommands(argparse._SubParsersAction):
    """Knows the name and help of every subcommand, and makes the parser of one only when it is chosen."""

    def add_parser(self, name, **kwargs):
        if "help" in kwargs:
            self._choices_actions.append(self._ChoicesPseudoAction(name, (), kwargs.pop("help")))
        self._name_parser_map[name] = later = Later(**kwargs)
        return later

    def made(self, name):
        """The real parser of `name`. argparse refuses a name it has, so it adds this one to an empty map; the full
        map keeps its order."""
        names = self._name_parser_map
        later = names[name]
        if isinstance(later, Later):
            self._name_parser_map = {}
            try:
                names[name] = super().add_parser(name, **later.kwargs)
            finally:
                self._name_parser_map = names
            later.build(names[name])
        return names[name]

    def __call__(self, parser, namespace, values, option_string=None):
        if values[0] in self._name_parser_map:
            self.made(values[0])
        super().__call__(parser, namespace, values, option_string)


class Parser(argparse.ArgumentParser):
    """An ArgumentParser with Subcommands; argparse gives the subparsers the same class."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.register("action", "parsers", Subcommands)


def main(argv=None):
    try:
        round_guard(sys.argv[1:] if argv is None else argv)
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 3
    p = Parser(prog="ork", description=__doc__.split("\n\n")[0])
    s = p.add_subparsers(dest="cmd", required=True)

    x = s.add_parser("plan-new", help="new job as a draft plan")
    x.add_argument("title"); x.add_argument("--id"); x.add_argument("--goal")
    x.add_argument("--repo"); x.add_argument("--suite"); x.set_defaults(f=cmd_plan_new)

    x = s.add_parser("plan-set", help="set plan fields; --repo also detects PR, Gitea or local landing")
    x.add_argument("job")
    for k in ("title", "goal", "cause", "change", "done-cond", "repo", "base", "suite", "done", "setup"):
        x.add_argument(f"--{k}")
    x.add_argument("--program", help="put the job in a program (its P<n> decisions bind this job)")
    x.add_argument("--after-jobs", help="jobs that must be closed before this job's tasks start, comma separated")
    x.add_argument("--loop", action="append", metavar="K=V", help="job-level loop config (repeatable)")
    x.add_argument("--landing", choices=["auto", "pr", "gitea", "local"]); x.set_defaults(f=cmd_plan_set)

    x = s.add_parser("git-credential", help="git credential helper for the Gitea host (get only)")
    x.add_argument("op"); x.set_defaults(f=cmd_git_credential)

    x = s.add_parser("plan-move", help="draft <-> next (next needs done-cond, repo, suite)")
    x.add_argument("job"); x.add_argument("state", choices=["draft", "next"]); x.set_defaults(f=cmd_plan_move)

    x = s.add_parser("plans", help="list plans"); x.add_argument("--state")
    x.set_defaults(f=cmd_plans)

    x = s.add_parser("plan-show", help="the whole plan as Markdown")
    x.add_argument("job"); x.add_argument("-n", type=int, default=20, help="log lines")
    x.set_defaults(f=cmd_plan_show)

    x = s.add_parser("program-new", help="a program: decisions and notes that bind several jobs")
    x.add_argument("id"); x.add_argument("--title", required=True); x.set_defaults(f=cmd_program_new)

    x = s.add_parser("program-show", help="a program's decisions, notes and jobs")
    x.add_argument("id"); x.set_defaults(f=cmd_program_show)

    x = s.add_parser("decide", help="record a decision in a job (D<n>) or a program (P<n>); --replace <n> changes one")
    x.add_argument("job"); x.add_argument("text")
    x.add_argument("--by", help=f"user: the user said it (default: {ORCHESTRATOR})")
    x.add_argument("--replace", help="D<n> (job) or P<n> (program), or just n"); x.set_defaults(f=cmd_decide)

    x = s.add_parser("note", help="ruled-out, followup, question, context or pitfall (job or program)")
    x.add_argument("job"); x.add_argument("kind", choices=NOTE_KINDS); x.add_argument("text")
    x.add_argument("--source"); x.set_defaults(f=cmd_note)

    x = s.add_parser("note-close", help="close a note (answered question, done follow-up)")
    x.add_argument("job"); x.add_argument("id"); x.add_argument("--reason"); x.set_defaults(f=cmd_note_close)

    x = s.add_parser("run-start", help="start a mode run")
    x.add_argument("--mode", required=True, choices=["cowork", "plan", "full send", "night"])
    x.add_argument("--until"); x.add_argument("--end-action", default="none",
                                              choices=["none", "stop services", "shutdown"])
    x.add_argument("--when-dry", default="plan more", choices=["stop", "plan more", "next jobs"])
    x.add_argument("--authorized", default="commit,push,pr,merge,parallel,opus")
    x.set_defaults(f=cmd_run_start)

    x = s.add_parser("run-note", help="service (what show started), parked, or log")
    x.add_argument("kind", choices=["service", "parked", "log", "user"],
                   help="user: an instruction the user gave, verbatim (ork handoff shows the last 10)")
    x.add_argument("text")
    x.set_defaults(f=cmd_run_note)

    x = s.add_parser("run-show", help="the current run"); x.set_defaults(f=cmd_run_show)

    x = s.add_parser("run-end", help="end the run, store its brief")
    x.add_argument("--brief", default=""); x.set_defaults(f=cmd_run_end)

    x = s.add_parser("task-add", help="add or replace a task")
    x.add_argument("job"); x.add_argument("n", type=int); x.add_argument("--title", required=True)
    x.add_argument("--role", default="implement"); x.add_argument("--model", default="sonnet")
    x.add_argument("--after", default=""); x.add_argument("--accept", required=True); x.add_argument("--brief")
    x.add_argument("--uses", default="", help="decisions the brief carries, e.g. D1,D3")
    x.add_argument("--covers", action="append", metavar="ID=PROOF",
                   help="a promise the task covers, with its proof command, part or manual (repeatable); none alone "
                        "clears them")
    x.set_defaults(f=cmd_task_add)

    x = s.add_parser("task-set", help="cancel (drop), park or re-queue a task; --loop sets its loop config")
    x.add_argument("job"); x.add_argument("n", type=int)
    x.add_argument("state", nargs="?", choices=["cancelled", "parked", "queued"],
                   help="required unless --loop is given"); x.add_argument("--note")
    x.add_argument("--loop", action="append", metavar="K=V", help="task-level loop config (repeatable)")
    x.set_defaults(f=cmd_task_set)

    x = s.add_parser("loop", help="ork loop commands")
    ls = x.add_subparsers(dest="loop_cmd", required=True)
    y = ls.add_parser("config", help="every loop config key with its effective value and level")
    y.add_argument("job"); y.add_argument("n", type=int)
    y.add_argument("--set", action="append", metavar="K=V", help="start-level value (repeatable)")
    y.add_argument("--json", action="store_true"); y.set_defaults(f=cmd_loop_config)
    y = ls.add_parser("step", help="run one step unit of a loop (the runner launches it in orksteps.slice)")
    y.add_argument("loop", help="L<id>"); y.add_argument("kind", choices=sorted(STEP_KINDS))
    y.add_argument("--unit", type=int, required=True, help="the step's seq (its unit dir u<seq>)")
    y.set_defaults(f=cmd_step)
    y = ls.add_parser("start", help="start a loop on a task now; prints L<id> (exit 3 if the task has a live loop)")
    y.add_argument("job"); y.add_argument("n", type=int)
    y.add_argument("--set", action="append", metavar="K=V", help="start-level value (repeatable)")
    y.set_defaults(f=cmd_loop_start)
    y = ls.add_parser("runner", help="the loop runner (a systemd user service): collect, classify and advance"
                      " rounds, start the next and queued loops; runs until stopped")
    y.add_argument("--once", action="store_true", help="run one tick and exit")
    y.add_argument("--units", action="store_true", help="print the systemd user units (runner and ork-notify@)")
    y.add_argument("--check", action="store_true", help="run the sandbox probes of design §7.5, one line each;"
                   " exit 1 (and no unit starts) when one fails")
    y.set_defaults(f=cmd_loop_runner)
    y = ls.add_parser("show", help="a loop and its units (sessions, config dirs, outcomes)")
    y.add_argument("loop", help="L<id>"); y.add_argument("--json", action="store_true")
    y.set_defaults(f=cmd_loop_show)
    y = ls.add_parser("enqueue", help="queue a loop on a task (started by the runner by --prio, then queue order);"
                      " prints L<id> (exit 3 if the task has a live loop)")
    y.add_argument("job"); y.add_argument("n", type=int)
    y.add_argument("--prio", type=int, default=0, help="higher starts first (default 0)")
    y.add_argument("--set", action="append", metavar="K=V", help="start-level value (repeatable)")
    y.set_defaults(f=cmd_loop_enqueue)
    y = ls.add_parser("pause", help="start no new unit of a loop; its running unit finishes")
    y.add_argument("loop", help="L<id>"); y.set_defaults(f=cmd_loop_pause)
    y = ls.add_parser("resume", help="continue a paused or parked loop on the next tick")
    y.add_argument("loop", help="L<id>")
    y.add_argument("--phase", help="parked loop: re-enter this phase (one it has reached)")
    y.add_argument("--add-rounds", type=int, help="raise max_rounds and max_total_rounds by n (parked default:"
                   " enough for one more round)")
    y.add_argument("--set", action="append", metavar="K=V", help="raise a time limit, loop.round_timeout_min or"
                   " loop.step_timeout_min, or correct loop.ci.expect or loop.ci.missing_min (repeatable); on a"
                   " running or waiting loop it changes nothing else")
    y.add_argument("--take-job-suite", action="store_true", help="give the loop the job's current SUITE and SETUP"
                   " in place of the ones it was created with; also on a queued, running or waiting loop, which"
                   " keeps its state")
    y.set_defaults(f=cmd_loop_resume, move=move)
    y = ls.add_parser("cancel", help="stop a loop's running unit; attempt kept, loop cancelled, worktree stays")
    y.add_argument("loop", help="L<id>"); y.set_defaults(f=cmd_loop_cancel, move=move)
    y = ls.add_parser("drain", help="start no queued loop; running loops go on to done or parked (until --off)")
    y.add_argument("--off", action="store_true", help="lift the drain: queued loops start again")
    y.set_defaults(f=cmd_loop_drain)
    y = ls.add_parser("say", help="add a note to a loop's dossier")
    y.add_argument("loop", help="L<id>"); y.add_argument("text")
    y.add_argument("--by", choices=NOTE_AUTHORS, default=ORCHESTRATOR,
                   help=f"user: the user said it (default: {ORCHESTRATOR})")
    y.set_defaults(f=cmd_loop_say)
    y = ls.add_parser("event", help="a round's hook reports an event (PreCompact: compacted); needs its token")
    y.add_argument("unit", help="the round's unit name, ork-L<id>-u<seq>")
    y.add_argument("kind", choices=["compacted"])
    y.add_argument("--token", required=True); y.set_defaults(f=cmd_loop_event)
    x = s.add_parser("loops", help="every loop: phase, state, rounds, models, elapsed, spend, last event")
    x.add_argument("--json", action="store_true"); x.set_defaults(f=cmd_loops)
    x = s.add_parser("claim", help="issues and tasks the loops' agents proposed: list, approve, refuse")
    cs = x.add_subparsers(dest="claim_cmd", required=True)
    y = cs.add_parser("list", help="every claim with its state"); y.add_argument("--loop", help="L<id>")
    y.set_defaults(f=claimflow.cmd_claim_list)
    y = cs.add_parser("approve", help="queue a proposed task claim as a loop (brief with EDIT/CREATE lines and an"
                      " ACCEPT required), or post a confirmed-pending issue claim (prints the redacted text)")
    y.add_argument("id", type=int); y.add_argument("--brief", help="brief file for a task claim")
    y.add_argument("--accept", help="ACCEPT command for a task claim"); y.set_defaults(f=claimflow.cmd_claim_approve)
    y = cs.add_parser("refuse", help="refuse a proposed or confirmed-pending claim (a task claim's task is cancelled)")
    y.add_argument("id", type=int); y.add_argument("--reason"); y.set_defaults(f=claimflow.cmd_claim_refuse)
    x = s.add_parser("memory", help="distilled lessons.md and reviewer.md entries: list, accept, reject")
    ms = x.add_subparsers(dest="memory_cmd", required=True)
    y = ms.add_parser("list", help="every memory entry with its state"); y.add_argument("--project")
    y.set_defaults(f=cmd_memory_list)
    y = ms.add_parser("accept", help="accept proposed entries")
    y.add_argument("ids", nargs="+", type=int); y.set_defaults(f=cmd_memory_accept)
    y = ms.add_parser("reject", help="reject proposed entries")
    y.add_argument("ids", nargs="+", type=int); y.set_defaults(f=cmd_memory_reject)
    spec.add_parser(s)

    x = s.add_parser("attempt-show", help="every field of an attempt (base, head, wt, pr ...)")
    x.add_argument("id"); x.add_argument("--brief", action="store_true", help="print the stored brief")
    x.set_defaults(f=cmd_attempt_show)

    x = s.add_parser("uses", help="tasks that carried a decision (when the user changes it)")
    x.add_argument("job"); x.add_argument("decision"); x.set_defaults(f=cmd_uses)

    x = s.add_parser("ready", help="tasks that can start now"); x.add_argument("job", nargs="?")
    x.set_defaults(f=cmd_ready)

    x = s.add_parser("attempt-new", help="record an attempt and make its worktree")
    x.add_argument("job"); x.add_argument("n", type=int)
    x.add_argument("--collapse", action="store_true",
                   help="you make this small change yourself (no worker); verify caps it at limit.collapse_lines")
    x.set_defaults(f=cmd_attempt_new)

    x = s.add_parser("preflight", help="before a job's first attempt: origin moved?, identity, access, setup+suite on base")
    x.add_argument("job"); x.add_argument("--no-run", action="store_true", help="skip running setup and the suite")
    x.set_defaults(f=cmd_preflight)

    x = s.add_parser("brief-check", help="lint a task's brief; ACCEPT must fail on the base (dispatch needs it)")
    x.add_argument("job"); x.add_argument("n", type=int); x.set_defaults(f=cmd_brief_check)

    x = s.add_parser("dispatch", help="print and record the exact text a worker starts with")
    x.add_argument("id"); x.add_argument("--role", choices=["implement", "review"], default="implement")
    x.add_argument("--previous-failure", help="file: the failed command and its output (implement retry)")
    x.add_argument("--previous-blockers", help="file: the round-1 blocking findings, verbatim (review round 2)")
    x.set_defaults(f=cmd_dispatch)

    x = s.add_parser("attempt-set", help="record the worker's thread id, or move to kept, failed or discarded")
    x.add_argument("id"); x.add_argument("--thread"); x.add_argument("--state", choices=list(FLOW))
    x.add_argument("--note"); x.set_defaults(f=cmd_attempt_set)

    x = s.add_parser("verify", help="clean tree, scope, parent untouched, ACCEPT, suite")
    x.add_argument("id"); x.add_argument("--brief"); x.add_argument("--allow-parent-change", action="store_true")
    x.set_defaults(f=cmd_verify)

    x = s.add_parser("review", help="record a review round (max 2); needs a review dispatch at this head")
    x.add_argument("id"); x.add_argument("--round", type=int, help="optional; ork knows the round")
    x.add_argument("--verdict", choices=["pass", "block"])
    x.add_argument("--blockers", type=int, default=0); x.add_argument("--followups", type=int, default=0)
    x.add_argument("--dismissed", type=int, default=0); x.add_argument("--thread")
    x.add_argument("--dangerously-skip-review", action="store_true",
                   help="approve with no reviewer; logged and listed in status and the closing card")
    x.add_argument("--reason", help="why no reviewer (needed with --dangerously-skip-review)")
    x.set_defaults(f=cmd_review)

    x = s.add_parser("land", help="trial merge on newest base, then PR + merge or local merge")
    x.add_argument("id"); x.add_argument("--squash", action="store_true")
    x.add_argument("--no-merge", action="store_true"); x.add_argument("--body")
    x.set_defaults(f=cmd_land)

    x = s.add_parser("pr", help="CI statuses and reviews of a Gitea PR; --wait until they settle")
    x.add_argument("id"); x.add_argument("--wait", action="store_true")
    x.add_argument("--timeout", type=float, default=3600, help="seconds --wait polls (default 3600)")
    x.set_defaults(f=cmd_pr)

    x = s.add_parser("reconcile", help="settle PRs, crashed attempts, pending cleanup")
    x.add_argument("job", nargs="?"); x.set_defaults(f=cmd_reconcile)

    x = s.add_parser("clean", help="remove what is safe to remove")
    x.add_argument("id", nargs="?"); x.add_argument("--job"); x.add_argument("--dry-run", action="store_true")
    x.set_defaults(f=cmd_clean)

    x = s.add_parser("discard", help="throw a job away (needs --yes after the user confirmed)")
    x.add_argument("job"); x.add_argument("--yes", action="store_true"); x.add_argument("--reason")
    x.set_defaults(f=cmd_discard)

    x = s.add_parser("cleanup", help="list what can go, what is kept, what is not mine, then remove"
                                           " what can go (--dry-run only lists)")
    x.add_argument("--dry-run", action="store_true"); x.set_defaults(f=cmd_cleanup)

    x = s.add_parser("followups", help="a job's open follow-ups; --promote <job> moves them into a draft plan")
    x.add_argument("job"); x.add_argument("--promote"); x.add_argument("--title")
    x.set_defaults(f=cmd_followups)

    x = s.add_parser("watchdog", help="is the current run stalled or past its end? (--units: a systemd timer)")
    x.add_argument("--stale", type=int, help="minutes (default: watchdog.stale_minutes or 15)")
    x.add_argument("--units", action="store_true"); x.set_defaults(f=cmd_watchdog)

    x = s.add_parser("handoff", help="compact state for a fresh or compacted orchestrator session")
    x.set_defaults(f=cmd_handoff)

    x = s.add_parser("close", help="final proof on the base, sweep, close the job (follow-ups triaged first)")
    x.add_argument("job"); x.set_defaults(f=cmd_close)

    x = s.add_parser("config-set", help="set a profile value (orkestra-setup writes these)")
    x.add_argument("key"); x.add_argument("value"); x.set_defaults(f=cmd_config_set)

    x = s.add_parser("config-show", help="the profile: harness, models per role, language, defaults")
    x.set_defaults(f=cmd_config_show)

    x = s.add_parser("status", help="status card"); x.add_argument("job", nargs="?")
    x.set_defaults(f=cmd_status)

    x = s.add_parser("log", help="recent events"); x.add_argument("job", nargs="?")
    x.add_argument("-n", type=int, default=30); x.set_defaults(f=cmd_log)

    a = p.parse_args(argv)
    try:
        a.f(a)
    except core.Damaged as e:
        print(e, file=sys.stderr)
        print("To restore: run no ork command until the copy is in place.\n"
              f"1. Stop the runner, also when it seems to be off: systemctl --user stop {runner.RUNNER_UNIT}\n"
              f"2. Move ork.db out of {STATE} into a new folder, and ork.db-wal and ork.db-shm too when they are there;"
              " do not delete them.\n"
              f"3. Look again: if one of the three is in {STATE}, move it out too. Then copy the newest"
              f" {STATE}/backup/ork-<date>.db to {STATE}/ork.db.\n"
              "4. Run ork loops: it shows the loops as they were at the time of the copy; \"no loops\" means that the"
              " copy is not in place. Cancel each loop that you had cancelled after it: ork loop cancel L<id>. Only then"
              " run ork reconcile (it can merge open PRs), and cancel each loop whose task was merged after the copy.\n"
              f"5. Start the runner: systemctl --user start {runner.RUNNER_UNIT}. If it stops with exit 65 again, repeat"
              " from step 1 with the next older copy.", file=sys.stderr)
        return core.DAMAGED_EXIT
    except Failed as e:
        print(e, file=sys.stderr); return 1
    except Usage as e:
        print(f"ork: {e}", file=sys.stderr); return 2
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
