"""The trial of ork loose (#757): each piece of a merged change is undone alone and the tests of its loop are run.

It runs as a scope of its own, for the runner as the step `loose` and for `ork loose --run`. It writes no row: the
results are in STATE/loose/L<id>.json, which each save replaces as a whole."""
import json
import os
import re
import secrets
import shlex
import subprocess

from . import redphase, start as trial_step, steps
from ..attempt import prepare, tree
from ..guards import pieces, proof
from ..guards.guards import match_globs, parse_junit
from ..loop import places, store
from ..sandbox.isolation import git_safe_args
from ..state import core


ITEM = "item.json"
PID = "pid"
RESULT = "result.json"
PUBLIC = ("file", "lines", "result", "tests", "why")
STOPPED = (124, 137)
IDENTITY = {"GIT_AUTHOR_NAME": "ork", "GIT_AUTHOR_EMAIL": "ork@localhost", "GIT_COMMITTER_NAME": "ork",
            "GIT_COMMITTER_EMAIL": "ork@localhost"}


def folder():
    return os.path.join(os.path.abspath(core.STATE), "loose")


def path(lid):
    return os.path.join(folder(), f"L{lid}.json")


def write_json(name, data):
    os.makedirs(os.path.dirname(name), exist_ok=True)
    tmp = f"{name}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, name)


def load(lid):
    try:
        with open(path(lid)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def merged_detail(c, loop):
    """The detail of the merged event of the loop's attempt, None when it was not merged."""
    row = c.execute("SELECT detail FROM events WHERE kind='merged' AND ref=? ORDER BY rowid DESC LIMIT 1",
                    (loop["attempt"],)).fetchone()
    return row and (row["detail"] or "")


def read(c, loop):
    """The stored trial of the loop's attempt, or None."""
    state = load(loop["id"])
    return state if state and state.get("attempt") == loop["attempt"] else None


def public(lid, state):
    """What ork loose prints: pieces is None until a piece has a result."""
    found = state and state["pieces"]
    if found is not None and not state["done"] and all(p["result"] is None for p in found):
        found = None
    return {"loop": lid, "done": bool(state and state["done"]),
            "pieces": None if found is None else [{k: p[k] for k in PUBLIC} for p in found]}


def git(repo, *args, env=None):
    """(exit code, output as bytes) of a git command that changes no ref and asks no remote."""
    p = subprocess.run(["git", *git_safe_args(), "-C", repo, *args], capture_output=True,
                       env=None if env is None else {**os.environ, **env})
    return p.returncode, p.stdout


def output(repo, *args):
    code, out = git(repo, *args)
    if code:
        raise core.Failed(f"git {args[0]} failed ({code}) in {repo}")
    return out


def commit(repo, name):
    code, out = git(repo, "rev-parse", "--verify", "-q", f"{name}^{{commit}}")
    return None if code else out.decode().strip()


def contains(repo, ancestor, of):
    return git(repo, "merge-base", "--is-ancestor", ancestor, of)[0] == 0


def before_rebase(repo, merge, head, base_sha):
    """The base below the commits of a rebase merge: the first-parent commits from merge that repeat the author, date
    and subject of a commit of the head. None when merge repeats none."""
    fields = "%an%x00%aI%x00%s"
    mine = set(output(repo, "log", "--no-merges", f"--format={fields}", head, f"^{merge}",
                      *([f"^{base_sha}"] if base_sha and commit(repo, base_sha) else [])).splitlines())
    count = 0
    for line in output(repo, "log", "--first-parent", f"--format={fields}", "-n", str(len(mine)), merge).splitlines():
        if line not in mine:
            break
        count += 1
    return commit(repo, f"{merge}~{count}") if count else None


def find(repo, base_ref, base_sha, head, detail):
    """(old, new) commits whose difference is the merged change, from what the repository has, or None. When the merge
    commit is not there, the base ref is from before the merge, and merging the head into it gives the merged files."""
    _, named_after, name = detail.rpartition(proof.MERGE)
    merge = commit(repo, name) if named_after and re.fullmatch(r"[0-9a-f]{7,64}", name) else None
    head = commit(repo, head) if head else None
    if merge:
        parent = commit(repo, f"{merge}^1")
        if parent and head and not commit(repo, f"{merge}^2"):
            parent = before_rebase(repo, merge, head, base_sha) or parent
        return parent and (parent, merge)
    base = commit(repo, base_ref)
    if not head or not base:
        return None
    if contains(repo, head, base):
        chain = output(repo, "rev-list", "--first-parent", "--ancestry-path", f"{head}..{base}").decode().split()
        parent = chain and commit(repo, f"{chain[-1]}^1")
        return (parent, chain[-1]) if parent and not contains(repo, head, parent) else None
    code, out = git(repo, "merge-tree", "--write-tree", base, head)
    if code:
        return None
    merged = out.split()[0].decode()
    if merged == output(repo, "rev-parse", f"{base}^{{tree}}").decode().strip():
        return None
    code, out = git(repo, "commit-tree", merged, "-p", base, "-m", "ork loose", env=IDENTITY)
    return None if code else (base, out.decode().strip())


def blob(repo, sha):
    return output(repo, "cat-file", "blob", sha) if sha.strip("0") else b""


def split(repo, old, new, test_globs):
    """The pieces of the difference in the order of git diff."""
    raw = output(repo, "diff", "--raw", "-z", "--no-abbrev", "--no-ext-diff", "-M", old, new).split(b"\0")
    out, i = [], 0
    while i + 1 < len(raw):
        old_mode, new_mode, old_sha, new_sha, status = raw[i].decode()[1:].split()
        old_path = name = os.fsdecode(raw[i + 1])
        i += 2
        if status[0] in "RC":
            name = os.fsdecode(raw[i])
            i += 1
        if old_sha == new_sha or "160000" in (old_mode, new_mode) or match_globs(name, test_globs) \
                or pieces.document(name):
            continue
        patch = output(repo, "--literal-pathspecs", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "-M",
                       "-U3", "--inter-hunk-context=0", old, new, "--", *dict.fromkeys((old_path, name)))
        found = pieces.hunks(patch)
        link = "120000" in (old_mode, new_mode)
        comments = (set(), set()) if link else (pieces.comment_lines(old_path, blob(repo, old_sha)),
                                                pieces.comment_lines(name, blob(repo, new_sha)))
        found = [h for h in found if not pieces.noise(*h, *comments)]
        whole = status[0] in "ADT" or link
        for group in ([found] if found else []) if whole else [[h] for h in found]:
            at = set().union(*(pieces.positions(*h) for h in group))
            out.append({"file": name, "lines": [min(at), max(at)], "result": None, "tests": [], "why": "",
                        "status": status[0], "old_mode": old_mode, "old_sha": old_sha, "new_sha": new_sha,
                        "new_mode": new_mode, "at": None if whole else group[0][0]})
    return out


def content(target, mode):
    if mode == "120000":
        return os.fsencode(os.readlink(target)) if os.path.islink(target) else None
    if os.path.islink(target) or not os.path.isfile(target):
        return None
    with open(target, "rb") as f:
        return f.read()


def undo(repo, wt, piece):
    """Undo one piece in the worktree, byte for byte: None, or why it does not apply."""
    target = os.path.join(wt, piece["file"])
    refused = f"the undo does not apply: {piece['file']} in the worktree is not the merged one"
    top = os.path.realpath(wt)
    if not os.path.realpath(os.path.dirname(target)).startswith(os.path.join(top, "")) \
            and os.path.realpath(os.path.dirname(target)) != top:
        return refused
    old, new = blob(repo, piece["old_sha"]), blob(repo, piece["new_sha"])
    if piece["status"] != "D":
        found = content(target, piece["new_mode"])
        crlf = found is not None and found != new and found == new.replace(b"\n", b"\r\n")
        if crlf:
            old, new = old.replace(b"\n", b"\r\n"), new.replace(b"\n", b"\r\n")
        if found != new:
            return refused
    if piece["at"]:
        with open(target, "wb") as f:
            f.write(pieces.undone(new, old, piece["at"]))
        return None
    if piece["status"] != "D":
        os.remove(target)
    if piece["status"] == "A":
        return None
    if os.path.lexists(target):
        return refused
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if piece["old_mode"] == "120000":
        os.symlink(os.fsdecode(old), target)
        return None
    with open(target, "wb") as f:
        f.write(old)
    if piece["old_mode"] == "100755":
        os.chmod(target, 0o755)
    return None


class Runs:
    """The test commands of one trial, each in a fresh worktree of the merged change after SETUP."""

    def __init__(self, ctx, job, new, accept, shown):
        self.ctx, self.job, self.new, self.accept, self.shown = ctx, job, new, accept, shown
        cmd = ctx["cfg"]["loop.suite_junit_cmd"]
        self.suite = "" if cmd in ("", "unset") else cmd

    def fresh(self, fn, piece):
        """fn(worktree) with the piece undone, or why it could not be run."""
        def go(wt):
            try:
                why = piece and undo(self.job["repo"], wt, piece)
                if why:
                    return why
                for name in (".ork-tmp", ".pytest_cache"):
                    os.makedirs(os.path.join(wt, name), exist_ok=True)
                return redphase.setup_trial(None, self.ctx, wt) or fn(wt)
            finally:
                trial_step._unlock_folders(wt)
        try:
            return prepare.in_fresh_worktree(self.job, self.new, go)
        except (core.Failed, OSError) as e:
            return f"the run failed: {e}"

    def command(self, wt, command, junit_dir=None):
        """The exit code, or why there is none that judges the code."""
        rc = redphase.step_cmd(self.ctx, "suite", wt, command, junit_dir)[1]
        if rc is None:
            return "the command could not be run"
        return "stopped at the time limit" if rc in STOPPED else rc

    def run_accept(self, piece):
        return self.fresh(lambda wt: self.command(wt, self.accept), piece)

    def run_suite(self, piece):
        """The JUnit report as a dict, or why there is none."""
        junit_dir = os.path.join(self.ctx["unit"]["dir"], "junit")
        junit = os.path.join(junit_dir, "visible.xml")

        def go(wt):
            if os.path.lexists(junit):
                os.remove(junit)
            rc = self.command(wt, self.suite.replace("{junit}", shlex.quote(junit)), junit_dir)
            if isinstance(rc, str):
                return rc
            try:
                with open(junit) as f:
                    return parse_junit(f.read())
            except (OSError, ValueError, SyntaxError):
                return f"the suite command wrote no report (exit {rc})"
        return self.fresh(go, piece)

    def full(self):
        """The run with the whole change: why every piece is unclear, the red round's tests that pass, and why the
        others say nothing."""
        out = {"why": "", "known": [], "broken": ""}
        if not self.accept and not self.shown:
            out["why"] = "the loop has no test of its own: no ACCEPT and no test of a red round"
            return out
        if self.accept:
            rc = self.run_accept(None)
            if rc != 0:
                out["why"] = f"ACCEPT fails or cannot run with the full change: {rc}"
                return out
        if not self.shown:
            return out
        report = self.run_suite(None) if self.suite else "loop.suite_junit_cmd is unset"
        if isinstance(report, str):
            out["broken"] = f"the tests of the red round give no result with the full change: {report}"
            return out
        out["known"] = [t for t in self.shown if report.get(t) == "passed"]
        failing = [t for t in self.shown if t not in out["known"]]
        if failing:
            out["broken"] = "a test already fails with the full change: " + ", ".join(failing)
        return out

    def piece(self, piece, full):
        """(result, tests, why) of one piece."""
        if self.accept:
            rc = self.run_accept(piece)
            if isinstance(rc, str):
                return "unclear", [], rc
            if rc != 0:
                return "held", [self.accept], ""
        if full["known"]:
            report = self.run_suite(piece)
            if isinstance(report, str):
                return "unclear", [], report
            failed = [t for t in full["known"] if report.get(t) != "passed"]
            if failed:
                return "held", failed, ""
        if full["broken"]:
            return "unclear", [], full["broken"]
        return "loose", [], ""


class Store:
    """The state file of the trial this process makes. A later trial of the loop takes the file over."""

    def __init__(self, lid, state):
        self.lid, self.state = lid, state
        with core.locked():
            write_json(path(lid), state)

    def save(self):
        """False when another trial has taken over."""
        with core.locked():
            found = load(self.lid)
            if found and found.get("run") != self.state["run"]:
                return False
            write_json(path(self.lid), self.state)
            return True


def trial(c, loop, unit, D, by):
    """Try the pieces of the merged loop that have no result yet and return the state. by is "runner", which goes on
    with a stored trial, or "run", which replaces it."""
    os.nice(19 - os.nice(0))
    with open(os.path.join(D, PID), "w") as f:
        f.write(f"{os.getpid()} {places.pid_start(os.getpid())}")
    prof = store.loop_profile(c)
    most = int(store.loop_live(prof, "loop.loose_max_pieces"))
    limit = float(store.loop_live(prof, "loop.loose_max_min"))
    before = read(c, loop) if by == "runner" else None
    state = before or {"attempt": loop["attempt"], "used": 0, "full": None, "pieces": None, "done": False,
                       "old": None, "new": None}
    state.update(by=by, pid=os.getpid(), pid_start=places.pid_start(os.getpid()), run=secrets.token_hex(8), gone=False)
    kept = Store(loop["id"], state)
    cfg = store.loop_cfg(c, loop)
    job = core.get_job(c, loop["job"])
    repo = job["repo"]
    at = core.get_attempt(c, loop["attempt"])
    old, new = state["old"], state["new"]
    if not (old and new and commit(repo, old) and commit(repo, new)):
        found = find(repo, tree.base_ref(job), at["base_sha"], at["head"], merged_detail(c, loop) or "")
        if not found:
            state.update(gone=True, pieces=None, done=False)
            kept.save()
            return state
        old, new = found
        state.update(old=old, new=new)
    have = {(p["file"], *p["lines"]): p for p in state["pieces"] or ()}
    globs = [g.strip() for g in cfg["loop.test_globs"].split(",") if g.strip()]
    state["pieces"] = [have.get((p["file"], *p["lines"]), p) for p in split(repo, old, new, globs)]
    accept = c.execute("SELECT accept FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()
    red = redphase.red_result(c, loop["id"]) if loop["red_head"] else None
    shown = [t["id"] for t in (red or {}).get("tests") or () if not t["hidden"]]
    ctx = {"loop": {"id": None}, "cfg": cfg, "unit": {"unit": unit, "dir": D}, "common": steps.loop_common(c, loop),
           "pkg": os.path.join(os.path.abspath(core.STATE), "pkgcache", os.path.basename(repo)),
           "props": ["-p", "CPUWeight=1"]}
    runs = Runs(ctx, job, new, ((accept and accept["accept"]) or "").strip(), shown)
    open_ = [(n, p) for n, p in enumerate(state["pieces"]) if p["result"] is None]
    if open_ and state["full"] is None and most > 0:
        began = store.loop_clock()
        state["full"] = runs.full()
        state["used"] += store.loop_clock() - began
        if state["full"]["why"]:
            for _, p in open_:
                p.update(result="unclear", why=state["full"]["why"])
            open_ = []
        if not kept.save():
            return state
    for n, p in open_:
        if n >= most:
            p.update(result="left-out", why=f"more pieces than loop.loose_max_pieces ({most})")
        elif state["used"] >= limit * 60:
            p.update(result="left-out", why=f"the time of loop.loose_max_min ({limit:g} min) was used up")
        else:
            began = store.loop_clock()
            p["result"], p["tests"], p["why"] = runs.piece(p, state["full"])
            state["used"] += store.loop_clock() - began
        if not kept.save():
            return state
    state["done"] = True
    kept.save()
    return state


def step_loose(c, ctx):
    """The runner's trial of the loop in D/item.json."""
    u = ctx["unit"]
    with open(os.path.join(u["dir"], ITEM)) as f:
        lid = json.load(f)["loop"]
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    trial(c, loop, u["unit"], u["dir"], "runner")
    return {"event": "tried", "detail": f"L{lid}"}
