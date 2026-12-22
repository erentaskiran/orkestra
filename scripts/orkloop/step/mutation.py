"""Hidden runs, mutation score, canaries, leak filter."""
import hashlib
import json
import os
import posixpath
import re
import secrets
import shlex
import shutil

from . import redphase, steps, verify
from ..loop import store
from ..round import dirs as dirs_mod
from ..state import core
from ..guards.guards import find_markers, parse_junit, strip_checklist_item5


HIDDEN_FILE = "hidden.json"
ENV_DIRS = (".venv", "node_modules", "target")
LEAK_INVALID = ("review", "acceptance", "judge")
TAMPERED = "tampered (T7): "
CANARY_TEMPLATES = ("pytest", "unittest")
_SCORE = re.compile(r"(?im)^[ \t]*mutation score[ \t]*[:=][ \t]*([0-9]+(?:\.[0-9]+)?)[ \t]*(%?)[ \t]*$")
_KILLED = (re.compile(r"(?i)\bkilled[ \t]*:?[ \t]*([0-9]+)[ \t]*(?:of|/|out of)[ \t]*([0-9]+)\b"),
           re.compile(r"(?i)\b([0-9]+)[ \t]*(?:of|/|out of)[ \t]*([0-9]+)[ \t]+(?:mutants?[ \t]+)?killed\b"))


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
        if p in tracked and p not in changed and posixpath.basename(p) not in redphase.GENERIC_NAMES:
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
                          else (redphase._sha(p) or "").encode()) + b"\0")
    return h.hexdigest()


def canary_dir(cfg, lid, tests):
    """Where verify's runs write their canary pair, so a suite restricted to the test dir collects it (T7): the
    directory of the first red test that has one (visible tests first, then hidden ones at their place in the
    trial), else the directory of the first `<dir>/**` glob of loop.test_globs, else the trial root."""
    for t in sorted(tests, key=lambda t: bool(t["hidden"])):
        d = posixpath.dirname((redphase.hidden_rel(lid, t["path"]) if t["hidden"] else t["path"]) or "")
        if d:
            return d
    for g in verify._globs(cfg["loop.test_globs"]):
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
    root = dirs_mod.loop_hidden(lid)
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
    root = dirs_mod.loop_hidden(lid)
    changed = [r for r in rows if redphase._sha(os.path.join(root, r["path"])) != r["sha"]]
    if changed:
        return [TAMPERED + f"{len(changed)} hidden test file(s) changed since red"]
    tests = [t for t in red.get("tests") or () if t["hidden"]]
    paths = [r["path"] for r in rows if json.loads(r["test_ids"])]
    junit_dir = os.path.join(u["dir"], "junit")
    junit = os.path.join(junit_dir, "hidden.xml")
    if os.path.exists(junit):
        os.remove(junit)
    with verify.trial(repo, lid, head, "h") as t:
        err = redphase.setup_trial(c, ctx, t)
        if err:
            return [err]
        _copy_hidden(lid, [r["path"] for r in rows], t)
        can = canaries(ctx["cfg"], t, canary_dir(ctx["cfg"], lid, red.get("tests") or ()))
        cmd = red["run_cmd"].replace("{paths}", shlex.join(paths + ([can["path"]] if can else [])))
        rc = redphase.step_cmd(ctx, "hidden", t, cmd.replace("{junit}", shlex.quote(junit)), junit_dir)[1]
    try:
        with open(junit) as f:
            report = parse_junit(f.read())
    except (OSError, ValueError, SyntaxError) as e:
        return [f"the hidden run gave no JUnit report (exit {rc}; {type(e).__name__})"]
    report, bad = canary_check(report, can)
    per = [{"id": t["id"], "criterion": t["criterion"], "outcome": report.get(t["id"], "missing")} for t in tests]
    verify._write_json(os.path.join(u["dir"], HIDDEN_FILE), per)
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
    with verify.trial(repo, lid, head, "m") as t:
        err = redphase.setup_trial(c, ctx, t)
        if err:
            return [err]
        k, rc = redphase.step_cmd(ctx, "mutation", t, "exec 2>&1\n" + cmd)
    Dk = os.path.join(ctx["unit"]["dir"], f"c{k}")
    try:
        score = mutation_score(store.loop_read(Dk, "out.json") or "", regex)
    except ValueError as e:
        return [f"{e} (T8)"]
    if score is None:
        return [f"loop.mutation.cmd printed no mutation score (exit {rc}): it must print a line `mutation score: "
                "<fraction>` or `mutation score: <x>%`, or `killed <n> of <total>` (T8)"
                + ("" if regex is None else ", or a line loop.mutation.score_regex matches")]
    want = float(cfg["loop.mutation.min_score"])
    return [] if score >= want else [f"mutation score {score:g} is below loop.mutation.min_score {want:g} (T8)"]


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
        markers = redphase.loop_marker_set(redphase.hidden_files(loop["id"]), [t.get("id") for t in res.get("tests") or ()
                                                             if isinstance(t, dict) and t.get("hidden")])
    else:
        markers = redphase.loop_markers(loop["id"])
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
