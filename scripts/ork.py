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
import contextlib
import fcntl
import fnmatch
import json
import os
import re
import shlex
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

STATE = os.path.expanduser(os.environ.get("ORK_STATE", "~/.local/state/orkestra"))
WT_ROOT = os.path.expanduser(os.environ.get("ORK_WORKTREES", "~/.local/share/orkestra/worktrees"))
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


class Refused(Exception):
    """A rule says no. Exit 3."""


class Failed(Exception):
    """A check failed. Exit 1."""


class Usage(Exception):
    """Bad input or state. Exit 2."""


# ---------- helpers ----------

def now():
    return time.strftime("%Y-%m-%d %H:%M")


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
    """)
    return c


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
        c.execute("INSERT INTO jobs(id, title, state, goal, created) VALUES(?,?,?,?,?)",
                  (jid, a.title, "draft", a.goal, now()))
        event(c, jid, jid, "draft", a.title)
        c.commit()
    print(jid)
    if a.repo or a.suite:
        a.job = jid
        for k in ("title", "cause", "change", "done_cond", "base", "done", "setup"):
            setattr(a, k, getattr(a, k, None))
        a.landing = "auto"
        a.title = None
        cmd_plan_set(a)


def cmd_plan_set(a):
    with locked():
        c = db()
        job = get_job(c, a.job)
        fields = {"title": a.title, "goal": a.goal, "cause": a.cause, "change": a.change,
                  "done_cond": a.done_cond, "suite": a.suite, "done_cmd": a.done, "setup": getattr(a, "setup", None)}
        if a.repo:
            repo = os.path.abspath(a.repo)
            git(repo, "rev-parse", "--git-dir")
            fields["repo"] = repo
            fields["base"] = a.base or job["base"] or git(repo, "branch", "--show-current")
            fields["landing"] = detect_landing(repo) if a.landing in (None, "auto") else a.landing
        elif a.base:
            fields["base"] = a.base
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


def cmd_decide(a):
    with locked():
        c = db()
        get_job(c, a.job)
        if a.replace:
            old = c.execute("SELECT * FROM decisions WHERE job=? AND n=?", (a.job, a.replace)).fetchone()
            if not old:
                raise Usage(f"no D{a.replace} in {a.job}")
            event(c, a.job, f"D{a.replace}", "decision-replaced", f"was: {old['text']} | by {old['by']} {old['date']}")
            c.execute("UPDATE decisions SET text=?, by=?, date=? WHERE job=? AND n=?",
                      (a.text, a.by, now(), a.job, a.replace))
            n = a.replace
        else:
            n = (c.execute("SELECT MAX(n) FROM decisions WHERE job=?", (a.job,)).fetchone()[0] or 0) + 1
            c.execute("INSERT INTO decisions VALUES(?,?,?,?,?)", (a.job, n, a.text, a.by, now()))
            event(c, a.job, f"D{n}", "decision", a.text)
        c.commit()
    print(f"D{n}" + (f" (replaced; ork uses {a.job} D{n} lists what to cancel)" if a.replace else ""))


def cmd_note(a):
    with locked():
        c = db()
        get_job(c, a.job)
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
            f"- done check: `{j['done_cmd'] or '-'}`", ""]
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
        c.execute("INSERT OR REPLACE INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (a.job, a.n, a.title, a.role, a.model, after, a.accept, a.brief, "queued", uses, text))
        event(c, a.job, f"T{a.n}", "task", a.title)
        c.commit()
    print(f"{a.job} T{a.n} queued")


def ready_tasks(c, job):
    out = []
    for t in c.execute("SELECT * FROM tasks WHERE job=? ORDER BY n", (job,)):
        if task_merged(c, job, t["n"]) or t["state"] in ("cancelled", "parked"):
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
    with locked():
        c = db()
        if not c.execute("SELECT 1 FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone():
            raise Usage(f"no task T{a.n} in {a.job}")
        if task_merged(c, a.job, a.n):
            raise Refused(f"T{a.n} is merged")
        c.execute("UPDATE tasks SET state=? WHERE job=? AND n=?", (a.state, a.job, a.n))
        event(c, a.job, f"T{a.n}", f"task-{a.state}", a.note or "")
        c.commit()
    print(f"{a.job} T{a.n} {a.state}")


def cmd_attempt_show(a):
    c = db()
    at = get_attempt(c, a.id)
    if a.brief:
        t = c.execute("SELECT brief_text FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
        print(t["brief_text"] or "(no brief stored)")
        return
    print(json.dumps({k: at[k] for k in at.keys() if k != "parent_tree"}, indent=1))


def cmd_uses(a):
    """Which tasks carried a decision, and what to do with each when it changes."""
    c = db()
    for t in c.execute("SELECT * FROM tasks WHERE job=? ORDER BY n", (a.job,)):
        if a.decision not in (t["uses"] or "").split(","):
            continue
        if task_merged(c, a.job, t["n"]):
            print(f"T{t['n']} merged: ask the user whether it needs rework")
            continue
        for at in c.execute("SELECT * FROM attempts WHERE job=? AND n=? AND state IN "
                            f"({','.join('?' * len(OPEN_STATES))})", (a.job, t["n"], *OPEN_STATES)):
            print(f"T{t['n']} {at['id']} {at['state']} thread {at['thread'] or '-'}: cancel the worker, "
                  f"then ork attempt-set {at['id']} --state kept --note 'stale: {a.decision} changed'")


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
        c.execute("INSERT INTO attempts VALUES(?,?,?,?,?,NULL,?,?,NULL,NULL,NULL,NULL,'planned',NULL,?,?)",
                  (aid, a.job, a.n, n_a, "implement", wt, branch, now(), now()))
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
    brief = a.brief or t["brief"]
    text = open(brief).read() if brief and os.path.exists(brief) else t["brief_text"]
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


def cmd_review(a):
    with locked():
        c = db()
        at = get_attempt(c, a.id)
        rounds = c.execute("SELECT * FROM reviews WHERE attempt=? ORDER BY round", (a.id,)).fetchall()
        expected = len(rounds) + 1
        if expected > 2:
            raise Refused("round limit: this attempt already had 2 review rounds. "
                          "Cowork: ask the user (merge + follow-up / fix yourself / drop). Night: park it.")
        if a.round != expected:
            raise Usage(f"next round is {expected}, not {a.round}")
        if expected == 2 and rounds[0]["verdict"] != "block":
            raise Refused("round 2 only follows a blocked round 1")
        if at["state"] != "verified":
            raise Refused(f"{a.id} is {at['state']}; run ork verify first (after any fix)")
        c.execute("INSERT INTO reviews VALUES(?,?,?,?,?,?,?,?)",
                  (a.id, a.round, a.verdict, a.blockers, a.followups, a.dismissed, a.thread, now()))
        detail = f"r{a.round} {a.verdict}: {a.blockers} blockers, {a.followups} follow-ups, {a.dismissed} dismissed"
        if a.verdict == "pass":
            move(c, at, "approved", detail)
            msg = "APPROVED: land it (ork land)"
        elif a.round == 1:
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
    if not job["setup"]:
        return None
    code, out = sh(job["setup"], cwd=wt, check=False)
    return None if code == 0 else f"SETUP failed in a fresh worktree:\n$ {job['setup']}\n{tail(out)}"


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
}


def cmd_config_set(a):
    if a.key not in CONFIG_KEYS:
        raise Usage(f"unknown key {a.key}; known: {', '.join(CONFIG_KEYS)}")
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

    x = s.add_parser("decide", help="record a decision (or --replace <n> to change D<n>)")
    x.add_argument("job"); x.add_argument("text"); x.add_argument("--by", default="user")
    x.add_argument("--replace", type=lambda v: int(str(v).lstrip("Dd"))); x.set_defaults(f=cmd_decide)

    x = s.add_parser("note", help="ruled-out, followup, question, context or pitfall")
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
    x.add_argument("kind", choices=["service", "parked", "log"]); x.add_argument("text")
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

    x = s.add_parser("task-set", help="cancel (drop), park or re-queue a task")
    x.add_argument("job"); x.add_argument("n", type=int)
    x.add_argument("state", choices=["cancelled", "parked", "queued"]); x.add_argument("--note")
    x.set_defaults(f=cmd_task_set)

    x = s.add_parser("attempt-show", help="every field of an attempt (base, head, wt, pr ...)")
    x.add_argument("id"); x.add_argument("--brief", action="store_true", help="print the stored brief")
    x.set_defaults(f=cmd_attempt_show)

    x = s.add_parser("uses", help="tasks that carried a decision (when the user changes it)")
    x.add_argument("job"); x.add_argument("decision"); x.set_defaults(f=cmd_uses)

    x = s.add_parser("ready", help="tasks that can start now"); x.add_argument("job", nargs="?")
    x.set_defaults(f=cmd_ready)

    x = s.add_parser("attempt-new", help="record an attempt and make its worktree")
    x.add_argument("job"); x.add_argument("n", type=int); x.set_defaults(f=cmd_attempt_new)

    x = s.add_parser("attempt-set", help="record the worker's thread id, or move state by hand")
    x.add_argument("id"); x.add_argument("--thread"); x.add_argument("--state", choices=list(FLOW))
    x.add_argument("--note"); x.set_defaults(f=cmd_attempt_set)

    x = s.add_parser("verify", help="clean tree, scope, parent untouched, ACCEPT, suite")
    x.add_argument("id"); x.add_argument("--brief"); x.add_argument("--allow-parent-change", action="store_true")
    x.set_defaults(f=cmd_verify)

    x = s.add_parser("review", help="record a review round (max 2)")
    x.add_argument("id"); x.add_argument("--round", type=int, required=True)
    x.add_argument("--verdict", choices=["pass", "block"], required=True)
    x.add_argument("--blockers", type=int, default=0); x.add_argument("--followups", type=int, default=0)
    x.add_argument("--dismissed", type=int, default=0); x.add_argument("--thread")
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

    x = s.add_parser("close", help="final proof on the base, sweep, close the job")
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
