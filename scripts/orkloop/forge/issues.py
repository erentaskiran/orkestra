"""GitHub issues through gh. An answer that cannot be used is Failed: it never reads as closed, empty or nobody."""
import hashlib
import json
import re
import subprocess

from ..state import core
from . import gitea, pull


SECONDS = 60
CLOSING = r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)(?:[ \t]*:[ \t]*|[ \t]+)"


def slug(repo):
    """owner/name in lower case when origin of the checkout repo is on github.com, else None."""
    parts = gitea.origin_parts(repo)
    return f"{parts[1]}/{parts[2]}".lower() if parts and parts[0].lower() == "github.com" else None


def _unread(what, why):
    return core.Failed(f"{what}: GitHub did not answer: {why}")


def _ask(repo, what, *args):
    """The JSON gh printed on stdout; what names the thing asked for in the Failed."""
    try:
        p = subprocess.run([core.GH, *args], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=SECONDS)
    except subprocess.TimeoutExpired:
        raise _unread(what, f"gh {' '.join(args[:2])} gave no answer in {SECONDS} s")
    except OSError as e:
        raise _unread(what, str(e))
    if p.returncode:
        raise _unread(what, pull.first_line(p.stderr or p.stdout))
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise _unread(what, f"no JSON: {pull.first_line(p.stdout)}")


def _field(what, row, key, kind):
    """row[key] of the type kind; no default stands in for it."""
    if not isinstance(row, dict) or key not in row:
        raise _unread(what, f"no field {key} in the answer")
    if not isinstance(row[key], kind):
        raise _unread(what, f"the field {key} has an unexpected value")
    return row[key]


def _author(what, row):
    who = _field(what, row, "author", (dict, type(None)))
    return "" if who is None else _field(what, who, "login", str)


def read(repo, name, number):
    """Issue number of name with all its comments; Refused when number is a pull request."""
    what = f"issue #{number}"
    got = _ask(repo, what, "issue", "view", str(number), "--repo", f"github.com/{name}",
               "--json", "number,title,body,state,url,author,comments")
    out = {key: _field(what, got, key, kind) for key, kind in
           (("number", int), ("title", str), ("body", str), ("state", str), ("url", str))}
    out["author"] = _author(what, got)
    out["comments"] = [{"author": _author(what, x), "body": _field(what, x, "body", str),
                        "created": _field(what, x, "createdAt", str)} for x in _field(what, got, "comments", list)]
    if out["number"] != number:
        raise _unread(what, f"it gave the number {out['number']}")
    if out["url"].endswith(f"/pull/{number}"):
        raise core.Refused(f"#{number} of {name} is a pull request, not an issue")
    if out["state"] not in ("OPEN", "CLOSED"):
        raise _unread(what, f"the state {out['state']!r} is not OPEN or CLOSED")
    return out


def login(repo):
    """The login gh works with on github.com."""
    what = "the login of gh"
    name = _field(what, _ask(repo, what, "api", "user", "--hostname", "github.com"), "login", str)
    if not name:
        raise _unread(what, "the login is empty")
    return name


def closers(repo, name, number):
    """The numbers of the open pull requests whose body closes the issue, ascending."""
    what = f"the pull requests that close #{number}"
    rows = _ask(repo, what, "pr", "list", "--repo", f"github.com/{name}", "--state", "open", "--limit", "1000",
                "--json", "number,body")
    if not isinstance(rows, list):
        raise _unread(what, "the answer is no list")
    repository = re.escape(name)
    closes = re.compile(rf"{CLOSING}(?:(?:{repository})?#{number}|https://github\.com/{repository}/issues/{number})(?!\w)",
                        re.IGNORECASE)
    found = [(_field(what, row, "number", int), _field(what, row, "body", str)) for row in rows]
    return sorted(n for n, body in found if closes.search(body))


def digest(title, body):
    """A hash of title and body as two separate texts. A later version of ork compares stored values: keep the form."""
    return hashlib.sha256(json.dumps([title, body]).encode()).hexdigest()
