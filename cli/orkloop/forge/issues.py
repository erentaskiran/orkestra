"""GitHub issues through gh. An answer that cannot be used is Failed: it never reads as closed, empty or nobody."""
import hashlib
import json
import re
import subprocess

from ..state import core
from . import gitea, pull


SECONDS = 60
MOST = 5000
CLOSING = r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)(?:[ \t]*:[ \t]*|[ \t]+)"
EDITS = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    userContentEdits(first: 100) { totalCount nodes { editor { login } } }
    timelineItems(first: 100, itemTypes: [RENAMED_TITLE_EVENT]) {
      pageInfo { hasNextPage } nodes { ... on RenamedTitleEvent { actor { login } } } }
    comments(first: 100) { totalCount nodes { author { login } userContentEdits(first: 100) { totalCount nodes { editor { login } } } } }
  } }
}"""


def slug(repo):
    """owner/name in lower case when origin of the checkout repo is on github.com, else None."""
    parts = gitea.origin_parts(repo)
    return f"{parts[1]}/{parts[2]}".lower() if parts and parts[0].lower() == "github.com" else None


def _unread(what, why):
    return core.Failed(f"{what}: GitHub did not answer: {why}")


def _run(repo, what, *args):
    """What gh printed on stdout; what names the thing asked for in the Failed."""
    try:
        p = subprocess.run([core.GH, *args], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=SECONDS)
    except subprocess.TimeoutExpired:
        raise _unread(what, f"gh {' '.join(args[:2])} gave no answer in {SECONDS} s")
    except OSError as e:
        raise _unread(what, str(e))
    if p.returncode:
        raise _unread(what, pull.first_line(p.stderr or p.stdout))
    return p.stdout


def _ask(repo, what, *args):
    """The JSON gh printed on stdout."""
    out = _run(repo, what, *args)
    try:
        return json.loads(out)
    except ValueError:
        raise _unread(what, f"no JSON: {pull.first_line(out)}")


def _field(what, row, key, kind):
    """row[key] of the type kind; no default stands in for it."""
    if not isinstance(row, dict) or key not in row:
        raise _unread(what, f"no field {key} in the answer")
    if not isinstance(row[key], kind):
        raise _unread(what, f"the field {key} has an unexpected value")
    return row[key]


def _who(what, row, key):
    """The login in row[key], empty for a deleted account."""
    who = _field(what, row, key, (dict, type(None)))
    return "" if who is None else _field(what, who, "login", str)


def read(repo, name, number):
    """Issue number of name with all its comments; Refused when number is a pull request."""
    what = f"issue #{number}"
    got = _ask(repo, what, "issue", "view", str(number), "--repo", f"github.com/{name}",
               "--json", "number,title,body,state,url,author,comments")
    out = {key: _field(what, got, key, kind) for key, kind in
           (("number", int), ("title", str), ("body", str), ("state", str), ("url", str))}
    out["author"] = _who(what, got, "author")
    out["comments"] = [{"author": _who(what, x, "author"), "body": _field(what, x, "body", str),
                        "created": _field(what, x, "createdAt", str)} for x in _field(what, got, "comments", list)]
    if out["number"] != number:
        raise _unread(what, f"it gave the number {out['number']}")
    if out["url"].endswith(f"/pull/{number}"):
        raise core.Refused(f"#{number} of {name} is a pull request, not an issue")
    if out["state"] not in ("OPEN", "CLOSED"):
        raise _unread(what, f"the state {out['state']!r} is not OPEN or CLOSED")
    return out


def present_name(number, url):
    """The owner/name in lower case that the repository has now, out of the address of issue number; Failed when url is not
    that of this issue on github.com."""
    address = re.fullmatch(rf"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/{number}", url)
    if not address:
        raise _unread(f"issue #{number}", f"the address {url!r} is not that of this issue on github.com")
    return address[1].lower()


def _whole(what, row, key):
    """The nodes of the connection row[key], Failed unless they are all of it. A connection that is asked with pageInfo says
    so itself, another one gives its total."""
    found = _field(what, row, key, dict)
    nodes = _field(what, found, "nodes", list)
    if key == "timelineItems":
        more = _field(what, _field(what, found, "pageInfo", dict), "hasNextPage", bool)
    else:
        more = _field(what, found, "totalCount", int) > len(nodes)
    if more:
        raise _unread(what, f"the list {key} is too long for one answer, so a new try does not help")
    return nodes


def editors(repo, name, number, me):
    """Who but me ever edited the text of the issue, renamed it or edited a comment of me; empty stands for a deleted account."""
    what = f"who edited issue #{number}"
    owner, short = name.split("/")
    got = _ask(repo, what, "api", "graphql", "--hostname", "github.com", "-f", f"owner={owner}", "-f", f"name={short}",
               "-F", f"number={number}", "-f", f"query={EDITS}")
    issue = _field(what, _field(what, _field(what, got, "data", dict), "repository", dict), "issue", dict)
    found = [_who(what, x, "editor") for x in _whole(what, issue, "userContentEdits")]
    found += [_who(what, x, "actor") for x in _whole(what, issue, "timelineItems")]
    for comment in _whole(what, issue, "comments"):
        if _who(what, comment, "author") == me:
            found += [_who(what, x, "editor") for x in _whole(what, comment, "userContentEdits")]
    return list(dict.fromkeys(x for x in found if x != me))


def login(repo):
    """The login gh works with on github.com."""
    what = "the login of gh"
    name = _field(what, _ask(repo, what, "api", "user", "--hostname", "github.com"), "login", str)
    if not name:
        raise _unread(what, "the login is empty")
    return name


def create(repo, name, title, body):
    """(number, address) of the issue that gh opens in name with exactly this title and body."""
    what = "the new issue"
    out = _run(repo, what, "issue", "create", "--repo", f"github.com/{name}", "--title", title, "--body", body)
    address = re.search(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/([1-9][0-9]*)(?!\S)", out)
    if not address:
        raise _unread(what, f"no address of an issue: {pull.first_line(out)}")
    return int(address[1]), address[0]


def public(repo, name):
    """True when name is a public repository, False when it is a private one, None when GitHub does not tell."""
    what = f"the visibility of {name}"
    try:
        got = _ask(repo, what, "repo", "view", f"github.com/{name}", "--json", "visibility")
        return {"PUBLIC": True, "PRIVATE": False}.get(_field(what, got, "visibility", str))
    except core.Failed:
        return None


def mine(repo, name):
    """All open issues of gh's login in name, the oldest first; Failed when there may be more than gh was asked for, because
    gh leaves out the oldest."""
    what = f"the open issues of {name}"
    rows = _ask(repo, what, "issue", "list", "--repo", f"github.com/{name}", "--author", "@me", "--state", "open",
                "--limit", str(MOST), "--json", "number,createdAt,updatedAt,labels,url")
    if not isinstance(rows, list):
        raise _unread(what, "the answer is no list")
    if len(rows) >= MOST:
        raise _unread(what, f"there are {MOST} or more, so the oldest may be missing")
    out = []
    for row in rows:
        number, created = _field(what, row, "number", int), _field(what, row, "createdAt", str)
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created):
            raise _unread(what, f"the date {created!r} of #{number} has an unexpected form")
        out.append({"number": number, "created": created, "updated": _field(what, row, "updatedAt", str),
                    "name": present_name(number, _field(what, row, "url", str)),
                    "labels": {_field(what, x, "name", str).lower() for x in _field(what, row, "labels", list)}})
    return sorted(out, key=lambda x: (x["created"], x["number"]))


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
