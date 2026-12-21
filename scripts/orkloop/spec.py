"""ork spec: the promises a project owes (#362). A promise is one outcome a user of the system would miss.
Its text never changes; `add`, `drop` and `accept` are requests that count after `ork spec approve <spec> <code>`
with the code `ork spec show` printed for exactly that content. db() makes the tables."""
import hashlib
import json
import os
import re
import subprocess

from . import core
from .core import Refused, Usage
from .isolation import git_safe_args

SPEC_ID = r"[A-Z][A-Z0-9]*"
SOURCE_REFERENCE = re.compile(r"\w\.(?:py|rs|ts|tsx|js|jsx|go|kt|java|c|h|cpp|cs|rb|php|swift|sh|sql|md)\b|\w\(\)")
STATUSES = ("not approved", "asks to drop", "asks to accept", "accepted", "dropped", "no task")


def one_line(text):
    """The text as one printable line: unprintable characters and runs of whitespace become one space."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


def required(text, what):
    line = one_line(text or "")
    if not line:
        raise Usage(f"{what} is empty")
    return line


def root_of(path):
    """The realpath of the repository `path` lies in; all worktrees of one repository give one value."""
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isdir(path):
        raise Usage(f"not a folder: {one_line(path)}")
    r = subprocess.run(["git", *git_safe_args(), "-C", path, "rev-parse", "--path-format=absolute",
                        "--git-common-dir"], capture_output=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise Usage(f"not inside a git repository: {one_line(path)}")
    common = os.fsdecode(r.stdout.removesuffix(b"\n"))
    root = os.path.realpath(os.path.dirname(common) if common.endswith("/.git") else common)
    if not root.isprintable():
        raise Usage(f"the repository path holds a character that is not printable: {one_line(root)}")
    return root


def spec_row(c, sid):
    r = c.execute("SELECT * FROM specs WHERE id=?", (sid,)).fetchone()
    if not r:
        raise Usage(f"no spec {one_line(sid)}")
    return r


def promise_row(c, pid):
    r = c.execute("SELECT * FROM promises WHERE id=?", (pid,)).fetchone()
    if not r:
        raise Usage(f"no promise {one_line(pid)}")
    return r


def promises_of(c, sid):
    return c.execute("SELECT * FROM promises WHERE spec=? ORDER BY n", (sid,)).fetchall()


def digest(spec, promises):
    """The code of a spec row and its promise rows: JSON lists keep every field in its own place."""
    form = [[spec[k] for k in ("id", "repo", "title", "doc")],
            [[p[k] for k in ("id", "text", "why", "state", "state_why", "ask", "ask_why", "replaces")]
             for p in promises]]
    return hashlib.sha256(json.dumps(form).encode()).hexdigest()[:16]


def code(c, sid):
    return digest(spec_row(c, sid), promises_of(c, sid))


def leaving(p):
    """True when the promise is dropped or asked to be dropped, so it does not stay in force."""
    return p["state"] == "dropped" or p["ask"] == "drop"


def open_replacement(c, pid):
    """The first promise that replaces `pid` and would stay in force, or None."""
    rows = c.execute("SELECT * FROM promises WHERE replaces=? ORDER BY n", (pid,)).fetchall()
    return next((p for p in rows if not leaving(p)), None)


def refuse_beside_replacement(c, pid):
    new = open_replacement(c, pid)
    if new:
        raise Refused(f"{new['id']} replaces {pid}; drop {new['id']} first")


def set_ask(c, p, ask, ask_why):
    c.execute("UPDATE promises SET ask=?, ask_why=? WHERE id=?", (ask, ask_why, p["id"]))
    core.event(c, p["spec"], p["id"], f"promise-ask-{ask if ask in ('drop', 'accept') else 'none'}")


def warnings(pid, text):
    out = []
    if ";" in text or len(re.findall(r"[.!?](?= |$)", text)) > 1:
        out.append(f"warning: {pid} holds more than one statement; a promise is one outcome")
    if SOURCE_REFERENCE.search(text):
        out.append(f"warning: {pid} names a file or a function; a promise is an outcome a user would miss")
    return out


def cmd_new(a):
    if not re.fullmatch(SPEC_ID, a.spec):
        raise Usage(f"a spec id is a capital letter, then capital letters and digits, got {one_line(a.spec)!r}")
    title = required(a.title, "the title")
    doc = one_line(a.doc or "") or None
    repo = root_of(a.repo)
    with core.locked():
        c = core.db()
        if c.execute("SELECT 1 FROM specs WHERE id=?", (a.spec,)).fetchone():
            raise Refused(f"spec {a.spec} exists")
        c.execute("INSERT INTO specs(id, repo, title, doc, created) VALUES(?,?,?,?,?)",
                  (a.spec, repo, title, doc, core.now()))
        core.event(c, a.spec, a.spec, "spec-new")
        c.commit()
    print(a.spec)


def cmd_add(a):
    texts = [required(t, "a promise text") for t in a.texts]
    why = one_line(a.why or "") or None
    if a.replaces is not None and len(texts) != 1:
        raise Usage("--replaces takes exactly one text")
    added = []
    with core.locked():
        c = core.db()
        spec_row(c, a.spec)
        old = None
        if a.replaces is not None:
            old = promise_row(c, a.replaces)
            if old["spec"] != a.spec:
                raise Refused(f"{old['id']} is not a promise of {a.spec}")
            if leaving(old):
                raise Refused(f"{old['id']} is dropped or already asked to be dropped")
        n = c.execute("SELECT COALESCE(MAX(n), 0) FROM promises WHERE spec=?", (a.spec,)).fetchone()[0]
        for n, text in enumerate(texts, n + 1):
            pid = f"{a.spec}-{n}"
            c.execute("INSERT INTO promises(id, spec, n, text, why, state, ask, replaces) VALUES(?,?,?,?,?,'new','add',?)",
                      (pid, a.spec, n, text, why, old["id"] if old else None))
            core.event(c, a.spec, pid, "promise-add")
            added.append((pid, text))
        if old:
            set_ask(c, old, "drop", f"replaced by {added[0][0]}")
        c.commit()
    for pid, text in added:
        print(f"{pid} {text}")
        for line in warnings(pid, text):
            print(line)


def cmd_request(a):
    """`drop` and `accept`: record the request; only approve changes the state."""
    why = required(a.why, "--why")
    with core.locked():
        c = core.db()
        p = promise_row(c, a.id)
        if p["state"] == "dropped":
            raise Refused(f"{p['id']} is dropped")
        if a.spec_cmd == "accept":
            refuse_beside_replacement(c, p["id"])
            if p["state"] != "active":
                raise Refused(f"{p['id']} is {p['state']}; only an active promise can be accepted")
        set_ask(c, p, a.spec_cmd, why)
        c.commit()


def cmd_keep(a):
    with core.locked():
        c = core.db()
        p = promise_row(c, a.id)
        if p["ask"] not in ("drop", "accept"):
            raise Refused(f"{p['id']} has no drop or accept request")
        refuse_beside_replacement(c, p["id"])
        if p["replaces"] is not None and not leaving(promise_row(c, p["replaces"])):
            raise Refused(f"{p['id']} replaces {p['replaces']}; drop {p['replaces']} first")
        set_ask(c, p, "add" if p["state"] == "new" else None, None)
        c.commit()


def cmd_approve(a):
    applied = {"add": "active", "drop": "dropped", "accept": "accepted"}
    with core.locked():
        c = core.db()
        spec_row(c, a.spec)
        if a.code != code(c, a.spec):
            raise Refused(f"changed since that code was printed; read ork spec show {a.spec} again")
        asked = [p for p in promises_of(c, a.spec) if p["ask"]]
        if not asked:
            raise Refused(f"nothing is asked in {a.spec}")
        for p in asked:
            state = applied[p["ask"]]
            state_why = p["state_why"] if p["ask"] == "add" else p["ask_why"]
            c.execute("UPDATE promises SET state=?, state_why=?, ask=NULL, ask_why=NULL WHERE id=?",
                      (state, state_why, p["id"]))
            core.event(c, a.spec, p["id"], f"promise-{state}")
        core.event(c, a.spec, a.spec, "spec-approved", a.code)
        c.commit()
    print(f"{a.spec} approved")


def status(p):
    """(name, lines) of the promise's status, as show prints and counts it."""
    if p["ask"] == "add":
        return "not approved", ["not approved"]
    if p["ask"] == "drop":
        lines = [f"asks to drop: {p['ask_why']}"]
        if p["state"] == "accepted":
            lines.append(f"now accepted: {p['state_why']}")
        return "asks to drop", lines
    if p["ask"] == "accept":
        return "asks to accept", [f"asks to accept: {p['ask_why']}"]
    if p["state"] in ("accepted", "dropped"):
        return p["state"], [f"{p['state']}: {p['state_why']}"]
    return "no task", ["no task"]


def cmd_show(a):
    c = core.db()
    c.execute("BEGIN")
    try:
        spec = spec_row(c, a.spec)
        promises = promises_of(c, a.spec)
    finally:
        c.rollback()
    out = [f"{spec['id']}: {spec['title']}", f"repo: {spec['repo']}"]
    if spec["doc"]:
        out.append(f"doc: {spec['doc']}")
    counts = dict.fromkeys(STATUSES, 0)
    for p in promises:
        out.append(f"- {p['id']} {p['text']}")
        if p["why"]:
            out.append(f"    why: {p['why']}")
        if p["replaces"]:
            out.append(f"    replaces {p['replaces']}")
        name, lines = status(p)
        counts[name] += 1
        out += [f"    {line}" for line in lines]
    summary = ", ".join(f"{k} {v}" for k, v in counts.items() if v)
    out.append(f"{len(promises)} promises: {summary}")
    if any(p["ask"] for p in promises):
        out.append(f"to approve exactly this text: ork spec approve {spec['id']} {digest(spec, promises)}")
    print("\n".join(out))


def add_parser(s):
    x = s.add_parser("spec", help="the promises of a project: what it owes its users")
    ss = x.add_subparsers(dest="spec_cmd", required=True)
    y = ss.add_parser("new", help="a new spec for a repository")
    y.add_argument("spec", help="capital letter, then capital letters and digits")
    y.add_argument("--repo", required=True); y.add_argument("--title", required=True)
    y.add_argument("--doc", help="where the reasoning is"); y.set_defaults(f=cmd_new)
    y = ss.add_parser("add", help="add promises; they count after approve")
    y.add_argument("spec"); y.add_argument("texts", nargs="+", metavar="text"); y.add_argument("--why")
    y.add_argument("--replaces", metavar="ID", help="the promise this one replaces (asks to drop it)")
    y.set_defaults(f=cmd_add)
    for name, text in (("drop", "ask to drop a promise"), ("accept", "ask to accept a promise by hand")):
        y = ss.add_parser(name, help=text)
        y.add_argument("id"); y.add_argument("--why", required=True); y.set_defaults(f=cmd_request)
    y = ss.add_parser("keep", help="withdraw a drop or accept request")
    y.add_argument("id"); y.set_defaults(f=cmd_keep)
    y = ss.add_parser("approve", help="apply every request, with the code show printed for this content")
    y.add_argument("spec"); y.add_argument("code"); y.set_defaults(f=cmd_approve)
    y = ss.add_parser("show", help="every promise with its status, and the code to approve")
    y.add_argument("spec"); y.set_defaults(f=cmd_show)
