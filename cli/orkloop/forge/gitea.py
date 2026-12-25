"""Gitea: credentials, HTTP, the gates of a pull request, the git credential helper."""
import http.client
import json
import os
import re
import shlex
import stat
import sys
import urllib.request

from ..state import core
from ..state.config import not_posted
from ..state.core import Failed, Refused, Usage, git


def gitea_env():
    """KEY=VALUE pairs of the Gitea token file, {} when there is none.
    Refused unless the file is mode 0600 and owned by this user."""
    try:
        st = os.stat(core.GITEA_ENV)
    except FileNotFoundError:
        return {}
    if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
        raise Refused(f"{core.GITEA_ENV} must be mode 0600 and owned by you; not reading it")
    out = {}
    with open(core.GITEA_ENV) as f:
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
            raise Usage(f"gitea landing needs GITEA_URL and GITEA_TOKEN in {core.GITEA_ENV}")
        self.env = env
        base, self.token = gitea_target(parts[0], env)
        if not self.token:
            raise Usage(f"GITEA_URL in {core.GITEA_ENV} does not name origin's host {parts[0]}")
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
    helper = f"!{shlex.quote(sys.executable)} {shlex.quote(core.lasting_script())} git-credential"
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


def args_git_credential(s):
    x = s.add_parser("git-credential", help="git credential helper for the Gitea host (get only)")
    x.add_argument("op"); x.set_defaults(f=cmd_git_credential)
