"""The red round's tests: staging, setup step, redcheck step.

ork loop: tests first (design §3, §6, §7.3, §8; T1-T4, T7, T8, T10, T11). The red commit's staging, cleanup
and marker scan, the setup and redcheck steps (registered in kinds.STEP_KINDS), the SETUP of a trial and the
per-loop T11 marker set. The environment hash, canaries, hidden run, mutation run and leak filter are in
step/mutation. Hidden test sources, ids and paths never enter a text this module hands to a dossier row, a
verify problem or a validation error: those carry field paths, indexes and counts only."""
import glob
import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil

from . import mutation, start, steps, verify
from ..attempt import prepare
from ..loop import store
from ..round import collect, dirs as dirs_mod
from ..state import core
from ..guards.guards import find_markers, marker_set, match_globs, parse_junit
from ..sandbox.isolation import worktree_pointer_ok
from ..state.core import Failed, Refused


MARKERS_FILE = "markers.json"
SMALL = 256 * 1024
GENERIC_NAMES = ("__init__.py", "conftest.py")
ROUND_SETUP_PHASES = ("green", "review", "acceptance")
TIDY_FILE = "tidy-after-setup"


def loop_setup(cfg):
    """The SETUP the loop has (#368), or None ("none", "-", "n/a" and blanks mean none): setup_cmd."""
    return prepare.setup_cmd({"setup": cfg["job.setup"]})


def _read(path, limit=None):
    try:
        with open(path, "rb") as f:
            data = f.read() if limit is None else f.read(limit + 1)
    except OSError:
        return None
    if limit is not None and len(data) > limit:
        return None
    return data.decode("utf-8", "replace")


def _sha(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def step_cmd(ctx, kind, trial, command, junit_dir=None):
    """steps.step_command with the next free c<k> of this step; (k, exit code)."""
    ctx["k"] = ctx.get("k", 0) + 1
    return ctx["k"], steps.step_command(ctx, ctx["k"], kind, trial, command, junit_dir)


def red_result(c, lid):
    """The structured output of the loop's last accepted red round, or None (TDD off or red not run)."""
    u = c.execute("SELECT dir FROM loop_units WHERE loop=? AND role='red' AND outcome='ok' ORDER BY seq DESC LIMIT 1",
                  (lid,)).fetchone()
    return u and (collect.loop_json(store.loop_read(u["dir"], "out.json") or "") or {}).get("structured_output")


def hidden_rel(lid, path):
    """A red test's `path` as a path relative to HIDDEN/L<id> (absolute under it, or already relative), or None
    when it points outside the hidden dir."""
    root = os.path.realpath(dirs_mod.loop_hidden(lid))
    full = os.path.realpath(path if os.path.isabs(path) else os.path.join(root, path))
    if not full.startswith(root + os.sep):
        return None
    return os.path.relpath(full, root).replace(os.sep, "/")


def hidden_files(lid):
    """{path relative to HIDDEN/L<id>: text} of the hidden store, without its top-level dot entries (.tmp)."""
    root, out = dirs_mod.loop_hidden(lid), {}
    for d, dirs, files in os.walk(root):
        if d == root:
            dirs[:] = [x for x in dirs if not x.startswith(".")]
            files = [x for x in files if not x.startswith(".")]
        for name in files:
            p = os.path.join(d, name)
            if os.path.isfile(p) and not os.path.islink(p):
                out[os.path.relpath(p, root).replace(os.sep, "/")] = _read(p) or ""
    return out


def markers_path(lid):
    return os.path.join(os.path.abspath(core.STATE), "loops", f"L{lid}", MARKERS_FILE)


def public_texts(c, loop):
    """The task's title, brief, ACCEPT and contract, without empty ones: what the loop shows from before red ran,
    so a hidden line shown there is no marker (#437)."""
    task = c.execute("SELECT title, brief_text, accept FROM tasks WHERE job=? AND n=?",
                     (loop["job"], loop["n"])).fetchone()
    contract = collect.loop_contract_text(collect.loop_contract(c, loop["id"]))
    return [t for t in (task["title"], task["brief_text"], task["accept"], contract) if t]


def loop_marker_set(files, test_ids, lines=(), names=(), visible=()):
    """guards.marker_set without what is not specific to the hidden tests (§6, V-T2b): a hidden file's basename
    when it is in GENERIC_NAMES or names (the basenames of the visible and base files), and the whole path of a
    hidden file with a GENERIC_NAMES basename (installed packages' RECORD files list `tests/__init__.py`)."""
    markers = marker_set(files, test_ids, lines, visible)
    for path in files:
        name = posixpath.basename(path)
        if name in GENERIC_NAMES or name in names:
            markers.discard(name)
        if name in GENERIC_NAMES:
            markers.discard(path)
    return markers


def loop_markers(lid):
    """The loop's T11 marker set (§6), empty before red ran (TDD off)."""
    text = _read(markers_path(lid))
    return set(json.loads(text)) if text else set()


def text_hits(text, markers, needles=None):
    """find_markers, with a whitespace-squashed prefilter for large texts (worktree files, caches)."""
    if len(text) <= SMALL:
        return find_markers(text, markers)
    squashed = re.sub(r"\s+", "", text)
    needles = needles or {m: re.sub(r"\s+", "", m) for m in markers}
    cand = [m for m, n in needles.items() if n and n in squashed]
    return find_markers(text, cand) if cand else []


def scan_tree(root, markers):
    """Paths (relative to root) of the regular files under root holding a T11 marker; a worktree's .git is skipped."""
    if not markers or not os.path.isdir(root):
        return []
    needles = {m: re.sub(r"\s+", "", m) for m in markers}
    hits = []
    for d, dirs, files in os.walk(root):
        if d == root:
            dirs[:] = [x for x in dirs if x != ".git"]
        dirs.sort()
        for name in sorted(files):
            p = os.path.join(d, name)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            text = _read(p)
            if text and text_hits(text, markers, needles):
                hits.append(os.path.relpath(p, root))
    return hits


def red_stage(c, ctx, rnd):
    """Before the commit after red: the paths to commit (test files and the contract's deps files; untracked
    others are left to the cleanup). Builds the loop's marker set and hidden rows first. Refused (red fails) when
    red changed a tracked file that is neither, or a file to commit carries a hidden-test marker."""
    loop, cfg, wt = ctx["loop"], ctx["cfg"], ctx["wt"]
    lid = loop["id"]
    result = verify._structured(rnd)
    deps = {d["file"] for d in (collect.loop_contract(c, lid) or {}).get("deps", ())}
    globs = verify._globs(cfg["loop.test_globs"])
    stage, bad = [], []
    for entry in steps.step_git(wt, "status", "--porcelain", "-z", "-uall", "--no-renames").split("\0"):
        if not entry:
            continue
        xy, path = entry[:2], entry[3:]
        if match_globs(path, globs) or path in deps:
            stage.append(path)
        elif xy != "??":
            bad.append(path)
    if bad:
        raise Refused("red changed file(s) that are neither tests nor contract deps (design §14): " + ", ".join(bad))
    files = hidden_files(lid)
    ids = {}
    for t in result.get("tests") or ():
        rel = hidden_rel(lid, t["path"]) if t["hidden"] else None
        if rel in files:
            ids.setdefault(rel, []).append(t["id"])
    tracked = [p for p in steps.step_git(wt, "ls-files", "-z").split("\0") if p]
    lines = []
    for p in dict.fromkeys(tracked + stage):
        text = _read(os.path.join(wt, p), limit=2 * 1024 * 1024)
        if text:
            lines += text.splitlines()
    markers = loop_marker_set(files, [i for v in ids.values() for i in v], lines,
                              {posixpath.basename(p) for p in tracked + stage}, public_texts(c, loop))
    os.makedirs(os.path.dirname(markers_path(lid)), exist_ok=True)
    with open(markers_path(lid), "w") as f:
        json.dump(sorted(markers), f)
    root = dirs_mod.loop_hidden(lid)
    with core.locked():
        c.execute("DELETE FROM hidden WHERE loop=?", (lid,))
        for rel in sorted(files):
            c.execute("INSERT INTO hidden(loop, path, sha, test_ids) VALUES(?,?,?,?)",
                      (lid, rel, _sha(os.path.join(root, rel)), json.dumps(ids.get(rel, []))))
        c.commit()
    leaks = []
    for p in stage:
        text = _read(os.path.join(wt, p))
        if text and text_hits(text, markers):
            leaks.append(p)
    if leaks:
        raise Refused(f"red's worktree file(s) {', '.join(leaks)} carry hidden-test markers (T2, T11); "
                      "nothing committed")
    return stage


def _cli_temp(wt):
    """The CLI's per-worktree temp output (§6): /tmp/claude-$UID/*<slug>*, ~/.cache/claude*/*<slug>*."""
    slugs = {re.sub(r"[^A-Za-z0-9]", "-", p) for p in (wt, os.path.realpath(wt))}
    gone = 0
    for s in slugs:
        for pat in (f"/tmp/claude-{os.getuid()}/*{s}*", os.path.expanduser(f"~/.cache/claude*/*{s}*")):
            for p in glob.glob(pat):
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)
                elif os.path.lexists(p):
                    os.unlink(p)
                gone += 1
    return gone


def red_finish(c, ctx, rnd, head):
    """After the commit after red (§6, T2): red_head, `git clean -ffdx` except loop.setup_keep, the CLI's
    per-worktree temp output removed, red's cache (HIDDEN/L<id>/.tmp, and its CACHE) emptied, then the worktree
    and the cache scanned for the marker set; any hit fails red (Refused)."""
    loop, cfg, wt = ctx["loop"], ctx["cfg"], ctx["wt"]
    lid = loop["id"]
    keep = [k.strip() for k in cfg["loop.setup_keep"].split(",") if k.strip()]
    steps.step_git(wt, "clean", "-ffdxq", *[x for k in keep for x in ("-e", k)])
    n = _cli_temp(wt)
    caches = (os.path.join(dirs_mod.loop_hidden(lid), ".tmp"), dirs_mod.loop_unit_paths(lid, rnd["seq"])[2])
    for p in caches:
        shutil.rmtree(p, ignore_errors=True)
    markers = loop_markers(lid)
    hits = scan_tree(wt, markers) + [p for d in caches for p in scan_tree(d, markers)]
    with core.locked():
        c.execute("UPDATE loops SET red_head=?, updated=? WHERE id=?", (head, core.now(), lid))
        core.event(c, loop["job"], f"L{lid}", "cleaned", f"u{rnd['seq']} red: worktree cleaned, {n} CLI temp "
                                                         "path(s) removed, cache emptied")
        c.commit()
    if hits:
        raise Refused(f"hidden-test markers remain after red's cleanup in {len(hits)} file(s): "
                      + ", ".join(hits[:10]) + " (T2)")


def _run_setup(ctx, path, cmd):
    """SETUP in the step sandbox (network allowed, PKG bound) in path; its exit code. The sandbox's TMPDIR
    (path/.ork-tmp) is removed from a loop worktree afterwards, so no commit or R7 check sees it."""
    os.makedirs(ctx["pkg"], exist_ok=True)
    tmp = os.path.join(path, ".ork-tmp")
    made = not os.path.exists(tmp)
    os.makedirs(tmp, exist_ok=True)
    try:
        return step_cmd(ctx, "setup", path, cmd)[1]
    finally:
        if made and path == ctx.get("wt"):
            shutil.rmtree(tmp, ignore_errors=True)


def setup_trial(c, ctx, trial):
    """SETUP in a trial when the loop has one: None, or the problem."""
    cmd = loop_setup(ctx["cfg"])
    if not cmd:
        return None
    rc = _run_setup(ctx, trial, cmd)
    return None if rc == 0 else f"SETUP failed in the trial worktree (exit {rc})"


def setup_due(c, loop):
    """True when phase red needs SETUP before its red round (§3): the loop has SETUP, the last round is not a red
    round (red's own steps re-run it) and no setup step passed since that round."""
    if loop["phase"] != "red" or not loop["attempt"] or not loop_setup(store.loop_cfg(c, loop)):
        return False
    rnd = c.execute("SELECT seq, role FROM loop_units WHERE loop=? AND kind='round' AND outcome IS NOT 'ended' ORDER BY"
                    " seq DESC LIMIT 1", (loop["id"],)).fetchone()
    if rnd and rnd["role"] == "red":
        return False
    return not any((collect.loop_json(store.loop_read(s["dir"], "out.json") or "") or {}).get("event") == "pass"
                   for s in c.execute("SELECT dir FROM loop_units WHERE loop=? AND kind='step' AND role='setup'"
                                      " AND outcome='ok' AND seq>?", (loop["id"], rnd["seq"] if rnd else 0)))


def rounds_setup_due(c, loop):
    """True when a loop with TDD off needs SETUP in its worktree before a round of ROUND_SETUP_PHASES (#627): it has
    SETUP, and since the last such setup step that passed a commit was recorded or a brief round, whose clean-up removes
    ignored folders, ran."""
    if loop["phase"] not in ROUND_SETUP_PHASES or not loop["attempt"]:
        return False
    cfg = store.loop_cfg(c, loop)
    baseline = c.execute("SELECT 1 FROM baseline WHERE loop=?", (loop["id"],)).fetchone() is not None
    if not loop_setup(cfg) or store.loop_tdd(cfg, baseline):
        return False
    marks = ",".join("?" * len(ROUND_SETUP_PHASES))
    last = c.execute(f"SELECT MAX(id) FROM loop_units WHERE loop=? AND kind='step' AND role='setup' AND phase IN ({marks})"
                     " AND outcome='ok'", (loop["id"], *ROUND_SETUP_PHASES)).fetchone()[0]
    if last is None:
        return True
    return bool(c.execute("SELECT 1 FROM loop_commits WHERE loop=? AND unit>? UNION ALL SELECT 1 FROM loop_units"
                          " WHERE loop=? AND kind='round' AND role='brief' AND id>?",
                          (loop["id"], last, loop["id"], last)).fetchone())


def _tidy(wt):
    """Remove what SETUP wrote beside ignored files, in a worktree that was clean before it ran. The tracked files come
    first, because a changed .gitignore must not decide what stays. Git cannot change or empty a folder without write
    permission, such as one of Go's module cache, so the owner gets all rights on every folder before."""
    start._unlock_folders(wt)
    steps.step_git(wt, "reset", "-q", "--hard")
    steps.step_git(wt, "clean", "-ffdq")


def _setup_for_rounds(c, ctx, cmd):
    """SETUP in the loop worktree for the rounds of a loop with TDD off (#627). A failing SETUP passes the step. With
    uncommitted work or a merge in progress SETUP does not run, so nothing of that is lost. Otherwise what SETUP wrote
    beside ignored files is removed (_tidy), also by the retry of a step that did not get so far."""
    u, wt = ctx["unit"], ctx["wt"]
    tampered = {"event": "git-tamper", "detail": f"{wt}/.git does not point to {ctx['common']}/worktrees/<name>"}
    if not worktree_pointer_ok(wt, ctx["common"]):
        return tampered
    mark = os.path.join(u["dir"], TIDY_FILE)
    uid = u["retry_of"]
    while uid:
        before = c.execute("SELECT dir, retry_of FROM loop_units WHERE id=?", (uid,)).fetchone()
        if store.loop_read(before["dir"], TIDY_FILE):
            _tidy(wt)
            break
        uid = before["retry_of"]
    if (steps.step_git(wt, "status", "--porcelain", "--untracked-files=normal").strip()
            or steps.step_git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).strip()):
        return {"event": "pass", "detail": "uncommitted work or a merge in the loop worktree: SETUP not run"}
    with open(mark, "w") as f:
        f.write("clean before SETUP\n")
    try:
        rc = _run_setup(ctx, wt, cmd)
        failed = f"SETUP failed in the loop worktree (exit {rc}); see {u['dir']}/c{ctx['k']}" if rc != 0 else None
    except Failed as e:
        failed = f"SETUP failed in the loop worktree: {e}"
    if not worktree_pointer_ok(wt, ctx["common"]):
        return tampered
    _tidy(wt)
    os.remove(mark)
    return {"event": "pass", "detail": failed or "SETUP ran in the loop worktree"}


def step_setup(c, ctx):
    """Design §3: SETUP in the loop worktree (UV_LINK_MODE=copy, network, PKG), before red and after red's
    cleanup when red changed a contract deps file. A failing SETUP fails the step (Failed, exit 1). In the phases
    of ROUND_SETUP_PHASES it runs for the rounds of a loop with TDD off (_setup_for_rounds)."""
    loop, u, wt = ctx["loop"], ctx["unit"], ctx["wt"]
    cmd = loop_setup(ctx["cfg"])
    if not cmd:
        return {"event": "pass", "detail": "the loop has no SETUP"}
    if u["phase"] in ROUND_SETUP_PHASES:
        return _setup_for_rounds(c, ctx, cmd)
    if start.held_round(c, u)["role"] == "red":
        base = core.get_attempt(c, loop["attempt"])["base_sha"]
        deps = {d["file"] for d in (collect.loop_contract(c, loop["id"]) or {}).get("deps", ())}
        names = steps.step_git(wt, "diff", "--name-only", "-z", f"{base}..{loop['red_head'] or base}")
        changed = set(names.split("\0"))
        if not deps & changed:
            return {"event": "pass", "detail": "red changed no contract deps file: SETUP not re-run"}
    rc = _run_setup(ctx, wt, cmd)
    if rc != 0:
        raise Failed(f"SETUP failed in the loop worktree (exit {rc}); see {ctx['unit']['dir']}/c{ctx['k']}")
    return {"event": "pass", "detail": "SETUP ran in the loop worktree"}


def _name(i, t):
    return f"tests[{i}] (hidden)" if t["hidden"] else f"tests[{i}] {t['id']}"


def _property_required(ctx):
    cfg = ctx["cfg"]
    mode = cfg["loop.property_tests"]
    if mode != "auto":
        return mode == "on"
    code = "import " + cfg["loop.property_lib"]
    return step_cmd(ctx, "proofs", ctx["wt"], f"python3 -c {shlex.quote(code)}")[1] == 0


def step_redcheck(c, ctx):
    """T3, T4, T10, T2 (hidden_ratio): every red test names a contract criterion; every criterion whose proof is
    not manual has a test, and the share of them with a hidden test is at least loop.hidden_ratio; every hidden
    test has its file in the hidden store; with property tests required (on, or auto with loop.property_lib
    importable) every generatable criterion has a property test; then every new test, visible and hidden, fails
    on the base: run_cmd in a trial at red_head (base + tests + deps, SETUP first) with the hidden files copied
    in. Otherwise red fails: Refused (exit 3), listing every problem. D22: an existing test, a visible test whose
    id the loop's baseline recorded as passing and whose file is a regular file tracked at the base and left
    unchanged by red, may cover a criterion that existing behaviour stays unchanged: it must pass on the base, in
    its own run over the existing tests' files only, and a criterion covered only by existing tests is left out
    of the T2 share and of T10. Every other test, and every hidden test, must fail on the base. A test that names
    a file-scope criterion (#279) is refused before any trial; the problem tells red to remove a visible one's
    test from its file, as red's commit is already at red_head and verify runs the whole suite."""
    loop, u = ctx["loop"], ctx["unit"]
    lid = loop["id"]
    red = verify._structured(start.held_round(c, u))
    tests = red.get("tests") or []
    crit = {k["id"]: k for k in (collect.loop_contract(c, lid) or {}).get("criteria", ())}
    known, passing, old = mutation._existing(c, ctx, tests)
    problems = [f"{_name(i, t)} names {t['criterion']}, not a contract criterion" for i, t in enumerate(tests)
                if t["criterion"] not in crit]
    problems += [f"{_name(i, t)} names {t['criterion']}, a file-scope criterion ork checks itself; write no test "
                 f"for it" + ("" if t["hidden"] else f": remove it from {t['path']} with Edit or Write")
                 + " and leave it out of tests[] (#279)"
                 for i, t in enumerate(tests) if crit.get(t["criterion"], {}).get("scope")]
    problems += [f"{_name(i, t)} is an existing test; a hidden test must be new (T3)" for i, t in enumerate(tests)
                 if t["hidden"] and t["id"] in known]
    need = [k for k, v in crit.items() if v["proof"] != "manual"]
    problems += [f"{k} has no test and its proof is not manual (T4)" for k in need
                 if not any(t["criterion"] == k for t in tests)]
    kept = [k for k in need if any(t["criterion"] == k for t in tests)
            and all(i in old for i, t in enumerate(tests) if t["criterion"] == k)]
    share = [k for k in need if k not in kept]
    ratio = float(ctx["cfg"]["loop.hidden_ratio"])
    covered = {t["criterion"] for t in tests if t["hidden"]} & set(share)
    if share and len(covered) / len(share) < ratio:
        problems.append(f"hidden tests cover {len(covered)} of {len(share)} criteria, below loop.hidden_ratio "
                        f"{ratio:g} (T2)")
    rows = {r["path"] for r in c.execute("SELECT path FROM hidden WHERE loop=?", (lid,))}
    problems += [f"{_name(i, t)} has no file in the hidden dir (T2)" for i, t in enumerate(tests)
                 if t["hidden"] and hidden_rel(lid, t["path"]) not in rows]
    if [k for k in share if crit[k]["generatable"]] and _property_required(ctx):
        problems += [f"{k} is generatable and has no property test (T10)" for k in share if crit[k]["generatable"]
                     and not any(t["criterion"] == k and t["kind"] == "property" and i not in old
                                 for i, t in enumerate(tests))]
    if problems:
        raise Refused("red fails the redcheck: " + "; ".join(problems))
    new_paths = list(dict.fromkeys(hidden_rel(lid, t["path"]) if t["hidden"] else t["path"]
                                   for i, t in enumerate(tests) if i not in old))
    old_paths = list(dict.fromkeys(posixpath.normpath(tests[i]["path"]) for i in sorted(old)))
    junit_dir = os.path.join(u["dir"], "junit")
    runs = {}
    rcs = {}
    with verify.trial(core.get_job(c, loop["job"])["repo"], lid, loop["red_head"]) as t:
        err = setup_trial(c, ctx, t)
        if err:
            raise Failed(err)
        mutation._copy_hidden(lid, rows, t)
        for name, paths in (("redcheck", new_paths), ("existing", old_paths)):
            if not paths:
                continue
            junit = os.path.join(junit_dir, name + ".xml")
            if os.path.exists(junit):
                os.remove(junit)
            cmd = red["run_cmd"].replace("{paths}", shlex.join(paths)).replace("{junit}", shlex.quote(junit))
            rcs[name] = step_cmd(ctx, "hidden", t, cmd, junit_dir)[1]
            runs[name] = junit
    reports = {}
    for name, junit in runs.items():
        try:
            with open(junit) as f:
                reports[name] = parse_junit(f.read())
        except (OSError, ValueError, SyntaxError) as e:
            raise Refused(f"red fails the redcheck: run_cmd gave no JUnit report on the base (exit {rcs[name]}; "
                          f"{type(e).__name__})")
    for i, t in enumerate(tests):
        o = reports["existing" if i in old else "redcheck"].get(t["id"])
        if o is None:
            problems.append(f"{_name(i, t)} is not in the report on the base (T3)")
        elif i in old:
            if o != "passed":
                problems.append(f"{_name(i, t)} is an existing test and is {o} on the base, not passed (T3)")
        elif o not in ("failed", "error"):
            suffix = ("; an existing test counts only while its file is unchanged since the base"
                      if not t["hidden"] and t["id"] in passing else "")
            problems.append(f"{_name(i, t)} is {o} on the base, not failing (T3){suffix}")
    if problems:
        raise Refused("red fails the redcheck: " + "; ".join(problems))
    detail = f"{len(tests)} new test(s) fail on the base; {len(need)} criteria covered"
    if old:
        detail = (f"{len(tests) - len(old)} new test(s) fail on the base; {len(old)} existing test(s) pass on the "
                  f"base; {len(need)} criteria covered")
        if kept:
            detail += f"; covered by existing tests only: {', '.join(kept)}"
    return {"event": "pass", "detail": detail}
