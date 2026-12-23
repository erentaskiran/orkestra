"""ork spec: the promises a project owes (#362). A promise is one outcome a user of the system would miss.
Its text never changes; `add`, `drop` and `accept` are requests that count after `ork spec approve <spec> <code>`
with the code `ork spec show` printed for exactly that content. db() makes the tables.
`ork task-add --covers` ties a task to promises (#363); what its tasks have done for a promise is computed at
each show and never stored."""
import hashlib
import json
import os
import re
import subprocess

from . import recheck, tasks
from ..guards import proof as proof_mod
from ..loop import queue
from ..state import core, schema
from ..sandbox.isolation import git_safe_args
from ..state.core import Refused, Usage


SPEC_ID = r"[A-Z][A-Z0-9]*"
SOURCE_REFERENCE = re.compile(r"\w\.(?:py|rs|ts|tsx|js|jsx|go|kt|java|c|h|cpp|cs|rb|php|swift|sh|sql|md)\b|\w\(\)")
STATUSES = ("not approved", "asks to drop", "asks to accept", "accepted", "dropped", "no task", "queued",
            "in work", "built", "broken", "stalled", "needs a look", "unproven")
PART = "part"
MANUAL = "manual"
CLOSED = ("built", "accepted", "dropped", "queued", "in work")
RECENT_MERGES = 20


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


def repo_key(path):
    """What specs.repo would hold for `path`, its realpath when it is no usable repository, None when empty."""
    if not path:
        return None
    try:
        return root_of(path)
    except Usage:
        return os.path.realpath(os.path.expanduser(path))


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


def refuse_beside(c, pid):
    """Refuse to keep `pid` in force beside a promise it is linked to by `replaces`, over any number of steps, up or
    down: of such promises at most one stays in force."""
    linked = c.execute("WITH RECURSIVE linked(id) AS (SELECT ? UNION SELECT p.id FROM promises p, linked l WHERE"
                       " p.replaces=l.id OR p.id=(SELECT replaces FROM promises WHERE id=l.id))"
                       " SELECT * FROM promises WHERE id IN linked AND id<>? ORDER BY n", (pid, pid)).fetchall()
    other = next((p for p in linked if not leaving(p)), None)
    if other:
        raise Refused(f"{other['id']} is in force in place of {pid}; drop {other['id']} first")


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
        c = schema.db()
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
        c = schema.db()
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
        c = schema.db()
        p = promise_row(c, a.id)
        if p["state"] == "dropped":
            raise Refused(f"{p['id']} is dropped")
        if a.spec_cmd == "accept":
            refuse_beside(c, p["id"])
            if p["state"] != "active":
                raise Refused(f"{p['id']} is {p['state']}; only an active promise can be accepted")
        set_ask(c, p, a.spec_cmd, why)
        c.commit()


def cmd_keep(a):
    with core.locked():
        c = schema.db()
        p = promise_row(c, a.id)
        if p["ask"] not in ("drop", "accept"):
            raise Refused(f"{p['id']} has no drop or accept request")
        refuse_beside(c, p["id"])
        set_ask(c, p, "add" if p["state"] == "new" else None, None)
        c.commit()


def cmd_approve(a):
    applied = {"add": "active", "drop": "dropped", "accept": "accepted"}
    with core.locked():
        c = schema.db()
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


def parse_covers(pairs):
    """The `--covers` values as promise -> proof; None when none was given, {} for the single value `none`."""
    if pairs is None:
        return None
    if pairs == ["none"]:
        return {}
    covers = {}
    for pair in pairs:
        pid, eq, proof = pair.partition("=")
        proof = proof.strip()
        if not eq:
            raise Usage(f"--covers takes <promise>=<proof command | part | manual>, or none alone; got "
                        f"{one_line(pair)!r}")
        if not proof:
            raise Usage(f"--covers {one_line(pid)}: the proof is empty")
        if not proof.isprintable():
            raise Usage(f"--covers {one_line(pid)}: the proof holds a character that is not printable")
        if pid in covers:
            raise Usage(f"--covers names {one_line(pid)} twice")
        covers[pid] = proof
    commands = [one_line(proof) for proof in covers.values() if proof not in (PART, MANUAL)]
    if len(set(commands)) != len(commands):
        raise Refused("two promises have the same proof command; each needs its own proof")
    return covers


def merge_of(c, job, n):
    """The newest `merged` event of an implement attempt of the task, as a row (at, head, base_sha, detail, attempt),
    or None."""
    return c.execute("SELECT e.rowid AS at, a.head, a.base_sha, e.detail, a.id AS attempt FROM events e"
                     " JOIN attempts a ON a.id=e.ref WHERE e.kind='merged' AND a.job=? AND a.n=? AND"
                     " a.role='implement' ORDER BY e.rowid DESC LIMIT 1", (job, n)).fetchone()


def merged_head(c, job, n):
    """The head of the task's merged attempt, "" when it has none recorded, None when nothing was merged."""
    merge = merge_of(c, job, n)
    return None if merge is None else merge["head"] or ""


class Walk:
    """One task_state call. Every task and job is looked at once; `path` holds those being looked at, so a
    cycle ends. A cause is (job, n or None for the job itself, why) of what a stalled or gone state comes from."""

    def __init__(self, c):
        self.c, self.tasks, self.jobs, self.path = c, {}, {}, set()

    def task(self, job, n):
        """(state, detail, cause) of task <job> T<n>."""
        if (job, n) not in self.tasks:
            self.path.add((job, n))
            self.tasks[job, n] = self.look(job, n)
            self.path.discard((job, n))
        return self.tasks[job, n]

    def look(self, job, n):
        c = self.c

        def own(state, why):
            return state, why, (job, n, why)

        if merged_head(c, job, n) is not None:
            return "merged", "", None
        t = c.execute("SELECT state, after FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
        if not t:
            return own("gone", "missing")
        j = c.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()
        if not j or j["state"] in ("done", "discarded"):
            return own("gone", "job closed")
        if t["state"] == "cancelled" and tasks.live_work(c, job, n) is None:
            return own("gone", "cancelled")
        loop = c.execute("SELECT id, phase, state, park_reason FROM loops WHERE job=? AND n=? ORDER BY id DESC"
                         " LIMIT 1", (job, n)).fetchone()
        loop_state = loop["state"] if loop else ""
        if t["state"] in ("parked", "proposed"):
            return own("stalled", t["state"])
        if j["state"] == "draft":
            return own("stalled", "job is a draft")
        if loop_state == "parked":
            reason = one_line(loop["park_reason"] or "")
            return own("stalled", f"L{loop['id']} parked" + (f": {reason}" if reason else ""))
        if loop_state == "paused":
            return own("stalled", f"L{loop['id']} paused")
        if loop_state == "running" or loop_state.startswith("waiting:"):
            return "in work", f"L{loop['id']} {loop['phase']}", None
        attempts = c.execute("SELECT id, state FROM attempts WHERE job=? AND n=? AND role='implement' ORDER BY a DESC",
                             (job, n)).fetchall()
        at = next((x for x in attempts if x["state"] in tasks.OPEN_STATES), None)
        if at:
            return "in work", f"{at['id']} {at['state']}", None
        for d in [int(x) for x in (t["after"] or "").split(",") if x]:
            if (job, d) in self.path:
                return self.waits(job, n, f"T{d}", (job, d, "waits for itself"))
            state, _, cause = self.task(job, d)
            if state in ("gone", "stalled"):
                return self.waits(job, n, f"T{d}", cause)
        held = self.held(job)
        if held:
            return self.waits(job, n, *held)
        if loop_state == "queued":
            if queue.draining():
                return own("stalled", "loops are drained")
            return "queued", f"L{loop['id']}", None
        if attempts:
            return own("stalled", f"{attempts[0]['id']} {attempts[0]['state']}")
        if loop:
            return own("stalled", f"L{loop['id']} {loop_state}")
        return "queued", "", None

    def waits(self, job, n, dependency, cause):
        if cause == (job, n, "waits for itself"):
            return "stalled", "waits for itself", cause
        other, m, why = cause
        who = other if m is None else f"T{m}" if other == job else f"{other} T{m}"
        return "stalled", f"waits for {dependency} ({who} {why})", cause

    def held(self, job):
        """(job id, cause) of the first --after-jobs job that holds `job` back, or None."""
        j = self.c.execute("SELECT after_jobs FROM jobs WHERE id=?", (job,)).fetchone()
        for d in [x for x in (j["after_jobs"] or "").split(",") if x]:
            cause = self.job(d)
            if cause:
                return d, cause
        return None

    def job(self, job):
        """What keeps a job that another one comes after from being done, as a cause, or None."""
        if ("job", job) in self.path:
            return job, None, "waits for itself"
        if job not in self.jobs:
            self.path.add(("job", job))
            self.jobs[job] = self.blocked(job)
            self.path.discard(("job", job))
        return self.jobs[job]

    def blocked(self, job):
        j = self.c.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()
        if not j:
            return job, None, "is missing"
        if j["state"] in ("done", "discarded"):
            return None
        if j["state"] == "draft":
            return job, None, "is a draft"
        held = self.held(job)
        if held:
            return held[1]
        for t in self.c.execute("SELECT n FROM tasks WHERE job=? ORDER BY n", (job,)).fetchall():
            if (job, t["n"]) not in self.path:
                state, _, cause = self.task(job, t["n"])
                if state == "stalled":
                    return cause
        return None


def task_state(c, job, n):
    """(state, detail) of task <job> T<n>: merged, gone, stalled, in work or queued."""
    state, detail, _ = Walk(c).task(job, n)
    return state, detail


def status(c, p):
    """(word, detail) of a promise row, as show prints and counts it."""
    if p["ask"] == "add":
        return "not approved", ""
    if p["ask"] in ("drop", "accept"):
        return f"asks to {p['ask']}", p["ask_why"]
    if p["state"] in ("accepted", "dropped"):
        return p["state"], p["state_why"]
    links = []
    for link in c.execute("SELECT job, n, proof FROM task_promises WHERE promise=? ORDER BY rowid",
                          (p["id"],)).fetchall():
        state, detail = task_state(c, link["job"], link["n"])
        if state != "gone":
            links.append((link, state, detail))
    full = [x for x in links if x[0]["proof"] != PART]
    if not full:
        named = ", ".join(f"{link['job']} T{link['n']} {state}" for link, state, _ in links)
        return "no task", f"only preparation: {named}" if named else ""
    owed = [x for x in full if x[1] != "merged"]
    if owed:
        link, state, detail = owed[-1]
        return state, f"{link['job']} T{link['n']} {detail}".rstrip()
    merge, link = newest_merge(c, [link for link, _, _ in full])
    task = f"{link['job']} T{link['n']}"
    if link["proof"] == MANUAL:
        return "needs a look", task
    this = c, link["job"], link["n"], p["id"], link["proof"]
    missing = proof_mod.evidence(*this, merge["base_sha"], merge["head"]) \
        or proof_mod.merge_evidence(*this, proof_mod.commit_owed(*this, merge["detail"]))
    return ("unproven", f"{task} merged, {missing}") if missing else recheck.built_text(c, p, merge, link)


def newest_merge(c, links):
    """(merge_of row, link) of the newest merge among these task_promises rows, or None when none is merged."""
    merges = [(merge_of(c, link["job"], link["n"]), link) for link in links]
    return max((x for x in merges if x[0]), key=lambda x: x[0]["at"], default=None)


def owed_runs(c, job):
    """[(n, promise, command, commit)] of the proofs of job id `job` that must still pass at a merge commit: the
    promise is unproven only because of that commit, the task holds its newest merge and the commit is known."""
    out = []
    for n, pid, command in c.execute("SELECT n, promise, proof FROM task_promises WHERE job=? AND proof NOT IN (?,?)"
                                     " ORDER BY n, rowid", (job, PART, MANUAL)).fetchall():
        if status(c, promise_row(c, pid))[0] != "unproven":
            continue
        merge, link = newest_merge(c, c.execute("SELECT job, n FROM task_promises WHERE promise=? AND proof<>?",
                                                (pid, PART)).fetchall())
        if (link["job"], link["n"]) != (job, n) \
                or proof_mod.evidence(c, job, n, pid, command, merge["base_sha"], merge["head"]):
            continue
        commit = proof_mod.commit_owed(c, job, n, pid, command, merge["detail"])
        if commit != proof_mod.UNKNOWN:
            out.append((n, pid, command, commit))
    return out


def stored_covers(c, job, n):
    rows = c.execute("SELECT promise, proof FROM task_promises WHERE job=? AND n=? ORDER BY rowid", (job, n))
    return {r["promise"]: r["proof"] for r in rows.fetchall()}


def check_covers(c, job, n, covers):
    """Refuse covers that task <job> T<n> may not hold now."""
    root = None
    for pid, proof in covers.items():
        p = promise_row(c, pid)
        if p["ask"] or p["state"] != "active":
            raise Refused(f"{pid} is {status(c, p)[0]}; a task covers only an active promise without an open request")
        if root is None:
            repo = c.execute("SELECT repo FROM jobs WHERE id=?", (job,)).fetchone()["repo"]
            if not repo:
                raise Refused(f"{job} has no repository, so its tasks cover no promise (ork plan-set {job} --repo)")
            root = root_of(repo)
        spec = spec_row(c, p["spec"])
        if spec["repo"] != root:
            raise Refused(f"{pid} is a promise of {spec['repo']}, not of the repository of {job}, {root}")
        if proof == PART:
            continue
        others = c.execute("SELECT job, n FROM task_promises WHERE promise=? AND proof<>? AND NOT (job=? AND n=?)"
                           " ORDER BY rowid", (pid, PART, job, n)).fetchall()
        for o in others:
            if task_state(c, o["job"], o["n"])[0] not in ("merged", "gone"):
                raise Refused(f"{o['job']} T{o['n']} covers {pid}: cancel it, clear it with --covers none, or cover "
                              f"{pid} with part")


def set_covers(c, job, n, covers):
    """Store what task-add says task <job> T<n> covers (None: what it covers already); the lines to print.
    Every refusal comes before the first write."""
    old = stored_covers(c, job, n)
    new = old if covers is None else covers
    if not old and not new:
        return []
    if new == old:
        row = c.execute("SELECT state FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
        if task_state(c, job, n)[0] != "gone" and not (row and row["state"] == "cancelled"):
            return []
    else:
        work = tasks.live_work(c, job, n)
        why = "is merged" if merged_head(c, job, n) is not None else f"has live work {work}" if work else None
        if why:
            raise Refused(f"{job} T{n} {why}, so what it covers cannot change: use a new task")
    check_covers(c, job, n, new)
    if new == old:
        return []
    c.execute("DELETE FROM task_promises WHERE job=? AND n=?", (job, n))
    c.executemany("INSERT INTO task_promises(job, n, promise, proof) VALUES(?,?,?,?)",
                  [(job, n, pid, proof) for pid, proof in new.items()])
    core.event(c, job, f"T{n}", "covers", ", ".join(new) or "none")
    let_go = [pid for pid in old if pid not in new]
    return [f"{job} T{n} no longer covers {', '.join(let_go)}"] if let_go else []


def check_revive(c, job, n):
    """A cancelled task keeps its covers; refuse to start it again when it may not hold them now."""
    t = c.execute("SELECT state FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
    if t and t["state"] == "cancelled":
        check_covers(c, job, n, stored_covers(c, job, n))


def check_repo(c, job, path):
    """Refuse to move a job whose tasks cover promises to another repository."""
    rows = c.execute("SELECT DISTINCT s.repo FROM task_promises t JOIN promises p ON p.id=t.promise"
                     " JOIN specs s ON s.id=p.spec WHERE t.job=?", (job,)).fetchall()
    if not rows:
        return
    root = root_of(path)
    for r in rows:
        if r["repo"] != root:
            raise Refused(f"{job} cannot move to {root}: its tasks cover promises of {r['repo']}")


def cmd_show(a):
    c = schema.db()
    c.execute("BEGIN")
    try:
        spec = spec_row(c, a.spec)
        promises = promises_of(c, a.spec)
        statuses = [status(c, p) for p in promises]
    finally:
        c.rollback()
    out = [f"{spec['id']}: {spec['title']}", f"repo: {spec['repo']}"]
    if spec["doc"]:
        out.append(f"doc: {spec['doc']}")
    for p, (word, detail) in zip(promises, statuses):
        out.append(f"- {p['id']} {p['text']}")
        if p["why"]:
            out.append(f"    why: {p['why']}")
        if p["replaces"]:
            out.append(f"    replaces {p['replaces']}")
        out.append(f"    {word}: {detail}" if detail else f"    {word}")
        if p["ask"] == "drop" and p["state"] == "accepted":
            out.append(f"    now accepted: {p['state_why']}")
    out.append(f"{len(promises)} promises: {counts([word for word, _ in statuses])}")
    if any(p["ask"] for p in promises):
        out.append(f"to approve exactly this text: ork spec approve {spec['id']} {digest(spec, promises)}")
    print("\n".join(out))


def counts(words):
    """How often each word occurs, in the order of STATUSES."""
    return ", ".join(f"{k} {words.count(k)}" for k in STATUSES if k in words)


def repos(c):
    """The repositories that have a spec, sorted."""
    return sorted(r["repo"] for r in c.execute("SELECT DISTINCT repo FROM specs").fetchall())


def promises_in(c, repo):
    """[(spec row, [(promise row, word, detail)])] of the repository, specs by created, then id."""
    specs = c.execute("SELECT * FROM specs WHERE repo=? ORDER BY created, id", (repo,)).fetchall()
    return [(s, [(p, *status(c, p)) for p in promises_of(c, s["id"])]) for s in specs]


def summary_line(repo, found):
    """The line of one repository from what promises_in gave for it."""
    words = [word for _, promises in found for _, word, _ in promises]
    owed = sum(word not in CLOSED for word in words)
    line = f"{repo} | {owed} of {len(words)} promises open"
    return f"{line} | {counts(words)}" if words else line


def repo_line(c, repo):
    """The summary line of the repository, or None when it has no spec."""
    found = promises_in(c, repo)
    return summary_line(repo, found) if found else None


def merges(c, repo):
    """[(job, n, covered)] of the newest RECENT_MERGES tasks of the repository merged since its oldest spec."""
    since = c.execute("SELECT MIN(created) FROM specs WHERE repo=?", (repo,)).fetchone()[0]
    if since is None:
        return []
    rows = c.execute("SELECT a.job, a.n, j.repo FROM events e JOIN attempts a ON a.id=e.ref"
                     " LEFT JOIN jobs j ON j.id=a.job WHERE e.kind='merged' AND a.role='implement' AND e.ts>=?"
                     " ORDER BY e.rowid DESC", (since,)).fetchall()
    found, seen, keys = [], set(), {}
    for r in rows:
        task = r["job"], r["n"]
        if task in seen:
            continue
        seen.add(task)
        of = {x["repo"] for x in c.execute("SELECT s.repo FROM task_promises t JOIN promises p ON p.id=t.promise"
                                           " JOIN specs s ON s.id=p.spec WHERE t.job=? AND t.n=?", task).fetchall()}
        covered = bool(of)
        if not covered:
            if r["repo"] not in keys:
                keys[r["repo"]] = repo_key(r["repo"])
            of = {keys[r["repo"]]}
        if repo in of:
            found.append((*task, covered))
            if len(found) == RECENT_MERGES:
                break
    return found


def cmd_gaps(a):
    c = schema.db()
    c.execute("BEGIN")
    try:
        known = repos(c)
        wanted = known
        if known and a.repo is not None:
            repo = a.repo if a.repo in known else root_of(a.repo)
            if repo not in known:
                raise Usage(f"no spec for {repo}; known: {', '.join(known)}")
            wanted = [repo]
        read = [(repo, promises_in(c, repo), merges(c, repo)) for repo in wanted]
    finally:
        c.rollback()
    if not read:
        print("no specs")
        return
    out, total = [], 0
    for repo, found, recent in read:
        out.append(summary_line(repo, found))
        for spec, promises in found:
            owed = [x for x in promises if x[1] not in CLOSED]
            total += len(owed)
            out.append(f"  {spec['id']}: {spec['title']} | {len(owed)} of {len(promises)} open")
            for p, word, detail in owed:
                out.append(f"    - {p['id']} {p['text']}")
                out.append(f"        {word}: {detail}" if detail else f"        {word}")
        if recent:
            none = [f"{job} T{n}" for job, n, covered in recent if not covered]
            line = (f"  last {len(recent)} merges since the first spec: {len(recent) - len(none)} for a promise, "
                    f"{len(none)} for none")
            out.append(f"{line}: {', '.join(none)}" if none else line)
    print("\n".join(out), flush=True)
    if total:
        raise core.Failed(f"{total} open promise(s)")
    print("nothing is open")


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
    y = ss.add_parser("gaps", help="every promise that is still owed; exit 1 when there is one")
    y.add_argument("repo", nargs="?"); y.set_defaults(f=cmd_gaps)
    y = ss.add_parser("recheck", help="run the proofs of built promises again at the newest base; exit 1 when one is broken")
    y.add_argument("repo", nargs="?"); y.set_defaults(f=recheck.cmd_recheck)
