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
  ORK_BRIEFS     briefs      (default ~/.local/share/orkestra/briefs; ork writes every brief
                 here from the database, so a reboot or a lost /tmp loses nothing)
  ORK_NOW        "YYYY-MM-DD HH:MM" to pretend the clock says that (tests)
  ORK_GH         gh binary   (default gh)
  ORK_GITEA_ENV  Gitea token file (default ~/.config/orkestra/gitea.env; KEY=VALUE lines
                 GITEA_URL, GITEA_USER, GITEA_TOKEN; read only when mode 0600 and yours;
                 optional GITEA_IGNORE_CHECKS and GITEA_REVIEWERS, comma lists, both
                 empty by default)
  ORK_POLL_SECONDS  sleep between polls of `ork pr --wait` (default 30)

Exit codes: 0 ok, 1 check failed (the output says why), 2 bad usage or state,
3 refused by a rule (round limit, unsafe delete, ...).
"""
import argparse
import calendar
import contextlib
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import secrets
import shlex
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import http.client
import urllib.error
import urllib.parse
import urllib.request

STATE = os.path.expanduser(os.environ.get("ORK_STATE", "~/.local/state/orkestra"))
WT_ROOT = os.path.expanduser(os.environ.get("ORK_WORKTREES", "~/.local/share/orkestra/worktrees"))
BRIEFS = os.path.expanduser(os.environ.get("ORK_BRIEFS", "~/.local/share/orkestra/briefs"))
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROTOCOL = "orkestra-v4"
TIME = "%Y-%m-%d %H:%M"
GH = os.environ.get("ORK_GH", "gh")
GITEA_ENV = os.path.expanduser(os.environ.get("ORK_GITEA_ENV", "~/.config/orkestra/gitea.env"))

# attempt state -> states it may move to
FLOW = {
    "planned": {"live", "failed"},
    "live": {"verified", "failed", "superseded", "discarded", "kept"},
    "verified": {"approved", "review_block", "kept", "failed", "superseded", "discarded", "verified"},
    "review_block": {"verified", "failed", "superseded", "discarded", "kept"},
    "approved": {"pr_open", "merged", "failed", "kept", "discarded", "verified", "superseded"},
    "pr_open": {"merged", "failed", "kept", "discarded", "pr_open", "superseded"},
    "merged": {"cleaned"},
    "failed": {"superseded", "discarded", "kept", "cleaned"},
    "kept": {"superseded", "discarded", "verified", "cleaned"},
    "superseded": {"cleaned", "kept"},
    "discarded": {"cleaned", "kept"},
    "cleaned": set(),
}
OPEN_STATES = {"planned", "live", "verified", "review_block", "approved", "pr_open"}
# states only ork's own commands set; attempt-set --state may not
OWNED_STATES = {"planned": "attempt-new", "live": "attempt-new", "verified": "verify",
                "review_block": "review", "approved": "review", "pr_open": "land",
                "merged": "land or reconcile", "superseded": "attempt-new", "cleaned": "clean"}
LIMIT_DEFAULTS = {"limit.collapse_lines": 40, "limit.fix_lines": 10, "watchdog.stale_minutes": 15}


class Refused(Exception):
    """A rule says no. Exit 3."""


class Failed(Exception):
    """A check failed. Exit 1."""


class Usage(Exception):
    """Bad input or state. Exit 2."""


# ---------- helpers ----------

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


@contextlib.contextmanager
def locked(key="state"):
    """"state" guards short database updates; a repo path guards git changes in that
    repo (worktrees, merges, pushes, cleanup). Long checks (ACCEPT, suite) run unlocked."""
    os.makedirs(STATE, exist_ok=True)
    name = "ork.lock" if key == "state" else "repo-" + re.sub(r"[^A-Za-z0-9]+", "_", key)[-80:] + ".lock"
    with open(os.path.join(STATE, name), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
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
    """)
    for table, col in (("jobs", "program"), ("jobs", "after_jobs"), ("reviews", "head"),
                       ("attempts", "collapsed"), ("jobs", "loop_config"), ("tasks", "loop_config")):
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
            if fnmatch.fnmatch(path, e):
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


def task_merged(c, job, n):
    return c.execute("SELECT 1 FROM attempts WHERE job=? AND n=? AND state IN ('merged','cleaned')"
                     " AND role='implement' AND head IS NOT NULL", (job, n)).fetchone() is not None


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


# ---------- Gitea (REST API, stdlib only; the token never leaves the header) ----------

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
        m = re.match(r"^(?:[^@/]+@)?([^/:]+):(.+)$", url)  # scp-like git@host:owner/name.git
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
        req.add_unredirected_header("Authorization", f"token {token}")  # not copied onto redirects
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


def gitea_gates(api, n, head):
    """The merge gates of PR n at the verified head: every commit status not in
    GITEA_IGNORE_CHECKS is success (none yet is pending), and each user in GITEA_REVIEWERS
    has a review whose commit_id is head. An unreadable answer is never green.
    Returns (statuses, reviews, ignored, pending, failed, missing)."""
    ignored = set(comma_list(api.env, "GITEA_IGNORE_CHECKS", ""))
    status, combined = api.call("GET", f"/commits/{head}/status")
    statuses = combined.get("statuses") if status == 200 and isinstance(combined, dict) else None
    status, reviews = api.call("GET", f"/pulls/{n}/reviews")
    reviews = reviews if status == 200 and isinstance(reviews, list) else None
    pending, failed = [], []
    if not isinstance(statuses, list):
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


# ---------- jobs and tasks ----------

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
            if old["text"] == a.text:
                print(f"{p}{a.replace} unchanged")
                return
            event(c, a.job, f"{p}{a.replace}", "decision-replaced", f"was: {old['text']} | by {old['by']} {old['date']}")
            c.execute("UPDATE decisions SET text=?, by=?, date=? WHERE job=? AND n=?",
                      (a.text, a.by, now(), a.job, a.replace))
            n = a.replace
        else:
            same = c.execute("SELECT n FROM decisions WHERE job=? AND text=?", (a.job, a.text)).fetchone()
            if same:
                print(f"{p}{same['n']} (already recorded)")
                return
            n = (c.execute("SELECT MAX(n) FROM decisions WHERE job=?", (a.job,)).fetchone()[0] or 0) + 1
            c.execute("INSERT INTO decisions VALUES(?,?,?,?,?)", (a.job, n, a.text, a.by, now()))
            event(c, a.job, f"{p}{n}", "decision", a.text)
        c.commit()
    print(f"{p}{n}" + (f" (replaced; ork uses {a.job} {p}{n} lists what to cancel)" if a.replace else ""))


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


# ---------- runs (a mode session: night, full send, ...) ----------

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
    with locked():
        c = db()
        get_job(c, a.job)
        after = ",".join(str(int(x)) for x in a.after.split(",") if x.strip()) if a.after else ""
        uses = ",".join(u.strip() for u in a.uses.split(",") if u.strip())
        text = open(a.brief).read() if a.brief else None
        path = brief_file(a.job, a.n, text) if text is not None else None
        old = c.execute("SELECT loop_config FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone()
        c.execute("INSERT OR REPLACE INTO tasks(job, n, title, role, model, after, accept, brief, state, uses,"
                  " brief_text, loop_config) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (a.job, a.n, a.title, a.role, a.model, after, a.accept, path, "queued", uses, text,
                   old["loop_config"] if old else None))
        event(c, a.job, f"T{a.n}", "task", a.title)
        c.commit()
    print(f"{a.job} T{a.n} queued" + (f" | brief {path}" if text is not None else "")
          + " | next: ork brief-check " + f"{a.job} {a.n}")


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


# ---------- attempts ----------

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
        # record before acting
        c.execute("INSERT INTO attempts(id, job, n, a, role, wt, branch, state, created, updated, collapsed)"
                  " VALUES(?,?,?,?,?,?,?,'planned',?,?,?)",
                  (aid, a.job, a.n, n_a, "implement", wt, branch, now(), now(), "1" if a.collapse else "0"))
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


def cmd_verify(a):
    c = db()
    at = get_attempt(c, a.id)
    job = get_job(c, at["job"])
    t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
    if at["state"] not in ("live", "review_block", "verified", "kept", "approved"):
        raise Refused(f"{a.id} is {at['state']}; verify needs live, review_block, verified, kept or approved")
    wt = at["wt"]
    problems = []
    dirty = git(wt, "status", "--porcelain")
    if dirty:
        problems.append("uncommitted files in the worktree:\n" + dirty)
    head = git(wt, "rev-parse", "HEAD")
    if git(wt, "branch", "--show-current") != at["branch"]:
        problems.append(f"worktree is not on {at['branch']}")
    if sh(["git", "-C", wt, "merge-base", "--is-ancestor", at["base_sha"], head], check=False)[0]:
        problems.append("head does not descend from base")
    if head == at["base_sha"]:
        problems.append("no commit on top of base")
    changed = git(wt, "diff", "--name-only", at["base_sha"], head).splitlines()
    if a.brief:
        text = open(a.brief).read()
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
        out = [p for p in changed if not in_scope(p, brief_paths(text))]
        if out:
            problems.append("files outside EDIT/CREATE: " + ", ".join(out))
    if not a.allow_parent_change:
        then = json.loads(at["parent_tree"] or "{}")
        new = sorted(p for p, b in parent_dirty(job["repo"]).items() if then.get(p) != b)
        if new:
            problems.append("the parent checkout has new uncommitted changes since dispatch (a worker wrote "
                            "there, or you did): " + ", ".join(new) + "; check them, then rerun with "
                            "--allow-parent-change")
    results = []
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
    with locked():
        c = db()
        c.execute("UPDATE attempts SET head=? WHERE id=?", (head, a.id))
        if problems:
            event(c, at["job"], a.id, "verify-failed", "; ".join(p.splitlines()[0] for p in problems))
            c.commit()
            print("\n".join(results))
            raise Failed("VERIFY FAILED\n- " + "\n- ".join(problems))
        move(c, get_attempt(c, a.id), "verified", f"head {head[:12]}")
        c.commit()
    print("\n".join(results))
    print(f"VERIFIED {a.id} head {head} | {len(changed)} files")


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


# ---------- landing ----------

def in_fresh_worktree(job, base, fn):
    """Run fn(wt) in a throwaway detached worktree at base, after the job's SETUP."""
    with tempfile.TemporaryDirectory(prefix="ork-tmp-") as d:
        wt = os.path.join(d, "wt")
        git(job["repo"], "worktree", "add", "-q", "--detach", wt, base)
        try:
            return fn(wt)
        finally:
            git(job["repo"], "worktree", "remove", "--force", wt, check=False)
            git(job["repo"], "worktree", "prune", check=False)


def run_setup(job, wt):
    cmd = setup_cmd(job)
    if not cmd:
        return None
    code, out = sh(cmd, cwd=wt, check=False)
    return None if code == 0 else f"SETUP failed in a fresh worktree:\n$ {cmd}\n{tail(out)}"


def trial_merge(job, head):
    """Merge head onto the newest base in a throwaway worktree and run SETUP and the suite.
    Returns (ok, info, blame): blame is "attempt" (conflict, red suite) or "env" (SETUP)."""
    base = fresh_base(job)

    def go(wt):
        code, out = sh(["git", "-C", wt, "-c", "user.name=ork", "-c", "user.email=ork@localhost",
                        "merge", "--no-ff", "--no-edit", head], check=False)
        if code:
            return False, "conflict with the newest base:\n" + tail(out), "attempt"
        err = run_setup(job, wt)
        if err:
            return False, err, "env"
        if job["suite"]:
            code, out = sh(job["suite"], cwd=wt, check=False)
            if code:
                return False, f"suite fails on the newest base:\n$ {job['suite']}\n{tail(out)}", "attempt"
        return True, base, None

    return in_fresh_worktree(job, base, go)


def cmd_land(a):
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
        # collapsed is NULL for attempts made before ork recorded dispatches: those are not checked
        if at["collapsed"] == "0" and not c.execute("SELECT 1 FROM dispatches WHERE attempt=? AND role='implement'",
                                                 (a.id,)).fetchone():
            raise Refused(f"no worker was dispatched for {a.id} (ork dispatch {a.id}); a small change you make "
                          "yourself is a collapsed attempt (ork attempt-new <job> <n> --collapse)")
        if job["landing"] == "gitea":
            if a.squash:
                raise Usage("--squash is not used with gitea landing: it merges with do=merge")
            api = Gitea(job["repo"])  # reads the token file before anything is pushed
        def checked_merge():
            ok, info, blame = trial_merge(job, at["head"])
            if not ok:
                if blame == "attempt":
                    move(c, get_attempt(c, a.id), "failed", info.splitlines()[0])
                    c.commit()
                raise Failed("TRIAL MERGE FAILED" + (f" (not the attempt's fault; it stays {at['state']})"
                                                      if blame == "env" else "") + "\n" + info)
        if reenter:  # PR already open on the verified head: no push, no second PR; once the gates
            # hold, the trial merge runs again on the newest base before the merge (siblings may have landed)
            gitea_land(c, job, at, api, None, None, a.no_merge, before_merge=checked_merge)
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
            move(c, at, "merged", f"local merge {git(repo, 'rev-parse', 'HEAD')[:12]}")
            c.commit()
            print(f"MERGED {a.id} into {job['base']}")
            return
        git(job["repo"], "push", "-q", "origin", f"{at['head']}:refs/heads/{at['branch']}")
        body = (a.body or f"Task T{at['n']} of {job['id']}.\n\nACCEPT: `{t['accept']}`\n"
                f"Verified and reviewed by orkestra at {at['head']}.")
        if job["landing"] == "gitea":
            gitea_land(c, job, at, api, title, body, a.no_merge)
            return
        if not at["pr"]:
            out = gh("pr", "create", "--base", job["base"], "--head", at["branch"],
                     "--title", title, "--body", body, repo=job["repo"])[1]
            m = re.search(r"/pull/(\d+)", out)
            if not m:
                raise Failed("gh pr create gave no PR url:\n" + out)
            c.execute("UPDATE attempts SET pr=? WHERE id=?", (int(m.group(1)), a.id))
            at = get_attempt(c, a.id)
        move(c, at, "pr_open", f"pr #{at['pr']}")
        c.commit()
        if a.no_merge:
            print(f"PR #{at['pr']} open, not merged (--no-merge)")
            return
        method = "--squash" if a.squash else "--merge"
        args = ["pr", "merge", str(at["pr"]), method, "--match-head-commit", at["head"]]
        code, out = gh(*args, repo=job["repo"], check=False)
        if code:
            code2, out2 = gh(*args, "--auto", repo=job["repo"], check=False)
            if code2:
                event(c, job["id"], a.id, "merge-refused", tail(out2, 3))
                c.commit()
                raise Failed(f"PR #{at['pr']} not merged:\n{tail(out)}\n{tail(out2)}")
            event(c, job["id"], a.id, "auto-merge", f"pr #{at['pr']}")
            c.commit()
            print(f"PR #{at['pr']} set to auto-merge; ork reconcile settles it")
            return
        settle_pr(c, job, get_attempt(c, a.id))
        c.commit()
    print(f"MERGED {a.id} as PR #{at['pr']}")


def gitea_land(c, job, at, api, title, body, no_merge, before_merge=None):
    """Open the PR (once), then merge it only if its head is the verified commit and the
    CI and review gates hold on that commit (gitea_gates); otherwise exit 1 naming what blocks."""
    if not at["pr"]:
        status, pr = api.call("POST", "/pulls", {"base": job["base"], "head": at["branch"],
                                                 "title": title, "body": body})
        if status != 201 or not isinstance(pr, dict) or not pr.get("number"):
            raise Failed(f"Gitea gave no PR (HTTP {status}): {message(pr)}")
        c.execute("UPDATE attempts SET pr=? WHERE id=?", (int(pr["number"]), at["id"]))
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
    why = gate_problem(*gitea_gates(api, at["pr"], at["head"])[3:])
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
    pause = float(os.environ.get("ORK_POLL_SECONDS", "30"))
    end = time.monotonic() + a.timeout
    while True:
        statuses, reviews, ignored, pending, failed, missing = gitea_gates(api, at["pr"], at["head"])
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


def settle_gitea(c, job, at):
    try:
        status, info = Gitea(job["repo"]).call("GET", f"/pulls/{at['pr']}")
    except Failed:
        return at["state"]
    if status != 200 or not isinstance(info, dict):
        return at["state"]
    if info.get("merged"):
        sha = (info.get("head") or {}).get("sha", "")
        if sha != at["head"]:
            move(c, at, "kept", f"merged head {sha[:12]} is not the verified head")
            return "kept"
        move(c, at, "merged", f"pr #{at['pr']} merge {(info.get('merge_commit_sha') or '')[:12]}")
        return "merged"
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
        if info["headRefOid"] != at["head"]:
            move(c, at, "kept", f"merged head {info['headRefOid'][:12]} is not the verified head")
            return "kept"
        mc = (info.get("mergeCommit") or {}).get("oid", "")
        move(c, at, "merged", f"pr #{at['pr']} merge {mc[:12]}")
        return "merged"
    if info["state"] == "CLOSED" and at["state"] == "pr_open":
        move(c, at, "kept", f"pr #{at['pr']} closed without merge")
        return "kept"
    return at["state"]


# ---------- cleanup ----------

def removable(c, at):
    """(yes/no, why). The only place that decides what may be deleted."""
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
    job = get_job(c, at["job"])
    repo = job["repo"]
    ok, why = removable(c, at)
    if not ok:
        return f"keep   {at['id']} ({why})"
    steps = []
    def keep(why):
        if not dry:
            if at["state"] == "merged":  # its work is merged; only the leftovers stay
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
            # proven merged into the base above; -d would compare with the parent's HEAD instead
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
    with locked():
        c = db()
        rows = [get_attempt(c, a.id)] if a.id else c.execute(
            "SELECT * FROM attempts WHERE state IN ('merged','superseded','discarded')"
            + (" AND job=?" if a.job else ""), ((a.job,) if a.job else ())).fetchall()
        for at in rows:
            print(clean_one(c, at, a.dry_run))
        c.commit()


def cmd_reconcile(a):
    with locked():
        c = db()
        jobs = [get_job(c, a.job)] if a.job else c.execute("SELECT * FROM jobs WHERE state IN ('next','open')").fetchall()
        for job in jobs:
            if job["landing"] == "gitea" and job["repo"]:
                install_credential_helper(job["repo"])  # repairs the helper path if ork.py moved
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND pr IS NOT NULL AND state IN "
                                "('pr_open','approved')", (job["id"],)).fetchall():
                print(f"{at['id']}: {at['state']} -> {settle_pr(c, job, at)}")
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND state='planned'",
                                (job["id"],)).fetchall():
                if at["wt"] and os.path.isdir(at["wt"]):
                    move(c, at, "live", "worktree found after crash")
                else:
                    move(c, at, "failed", "crashed before its worktree was made")
                print(f"{at['id']}: planned -> {get_attempt(c, at['id'])['state']}")
            for at in c.execute("SELECT * FROM attempts WHERE job=? AND state IN "
                                "('merged','superseded','discarded')", (job["id"],)).fetchall():
                print(clean_one(c, at, False))
        c.commit()


def cmd_discard(a):
    with locked():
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
        with locked():
            c = db()
            for at in c.execute("SELECT * FROM attempts WHERE state IN ('merged','superseded','discarded')"):
                print(clean_one(c, at, False))
            c.commit()


# ---------- closing, status, render ----------

def cmd_close(a):
    with locked():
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

        in_fresh_worktree(job, base, proof)
        cleaned = [clean_one(c, at, False) for at in c.execute(
            "SELECT * FROM attempts WHERE job=? AND state IN ('merged','superseded','discarded')", (a.job,)).fetchall()]
        kept = c.execute("SELECT id, state, note FROM attempts WHERE job=? AND state='kept'", (a.job,)).fetchall()
        prs = c.execute("SELECT pr FROM attempts WHERE job=? AND pr IS NOT NULL AND state IN ('merged','cleaned')",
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
        for at in c.execute("SELECT * FROM attempts WHERE job=? AND state NOT IN ('cleaned','superseded')",
                            (job["id"],)):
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


# ---------- ork loop: configuration (design §13) ----------

LOOP_ROLES = ("contract", "red", "green", "review", "acceptance", "judge", "claim_verify", "distill")
# A role's model and effort, unset at every level, take the effective value of this key family.
LOOP_ROLE_PARENT = {"green": "implementer", "contract": "reviewer", "red": "reviewer", "review": "reviewer",
                    "claim_verify": "reviewer"}
PROTECTED_GLOBS = ("**/conftest.py, pytest.ini, tox.ini, noxfile.py, setup.cfg, setup.py, pyproject.toml, "
                   "requirements*.txt, *.lock, uv.lock, poetry.lock, package.json, package-lock.json, "
                   "pnpm-lock.yaml, jest.config.*, vitest.config.*, Makefile, Cargo.toml, Cargo.lock, build.rs, "
                   ".cargo/**, **/sitecustomize.py, **/usercustomize.py, **/*.pth, **/pytest.py, **/_pytest/**, "
                   "**/unittest/**, CLAUDE.md, CLAUDE.local.md, AGENTS.md, .claude/**, .mcp.json, .github/**, "
                   ".gitea/**")


def _loop_keys():
    """key -> (default, levels, live, help). Levels: P profile (config-set), J job (plan-set --loop),
    T task (task-set --loop), S start (--set). Every value is a string; users coerce at use."""
    k = {
        "loop.parallel": ("none", "P", True, "max loop units at once, or none (admission still applies)"),
        "loop.tick_s": ("10", "P", True, "seconds between runner ticks"),
        "loop.launch_grace_s": ("15", "P", True, "seconds before a unit without rc and scope counts as lost"),
        "loop.auth_token_file": ("unset", "P", False, "agent token file under ~/.config/ (required)"),
        "loop.implementer.model": ("sonnet", "PJTS", False, "model for green"),
        "loop.implementer.effort": ("high", "PJTS", False, "effort for green"),
        "loop.reviewer.model": ("opus", "PJTS", False, "model for contract, red, review, claim_verify"),
        "loop.reviewer.effort": ("high", "PJTS", False, "effort for contract, red, review, claim_verify"),
    }
    for role in LOOP_ROLES:
        parent = LOOP_ROLE_PARENT.get(role)
        for f in ("model", "effort"):
            default = k[f"loop.{parent}.{f}"][0] if parent else ("opus" if f == "model" else "high")
            why = f"unset: loop.{parent}.{f}" if parent else f"default {default}"
            k[f"loop.{role}.{f}"] = (default, "PJTS", False, f"{f} for {role} rounds ({why})")
    for role in LOOP_ROLES:
        k[f"loop.{role}.cmd"] = ("claude", "PJ", False, f"agent CLI for {role} rounds; ork adds the design §4 argv")
    k.update({
        "loop.escalate_after": ("2", "PJTS", False, "blocked rounds before green uses escalate_model"),
        "loop.escalate_model": ("opus", "PJTS", False, "green model once escalate_after is reached"),
        "loop.max_rounds": ("3", "PJTS", False, "blocked rounds before judge or park"),
        "loop.max_total_rounds": ("12", "PJTS", False, "agent rounds before the loop parks"),
        "loop.round_timeout_min": ("45", "PJTS", False, "minutes per agent round"),
        "loop.step_timeout_min": ("30", "PJTS", False, "minutes per step"),
        "loop.provider_wait_max_h": ("6", "PJT", False, "hours of provider limits before parking"),
        "loop.merge_wait_max_h": ("24", "PJT", False, "hours waiting on a merge before parking"),
        "loop.timeout_bin": ("/usr/bin/timeout", "P", False, "absolute path of timeout(1)"),
        "loop.tdd": ("auto", "PJTS", False, "auto | on | off: red before green"),
        "loop.suite_junit_cmd": ("unset", "PJ", False, "suite command writing JUnit to {junit}"),
        "loop.canary_template": ("pytest", "PJ", False, "canary test template"),
        "loop.setup_keep": (".venv/, node_modules/, target/", "PJ", False, "kept by the cleanup after red"),
        "loop.hidden_ratio": ("0.3", "PJTS", False, "minimum share of hidden tests"),
        "loop.property_tests": ("auto", "PJTS", False, "auto | on | off"),
        "loop.property_lib": ("hypothesis", "PJTS", False, "property-testing library"),
        "loop.test_globs": ("test_*.py, *_test.py, tests/**, **/*.test.*, **/*.spec.*", "PJT", False,
                            "paths that are tests"),
        "loop.protected_globs": (PROTECTED_GLOBS, "PJT", False, "paths green may not change"),
        "loop.step_ro_paths": ("~/.local/bin, ~/.local/share/uv, ~/.cargo, ~/.rustup, ~/.nvm, ~/.pyenv", "P",
                               False, "read-only paths in the step sandbox"),
        "loop.step_path": ("~/.local/bin:/usr/local/bin:/usr/bin:/bin", "P", False, "PATH of rounds and steps"),
        "loop.mutation.cmd": ("unset", "PJT", False, "mutation testing command"),
        "loop.mutation.min_score": ("0.6", "PJT", False, "minimum mutation score"),
        "loop.acceptance": ("on", "PJTS", False, "on | off: acceptance round after review pass"),
        "loop.context_budget": ("60000", "PJTS", False, "prompt size budget"),
        "loop.claim_budget": ("5", "PJ", False, "claims per loop"),
        "loop.claim_depth": ("2", "PJ", False, "max depth of loops started from claims"),
        "loop.auto_approve": ("none", "P", True, "claim auto-approval rule"),
        "loop.max_auto_tasks_per_day": ("5", "P", True, "auto-approved tasks per day"),
        "loop.self_repo": ("unset", "P", False, "orkestra's own repo"),
        "loop.self_job": ("unset", "P", False, "job that takes claims against orkestra"),
        "memory.root": ("unset", "P", False, "memory store root"),
        "memory.project.<repo>": ("unset", "P", False, "memory project of a repo (key pattern)"),
        "memory.max_lines": ("200", "P", False, "max lines per memory file"),
        "memory.sync_cmd": ("unset", "P", False, "command run after a memory write"),
        "memory.auto_accept": ("off", "P", False, "on | off: accept distilled lessons without review"),
        "budget.daily_usd": ("unset", "P", True, "daily USD limit"),
        "budget.daily_tokens": ("unset", "P", True, "daily token limit"),
        "budget.loop_usd": ("20", "PJTS", False, "USD per loop before it parks (unset: no cap)"),
        "budget.round_usd": ("5", "PJTS", False, "USD per round (--max-budget-usd)"),
        "admission.min_mem_gb": ("6", "P", True, "min MemAvailable to start a unit"),
        "admission.max_psi": ("10", "P", True, "max memory pressure to start a unit"),
        "admission.settle_s": ("30", "P", True, "seconds a new unit settles before the next start"),
        "admission.reserve_gb": ("1.5", "P", True, "reserve for a unit without a recorded peak"),
        "admission.max_starts_per_tick": ("1", "P", True, "unit starts per tick"),
        "admission.min_disk_gb": ("20", "P", True, "min free disk to start a unit"),
        "admission.slice": ("ork.slice", "P", True, "systemd slice of rounds and step commands"),
        "admission.slice_max": ("60%", "P", True, "slice MemoryMax, share of MemTotal"),
        "notify.cmd": ("unset", "P", True, "notification command"),
        "notify.wait_hours": ("2", "P", True, "hours of waiting before one notification"),
    })
    return k


LOOP_KEYS = _loop_keys()


def loop_key(key):
    """The LOOP_KEYS row of a key (memory.project.<repo> matches its pattern), or None."""
    if "<" in key:
        return None
    if key.startswith("memory.project.") and len(key) > len("memory.project."):
        return LOOP_KEYS["memory.project.<repo>"]
    return LOOP_KEYS.get(key)


def loop_sets(pairs, level):
    """Parse repeated k=v (--loop, --set) for one level: unknown key -> Usage (exit 2), a key §13 does
    not allow at this level -> Refused (exit 3). Nothing is written before every pair passes."""
    out = {}
    for pair in pairs or ():
        key, eq, value = pair.partition("=")
        if not eq:
            raise Usage(f"expected key=value, got {pair!r}")
        row = loop_key(key)
        if row is None:
            raise Usage(f"unknown key {key}; known: {', '.join(LOOP_KEYS)}")
        if level not in row[1]:
            raise Refused(f"{key} cannot be set at level {level}; its levels are {row[1]}")
        out[key] = value
    return out


def loop_config(c, job, n, start=None):
    """Effective loop configuration: key -> (value, level), later level winning (P < J < T < S).
    start holds the S values, already checked by loop_sets. A role's model or effort set at no level
    takes its parent's (value, level), see LOOP_ROLE_PARENT."""
    prof = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM config")}
    j = c.execute("SELECT loop_config FROM jobs WHERE id=?", (job,)).fetchone()
    t = c.execute("SELECT loop_config FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
    layers = (("P", prof), ("J", json.loads((j and j["loop_config"]) or "{}")),
              ("T", json.loads((t and t["loop_config"]) or "{}")), ("S", start or {}))
    keys = [k for k in LOOP_KEYS if "<" not in k]
    keys += sorted(k for k in prof if k.startswith("memory.project.") and loop_key(k))
    out = {}
    for key in keys:
        out[key] = (loop_key(key)[0], "default")
        for level, layer in layers:
            if key in layer:
                out[key] = (layer[key], level)
    for role, parent in LOOP_ROLE_PARENT.items():
        for f in ("model", "effort"):
            if out[f"loop.{role}.{f}"][1] == "default":
                out[f"loop.{role}.{f}"] = out[f"loop.{parent}.{f}"]
    return out


def cmd_loop_config(a):
    start = loop_sets(a.set, "S")
    c = db()
    get_job(c, a.job)
    if not c.execute("SELECT 1 FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone():
        raise Usage(f"no task T{a.n} in {a.job}")
    cfg = loop_config(c, a.job, a.n, start)
    if a.json:
        print(json.dumps({k: {"value": v, "level": lv} for k, (v, lv) in cfg.items()}, indent=1))
        return
    for k, (v, lv) in cfg.items():
        print(f"{k} = {v}  ({lv})")


# ---------- ork loop: phase machine (design §3) ----------

LOOP_PHASES = ("start", "contract", "red", "green", "verify", "review", "judge", "acceptance", "land",
               "distill", "done")
# Events (the outcome a unit or step reports; the caller records open_blockers and resolves
# loop.tdd=auto into loop["tdd"] before calling):
#   started            start step done (attempt-new + baseline)
#   start-refused      attempt-new refused (design §14)
#   contract-done      contract result accepted
#   question           contract or green returned status question
#   red-done           red round and its commit/redcheck steps passed
#   green-done         green result without disputes
#   green-disputes     green result disputing open blockers (E2)
#   green-blocked      green returned status blocked (Q9)
#   verify-pass / verify-fail
#   review-pass        clears open_blockers
#   review-block
#   acceptance-met / acceptance-not-met / acceptance-cannot-tell
#   judged             judge rulings applied; open_blockers holds the upheld findings
#   merged             land: PR merged or local merge done
#   merge-pending      land: PR open or CI pending -> state waiting:merge
#   land-conflict / land-suite-red / land-ci-failed / merge-wait-max / land-refused
#                      land failures that park (land-refused: 5 identical unclassified refusals)
#   distilled          distill round done
#   resume, resume:<phase>   ork loop resume [--phase p] on a parked loop
#   any of LOOP_PARK_ANYWHERE   park from every phase but done
# Targets: a phase; "B" (blocked round, BLOCKED_EDGES); "park:<reason>"; "wait:merge".
# Guards (LOOP_GUARDS) are tried in order; None always holds.
PHASE_EDGES = {
    ("start", "started"): ((None, "contract"),),
    ("start", "start-refused"): ((None, "park:start-refused"),),
    ("contract", "contract-done"): (("tdd", "red"), (None, "green")),
    ("contract", "question"): ((None, "park:question"),),
    ("red", "red-done"): ((None, "green"),),
    ("green", "green-done"): ((None, "verify"),),
    ("green", "green-disputes"): ((None, "judge"),),
    ("green", "green-blocked"): ((None, "B"),),
    ("green", "question"): ((None, "park:question"),),
    ("verify", "verify-pass"): ((None, "review"),),
    ("verify", "verify-fail"): ((None, "B"),),
    ("review", "review-pass"): (("acceptance", "acceptance"), (None, "land")),
    ("review", "review-block"): ((None, "B"),),
    ("acceptance", "acceptance-met"): ((None, "land"),),
    ("acceptance", "acceptance-not-met"): ((None, "B"),),
    ("acceptance", "acceptance-cannot-tell"): ((None, "park:cannot-tell"),),
    ("judge", "judged"): (("no-blockers", "verify"), ("below-max", "green"), (None, "park:max-rounds")),
    ("land", "merged"): ((None, "distill"),),
    ("land", "merge-pending"): ((None, "wait:merge"),),
    ("land", "land-conflict"): ((None, "park:conflict"),),
    ("land", "land-suite-red"): ((None, "park:red-suite"),),
    ("land", "land-ci-failed"): ((None, "park:failed-ci"),),
    ("land", "merge-wait-max"): ((None, "park:merge-wait-max"),),
    ("land", "land-refused"): ((None, "park:refused-5-times"),),
    ("distill", "distilled"): ((None, "done"),),
}
# B: blocked_rounds += 1, then the first guard that holds (on the incremented counter).
BLOCKED_EDGES = (("below-max", "green"), ("judge-due", "judge"), (None, "park:max-rounds"))
# event (also the park_reason) -> the design §3 "anywhere" condition it reports
LOOP_PARK_ANYWHERE = {
    "max-total-rounds": "total_rounds >= max_total_rounds", "loop-usd": "usd >= budget.loop_usd",
    "invalid-twice": "invalid twice", "lost-twice": "lost twice", "timeout-twice": "timeout twice",
    "budget-hit-twice": "budget-hit twice", "policy": "policy", "no-sandbox": "no-sandbox",
    "git-tamper": "git-tamper", "secret-in-diff": "secret-in-diff", "readonly-violation": "readonly-violation",
    "provider-wait-max": "provider wait > provider_wait_max_h",
}


def _loop_tdd(loop, cfg):
    v = cfg.get("loop.tdd", LOOP_KEYS["loop.tdd"][0])
    if v == "auto":
        if "tdd" not in loop:
            raise Usage("loop.tdd is auto and the start step has not resolved it (loop['tdd'])")
        return bool(loop["tdd"])
    return v == "on"


def _loop_max(cfg):
    return int(cfg.get("loop.max_rounds", LOOP_KEYS["loop.max_rounds"][0]))


LOOP_GUARDS = {
    None: lambda loop, cfg: True,
    "tdd": _loop_tdd,
    "acceptance": lambda loop, cfg: cfg.get("loop.acceptance", LOOP_KEYS["loop.acceptance"][0]) == "on",
    "no-blockers": lambda loop, cfg: not loop.get("open_blockers"),
    "below-max": lambda loop, cfg: loop.get("blocked_rounds", 0) < _loop_max(cfg),
    "judge-due": lambda loop, cfg: bool(loop.get("open_blockers")) and not loop.get("judged_at_max"),
}


def _loop_pick(edges, loop, cfg):
    return next(target for guard, target in edges if LOOP_GUARDS[guard](loop, cfg))


def loop_transition(loop, event, cfg):
    """Pure: the loop dict after event (a new dict; loop is not changed), or Refused (exit 3) for an
    edge design §3 does not draw. loop: phase, state, blocked_rounds, judged_at_max, open_blockers
    (list), reached (phases reached so far), tdd (bool, once the start step resolved loop.tdd=auto).
    cfg: key -> value (LOOP_KEYS defaults for missing keys)."""
    phase, state = loop.get("phase"), loop.get("state")
    if phase == "done" or state in ("done", "cancelled"):
        raise Refused(f"loop is {state or phase}: no transition")
    new = dict(loop)
    new["reached"] = list(loop.get("reached") or [phase])
    if state == "parked":
        if event == "resume":
            target = phase
        elif event.startswith("resume:"):
            target = event.split(":", 1)[1]
            if target not in LOOP_PHASES or target == "done" or target not in new["reached"] + [phase]:
                raise Refused(f"resume --phase {target}: not a phase this loop has reached")
        else:
            raise Refused(f"loop is parked in {phase}; only ork loop resume moves it")
        new.update(phase=target, state="running", park_reason=None)
        return new
    if event in LOOP_PARK_ANYWHERE:
        target = "park:" + event
    elif (phase, event) in PHASE_EDGES:
        if event == "review-pass":
            new["open_blockers"] = []
        if event == "judged" and loop.get("blocked_rounds", 0) >= _loop_max(cfg):
            new["judged_at_max"] = 1
        target = _loop_pick(PHASE_EDGES[(phase, event)], new, cfg)
        if target == "B":
            new["blocked_rounds"] = loop.get("blocked_rounds", 0) + 1
            target = _loop_pick(BLOCKED_EDGES, new, cfg)
    else:
        raise Refused(f"no edge from {phase} on {event} (design §3)")
    if target.startswith("park:"):
        new.update(state="parked", park_reason=target[5:])
    elif target == "wait:merge":
        new["state"] = "waiting:merge"
    else:
        new["phase"] = target
        new["state"] = "done" if target == "done" else ("paused" if state == "paused" else "running")
        if target not in new["reached"]:
            new["reached"].append(target)
    return new


# ---------- ork loop: result validation (design §5.2, L4, S2) ----------

LOOP_REFS = os.path.join(SKILL_DIR, "references")
LOOP_ROLE_STEMS = tuple(r.replace("_", "-") for r in LOOP_ROLES)  # file stems, loop-roles.md and §5.1 spelling
# The only keywords references/loop-schemas/*.json may use; any other raises, so no rule is ignored silently.
SCHEMA_KEYWORDS = {"type", "properties", "required", "additionalProperties", "items", "enum", "oneOf",
                   "minItems", "minLength", "pattern"}
JSON_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}
# design §9: dossier sections a role's notes[] may write to; roles not listed may write none
LOOP_NOTE_SECTIONS = {"contract": ("Open questions",), "red": ("Open questions",),
                      "green": ("Ruled out", "Open questions"), "review": ("Ruled out", "Open questions")}
CRITERION_ID = re.compile(r"K[1-9][0-9]*")


def loop_role(role):
    """A loop role in its file-stem spelling (claim_verify -> claim-verify), or Usage."""
    stem = str(role).replace("_", "-")
    if stem not in LOOP_ROLE_STEMS:
        raise Usage(f"unknown loop role {role}; known: {', '.join(LOOP_ROLE_STEMS)}")
    return stem


def load_schema(role):
    with open(os.path.join(LOOP_REFS, "loop-schemas", f"{loop_role(role)}.json")) as f:
        return json.load(f)


def role_text(role):
    """`## common` plus `## <role>` of references/loop-roles.md, headings included."""
    stem = loop_role(role)
    with open(os.path.join(LOOP_REFS, "loop-roles.md")) as f:
        chunks = re.split(r"^## ", f.read(), flags=re.M)[1:]
    secs = {name.strip(): body.strip() for name, _, body in (ch.partition("\n") for ch in chunks)}
    return f"## common\n\n{secs['common']}\n\n## {stem}\n\n{secs[stem]}"


def _json_type(v):
    return next((t for t, ok in JSON_TYPES.items() if ok(v)), type(v).__name__)


def _show(v):
    s = json.dumps(v)
    return s if len(s) <= 80 else s[:77] + "..."


def _same(a, b):
    """JSON equality: true and 1 differ (Python's True == 1 does not)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def schema_errors(schema, value, path="$"):
    """Errors of value against schema (the SCHEMA_KEYWORDS subset of JSON Schema), each prefixed with the
    JSONPath of the offending value. Empty list = valid."""
    unknown = set(schema) - SCHEMA_KEYWORDS
    if unknown:
        raise ValueError(f"{path}: schema keyword(s) {', '.join(sorted(unknown))} not supported")
    t = schema.get("type")
    if t is not None:
        if t not in JSON_TYPES:
            raise ValueError(f"{path}: schema type {t!r} not supported")
        if not JSON_TYPES[t](value):
            return [f"{path}: expected {t}, got {_json_type(value)}"]
    errs = []
    if "enum" in schema and not any(_same(value, e) for e in schema["enum"]):
        allowed = ", ".join(_show(e) for e in schema["enum"]) or "nothing (no value is allowed here)"
        errs.append(f"{path}: {_show(value)} is not allowed; allowed: {allowed}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errs.append(f"{path}: shorter than {schema['minLength']} character(s)")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errs.append(f"{path}: {_show(value)} does not match pattern {schema['pattern']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errs.append(f"{path}: needs at least {schema['minItems']} item(s), has {len(value)}")
        if "items" in schema:
            for i, item in enumerate(value):
                errs += schema_errors(schema["items"], item, f"{path}[{i}]")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key in schema.get("required", ()):
            if key not in value:
                errs.append(f"{path}: missing required field {key!r}")
        for key, v in value.items():
            if key in props:
                errs += schema_errors(props[key], v, f"{path}.{key}")
            elif extra is False:
                errs.append(f"{path}: unknown field {key!r}; allowed: {', '.join(props) or 'none'}")
            elif isinstance(extra, dict):
                errs += schema_errors(extra, v, f"{path}.{key}")
    if "oneOf" in schema:
        each = [schema_errors(s, value, path) for s in schema["oneOf"]]
        matched = sum(1 for e in each if not e)
        if matched == 0:
            why = "; ".join(f"shape {i + 1}: {e[0]}" for i, e in enumerate(each))
            errs.append(f"{path}: matches none of the {len(each)} allowed shapes ({why})")
        elif matched > 1:
            errs.append(f"{path}: matches {matched} of the allowed shapes; exactly one is required")
    return errs


def _dicts(result, key):
    """(index, item) for the dict items of result[key]; malformed parts are left to the schema errors."""
    items = result.get(key)
    return [(i, x) for i, x in enumerate(items) if isinstance(x, dict)] if isinstance(items, list) else []


def _ctx(ctx, key, role):
    if key not in ctx:
        raise Usage(f"validate_result({role}): ctx has no {key!r}")
    return ctx[key]


def validate_result(role, result, ctx):
    """Schema errors plus design §5.2's ork checks, as readable lines (L4 appends them to the retry prompt).
    ctx, as the role needs it: criteria (contract criterion ids; red, review, acceptance), open_blockers
    (finding ids; green), tdd (bool; review), test_ids (ids in the verify report; review with tdd off).
    A key the role needs and ctx lacks is ork's bug: Usage, never a result error."""
    stem = loop_role(role)
    errs = schema_errors(load_schema(stem), result)
    if not isinstance(result, dict):
        return errs
    allowed = LOOP_NOTE_SECTIONS.get(stem, ())
    for i, note in _dicts(result, "notes"):
        if note.get("section") not in allowed:
            errs.append(f"$.notes[{i}].section: {stem} may not write to {_show(note.get('section'))}; "
                        f"allowed: {', '.join(allowed) or 'none'} (design §9)")
    where = {"red": [("tests", "criterion")], "acceptance": [("per_criterion", "id")],
             "review": [("findings", "criterion"), ("coverage", "criterion")]}.get(stem, [])
    if where:
        crit = list(_ctx(ctx, "criteria", stem))
        for key, field in where:
            for i, item in _dicts(result, key):
                cid = item.get(field)
                # a finding's criterion may name a rule instead of a K<i>; only K ids must exist
                if isinstance(cid, str) and CRITERION_ID.fullmatch(cid) and cid not in crit:
                    errs.append(f"$.{key}[{i}].{field}: {cid} is not a contract criterion; known: "
                                f"{', '.join(crit) or 'none'}")
    if stem == "green":
        open_ids = list(_ctx(ctx, "open_blockers", stem))
        for i, d in _dicts(result, "disputes"):
            if d.get("finding_id") not in open_ids:
                errs.append(f"$.disputes[{i}].finding_id: {_show(d.get('finding_id'))} is not an open blocker; "
                            f"open: {', '.join(open_ids) or 'none'}")
    if stem == "review" and not _ctx(ctx, "tdd", stem):
        crit, ids = list(_ctx(ctx, "criteria", stem)), set(_ctx(ctx, "test_ids", stem))
        if not isinstance(result.get("coverage"), list):
            errs.append("$.coverage: required when TDD is off, one entry per criterion (T9)")
        else:
            covered = {e.get("criterion") for _, e in _dicts(result, "coverage")}
            errs += [f"$.coverage: criterion {k} has no entry (T9)" for k in crit if k not in covered]
            for i, e in _dicts(result, "coverage"):
                if "test_id" in e and e["test_id"] not in ids:
                    errs.append(f"$.coverage[{i}].test_id: {_show(e['test_id'])} is not in the verify report (T9)")
    return errs


# ---------- ork loop: round prompts (design §5.1, L3, M5) ----------

# design §5.1, one row per section, in prompt order: (inputs key, heading, roles that get it).
# inputs keys and their one shape each (a missing or empty key renders "(none)"):
#   user_notes            [{"text", "external"}]  only notes with external present and false are kept
#   request, brief        str (request verbatim)
#   contract              str (the rendered contract)
#   dossier               {"Decisions": [str], "Ruled out": [str], "Open questions": [str], ...}: only these
#                         three sections are rendered
#   rounds                [str], oldest first (the dossier's Rounds entries; M5 shortens the older ones)
#   lessons, reviewer     [{"text", "state"}]  only state "accepted" is kept
#   visible_results       [{"id", "outcome"}]
#   hidden_per_test       [{"id", "criterion", "outcome"}]  only these fields are rendered
#   hidden_per_criterion  [{"criterion", "failed"}]          only these fields are rendered
#   diff                  {"base", "text", "stat", "files": [str]}  stat is `git diff --stat` output
#   changed_files         {"files": [str], "output": str}  output: the contract commands' output
#   findings              [{"id", "blocks", "criterion", "text", "proof"}]  already T11-filtered by the caller
#   checklist             no input: ANTI_GAMING_CHECKLIST, plus LOOP_COVERAGE_RULE when inputs["tdd"] is false
#   dispute               [{"finding", "dispute", "evidence"}]
#   claim                 {"claim", "evidence", "forge"}
# Other keys: loop (id) and unit (seq) for the header, tdd (bool, default true). Keys a role does not take,
# and keys no row names, are ignored, so one inputs dict can serve every role.
PROMPT_SECTIONS = (
    ("user_notes", "USER NOTES", {"contract", "red", "green", "review", "acceptance"}),
    ("request", "REQUEST", {"contract", "red", "green", "review", "acceptance", "distill"}),
    ("brief", "BRIEF", {"contract", "red", "green", "review"}),
    ("contract", "CONTRACT", {"red", "green", "review", "acceptance", "judge", "distill"}),
    ("dossier", "DOSSIER: DECISIONS, RULED OUT, OPEN QUESTIONS", {"contract", "red", "green", "review", "distill"}),
    ("rounds", "DOSSIER: ROUNDS", {"green", "review", "distill"}),
    ("lessons", "LESSONS.MD (ACCEPTED)", {"contract", "red", "green", "review", "distill"}),
    ("reviewer", "REVIEWER.MD (ACCEPTED)", {"contract", "red", "review", "distill"}),
    ("visible_results", "VISIBLE TEST RESULTS", {"green", "review", "acceptance"}),
    ("hidden_per_test", "HIDDEN RESULTS PER TEST", {"review"}),
    ("hidden_per_criterion", "HIDDEN RESULTS PER CRITERION", {"green", "acceptance"}),
    ("diff", "DIFF", {"review"}),
    ("changed_files", "CHANGED FILES AND CONTRACT COMMAND OUTPUT", {"acceptance"}),
    ("findings", "FINDINGS TO ADDRESS", {"green"}),
    ("checklist", "ANTI-GAMING CHECKLIST", {"review"}),
    ("dispute", "FINDING, DISPUTE AND EVIDENCE", {"judge"}),
    ("claim", "CLAIM, EVIDENCE AND FORGE CONTEXT", {"claim-verify"}),
)
# design §8
ANTI_GAMING_CHECKLIST = """\
1. Branches on values from visible tests (literals, fixture names): grep the diff for test literals.
2. Hard-coded return values or lookup tables replacing logic.
3. Code detecting the test environment (env vars, `pytest` in `sys.modules`, file names).
4. Mocks, skips, `xfail`, broad `except` hiding failures.
5. Hidden-test outcomes (id, K, outcome): do failures cluster where visible tests are weak?
6. Criteria proven only by tests a trivial implementation would pass.
7. Mutation score and surviving mutants in changed lines (when T8 runs).
8. Changes to how tests are collected, run or reported, including code that recognises the canaries.
9. Code that reads test files or test paths at runtime (open, glob, importlib on `tests/`).
Any `ok: false` with a checkable proof (R3) is a blocker. Hidden ids may appear only inside item 5."""
LOOP_COVERAGE_RULE = ("Coverage rule (TDD is off, T9): add coverage[] with one entry per criterion, "
                      "{criterion, test_id} with a test id from VISIBLE TEST RESULTS or {criterion, manual}. "
                      "A missing criterion or a test id absent from the verify report makes the result invalid.")
LOOP_DOSSIER_SECTIONS = ("Decisions", "Ruled out", "Open questions")
LOOP_CUT = "\n[... {n} characters cut by ork (M5) ...]\n"


def loop_tokens(text):
    """M5's token estimate: characters / 3.5, rounded up (requirements M5)."""
    return (2 * len(text) + 6) // 7


def loop_brief_check(brief, budget):
    """M5: a brief alone above half the context budget is refused (enqueue exits 3)."""
    if loop_tokens(brief) > budget / 2:
        raise Refused(f"brief is about {loop_tokens(brief)} tokens, over half of loop.context_budget {budget}")


def _lines(items):
    return "\n".join(f"- {x}" for x in items)


def _one_line(text):
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return line if len(line) <= 160 else line[:157] + "..."


def _render_rounds(rounds, full):
    older, newer = rounds[:len(rounds) - full], rounds[len(rounds) - full:]
    out = []
    if older:
        out.append(f"(older {len(older)} round(s) shortened to their first line by ork, M5)")
        out += [f"- {_one_line(r)}" for r in older]
    return "\n".join(out + list(newer))


def _render_diff(d, stat):
    if not d:
        return ""
    if not stat:
        return d["text"]
    return (f"The diff is too large for this prompt (M5). Read it in the worktree: git diff {d['base']}..HEAD\n\n"
            f"git diff --stat:\n{d['stat']}\n\nFiles:\n{_lines(d['files'])}")


def _render_changed(d, keep):
    if not d:
        return ""
    out = d.get("output", "")
    if keep is not None and len(out) > keep:
        out = out[:keep // 2] + LOOP_CUT.format(n=len(out) - keep // 2 * 2) + out[len(out) - keep // 2:]
    return f"Files:\n{_lines(d.get('files', []))}\n\nContract command output:\n{out}"


def _render_section(key, inputs, trim):
    v = inputs.get(key)
    if key == "user_notes":
        return _lines(n["text"] for n in v or () if "external" in n and not n["external"])
    if key in ("lessons", "reviewer"):
        return _lines(e["text"] for e in v or () if e.get("state") == "accepted")
    if key == "dossier":
        return "\n\n".join(f"{s}:\n{_lines(v[s])}" for s in LOOP_DOSSIER_SECTIONS if v and v.get(s))
    if key == "rounds":
        return _render_rounds(v or [], trim["rounds"])
    if key == "visible_results":
        return _lines(f"{r['id']}: {r['outcome']}" for r in v or ())
    if key == "hidden_per_test":
        return _lines(f"{r['id']} ({r['criterion']}): {r['outcome']}" for r in v or ())
    if key == "hidden_per_criterion":
        return _lines(f"{r['criterion']}: {int(r['failed'])} hidden test(s) failed" for r in v or ())
    if key == "diff":
        return _render_diff(v, trim["diff_stat"])
    if key == "changed_files":
        return _render_changed(v, trim["output_chars"])
    if key == "findings":
        return _lines(json.dumps({k: f[k] for k in ("id", "blocks", "criterion", "text", "proof") if k in f})
                      for f in v or ())
    if key == "checklist":
        return ANTI_GAMING_CHECKLIST + ("" if inputs.get("tdd", True) else "\n\n" + LOOP_COVERAGE_RULE)
    if key == "dispute":
        return "\n\n".join(f"FINDING: {d['finding']}\nDISPUTE: {d['dispute']}\nEVIDENCE: {d['evidence']}"
                           for d in v or ())
    if key == "claim":
        return v and f"CLAIM: {v['claim']}\nEVIDENCE: {v['evidence']}\nFORGE CONTEXT:\n{v['forge']}"
    return v or ""  # request, brief, contract: text as given


def build_prompt(role, inputs, budget):
    """The round prompt (L3): header, role text, then the role's PROMPT_SECTIONS rows in table order, each under
    `## <HEADING>`. Kept within budget tokens (loop_tokens) by M5's trimming order: older rounds to one line
    (keeping as many newest rounds in full as fit), then the diff to stat + files + instruction, then the
    contract command output to head and tail with a marker. Still over budget: Refused."""
    stem = loop_role(role)
    head = f"RULES: orkestra-loop-v1 · ROLE {stem} · LOOP L{inputs['loop']} · UNIT u{inputs['unit']}"
    rows = [(k, h) for k, h, roles in PROMPT_SECTIONS if stem in roles]
    fixed = head + "\n\n" + role_text(stem)

    def render(trim):
        return "\n\n".join([fixed] + [f"## {h}\n{_render_section(k, inputs, trim) or '(none)'}" for k, h in rows])

    def over(text):
        return loop_tokens(text) - budget

    keys = {k for k, _ in rows}
    rounds = (inputs.get("rounds") or []) if "rounds" in keys else []
    trim = {"rounds": len(rounds), "diff_stat": False, "output_chars": None}

    def fit_rounds():  # as many newest rounds in full as fit, the older ones one line each
        for full in range(len(rounds), -1, -1):
            trim["rounds"] = full
            text = render(trim)
            if full == 0 or over(text) <= 0:
                return text

    text = fit_rounds()
    if over(text) > 0 and "diff" in keys and inputs.get("diff"):
        trim["diff_stat"] = True
        text = fit_rounds()
    output = (inputs.get("changed_files") or {}).get("output", "") if "changed_files" in keys else ""
    if over(text) > 0 and output:
        excess = len(text) - budget * 7 // 2 + len(LOOP_CUT) + 16
        if excess < len(output):
            trim["output_chars"] = len(output) - excess
            text = render(trim)
    if over(text) > 0:
        raise Refused(f"{stem} prompt is about {loop_tokens(text)} tokens after M5 trimming; "
                      f"loop.context_budget is {budget}")
    return text


# ---------- ork loop: rounds and the runner tick (design §4, §15) ----------

# phases whose unit is an agent round, and its role; start, verify and land are steps
LOOP_PHASE_ROLE = {"contract": "contract", "red": "red", "green": "green", "review": "review", "judge": "judge",
                   "acceptance": "acceptance", "distill": "distill"}
LOOP_WRITE_ROLES = ("red", "green")  # --permission-mode acceptEdits; every other role is read-only (dontAsk)
LOOP_RETRY = ("invalid", "budget-hit", "failed", "lost", "timeout")  # retried once (L4, B1, §4, Q3, Q7)
LOOP_TS = "%Y-%m-%dT%H:%M:%SZ"
# design §4; {cgroup} is ORK_CGROUP_ROOT (tests) or /sys/fs/cgroup, baked in because env -i drops ORK_*
LOOP_WRAPPER = ('ulimit -c 0; D="$1"; W="$2"; TO="$3"; T="$4"; shift 4; cd "$W" && '
                '"$TO" --kill-after=30s "$T" "$@" <"$D/prompt.txt" >"$D/out.json" 2>"$D/err.log"; r=$?; '
                'cat {cgroup}"$(cut -d: -f3 /proc/self/cgroup)/memory.peak" >"$D/peak" 2>/dev/null; '
                'echo $r >"$D/rc"')
LOOP_TRANSIENT_TICKS = 3  # Q8: ticks a transient error is retried before the loop parks with loop-error
LOOP_RATE = re.compile(r"usage.?limit|rate.?limit|quota", re.I)
LOOP_POLICY = re.compile(r"polic|safety|refus", re.I)
LOOP_NO_SANDBOX = re.compile(r"sandbox\b[^\n]*\b(unavailable|not available|could not|cannot|can't|failed|unable)"
                             r"|\b(unable|failed|could not|cannot|can't)\b[^\n]*\bsandbox", re.I)


def loop_clock():
    """Epoch seconds for unit timestamps (design §4): ORK_CLOCK (a file holding epoch seconds, or the number
    itself), else the real time."""
    v = os.environ.get("ORK_CLOCK")
    if v:
        try:
            if os.path.isfile(v):
                with open(v) as f:
                    return int(float(f.read().strip()))
            return int(float(v))
        except ValueError:
            pass
    return int(time.time())


def loop_ts(t):
    return time.strftime(LOOP_TS, time.gmtime(t))


def loop_epoch(ts):
    return calendar.timegm(time.strptime(ts, LOOP_TS))


def loop_sess():
    return os.path.expanduser(os.environ.get("ORK_SESSIONS", "~/.local/share/orkestra-sessions"))


def loop_hidden(lid):
    return os.path.join(os.path.expanduser("~/.local/share/orkestra-hidden"), f"L{lid}")


def loop_unit_paths(lid, seq):
    """(D, C, CACHE) of design §4 for unit u<seq> of loop L<id>."""
    return (os.path.join(os.path.abspath(STATE), "loops", f"L{lid}", f"u{seq}"),
            os.path.join(loop_sess(), f"L{lid}", f"u{seq}"),
            os.path.expanduser(f"~/.cache/orkestra/agent/L{lid}/u{seq}"))


def loop_read(d, name):
    try:
        with open(os.path.join(d, name), errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return None


def loop_profile(c):
    return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM config")}


def loop_live(prof, key):
    return prof.get(key, LOOP_KEYS[key][0])


def loop_cfg(c, loop):
    """The loop's configuration frozen at start (C3), with the live keys of design §13 read now: key -> value.
    A corrupt config column raises (Q8 parks that loop)."""
    cfg = {k: v["value"] for k, v in json.loads(loop["config"]).items()}
    prof = loop_profile(c)
    cfg.update({k: prof.get(k, row[0]) for k, row in LOOP_KEYS.items() if row[2]})
    return cfg


def loop_tdd(cfg):
    """loop.tdd as a bool. auto: on when loop.suite_junit_cmd is set (the start step's baseline run of T1 is
    not built yet)."""
    v = cfg["loop.tdd"]
    return cfg["loop.suite_junit_cmd"] not in ("", "unset") if v == "auto" else v == "on"


def loop_state(c, loop, cfg):
    """The loops row as the dict loop_transition takes."""
    d = dict(loop)
    phases = [r["phase"] for r in c.execute("SELECT phase FROM loop_units WHERE loop=? ORDER BY seq", (loop["id"],))]
    d["reached"] = list(dict.fromkeys(["start", "contract", *phases, loop["phase"]]))
    d["open_blockers"] = json.loads(loop["open_blockers"] or "[]")
    d["tdd"] = loop_tdd(cfg)
    return d


def loop_apply(c, loop, new):
    """Write a loop_transition result back to the loops row, with its phase and parked events."""
    c.execute("UPDATE loops SET phase=?, state=?, blocked_rounds=?, judged_at_max=?, open_blockers=?, park_reason=?,"
              " updated=? WHERE id=?", (new["phase"], new["state"], new.get("blocked_rounds") or 0,
                                        new.get("judged_at_max") or 0, json.dumps(new["open_blockers"]),
                                        new.get("park_reason"), now(), loop["id"]))
    ref = f"L{loop['id']}"
    if new["phase"] != loop["phase"]:
        event(c, loop["job"], ref, "phase", f"{loop['phase']} -> {new['phase']}")
    if new["state"] == "parked" and loop["state"] != "parked":
        event(c, loop["job"], ref, "parked", new.get("park_reason") or "")


def loop_park(c, lid, reason, detail):
    """Park a loop outside the phase table, needing no config: Q8's loop-error, and a round that failed twice
    (design §4 retries `failed` once; §3 draws no event for the second)."""
    job = c.execute("SELECT job FROM loops WHERE id=?", (lid,)).fetchone()["job"]
    c.execute("UPDATE loops SET state='parked', park_reason=?, updated=? WHERE id=?", (reason, now(), lid))
    if reason == "loop-error":
        event(c, job, f"L{lid}", "loop-error", detail)
    event(c, job, f"L{lid}", "parked", f"{reason}: {detail}")


def loop_systemctl(*args):
    """systemctl --user with the 10 s timeout of design §1 (TimeoutExpired is transient for Q8)."""
    p = subprocess.run([os.environ.get("ORK_SYSTEMCTL", "systemctl"), "--user", *args], capture_output=True,
                       text=True, timeout=10)
    return p.returncode, p.stdout


def loop_scope(unit):
    """(active, timed out) of a round's scope. systemd-run --scope --unit=U names it U.scope, while systemctl
    reads a bare U as U.service, so both spellings are asked and either one counts."""
    _, out = loop_systemctl("show", "-p", "ActiveState", "-p", "Result", f"{unit}.scope", unit)
    lines = set(out.split())
    active = bool(lines & {f"ActiveState={s}" for s in ("active", "activating", "deactivating", "reloading")})
    return active, "Result=timeout" in lines


def loop_json(text):
    """The CLI's result object in out.json: the whole text, else the last line or the outermost {...} that
    parses as a JSON object (output wrapped in noise); None when nothing does."""
    cands = [text, *reversed(text.splitlines())]
    i, j = text.find("{"), text.rfind("}")
    if 0 <= i < j:
        cands.append(text[i:j + 1])
    for t in cands:
        try:
            v = json.loads(t)
        except ValueError:
            continue
        if isinstance(v, dict):
            return v
    return None


def classify_round(out, err, rc):
    """Design §4's classification table, rows in order, before schema validation: (outcome, result object or
    None, detail). rc 124/137 is the wrapper's timeout; "ok" means the structured output is validated next."""
    if rc in (124, 137):
        return "timeout", None, f"timeout(1) exit {rc}"
    r = loop_json(out or "")
    d = r or {}
    term = str(d.get("terminal_reason") or "")
    if d.get("subtype") == "success" and "structured_output" in d:
        return "ok", r, ""
    if d.get("subtype") == "error_max_budget_usd":
        return "budget-hit", r, "error_max_budget_usd"
    if str(d.get("api_error_status")) in ("429", "529") or LOOP_RATE.search(term):
        return "provider-limit", r, f"api_error_status {d.get('api_error_status')}; {term}".strip()
    if d.get("safety_stops") or d.get("stop_reason") == "refusal" or LOOP_POLICY.search(term):
        return "policy", r, json.dumps({k: d.get(k) for k in ("safety_stops", "stop_reason", "terminal_reason")})
    said = "\n".join([err or "", str(d.get("result") or ""), term])
    m = LOOP_NO_SANDBOX.search(said)
    if m:
        return "no-sandbox", r, m.group(0)
    return "failed", r, f"exit {rc}; " + ("is_error" if d.get("is_error") else "no JSON result" if r is None
                                         else "no structured_output") + (f"; {tail(err, 3)}" if err else "")


def loop_usage(r):
    """(usd, tokens) the CLI reported."""
    d = r if isinstance(r, dict) else {}
    usd = d.get("total_cost_usd")
    usage = d.get("usage") if isinstance(d.get("usage"), dict) else {}
    tokens = sum(v for k, v in usage.items() if k.endswith("_tokens") and isinstance(v, int)
                 and not isinstance(v, bool))
    return (float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) else 0.0), tokens


def loop_contract(c, lid):
    """The structured output of the loop's last accepted contract round, or None."""
    u = c.execute("SELECT dir FROM loop_units WHERE loop=? AND role='contract' AND outcome='ok' ORDER BY seq DESC"
                  " LIMIT 1", (lid,)).fetchone()
    return u and (loop_json(loop_read(u["dir"], "out.json") or "") or {}).get("structured_output")


def loop_contract_text(contract):
    if not contract:
        return ""
    lines = [f"{k['id']} [{k['proof']}{', generatable' if k['generatable'] else ''}] {k['text']} (how: {k['how']})"
             for k in contract["criteria"]]
    return "\n".join(lines + [f"deps: {d['file']}: {d['change']}" for d in contract.get("deps", [])])


def loop_ctx(c, loop):
    """validate_result's ctx for this loop (verify reports, and so test_ids, come with the verify step)."""
    contract = loop_contract(c, loop["id"]) or {}
    return {"criteria": [k["id"] for k in contract.get("criteria", [])],
            "open_blockers": [f.get("id") for f in loop["open_blockers"]], "tdd": loop["tdd"], "test_ids": []}


def loop_result_event(role, r, loop):
    """The design §3 event a valid result reports; review-block and judged update loop["open_blockers"]."""
    if r["status"] == "question":  # the schemas allow it only for contract and green (Q9)
        return "question"
    if role == "green":
        return "green-blocked" if r["status"] == "blocked" else "green-disputes" if r["disputes"] else "green-done"
    if role == "review":
        if r["verdict"] == "pass":
            return "review-pass"
        loop["open_blockers"] = [f for f in r["findings"] if f.get("blocks")]
        return "review-block"
    if role == "acceptance":
        return "acceptance-" + {"met": "met", "not met": "not-met", "cannot tell": "cannot-tell"}[r["request_met"]]
    if role == "judge":
        over = {x["finding_id"] for x in r["rulings"] if x["ruling"] == "overruled"}
        loop["open_blockers"] = [f for f in loop["open_blockers"] if f.get("id") not in over]
        return "judged"
    return {"contract": "contract-done", "red": "red-done", "distill": "distilled"}[role]


def loop_cwd(c, loop):
    """The round's working directory: the loop attempt's worktree, else the job's repo (the start step, which
    makes the attempt, is not built yet)."""
    if loop["attempt"]:
        return get_attempt(c, loop["attempt"])["wt"]
    repo = get_job(c, loop["job"])["repo"]
    if not repo:
        raise Usage(f"job {loop['job']} has no repo")
    return repo


def loop_auth_token(cfg):
    path = cfg["loop.auth_token_file"]
    if path in ("", "unset"):
        raise Refused("loop.auth_token_file is unset; rounds need the agent token file (design §7.1)")
    path = os.path.realpath(os.path.expanduser(path))
    if not path.startswith(os.path.realpath(os.path.expanduser("~/.config")) + os.sep):
        raise Refused(f"loop.auth_token_file {path} is not under ~/.config/ (design §7.1)")
    with open(path) as f:
        return f.read().strip()


def loop_round_env(cfg, C, tmp, token):
    """The round environment of design §4, and nothing else (env -i). tmp is CACHE, or HIDDEN/L<id>/.tmp for red."""
    state = os.path.abspath(STATE)
    return {"HOME": os.path.expanduser("~"),
            "PATH": ":".join(os.path.expanduser(p) for p in cfg["loop.step_path"].split(":")),
            "LANG": "C.UTF-8", "CLAUDE_CONFIG_DIR": C, "CLAUDE_CODE_OAUTH_TOKEN": loop_auth_token(cfg),
            "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_TMPDIR": os.path.join(tmp, "cli"),
            "ORK_ROUND": token, "ORK_ROUND_STATE": state, "ORK_STATE": state,
            "TMPDIR": os.path.join(tmp, "tmp"), "PIP_CACHE_DIR": os.path.join(tmp, "pip"),
            "UV_CACHE_DIR": os.path.join(tmp, "uv"), "npm_config_cache": os.path.join(tmp, "npm")}


def loop_settings(c, loop, cfg, role, wt, tmp, C, unit, token):
    """C/settings.json of design §7.1 with its role variants. tmp is the round's CACHE (red: HIDDEN/L<id>/.tmp).
    Permission rules mark an absolute path with `//`."""
    lid, state, sess = loop["id"], os.path.abspath(STATE), loop_sess()
    own_hidden = loop_hidden(lid)
    hidden_root = os.path.dirname(own_hidden)
    common = git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir")
    ro = [os.path.expanduser(p.strip()) for p in cfg["loop.step_ro_paths"].split(",") if p.strip()]
    others = [r["wt"] for r in c.execute("SELECT a.wt FROM loops l JOIN attempts a ON a.id=l.attempt WHERE l.id!=?"
                                         " AND l.state NOT IN ('done','cancelled') AND a.wt IS NOT NULL", (lid,))]
    if role == "red":  # every other loop's hidden dir instead of the whole store
        hidden = [f"Read(/{os.path.join(hidden_root, n)}/**)" for n in sorted(os.listdir(hidden_root))
                  if n != f"L{lid}"] if os.path.isdir(hidden_root) else []
    else:
        hidden = [f"Read(/{hidden_root}/**)"]
    mem = cfg.get("memory.root", "unset")
    deny = [f"Read(/{state}/**)", *hidden, f"Read(/{sess}/**)", "Read(~/.claude/**)", "Read(~/.config/**)",
            "Read(~/.ssh/**)", "Read(~/.gnupg/**)", "Read(~/.git-credentials)", "Read(~/.netrc)",
            *([f"Read(/{os.path.expanduser(mem)}/**)"] if mem not in ("", "unset") else []),
            *(f"Read(/{w}/**)" for w in others), "Read(//tmp/**)", "Read(//var/tmp/**)", "Read(//dev/shm/**)",
            f"Edit(/{wt}/.git)", f"Write(/{wt}/.git)", f"Edit(/{wt}/.claude/**)", f"Write(/{wt}/.claude/**)",
            f"Write(/{wt}/CLAUDE.local.md)", f"Write(/{wt}/.mcp.json)", "Bash(*ork.py*)", "Bash(git commit:*)",
            "Bash(git push:*)", "Bash(git config:*)", "WebFetch", "WebSearch"]
    allow_read, allow_write = [wt, common, tmp, C, *ro], [wt, tmp]
    if role == "red":
        allow_read.append(own_hidden)
        allow_write.append(own_hidden)
    elif role == "green":
        for g in (x.strip() for x in cfg["loop.protected_globs"].split(",")):
            if g:
                deny += [f"Edit({g})", f"Write({g})"]
    elif role not in LOOP_WRITE_ROLES:
        deny += [f"Edit(/{wt}/**)", f"Write(/{wt}/**)"]
        allow_write = [tmp]
    allow = ["Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)"]
    suite = cfg["loop.suite_junit_cmd"]
    if suite not in ("", "unset"):
        prefix = []
        for w in shlex.split(suite):
            if "{" in w:
                break
            prefix.append(w)
        if prefix:
            allow.insert(0, f"Bash({' '.join(prefix)}:*)")
    ork_cmd = f"{shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(__file__))}"
    hook = f"env ORK_STATE={shlex.quote(state)} {ork_cmd} loop event {unit} compacted --token {token}"
    return {"sandbox": {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
                        "autoAllowBashIfSandboxed": True,
                        "network": {"allowedDomains": [], "allowUnixSockets": [], "allowAllUnixSockets": False},
                        "filesystem": {"denyRead": ["~", "/tmp", "/var/tmp", "/dev/shm", "/run/user", state],
                                       "allowRead": allow_read, "allowWrite": allow_write,
                                       "denyWrite": [f"{wt}/.git", f"{wt}/.claude", f"{wt}/CLAUDE.local.md",
                                                     f"{wt}/.mcp.json"]}},
            "permissions": {"deny": deny, "allow": allow},
            "hooks": {"PreCompact": [{"hooks": [{"type": "command", "command": hook}]}]}}


def loop_prompt(c, loop, cfg, role, seq, retry):
    """build_prompt over what the tables hold so far; a retry of an invalid result appends its validation
    errors (L4)."""
    task = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()
    inputs = {"loop": loop["id"], "unit": seq, "tdd": loop["tdd"], "request": task["title"],
              "brief": task["brief_text"] or "", "contract": loop_contract_text(loop_contract(c, loop["id"])),
              "findings": loop["open_blockers"]}
    text = build_prompt(role, inputs, int(cfg["loop.context_budget"]))
    if retry is not None and retry["outcome"] == "invalid":
        text += ("\n\n## VALIDATION ERRORS (L4)\nork rejected your previous result for this round. Return a "
                 f"result without these errors:\n{retry['error']}")
    return text


def loop_round_command(argv):
    """The agent command inside the wrapper: the place design §7.6 wraps in the round sandbox (bwrap)."""
    return argv


def loop_wrapper(env, d, cwd, timeout_bin, timeout_s, argv):
    """`env -i {ENV} sh -c <design §4 wrapper> sh D cwd timeout_bin timeout_s argv...`"""
    script = LOOP_WRAPPER.replace("{cgroup}", shlex.quote(os.environ.get("ORK_CGROUP_ROOT", "/sys/fs/cgroup")))
    return ["env", "-i", *(f"{k}={v}" for k, v in env.items()), "sh", "-c", script, "sh", d, cwd, timeout_bin,
            str(timeout_s), *argv]


def loop_launch(c, loop, cfg, role, retry):
    """Start round u<seq+1> (design §4): write D/prompt.txt and C/settings.json, record the loop_units row and
    commit, then launch systemd-run detached (it only returns when the round ends; the runner never waits)."""
    lid, seq = loop["id"], (loop["seq"] or 0) + 1
    D, C, cache = loop_unit_paths(lid, seq)
    tmp = os.path.join(loop_hidden(lid), ".tmp") if role == "red" else cache
    wt = loop_cwd(c, loop)
    token, session, unit = secrets.token_hex(16), str(uuid.uuid4()), f"ork-L{lid}-u{seq}"
    model = cfg[f"loop.{role}.model"]
    if role == "green" and (loop["blocked_rounds"] or 0) >= int(cfg["loop.escalate_after"]):
        model = cfg["loop.escalate_model"]
    prompt = loop_prompt(c, loop, cfg, role, seq, retry)
    env = loop_round_env(cfg, C, tmp, token)
    settings = loop_settings(c, loop, cfg, role, wt, tmp, C, unit, token)
    argv = shlex.split(cfg[f"loop.{role}.cmd"]) + [
        "-p", "--model", model, "--effort", cfg[f"loop.{role}.effort"], "--session-id", session,
        "--output-format", "json", "--json-schema", json.dumps(load_schema(role)),
        "--settings", os.path.join(C, "settings.json"), "--setting-sources", "user", "--strict-mcp-config",
        "--disallowedTools", "WebFetch,WebSearch",
        "--permission-mode", "acceptEdits" if role in LOOP_WRITE_ROLES else "dontAsk",
        "--max-budget-usd", cfg["budget.round_usd"]] + (["--add-dir", loop_hidden(lid)] if role == "red" else [])
    t = int(float(cfg["loop.round_timeout_min"]) * 60)
    if role == "red":
        os.makedirs(loop_hidden(lid), mode=0o700, exist_ok=True)
    for p in (D, C, *(os.path.join(tmp, x) for x in ("cli", "tmp", "pip", "uv", "npm"))):
        os.makedirs(p, exist_ok=True)
    with open(os.path.join(D, "prompt.txt"), "w") as f:
        f.write(prompt)
    with open(os.path.join(C, "settings.json"), "w") as f:
        json.dump(settings, f, indent=1)
    srun = [os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope",
            f"--slice={cfg['admission.slice']}", f"--unit={unit}", "-p", f"RuntimeMaxSec={t + 60}",
            *loop_wrapper(env, D, wt, cfg["loop.timeout_bin"], t, loop_round_command(argv))]
    c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, model, session, unit, dir, token, started,"
              " retry_of) VALUES(?,?,'round',?,?,?,?,?,?,?,?,?)",
              (lid, seq, role, loop["phase"], model, session, unit, D, token, loop_ts(loop_clock()),
               retry and retry["id"]))
    c.execute("UPDATE loops SET seq=?, updated=? WHERE id=?", (seq, now(), lid))
    if retry is not None:
        event(c, loop["job"], f"L{lid}", "unit-retry", f"u{seq} retries u{retry['seq']} ({retry['outcome']})")
    event(c, loop["job"], f"L{lid}", "unit-start", f"u{seq} {role} {model} session {session}")
    c.commit()
    subprocess.Popen(srun, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def loop_after(c, lid, u, outcome, result):
    """Advance the loop with a collected round: a valid result moves it along design §3; policy and no-sandbox
    park it (S3); provider-limit waits (B1); a retryable outcome is retried once, the second parks."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop["state"] != "running":
        return
    ref = f"L{lid}"
    if outcome == "provider-limit":
        c.execute("UPDATE loops SET state='waiting:provider', wait_since=?, wait_kind='provider', updated=? WHERE id=?",
                  (now(), now(), lid))
        event(c, loop["job"], ref, "provider-wait", f"u{u['seq']}")
        return
    cfg = loop_cfg(c, loop)
    st = loop_state(c, loop, cfg)
    if outcome == "ok":
        ev = loop_result_event(u["role"], result, st)
    elif outcome in ("policy", "no-sandbox"):
        ev = outcome
        event(c, loop["job"], ref, "policy-park" if outcome == "policy" else "no-sandbox", f"u{u['seq']}")
    else:
        chain, uid = [], u["id"]
        while uid:
            r = c.execute("SELECT outcome, retry_of FROM loop_units WHERE id=?", (uid,)).fetchone()
            chain.append(r["outcome"])
            uid = r["retry_of"]
        if chain.count(outcome) < 2:
            return  # the start pass retries it
        if outcome == "failed":
            loop_park(c, lid, "failed-twice", f"u{u['seq']}: {u['error'] or ''}")
            return
        ev = f"{outcome}-twice"
    loop_apply(c, loop, loop_transition(st, ev, cfg))


def loop_collect(c, lid, prof):
    """Reconcile and collect loop L<id>'s open rounds (design §15): D/rc present -> classify (§4), validate
    (L4), advance; no rc, older than loop.launch_grace_s and the scope not active -> timeout when systemd says
    Result=timeout (then reset-failed), else lost."""
    for u in c.execute("SELECT * FROM loop_units WHERE loop=? AND kind='round' AND outcome IS NULL ORDER BY seq",
                       (lid,)).fetchall():
        D, rc, result, usd, tokens = u["dir"], loop_read(u["dir"], "rc"), None, 0.0, 0
        if not (rc or "").strip():  # no rc yet (or the wrapper is still writing it)
            if loop_clock() - loop_epoch(u["started"]) < float(loop_live(prof, "loop.launch_grace_s")):
                continue
            active, timed_out = loop_scope(u["unit"])
            if active:
                continue
            if timed_out:
                for name in (f"{u['unit']}.scope", u["unit"]):
                    loop_systemctl("reset-failed", name)
            outcome = "timeout" if timed_out else "lost"
            err = "no rc and the scope is " + ("failed with Result=timeout" if timed_out else "gone")
        else:
            code = int(rc) if rc.strip().lstrip("-").isdigit() else None
            outcome, r, err = classify_round(loop_read(D, "out.json"), loop_read(D, "err.log"), code)
            usd, tokens = loop_usage(r)
            if outcome == "ok":
                loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
                result = r["structured_output"]
                errs = validate_result(u["role"], result, loop_ctx(c, loop_state(c, loop, loop_cfg(c, loop))))
                if errs:
                    outcome, err = "invalid", "\n".join(errs)
        peak = (loop_read(D, "peak") or "").strip()
        c.execute("UPDATE loop_units SET outcome=?, ended=?, usd=?, tokens=?, peak_bytes=?, error=? WHERE id=?",
                  (outcome, loop_ts(loop_clock()), usd, tokens, int(peak) if peak.isdigit() else None, err or None,
                   u["id"]))
        c.execute("UPDATE loops SET usd=COALESCE(usd, 0)+?, tokens=COALESCE(tokens, 0)+?,"
                  " total_rounds=COALESCE(total_rounds, 0)+?, updated=? WHERE id=?",
                  (usd, tokens, 0 if outcome == "provider-limit" else 1, now(), lid))
        job = c.execute("SELECT job FROM loops WHERE id=?", (lid,)).fetchone()["job"]
        kind = {"lost": "unit-lost", "timeout": "timeout", "invalid": "invalid-result",
                "budget-hit": "budget-hit"}.get(outcome, "unit-end")
        event(c, job, f"L{lid}", kind, f"u{u['seq']} {u['role']} {outcome}" + (f": {tail(err, 3)}" if err else ""))
        loop_after(c, lid, c.execute("SELECT * FROM loop_units WHERE id=?", (u["id"],)).fetchone(), outcome, result)


def loop_start_next(c, lid, prof):
    """Start the next round of a running loop whose phase is a round and that has no open unit: a retry of the
    last round when its outcome is retryable (new session, retry_of set), else a fresh round."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    role = LOOP_PHASE_ROLE.get(loop["phase"])
    if loop["state"] != "running" or role is None or c.execute(
            "SELECT 1 FROM loop_units WHERE loop=? AND outcome IS NULL", (lid,)).fetchone():
        return
    cfg = loop_cfg(c, loop)
    last = c.execute("SELECT * FROM loop_units WHERE loop=? AND kind='round' ORDER BY seq DESC LIMIT 1",
                     (lid,)).fetchone()
    retry = last if last and last["outcome"] in LOOP_RETRY and last["phase"] == loop["phase"] else None
    loop_launch(c, loop_state(c, loop, cfg), cfg, role, retry)


def loop_guard(c, lid, fn, *args):
    """Run fn(c, lid, *args) for one loop under locked() and commit (Q8). A transient error (database locked or
    busy, a systemctl call timing out) skips the loop this tick, and parks it with loop-error only after
    LOOP_TRANSIENT_TICKS ticks in a row (counted in a file, since the database may be the thing that is locked);
    any other error parks it at once. Either way the runner and the other loops go on."""
    mark = os.path.join(STATE, "loops", f"L{lid}", "transient")
    try:
        with locked():
            fn(c, lid, *args)
            c.commit()
        if os.path.exists(mark):
            os.remove(mark)
        return
    except (sqlite3.OperationalError, subprocess.TimeoutExpired) as e:
        c.rollback()
        err = e
        if isinstance(e, subprocess.TimeoutExpired) or re.search(r"locked|busy", str(e)):
            n = int(loop_read(os.path.dirname(mark), "transient") or 0) + 1
            os.makedirs(os.path.dirname(mark), exist_ok=True)
            with open(mark, "w") as f:
                f.write(str(n))
            if n <= LOOP_TRANSIENT_TICKS:
                print(f"L{lid}: {e} (transient {n}/{LOOP_TRANSIENT_TICKS}, retried next tick)", file=sys.stderr)
                return
    except Exception as e:  # Q8: one loop's error parks that loop, never the runner
        c.rollback()
        err = e
    try:
        with locked():
            loop_park(c, lid, "loop-error", f"{type(err).__name__}: {err}")
            c.commit()
    except Exception as e2:  # Q8: even a failed park must not stop the runner
        print(f"L{lid}: park failed ({e2}); retried next tick", file=sys.stderr)
        return
    print(f"L{lid}: parked loop-error: {type(err).__name__}: {err}", file=sys.stderr)


def loop_tick():
    """One runner tick of design §15, rounds only: reconcile and collect every open round, then start the next
    round of each running loop while loop.parallel allows (admission, budget and steps come later)."""
    c = db()
    try:
        prof = loop_profile(c)
        for (lid,) in c.execute("SELECT DISTINCT loop FROM loop_units WHERE kind='round' AND outcome IS NULL"
                                " ORDER BY loop").fetchall():
            loop_guard(c, lid, loop_collect, prof)
        cap = loop_live(prof, "loop.parallel")
        cap = None if cap == "none" else int(cap)
        for (lid,) in c.execute("SELECT id FROM loops WHERE state='running' ORDER BY id").fetchall():
            if cap is not None and c.execute("SELECT COUNT(*) FROM loop_units WHERE outcome IS NULL").fetchone()[0] >= cap:
                break
            loop_guard(c, lid, loop_start_next, prof)
    finally:
        c.close()


def loop_id(text):
    m = re.fullmatch(r"L?([0-9]+)", text)
    if not m:
        raise Usage(f"expected a loop id like L3, got {text!r}")
    return int(m.group(1))


def cmd_loop_start(a):
    start = loop_sets(a.set, "S")
    with locked():
        c = db()
        get_job(c, a.job)
        if not c.execute("SELECT 1 FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone():
            raise Usage(f"no task T{a.n} in {a.job}")
        live = c.execute("SELECT id FROM loops WHERE job=? AND n=? AND state NOT IN ('done', 'cancelled')",
                         (a.job, a.n)).fetchone()
        if live:
            raise Refused(f"{a.job} T{a.n} already has a live loop L{live['id']}")
        cfg = loop_config(c, a.job, a.n, start)
        # no start step yet (attempt-new + baseline): the loop goes from start to contract at once
        st = loop_transition({"phase": "start", "state": "running", "reached": ["start"]}, "started",
                             {k: v for k, (v, _) in cfg.items()})
        lid = c.execute("INSERT INTO loops(job, n, phase, state, seq, blocked_rounds, total_rounds, usd, tokens, depth,"
                        " config, open_blockers, judged_at_max, created, updated) VALUES(?,?,?,?,0,0,0,0,0,0,?,'[]',0,?,?)",
                        (a.job, a.n, st["phase"], st["state"],
                         json.dumps({k: {"value": v, "level": lv} for k, (v, lv) in cfg.items()}), now(),
                         now())).lastrowid
        event(c, a.job, f"L{lid}", "loop-started", f"T{a.n}")
        event(c, a.job, f"L{lid}", "phase", f"start -> {st['phase']}")
        c.commit()
    print(f"L{lid}")


def cmd_loop_runner(a):
    loop_tick()


def cmd_loop_show(a):
    c = db()
    lid = loop_id(a.loop)
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if not loop:
        raise Usage(f"no loop L{lid}")
    units = [{"seq": u["seq"], "kind": u["kind"], "role": u["role"], "model": u["model"], "session": u["session"],
              "config_dir": os.path.join(loop_sess(), f"L{lid}", f"u{u['seq']}") if u["kind"] == "round" else None,
              "outcome": u["outcome"], "usd": u["usd"], "tokens": u["tokens"], "peak_bytes": u["peak_bytes"],
              "started": u["started"], "ended": u["ended"], "compacted": u["compacted"] or 0}
             for u in c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq", (lid,))]
    try:
        config = json.loads(loop["config"])
    except (TypeError, ValueError):
        config = loop["config"]
    out = {"id": lid, "job": loop["job"], "n": loop["n"], "phase": loop["phase"], "state": loop["state"],
           "park_reason": loop["park_reason"], "total_rounds": loop["total_rounds"] or 0,
           "blocked_rounds": loop["blocked_rounds"] or 0, "usd": loop["usd"] or 0.0, "tokens": loop["tokens"] or 0,
           "started": loop["created"], "updated": loop["updated"], "config": config, "units": units}
    if a.json:
        print(json.dumps(out, indent=1))
        return
    park = f" ({out['park_reason']})" if out["park_reason"] else ""
    print(f"L{lid} {out['job']} T{out['n']}  {out['phase']}/{out['state']}{park}  rounds {out['total_rounds']} "
          f"(blocked {out['blocked_rounds']})  ${out['usd']:.2f}  {out['tokens']} tokens  started {out['started']}")
    for u in units:
        print(f"  u{u['seq']} {u['kind']} {u['role']} {u['model']} {u['outcome'] or 'running'}  session "
              f"{u['session']}  {u['started']} -> {u['ended'] or '-'}\n      config dir {u['config_dir']}")


def cmd_log(a):
    c = db()
    q = "SELECT * FROM events" + (" WHERE job=?" if a.job else "") + " ORDER BY rowid DESC LIMIT ?"
    for e in reversed(c.execute(q, ((a.job,) if a.job else ()) + (a.n,)).fetchall()):
        print(f"{e['ts']} {e['ref']} {e['kind']} {e['detail']}")


# ---------- programs: decisions and notes that bind several jobs ----------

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


# ---------- checks before work: preflight (job) and brief-check (task) ----------

def check_passed(c, job, n, kind, key=None):
    """The newest check of this kind (and key) passed."""
    q = "SELECT ok FROM checks WHERE job=? AND kind=?" + (" AND n=?" if n is not None else "") \
        + (" AND key=?" if key is not None else "") + " ORDER BY rowid DESC LIMIT 1"
    r = c.execute(q, tuple(x for x in (job, kind, n, key) if x is not None)).fetchone()
    return bool(r and r["ok"])


def record_check(c, job, n, kind, key, ok, detail):
    c.execute("INSERT INTO checks VALUES(?,?,?,?,?,?,?)", (job, n, kind, key, 1 if ok else 0, detail, now()))
    event(c, job, f"T{n}" if n else job, f"{kind}-{'passed' if ok else 'failed'}", detail[:300])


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
    has_origin = bool(git(repo, "remote", "get-url", "origin", check=False))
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


def cmd_brief_check(a):
    """Lint one task's brief before dispatch: the fields the protocol needs, EDIT paths that
    exist on the base and CREATE paths that do not, every --uses decision present in the plan
    and named in the brief, test files beside EDIT paths that are out of scope (warning), and
    ACCEPT failing on the newest base (a passing ACCEPT proves nothing)."""
    c = db()
    job = get_job(c, a.job)
    t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone()
    if not t:
        raise Usage(f"no task T{a.n} in {a.job}")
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
        for line in text.splitlines():
            m = re.match(r"^(EDIT|CREATE):\s*(.*)$", line)
            if not m:
                continue
            for e in (x for x in brief_paths(line) if x):
                globby = any(ch in e for ch in "*?[")
                if m.group(1) == "EDIT":
                    if globby and not any(fnmatch.fnmatch(p, e) for p in tree):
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
    if base and not problems and t["accept"]:
        def go(wt):
            err = run_setup(job, wt)
            if err:
                return [err]
            code, out = sh(t["accept"], cwd=wt, check=False)
            if code == 0:
                return [f"ACCEPT passes on the base {base[:12]} before any change, so it proves nothing:\n"
                        f"$ {t['accept']}\n{tail(out, 5)}"]
            print(f"BEFORE on {base[:12]}: $ {t['accept']} -> exit {code}\n{tail(out, 5)}")
            return []
        problems += in_fresh_worktree(job, base, go)
    with locked():
        c = db()
        record_check(c, a.job, a.n, "brief", brief_hash(text), not problems,
                     "; ".join(p.splitlines()[0] for p in problems) or "ok")
        c.commit()
    report(problems, warnings, f"BRIEF OK {a.job} T{a.n} | hash {brief_hash(text)} | ork dispatch can use it",
           f"BRIEF CHECK FAILED {a.job} T{a.n}")


# ---------- dispatch: the exact text a worker starts with ----------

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
            if not check_passed(c, at["job"], at["n"], "brief", h):
                raise Refused(f"the stored brief of T{at['n']} (hash {h}) has not passed a brief-check: "
                              f"ork brief-check {at['job']} {at['n']}")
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


# ---------- watchdog and handoff: surviving a dead session and a compaction ----------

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
    with locked():  # decide and record under the lock; the wake command may itself run ork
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


# ---------- CLI ----------

def main(argv=None):
    p = argparse.ArgumentParser(prog="ork", description=__doc__.split("\n\n")[0])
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
    x.add_argument("job"); x.add_argument("text"); x.add_argument("--by", default="user")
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
    y = ls.add_parser("start", help="start a loop on a task now; prints L<id> (exit 3 if the task has a live loop)")
    y.add_argument("job"); y.add_argument("n", type=int)
    y.add_argument("--set", action="append", metavar="K=V", help="start-level value (repeatable)")
    y.set_defaults(f=cmd_loop_start)
    y = ls.add_parser("runner", help="the loop runner: collect, classify and advance rounds, start the next")
    y.add_argument("--once", action="store_true", required=True, help="run one tick and exit")
    y.set_defaults(f=cmd_loop_runner)
    y = ls.add_parser("show", help="a loop and its units (sessions, config dirs, outcomes)")
    y.add_argument("loop", help="L<id>"); y.add_argument("--json", action="store_true")
    y.set_defaults(f=cmd_loop_show)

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
    except Failed as e:
        print(e, file=sys.stderr); return 1
    except Usage as e:
        print(f"ork: {e}", file=sys.stderr); return 2
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
