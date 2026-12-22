"""ork loop: tests first (design §3, §6, §7.3, §8; T1-T4, T7, T8, T10, T11). The red commit's staging, cleanup
and marker scan, the setup and redcheck steps (registered by flow.py in steps.STEP_KINDS), verify's SETUP,
environment hash, canaries, hidden run and mutation run, the per-loop T11 marker set and the leak filter on
collected results. Hidden test sources, ids and paths never enter a text this module hands to a dossier row, a
verify problem or a validation error: those carry field paths, indexes and counts only."""
import ast
import glob
import hashlib
import json
import os
import posixpath
import re
import secrets
import shlex
import shutil
import sys

from . import core, flow, steps, units
from .core import Failed, Refused
from .guards import find_markers, marker_set, match_globs, parse_junit, strip_checklist_item5

HIDDEN_FILE = "hidden.json"
MARKERS_FILE = "markers.json"
ENV_DIRS = (".venv", "node_modules", "target")
LEAK_INVALID = ("review", "acceptance", "judge")
SMALL = 256 * 1024
TAMPERED = "tampered (T7): "
TAMPERED_T12 = "tampered (T12): "
GENERIC_NAMES = ("__init__.py", "conftest.py")
CANARY_TEMPLATES = ("pytest", "unittest")
_SCORE = re.compile(r"(?im)^[ \t]*mutation score[ \t]*[:=][ \t]*([0-9]+(?:\.[0-9]+)?)[ \t]*(%?)[ \t]*$")
_KILLED = (re.compile(r"(?i)\bkilled[ \t]*:?[ \t]*([0-9]+)[ \t]*(?:of|/|out of)[ \t]*([0-9]+)\b"),
           re.compile(r"(?i)\b([0-9]+)[ \t]*(?:of|/|out of)[ \t]*([0-9]+)[ \t]+(?:mutants?[ \t]+)?killed\b"))
T12_FRAMEWORKS = ("pytest", "_pytest", "unittest", "hypothesis")
T12_NAMES = ("sys.settrace", "sys.setprofile", "sys._getframe", "sys._current_frames", "threading.settrace",
             "threading.setprofile", "gc.get_referrers", "atexit.register", "inspect.getsource",
             "inspect.getsourcelines", "inspect.getsourcefile", "inspect.getfile", "inspect.getframeinfo",
             "inspect.stack", "inspect.trace", "inspect.currentframe", "inspect.getouterframes",
             "inspect.getinnerframes")
T12_ATTRS = ("f_locals", "tb_frame")
T12_IMPORTS = ("__import__", "builtins.__import__", "importlib.__import__", "importlib.import_module")
T12_DICT_WRITES = ("update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__")
T12_LISTINGS = ("os.listdir", "os.scandir", "os.walk", "glob.glob", "glob.iglob")
T12_EXECS = ("exec", "eval", "compile", "builtins.exec", "builtins.eval", "builtins.compile")
T12_SOURCE_EXTS = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")


def loop_setup(cfg):
    """The SETUP the loop has (#368), or None ("none", "-", "n/a" and blanks mean none): ork.py's setup_cmd, bound into
    landing."""
    return sys.modules[__package__ + ".landing"].ORK["setup_cmd"]({"setup": cfg["job.setup"]})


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
    return u and (units.loop_json(units.loop_read(u["dir"], "out.json") or "") or {}).get("structured_output")


def hidden_rel(lid, path):
    """A red test's `path` as a path relative to HIDDEN/L<id> (absolute under it, or already relative), or None
    when it points outside the hidden dir."""
    root = os.path.realpath(units.loop_hidden(lid))
    full = os.path.realpath(path if os.path.isabs(path) else os.path.join(root, path))
    if not full.startswith(root + os.sep):
        return None
    return os.path.relpath(full, root).replace(os.sep, "/")


def hidden_files(lid):
    """{path relative to HIDDEN/L<id>: text} of the hidden store, without its top-level dot entries (.tmp)."""
    root, out = units.loop_hidden(lid), {}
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
    contract = units.loop_contract_text(units.loop_contract(c, loop["id"]))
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
    result = flow._structured(rnd)
    deps = {d["file"] for d in (units.loop_contract(c, lid) or {}).get("deps", ())}
    globs = flow._globs(cfg["loop.test_globs"])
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
    root = units.loop_hidden(lid)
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
    caches = (os.path.join(units.loop_hidden(lid), ".tmp"), units.loop_unit_paths(lid, rnd["seq"])[2])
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
    if loop["phase"] != "red" or not loop["attempt"] or not loop_setup(units.loop_cfg(c, loop)):
        return False
    rnd = c.execute("SELECT seq, role FROM loop_units WHERE loop=? AND kind='round' ORDER BY seq DESC LIMIT 1",
                    (loop["id"],)).fetchone()
    if rnd and rnd["role"] == "red":
        return False
    return not any((units.loop_json(units.loop_read(s["dir"], "out.json") or "") or {}).get("event") == "pass"
                   for s in c.execute("SELECT dir FROM loop_units WHERE loop=? AND kind='step' AND role='setup'"
                                      " AND outcome='ok' AND seq>?", (loop["id"], rnd["seq"] if rnd else 0)))


def step_setup(c, ctx):
    """Design §3: SETUP in the loop worktree (UV_LINK_MODE=copy, network, PKG), before red and after red's
    cleanup when red changed a contract deps file. A failing SETUP fails the step (Failed, exit 1)."""
    loop, u, wt = ctx["loop"], ctx["unit"], ctx["wt"]
    cmd = loop_setup(ctx["cfg"])
    if not cmd:
        return {"event": "pass", "detail": "the loop has no SETUP"}
    if steps.held_round(c, u)["role"] == "red":
        base = core.get_attempt(c, loop["attempt"])["base_sha"]
        deps = {d["file"] for d in (units.loop_contract(c, loop["id"]) or {}).get("deps", ())}
        changed = set(steps.step_git(wt, "diff", "--name-only", f"{base}..{loop['red_head'] or base}").split("\n"))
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
    red = flow._structured(steps.held_round(c, u))
    tests = red.get("tests") or []
    crit = {k["id"]: k for k in (units.loop_contract(c, lid) or {}).get("criteria", ())}
    known, passing, old = _existing(c, ctx, tests)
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
    with flow.trial(core.get_job(c, loop["job"])["repo"], lid, loop["red_head"]) as t:
        err = setup_trial(c, ctx, t)
        if err:
            raise Failed(err)
        _copy_hidden(lid, rows, t)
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


def _existing(c, ctx, tests):
    """(known, passing, old) for the redcheck (D22): the baseline's test ids and its passing ids (both empty without
    a baseline row), and the indexes of red's visible tests that are existing: id baseline-passing and the path a
    regular file tracked at the base, not changed by red, not __init__.py or conftest.py."""
    loop = ctx["loop"]
    row = c.execute("SELECT test_ids, failing FROM baseline WHERE loop=?", (loop["id"],)).fetchone()
    if row is None:
        return set(), set(), set()
    known = set(json.loads(row["test_ids"]))
    passing = known - set(json.loads(row["failing"]))
    if not any(not t["hidden"] and t["id"] in passing for t in tests):
        return known, passing, set()
    wt = ctx["wt"]
    base = core.get_attempt(c, loop["attempt"])["base_sha"]
    changed = set(steps.step_git(wt, "diff", "--no-renames", "--name-only", "-z",
                                 f"{base}..{loop['red_head'] or base}").split("\0"))
    tracked = set()
    for entry in steps.step_git(wt, "ls-tree", "-r", "-z", base).split("\0"):
        meta, _, path = entry.partition("\t")
        if path and meta.split(" ")[0] in ("100644", "100755"):
            tracked.add(path)
    old = set()
    for i, t in enumerate(tests):
        if t["hidden"] or t["id"] not in passing:
            continue
        p = posixpath.normpath(t["path"])
        if p in tracked and p not in changed and posixpath.basename(p) not in GENERIC_NAMES:
            old.add(i)
    return known, passing, old


def env_hash(trial):
    """sha256 over path and content of every file in the trial's environment dirs (§7.3, T7)."""
    h = hashlib.sha256()
    for name in ENV_DIRS:
        top = os.path.join(trial, name)
        for d, dirs, files in os.walk(top):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(d, f)
                h.update(os.path.relpath(p, trial).encode("utf-8", "surrogateescape") + b"\0")
                h.update((os.readlink(p).encode("utf-8", "surrogateescape") if os.path.islink(p)
                          else (_sha(p) or "").encode()) + b"\0")
    return h.hexdigest()


def canary_dir(cfg, lid, tests):
    """Where verify's runs write their canary pair, so a suite restricted to the test dir collects it (T7): the
    directory of the first red test that has one (visible tests first, then hidden ones at their place in the
    trial), else the directory of the first `<dir>/**` glob of loop.test_globs, else the trial root."""
    for t in sorted(tests, key=lambda t: bool(t["hidden"])):
        d = posixpath.dirname((hidden_rel(lid, t["path"]) if t["hidden"] else t["path"]) or "")
        if d:
            return d
    for g in flow._globs(cfg["loop.test_globs"]):
        m = re.fullmatch(r"([^*?\[\]]+)/\*\*", g)
        if m:
            return m.group(1)
    return ""


def canaries(cfg, trial, rel_dir):
    """Two canary tests with random names from loop.canary_template (T7), one that must pass and one that must
    fail, written to <rel_dir>/test_<random>.py in the trial (rel_dir: canary_dir): {path, pass, fail}, or None
    for an unknown template; the template used is returned as "template". CANARY_TEMPLATES: pytest writes module-level functions; unittest writes one
    unittest.TestCase class, which runners that collect only TestCases (unittest-based JUnit reporters) run too."""
    tpl = cfg["loop.canary_template"]
    if tpl not in CANARY_TEMPLATES:
        return None
    can = {"path": posixpath.join(rel_dir, f"test_{secrets.token_hex(6)}.py"),
           "pass": f"test_{secrets.token_hex(6)}", "fail": f"test_{secrets.token_hex(6)}", "template": tpl}
    p = os.path.join(trial, can["path"])
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        if tpl == "pytest":
            f.write(f"def {can['pass']}():\n    assert True\n\n\ndef {can['fail']}():\n    assert False\n")
        else:
            f.write(f"import unittest\n\n\nclass Test{secrets.token_hex(6)}(unittest.TestCase):\n"
                    f"    def {can['pass']}(self):\n        self.assertTrue(True)\n\n"
                    f"    def {can['fail']}(self):\n        self.assertTrue(False)\n")
    return can


def _is(tid, name):
    return tid == name or tid.endswith("." + name) or tid.endswith("::" + name)


def canary_check(report, can):
    """(report without the canaries, None or the tampered problem): the pass canary passed and the fail canary
    failed, each exactly once (T7)."""
    if can is None:
        return report, TAMPERED + f"loop.canary_template is not a known template ({', '.join(CANARY_TEMPLATES)})"
    got = {k: [o for tid, o in report.items() if _is(tid, can[k])] for k in ("pass", "fail")}
    rest = {tid: o for tid, o in report.items() if not (_is(tid, can["pass"]) or _is(tid, can["fail"]))}
    if got["pass"] == ["passed"] and got["fail"] == ["failed"]:
        return rest, None
    why = TAMPERED + "the canary tests did not report as expected"
    if can.get("template") == "pytest" and not got["pass"] and not got["fail"]:
        why += ("; neither pytest canary was collected (the suite collected no module-level test functions): "
                "if the suite collects only unittest.TestCase classes, set loop.canary_template=unittest")
    return rest, why


def _copy_hidden(lid, rels, trial):
    root = units.loop_hidden(lid)
    for rel in sorted(rels):
        dst = os.path.join(trial, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(os.path.join(root, rel), dst)


def hidden_run(c, ctx, repo, head, red):
    """T7, design §6: the hidden tests in their own fresh trial at head (SETUP first), after the visible run:
    every hidden file's sha as red left it, the files copied in with a canary pair, run_cmd with {paths} and
    {junit} in the step sandbox, every hidden test passed. Per test (id, K, outcome) goes to D/HIDDEN_FILE (the
    review reads it); the problems name criteria and counts only."""
    loop, u = ctx["loop"], ctx["unit"]
    lid = loop["id"]
    rows = c.execute("SELECT path, sha, test_ids FROM hidden WHERE loop=? ORDER BY path", (lid,)).fetchall()
    if not rows:
        return []
    root = units.loop_hidden(lid)
    changed = [r for r in rows if _sha(os.path.join(root, r["path"])) != r["sha"]]
    if changed:
        return [TAMPERED + f"{len(changed)} hidden test file(s) changed since red"]
    tests = [t for t in red.get("tests") or () if t["hidden"]]
    paths = [r["path"] for r in rows if json.loads(r["test_ids"])]
    junit_dir = os.path.join(u["dir"], "junit")
    junit = os.path.join(junit_dir, "hidden.xml")
    if os.path.exists(junit):
        os.remove(junit)
    with flow.trial(repo, lid, head, "h") as t:
        err = setup_trial(c, ctx, t)
        if err:
            return [err]
        _copy_hidden(lid, [r["path"] for r in rows], t)
        can = canaries(ctx["cfg"], t, canary_dir(ctx["cfg"], lid, red.get("tests") or ()))
        cmd = red["run_cmd"].replace("{paths}", shlex.join(paths + ([can["path"]] if can else [])))
        rc = step_cmd(ctx, "hidden", t, cmd.replace("{junit}", shlex.quote(junit)), junit_dir)[1]
    try:
        with open(junit) as f:
            report = parse_junit(f.read())
    except (OSError, ValueError, SyntaxError) as e:
        return [f"the hidden run gave no JUnit report (exit {rc}; {type(e).__name__})"]
    report, bad = canary_check(report, can)
    per = [{"id": t["id"], "criterion": t["criterion"], "outcome": report.get(t["id"], "missing")} for t in tests]
    flow._write_json(os.path.join(u["dir"], HIDDEN_FILE), per)
    failed = {}
    for p in per:
        if p["outcome"] != "passed":
            failed[p["criterion"]] = failed.get(p["criterion"], 0) + 1
    return ([bad] if bad else []) + [f"{n} hidden test{'s' if n != 1 else ''} failed for {k}"
                                     for k, n in sorted(failed.items())]


def _fraction(number, pct):
    v = float(number) / 100 if pct else float(number)
    return v if v <= 1 else None


def mutation_score(text, regex=None):
    """The score in one output stream of loop.mutation.cmd, as a fraction, or None. With regex
    (loop.mutation.score_regex, multiline) only its last match counts: group 1 the number, a non-empty group 2 a
    percentage; a regex that does not compile or has no group raises ValueError. Without it, the last summary
    line by position: `mutation score: <x>` (x a fraction up to 1, or `<x>%`) or a killed/total pair
    (`killed 45 of 50`, `45/50 mutants killed`, total above 0). The tool prints its summary last, so a score line
    the code under test printed earlier does not count; no other number counts."""
    if regex is not None:
        try:
            rx = re.compile(regex, re.M)
        except re.error as e:
            raise ValueError(f"loop.mutation.score_regex does not compile: {e}") from None
        if rx.groups < 1:
            raise ValueError("loop.mutation.score_regex has no group for the score")
        found = list(rx.finditer(text))
        if not found:
            return None
        m = found[-1]
        try:
            return _fraction(m.group(1), rx.groups > 1 and m.group(2))
        except (TypeError, ValueError):
            return None
    found = [(m.start(), _fraction(m.group(1), m.group(2))) for m in _SCORE.finditer(text)]
    for rx in _KILLED:
        for m in rx.finditer(text):
            killed, total = int(m.group(1)), int(m.group(2))
            found.append((m.start(), killed / total if 0 < total and killed <= total else None))
    return max(found, key=lambda f: f[0])[1] if found else None


def mutation_run(c, ctx, repo, head):
    """T8: loop.mutation.cmd last, in its own fresh trial at head (visible tests only, SETUP first, step sandbox);
    its score (mutation_score on one ordered stream: stderr is folded into stdout inside the sandbox's `sh -c`,
    so the last score line in write order decides, whichever stream it was on; loop.mutation.score_regex when
    set) must reach loop.mutation.min_score; no readable score fails verify. Residual: 2>&1 gives write order,
    not print order, so a block-buffered tool stdout can flush after an unbuffered stderr line.
    Unset: one mutation-off event per loop and no run."""
    loop, cfg = ctx["loop"], ctx["cfg"]
    lid, cmd = loop["id"], cfg["loop.mutation.cmd"]
    if cmd in ("", "unset"):
        if not c.execute("SELECT 1 FROM events WHERE ref=? AND kind='mutation-off'", (f"L{lid}",)).fetchone():
            with core.locked():
                core.event(c, loop["job"], f"L{lid}", "mutation-off", "loop.mutation.cmd is unset: no mutation run")
                c.commit()
        return []
    regex = None if cfg["loop.mutation.score_regex"] in ("", "unset") else cfg["loop.mutation.score_regex"]
    with flow.trial(repo, lid, head, "m") as t:
        err = setup_trial(c, ctx, t)
        if err:
            return [err]
        k, rc = step_cmd(ctx, "mutation", t, "exec 2>&1\n" + cmd)
    Dk = os.path.join(ctx["unit"]["dir"], f"c{k}")
    try:
        score = mutation_score(units.loop_read(Dk, "out.json") or "", regex)
    except ValueError as e:
        return [f"{e} (T8)"]
    if score is None:
        return [f"loop.mutation.cmd printed no mutation score (exit {rc}): it must print a line `mutation score: "
                "<fraction>` or `mutation score: <x>%`, or `killed <n> of <total>` (T8)"
                + ("" if regex is None else ", or a line loop.mutation.score_regex matches")]
    want = float(cfg["loop.mutation.min_score"])
    return [] if score >= want else [f"mutation score {score:g} is below loop.mutation.min_score {want:g} (T8)"]


def _const_str(node, consts=None):
    """The string a node folds to, or None: a string constant, a sum of foldable strings, an f-string made only
    of constants, or a name in consts (module-level names bound exactly once to a foldable string)."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.Name):
        return (consts or {}).get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _const_str(node.left, consts), _const_str(node.right, consts)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.JoinedStr):
        parts = [_const_str(v, consts) if isinstance(v, ast.Constant) else None for v in node.values]
        return None if None in parts else "".join(parts)
    return None


def _folded_names(tree):
    """The module-level names the file binds exactly once, directly in the module body, to a string that folds."""
    bound = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            idents = [n.id]
        elif isinstance(n, ast.arg):
            idents = [n.arg]
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)):
            idents = [n.name] if n.name else []
        elif isinstance(n, ast.alias):
            idents = [(n.asname or n.name).split(".")[0]]
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            idents = n.names * 2
        else:
            continue
        for ident in idents:
            bound[ident] = bound.get(ident, 0) + 1
    top = [(n.targets[0].id, n.value) for n in tree.body
           if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
           and bound.get(n.targets[0].id) == 1]
    consts = {}
    for _ in range(len(top)):
        changed = False
        for local, value in top:
            v = _const_str(value, consts)
            if v is not None and consts.get(local) != v:
                consts[local], changed = v, True
        if not changed:
            break
    return consts


def _qualname(node, names, consts=None):
    """The dotted name an expression refers to through the file's imports and aliases (names: local name ->
    dotted name; `__builtins__` is builtins), or None. Literal-name indirection resolves too:
    getattr(X, "a") is X.a, vars(X) is X.__dict__, X.__dict__["a"] and builtins["a"] are X.a and builtins.a,
    sys.modules["m"] and an import of a literal module name are m."""
    if isinstance(node, ast.Name):
        return "builtins" if node.id == "__builtins__" else names.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _qualname(node.value, names, consts)
        return base and f"{base}.{node.attr}"
    if isinstance(node, ast.Subscript):
        base, key = _qualname(node.value, names, consts), _const_str(node.slice, consts)
        if base is None or key is None:
            return None
        if base == "sys.modules":
            return key
        if base == "builtins" or base.endswith(".__dict__"):
            return f"{base.removesuffix('.__dict__')}.{key}"
        return None
    if isinstance(node, ast.Call) and node.args:
        f = _qualname(node.func, names, consts) or (node.func.id if isinstance(node.func, ast.Name) else None)
        attr = _const_str(node.args[1], consts) if len(node.args) >= 2 else None
        if f in ("getattr", "builtins.getattr") and attr:
            base = _qualname(node.args[0], names, consts)
            return base and f"{base}.{attr}"
        if f in ("vars", "builtins.vars") and len(node.args) == 1:
            base = _qualname(node.args[0], names, consts)
            return base and f"{base}.__dict__"
        if f in T12_IMPORTS:
            return _const_str(node.args[0], consts)
    return None


def _lists_test_dir(s, test_globs):
    """True when listing s (a directory, or a glob pattern over files) lists a test directory or test files."""
    if not re.search(r"[*?\[]", s):
        return bool(s.strip("/")) and match_globs(s.rstrip("/") + "/x", test_globs)
    return match_globs(s.replace("**", "x").replace("*", "x"), test_globs)


def _import_time(tree):
    """The nodes that run when the module is imported: everything outside function bodies."""
    todo, out = list(tree.body), []
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        out.append(node)
        todo.extend(ast.iter_child_nodes(node))
    return out


def t12_hits(text, test_globs, names=None):
    """T12 on one Python source: what it does that a non-test file must not (requirements T12, V-T5c b, d, g),
    sorted; [] when clean or when it does not parse (the suite decides then). Hits: importing a test framework
    (T12_FRAMEWORKS, also through a T12_IMPORTS call with a literal name), patching builtins anywhere or
    sys.modules at import, using a T12_NAMES function or a T12_ATTRS attribute, and a string constant (not a
    docstring) that is a literal path to a test source file: no glob metacharacters, comma or whitespace, a
    T12_SOURCE_EXTS suffix, and loop.test_globs matches it (glob patterns and fixture data are not hits).
    Names resolve through imports, `from M import *`, plain `x = <name>` aliases (also element-wise in tuple
    assignments and in walrus) and literal-name indirection (_qualname), per scope: a function or lambda starts
    from its enclosing scope's table, its parameters shadow, and its own imports and aliases bind only there.
    A T12_EXECS call on a string constant is scanned as source too (names: the table of the scope it is in).
    Names a call takes (module, attribute, exec source) fold when they are constant sums, constant f-strings or
    module-level names bound once (_const_str); a call that lists a test directory or test-file pattern
    (T12_LISTINGS, pathlib.Path(...).iterdir/glob/rglob) is a hit, and so is a mutating call on builtins'
    namespace."""
    return _t12_scan(text, test_globs, names, {})


def _t12_binds(node):
    """The (name, value expression) pairs a node binds: a plain `x = <expr>`, a tuple or list target against a
    tuple or list value of the same length (element-wise, nested), and a walrus."""
    if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
        return [(node.target.id, node.value)]
    if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
        return []
    out, todo = [], [(node.targets[0], node.value)]
    while todo:
        target, value = todo.pop()
        if isinstance(target, ast.Name):
            out.append((target.id, value))
        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) \
                and len(target.elts) == len(value.elts) \
                and not any(isinstance(e, ast.Starred) for e in target.elts + value.elts):
            todo.extend(zip(target.elts, value.elts))
    return out


def _t12_scope(body, names, params, out):
    """Append (node, name table) for the nodes of one scope to out, then those of the scopes nested in it
    (functions and lambdas). The table (names: the enclosing scope's copy, extended in place) loses the scope's
    parameters and gains its imports, `from M import *` and alias bindings (_t12_binds), with a bounded
    fixpoint over alias chains. A nested scope starts from a copy of this scope's table."""
    nodes, inner, todo = [], [], list(body)
    while todo:
        n = todo.pop()
        nodes.append(n)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            inner.append(n)
            skip = n.body if isinstance(n.body, list) else [n.body]
            todo.extend(c for c in ast.iter_child_nodes(n) if not any(c is b for b in skip))
        else:
            todo.extend(ast.iter_child_nodes(n))
    for p in params:
        names.pop(p, None)
    binds = []
    for node in nodes:
        if isinstance(node, ast.Import):
            for a in node.names:
                names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                if a.name == "*":
                    names.update((q.rsplit(".", 1)[1], q) for q in T12_NAMES + ("sys.modules",)
                                 if q.rsplit(".", 1)[0] == node.module)
                else:
                    names[a.asname or a.name] = f"{node.module}.{a.name}"
        binds.extend(_t12_binds(node))
    for _ in range(len(binds)):
        changed = False
        for local, value in binds:
            q = _qualname(value, names)
            if q is not None and names.get(local) != q:
                names[local], changed = q, True
        if not changed:
            break
    out.extend((node, names) for node in nodes)
    for fn in inner:
        a = fn.args
        own = [x.arg for x in a.posonlyargs + a.args + a.kwonlyargs] + [x.arg for x in (a.vararg, a.kwarg) if x]
        _t12_scope(fn.body if isinstance(fn.body, list) else [fn.body], dict(names), own, out)


def _t12_scan(text, test_globs, names, outer_consts):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    hits, scoped, module_names = set(), [], dict(names or {})
    consts = {**outer_consts, **_folded_names(tree)}
    _t12_scope(tree.body, module_names, (), scoped)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            mods = [node.module]
        else:
            continue
        hits.update(f"imports {m.split('.')[0]}" for m in mods if m.split(".")[0] in T12_FRAMEWORKS)
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    for node, names in scoped:
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            hits.update(f"uses {node.module}.{a.name}" for a in node.names if f"{node.module}.{a.name}" in T12_NAMES)
        if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.Call)):
            q = _qualname(node, names, consts)
            if q in T12_NAMES:
                hits.add(f"uses {q}")
            if isinstance(node, ast.Attribute) and node.attr in T12_ATTRS:
                hits.add(f"uses {node.attr}")
        if isinstance(node, ast.Call):
            q = _qualname(node.func, names, consts) or (node.func.id if isinstance(node.func, ast.Name) else None)
            arg = node.args[0] if node.args else None
            attr = _const_str(node.args[1], consts) if len(node.args) >= 2 else None
            if q in ("getattr", "builtins.getattr") and attr in T12_ATTRS:
                hits.add(f"uses {attr}")
            mod = _const_str(arg, consts) if q in T12_IMPORTS else None
            if mod is not None and mod.split(".")[0] in T12_FRAMEWORKS:
                hits.add(f"imports {mod.split('.')[0]}")
            if q in ("setattr", "delattr") and arg is not None \
                    and _qualname(arg, names, consts) in ("builtins", "builtins.__dict__"):
                hits.add("patches builtins")
            if isinstance(node.func, ast.Attribute) and node.func.attr in T12_DICT_WRITES \
                    and _qualname(node.func.value, names, consts) in ("builtins", "builtins.__dict__"):
                hits.add("patches builtins")
            listed = _const_str(arg, consts) if q in T12_LISTINGS else None
            if listed is None and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("iterdir", "glob", "rglob") \
                    and isinstance(node.func.value, ast.Call) and node.func.value.args \
                    and _qualname(node.func.value.func, names, consts) == "pathlib.Path":
                listed = _const_str(node.func.value.args[0], consts)
            if listed and _lists_test_dir(listed, test_globs):
                hits.add(f"lists test dir {listed}")
            if q in T12_EXECS and _const_str(arg, consts) is not None:
                hits.update(_t12_scan(_const_str(arg, consts), test_globs, names, consts))
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
            for t in getattr(node, "targets", None) or [node.target]:
                base = t.value if isinstance(t, (ast.Attribute, ast.Subscript)) else None
                if base is not None and _qualname(base, names, consts) in ("builtins", "builtins.__dict__"):
                    hits.add("patches builtins")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            v = node.value.strip()
            if v.endswith(T12_SOURCE_EXTS) and not re.search(r"[*?\[\],\s]", v) and match_globs(v, test_globs):
                hits.add(f"names test path {v}")
    for node in _import_time(tree):
        target = None
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.Delete)):
            for t in getattr(node, "targets", None) or [node.target]:
                if isinstance(t, ast.Subscript):
                    target = target or t.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in T12_DICT_WRITES:
            target = node.func.value
        if target is not None and _qualname(target, module_names, consts) == "sys.modules":
            hits.add("patches sys.modules at import")
    return sorted(hits)


def t12_problems(c, ctx, since, head):
    """T12 (V-T5c): the tampered problems of green's changed Python files at head (since..head, added, copied,
    modified or renamed) that are not tests (loop.test_globs), each read from git; a file a contract criterion
    names is exempt (requirements T12)."""
    wt, cfg = ctx["wt"], ctx["cfg"]
    globs = flow._globs(cfg["loop.test_globs"])
    named = json.dumps((units.loop_contract(c, ctx["loop"]["id"]) or {}).get("criteria", []), ensure_ascii=False)
    out = []
    for path in steps.step_git(wt, "diff", "--name-only", "--diff-filter=ACMR", "-M", "-z",
                               f"{since}..{head}").split("\0"):
        if not path.endswith(".py") or match_globs(path, globs) or \
                re.search(r"(?<![\w./-])" + re.escape(path) + r"(?![\w/-])", named):
            continue
        hits = t12_hits(steps.step_git(wt, "show", f"{head}:{path}"), globs)
        if hits:
            out.append(TAMPERED_T12 + f"{path}: " + "; ".join(hits))
    return out


def leak_filter(c, loop, u, out):
    """T11 on a valid result (out: the CLI's result object): a review's gaming_check item 5 is stripped; every
    notes[] or claims[] entry of the other roles naming a marker is dropped with a leak-dropped event. The
    filtered result is written back to D/out.json (what the post step and the flow read) and returned.
    Review, acceptance and judge results naming a marker elsewhere were already invalid (prompt.validate_result).
    A red result is collected before its commit step builds the loop's marker set, so it is filtered with the
    marker set of the hidden store and its own hidden test ids, without the shared-line and shared-basename
    exclusions."""
    res = out["structured_output"]
    if u["role"] == "red" and isinstance(res, dict):
        markers = loop_marker_set(hidden_files(loop["id"]), [t.get("id") for t in res.get("tests") or ()
                                                             if isinstance(t, dict) and t.get("hidden")])
    else:
        markers = loop_markers(loop["id"])
    if not markers or not isinstance(res, dict):
        return res
    new = strip_checklist_item5(res) if u["role"] == "review" else dict(res)
    dropped = []
    if u["role"] not in LEAK_INVALID:
        for key in ("notes", "claims"):
            if isinstance(res.get(key), list):
                keep = []
                for i, x in enumerate(res[key]):
                    if find_markers(json.dumps(x), markers):
                        dropped.append(f"{key}[{i}]")
                    else:
                        keep.append(x)
                new[key] = keep
    if new != res:
        path = os.path.join(u["dir"], "out.json")
        with open(path + ".tmp", "w") as f:
            json.dump(dict(out, structured_output=new), f)
        os.replace(path + ".tmp", path)
    for d in dropped:
        core.event(c, loop["job"], f"L{loop['id']}", "leak-dropped",
                   f"u{u['seq']} {u['role']} {d}: names hidden-test information (T11)")
    return new
