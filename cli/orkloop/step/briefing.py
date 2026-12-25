"""The brief round's tests: which files ork commits, the clean-up, the brief that the runner stores, and the steps briefcheck and wrong.

The commit step calls stage before the commit and finish after it, also when a retry finds the commit made. The runner
holds the lock of ork, so it reads no git: finish leaves the brief in inputs.BRIEF_FILE in the folder of the round."""
import json
import os
import posixpath
import re
import shlex
import shutil

from . import failure, mutation, quick, redphase, start, steps, verify
from ..brief import lint, render
from ..guards import gaming, proof
from ..guards.guards import match_globs
from ..loop import store, systemd
from ..round import collect, inputs
from ..round.prompt import LEAST_WRONG
from ..state import briefs, core


RUNS = 2
MOST_COMMANDS = 3
RUN_SHARE = 12
SHORT_CHARS = 540
OUTPUT_LINES, OUTPUT_CHARS = 30, 5000
UNLOADED = re.compile(r"^(?:ERROR: .*\(unittest\.loader\._FailedTest\b.*|ERROR: setUp(?:Class|Module) \(.*|_{3,} ERROR collecting .*"
                      r"|!{3,} Interrupted: \d+ errors? during collection.*)$", re.M)
GO_UNBUILT = re.compile(r"^FAIL[ \t]+\S+[ \t]+\[(?:build|setup) failed\]$", re.M)
GO_FAILED = re.compile(r"^FAIL[ \t]+\S+[ \t]+\d[\d.]*s$", re.M)
GO_TEST_FAILED = re.compile(r"^[ \t]*--- FAIL: \S+ \(", re.M)
BROKEN_WORDS = re.compile(r"^.*(?:\b(?:Import|ModuleNotFound|Syntax|Indentation|Tab|Name|Reference|FileNotFound)Error\b|(?i:syntax error"
                          r"|no such file or directory|can't open file|cannot find (?:module|package)|command not found"
                          r"|no test target named|no module named|can't find '__main__' module|could not find or load main class"
                          r"|unable to access jarfile|npm (?:error|ERR!) missing script:|go: (?:go\.mod file not found|cannot find main module)"
                          r"|make: \*\*\* no (?:rule to make target|targets specified))).*$"
                          r"|^Could not find '.*'$|^error(?:\[\w+\])?:.*$", re.M)
EXIT_0 = {"passed": "passes on the base", "failed": "ends with exit 0 although a test failed, and verify judges by the exit code",
          "skipped": "only skips its tests", "no test": "runs no test"}
REFUSAL = """ork checked the brief and its test on the base and found what stands below. Repair all of it in this round, because a second
refusal parks the loop. Where a reason offers a line ALLOW: this round cannot write one, so change the test instead."""
OLD_BRIEF = """ork refused this brief of round u{seq} of this loop. Repair it instead of starting anew. The test files that ork committed
for it are in the worktree."""
UNANSWERED = ("the brief and its test are the same as before the findings in FINDINGS TO ADDRESS: change what they name, and answer "
              "a wrong finding by a limit or a hard case with its source")
MOST_WRONG, PATCH_CHARS = 6, 10000
RUN_DIRS = (".ork-tmp", ".pytest_cache")
UNSTEADY = re.compile(r"\b\d+(?:\.\d+)? ?(?:s|ms|secs?|seconds?)\b|\b\d+(?:\.\d+)?(?:us|µs|ns)\b|\bduration_ms:? [\d.]+"
                      r"|\b0x[0-9a-fA-F]{8,}\b")
WRONG_REFUSAL = """ork ran ACCEPT on the wrong solutions of this challenge, and they prove nothing about the test. Repair what stands below
and return the whole result again, because a second refusal parks the loop."""
UNREAD = ("no wrong solution changes what ACCEPT prints or its exit code: change code that the test runs, or report as a finding "
          "that the test does not say what it saw")


def _paths(wt, *args):
    return [p for p in steps.step_git(wt, *args).split("\0") if p]


def _base_files(wt, base, head):
    """The files of the commit where head left base: after a sync the base of the attempt is a newer one."""
    fork = steps.step_git(wt, "merge-base", base, head).strip()
    return set(_paths(wt, "ls-tree", "-r", "--name-only", "-z", fork))


def fixed_tests(c, wt, lid, base):
    """(sha of the newest brief commit of loop lid, its files that the base does not have), (None, []) without one."""
    row = c.execute("SELECT sha FROM loop_commits WHERE loop=? AND role='brief' ORDER BY rowid DESC LIMIT 1", (lid,)).fetchone()
    if row is None:
        return None, []
    old = _base_files(wt, base, row["sha"])
    return row["sha"], [p for p in _paths(wt, "ls-tree", "-r", "--name-only", "-z", row["sha"]) if p not in old]


def _entries(wt, sha):
    """{path: "mode type object"} of every file in commit sha."""
    return dict(reversed(entry.split("\t", 1)) for entry in _paths(wt, "ls-tree", "-r", "-z", sha))


def changed_fixed(c, wt, lid, base, head, paths=False):
    """The verify problems of the fixed tests of loop lid: each one that head does not hold as the newest brief commit has
    it, and each one whose name base has with another text or mode, whatever head holds. Whole trees are compared, so no
    path is read as a pattern and no rename hides a deletion. With paths, the paths instead of the problems."""
    sha, fixed = fixed_tests(c, wt, lid, base)
    if not fixed:
        return []
    want, on_base, now = (_entries(wt, commit) for commit in (sha, base, head))
    out = {}
    for path in fixed:
        if on_base.get(path, want[path]) != want[path]:
            out[path] = (f"the base {base} has another file with the name of the fixed test {path} (another text or file mode), and "
                         "only one of the two can stay: change nothing and return `question`")
        elif now.get(path) != want[path]:
            out[path] = (f"the fixed test {path} is not as the brief round committed it: it must have this name, the text that "
                         f"`git show {shlex.quote(f'{sha}:{path}')}` prints, and the file mode {want[path].split()[0]}, because the "
                         "mode counts too. When the test contradicts REQUEST, change nothing and return `question`")
    return list(out if paths else out.values())


def chosen(wt, names, base, cfg):
    """The paths of names that ork commits: regular files, not reached through a symlink, that match loop.test_globs and
    no protected glob, that the base does not have and that stand in the place of nothing the base has."""
    tests, protected = (verify._globs(cfg[k]) for k in ("loop.test_globs", "loop.protected_globs"))
    old, top = _base_files(wt, base, "HEAD"), os.path.realpath(wt)
    taken = old | {f[:i] for f in old for i, ch in enumerate(f) if ch == "/"}
    out = []
    for path in dict.fromkeys(posixpath.normpath(name) for name in names):
        full, parts = os.path.join(top, path), path.split("/")
        if (os.path.isfile(full) and os.path.realpath(full) == full and ".git" not in parts and path not in taken
                and not any("/".join(parts[:i]) in old for i in range(1, len(parts)))
                and match_globs(path, tests) and not match_globs(path, protected)):
            out.append(path)
    return out


def stage(c, ctx, rnd):
    """Stage the chosen tests of a done brief round and the end of each earlier one that its result no longer names;
    nothing for another status. What the round staged itself does not count."""
    loop, wt, result = ctx["loop"], ctx["wt"], verify._structured(rnd)
    steps.step_git(wt, "reset", "-q")
    if result["status"] != "done":
        return
    base = core.get_attempt(c, loop["attempt"])["base_sha"]
    new = chosen(wt, result["tests"], base, ctx["cfg"])
    gone = [p for p in fixed_tests(c, wt, loop["id"], base)[1] if p not in new]
    for paths, command in ((new, ("add", "-f")), (gone, ("rm", "-q", "--cached"))):
        if paths:
            steps.step_git(wt, "--literal-pathspecs", *command, "--", *paths)


def clean(wt, keep):
    """Bring the worktree back to HEAD. The tracked files come first, because a changed .gitignore must not decide what
    stays: only what a pattern of keep names and git ignores."""
    steps.step_git(wt, "reset", "-q", "--hard")
    steps.step_git(wt, "clean", "-ffdxq", *[x for k in keep for x in ("-e", k)])
    steps.step_git(wt, "clean", "-ffdq")


def finish(c, ctx, rnd, sha):
    """After the commit step recorded sha, the commit of brief round rnd or None: the clean-up, loops.red_head, and for a
    done round the brief for the runner (inputs.recorded)."""
    loop, wt, result = ctx["loop"], ctx["wt"], verify._structured(rnd)
    clean(wt, verify._globs(ctx["cfg"]["loop.setup_keep"]))
    redphase._cli_temp(wt)
    if sha:
        with core.locked():
            c.execute("UPDATE loops SET red_head=?, updated=? WHERE id=?", (sha, core.now(), loop["id"]))
            c.commit()
    if result["status"] != "done":
        return
    base = core.get_attempt(c, loop["attempt"])["base_sha"]
    title = c.execute("SELECT title FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()["title"]
    old = _base_files(wt, base, "HEAD")
    text = render.brief_text(result, title, fixed_tests(c, wt, loop["id"], base)[1],
                             lambda path: any(briefs.in_scope(p, [posixpath.normpath(path)]) for p in old))
    with open(os.path.join(rnd["dir"], inputs.BRIEF_FILE), "w") as f:
        json.dump({"text": text, "accept": result["accept"]}, f)


def _made(rnd):
    """The brief that finish left in the folder of round rnd, or None."""
    return collect.loop_json(store.loop_read(rnd["dir"], inputs.BRIEF_FILE) or "")


def _left_out(name, old, cfg):
    """Why the file that a result names as a test is not committed. The clean-up of the commit step has removed it, so its
    name decides, and what no rule on names explains was no regular file."""
    path, why = posixpath.normpath(name), []
    if path in old:
        why.append("the base has a file of that name, and a test needs a new one")
    why += [f"its path collides with {p} of the base, which is a file, a symlink or a submodule and no folder"
            for p in sorted(old) if path.startswith(p + "/")]
    if any(p.startswith(path + "/") for p in old):
        why.append(f"its path collides with the folder {path} of the base")
    if not match_globs(path, verify._globs(cfg["loop.test_globs"])):
        why.append(f"it matches no glob of loop.test_globs ({cfg['loop.test_globs']})")
    why += [f"it matches loop.protected_globs ({g})" for g in verify._globs(cfg["loop.protected_globs"]) if match_globs(path, [g])][:1]
    return (f"the result names the test {name}, but it is not committed: "
            + (" and ".join(why) or "it was no regular file (it was missing, a folder, a symlink or behind one)"))


def _commands(accept):
    """(the commands of ACCEPT as they are written, what is wrong with its form or None)."""
    parts, rest, cmds = lint.split_commands(accept), accept, []
    for i in range(0, len(parts), 2):
        found = re.match(r"\s*" + r"\s+".join(map(re.escape, parts[i].split())), rest)
        cmds.append(found.group().strip())
        rest = rest[found.end():].lstrip(" \t").removeprefix("".join(parts[i + 1:i + 2]))
    wrong = ["a line break" if sep == "\n" else f"`{sep}`" for sep in dict.fromkeys(parts[1::2]) if sep != "&&"]
    if not all(cmds):
        wrong.append("an empty command")
    if len(cmds) > MOST_COMMANDS:
        wrong.append(f"{len(cmds)} commands")
    return cmds, f"ACCEPT must be one to {MOST_COMMANDS} commands joined by `&&`, but it has {', '.join(wrong)}" if wrong else None


def _names(cmd, path):
    """Whether cmd names the test file path: by its path, its name without the ending, or its folder as a word of its own."""
    words = [posixpath.normpath(w.removesuffix("/...")) for toks in lint.command_tokens([cmd]) for w in toks]
    stem = re.escape(posixpath.splitext(posixpath.basename(path))[0])
    return (posixpath.dirname(path) or ".") in words or re.search(rf"(?<![\w-]){stem}(?![\w-])", cmd) is not None


def run_problem(rc, out, minutes):
    """(why a run of a command of ACCEPT on the base is no right failure or None, a warning or None). A right failure has an
    exit code other than 0 and shows a failed test. The lines of a runner count, not a word that a failed test may print."""
    text = proof.ANSI.sub("", out).replace("\r\n", "\n")
    if rc == 0:
        return EXIT_0[proof.result(0, text)], None
    if rc in (124, 137):
        return f"reaches the time limit of {minutes:g} min for one run", None
    if rc in (126, 127):
        return "cannot start: a wrong path or a missing program", None
    if verify.RAN_ZERO.search(text):
        return EXIT_0["no test"], None
    units, others = proof.unittest_summaries(text), proof.summaries_of_pytest(text) + proof.cargo_summaries(text)
    broken = UNLOADED.search(text) or not (units or others) and GO_UNBUILT.search(text)
    if broken:
        return f"does not load or build its test: {broken.group()}", None
    if any(ran and failed for ran, _, failed in units) or any(failed for _, _, failed in others) or GO_TEST_FAILED.search(text):
        return None, None
    return _without_failure(text, units + others + [s for s in proof.go_summaries(text) if not s[2]])


def _without_failure(text, summaries):
    """run_problem of an output in which no known runner shows a failed test."""
    if GO_FAILED.search(text) or any(ran for ran, _, _ in summaries):
        return "shows no failed test", None
    if summaries:
        return EXIT_0["skipped" if any(skipped for _, skipped, _ in summaries) else "no test"], None
    broken = BROKEN_WORDS.search(text)
    if broken:
        return (f"does not load its test, or fails in words that look so: {broken.group().strip()}\nCatch the error in the "
                "test and fail in its own words."), None
    return None, "prints no summary of a test runner that ork knows, so ork cannot tell whether a test failed"


def _output(ctx, k, rc):
    """What command k of the step printed. Failed when not the command but the sandbox did not work."""
    d = os.path.join(ctx["unit"]["dir"], f"c{k}")
    printed, errors = (store.loop_read(d, name) or "" for name in ("out.json", "err.log"))
    if rc is None or rc != 0 and not printed and errors.startswith("bwrap: "):
        raise core.Failed(f"the sandbox of ACCEPT did not work (exit {'-' if rc is None else rc}): "
                          f"{core.tail(errors, 3) or 'no output'}; see {d}")
    return printed + errors


def _for_one_run(cfg):
    """(the minutes of one run of ACCEPT, cfg with them as the time limit)."""
    minutes = max(0.02, float(cfg["loop.step_timeout_min"]) / RUN_SHARE)
    return minutes, dict(cfg, **{"loop.step_timeout_min": str(minutes)})


def _runs(ctx, trial, cmds, reasons, warnings):
    """Run each command of cmds alone, RUNS times, in the sandbox in which verify runs ACCEPT; the outputs of the last runs.
    What is wrong goes to reasons."""
    own, shown = ctx["cfg"], []
    minutes, ctx["cfg"] = _for_one_run(own)
    before = mutation.env_hash(trial)
    for cmd in cmds:
        for turn in range(1, RUNS + 1):
            k, rc = redphase.step_cmd(ctx, "suite", trial, cmd)
            out = _output(ctx, k, rc)
            why, warning = run_problem(rc, out, minutes)
            if why:
                first, _, more = why.partition("\n")
                excerpt = failure._middle_out(failure.failure_excerpt(out, tail_lines=OUTPUT_LINES)[1], OUTPUT_CHARS)
                reasons.append("\n".join(filter(None, (f"`{failure._clip(cmd, 120)}` {failure._clip(first, 200)}", more,
                                                       f"Run {turn} of {RUNS}, exit {rc}:\n$ {cmd}\n{excerpt}"))))
                break
        else:
            shown.append(f"$ {cmd}\n{out}")
            warnings += [f"`{cmd}` {warning}"] if warning else []
    ctx["cfg"] = own
    if mutation.env_hash(trial) != before:
        reasons.append("ACCEPT changes .venv, node_modules or target, and verify calls that tampered")
    return failure._middle_out("\n".join(shown), failure.LIMIT)


def _refusal(reasons, head=REFUSAL):
    """The text of a refusal, under head. The message of a park takes its last three lines and cuts them at 600 characters, so the first
    lines of all reasons stand there as one line, after two empty ones."""
    short = [r.splitlines()[0].rstrip(":") for r in reasons]
    if len("; ".join(short)) > SHORT_CHARS:
        short = [failure._clip(s, max(SHORT_CHARS // len(short) - 2, 20)) for s in short]
    return "\n".join([head, *(f"- {r}" for r in reasons), "", "", "; ".join(short)])


def _wrong_text(c, ctx, result, made, base, fixed):
    """(reasons, warnings) of what the text of the brief and the names of its tests show without a run."""
    loop, cfg, old = ctx["loop"], ctx["cfg"], _base_files(ctx["wt"], base, "HEAD")
    title = c.execute("SELECT title FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()["title"]
    cmds, malformed = _commands(made["accept"])
    out = [] if fixed else ["no test is committed, so ACCEPT did not run"]
    out += [_left_out(name, old, cfg) for name in result["tests"] if posixpath.normpath(name) not in fixed]
    out += [malformed] if malformed else []
    out += [f"ACCEPT does not run the test {p}: name its path, its name without the ending or its folder" for p in fixed
            if not any(_names(cmd, p) for cmd in cmds)]
    problems, warnings = lint.text_problems(
        made["text"], role="implement", title=title, accept=made["accept"], suite=cfg["job.suite"],
        step_path=cfg["loop.step_path"], protected=verify._globs(cfg["loop.protected_globs"]), tree=old,
        where=f"the base {base[:12]}")
    return out + problems, warnings


def _unanswered(c, ctx, made, base):
    """The reason against a brief that answers the open findings of a challenge with the text and the tests that this
    challenge saw. The next one does not know the findings and may miss them."""
    loop, wt = ctx["loop"], ctx["wt"]
    seen = report(c, loop["id"]) if json.loads(loop["open_blockers"] or "[]") else None
    if not seen or made["text"].split() != seen["text"].split():
        return []
    sha, fixed = fixed_tests(c, wt, loop["id"], base)
    now, then = (_entries(wt, commit) for commit in (sha, seen["head"]))
    return [UNANSWERED] if all(now[p] == then.get(p) for p in fixed) else []


def step_briefcheck(c, ctx):
    """After the commit step of a done brief round: refuse (exit 3) a brief that verify would refuse later or whose ACCEPT does
    not fail on the base as a test, with all reasons at once (after.red_refused gives them back to the round). What is no
    fault of the brief fails the step. The verdict holds what report gives. A malformed ACCEPT runs only the commands
    that name a test, because the others may be the end of a pipe."""
    loop, wt = ctx["loop"], ctx["wt"]
    rnd = start.held_round(c, ctx["unit"])
    result, made = verify._structured(rnd), _made(rnd)
    if not result or result["status"] == "done" and not made:
        raise core.Failed(f"the result of the brief round u{rnd['seq']} cannot be read; see {rnd['dir']}")
    if result["status"] != "done":
        return {"event": "pass", "detail": f"no brief to check: the round ended with {result['status']}"}
    base, output = core.get_attempt(c, loop["attempt"])["base_sha"], ""
    sha, fixed = fixed_tests(c, wt, loop["id"], base)
    reasons, warnings = _wrong_text(c, ctx, result, made, base, fixed)
    reasons += _unanswered(c, ctx, made, base)
    if fixed:
        globs = verify._globs(ctx["cfg"]["loop.test_globs"])
        reasons += gaming.gaming_problems(wt, base, sha, globs, made["text"], (), warnings)
        reasons += [f"the test {p} has a line like a conflict marker, which verify refuses" for p in gaming.conflict_marker_files(wt, fixed)]
        cmds, malformed = _commands(made["accept"])
        if malformed:
            cmds = [cmd for cmd in cmds if any(_names(cmd, p) for p in fixed)][:MOST_COMMANDS]
        with verify.trial(core.get_job(c, loop["job"])["repo"], loop["id"], sha) as t:
            broken = redphase.setup_trial(c, ctx, t)
            if broken:
                raise core.Failed(f"{broken}; see {ctx['unit']['dir']}")
            found = quick.finding(c, ctx, t)
            reasons += [found] if found else []
            output = _runs(ctx, t, cmds, reasons, warnings)
    if reasons:
        raise core.Refused(_refusal(reasons))
    return {"event": "pass", "detail": f"the test of the brief fails on the base as it must; {len(warnings)} warning(s)",
            "report": {"head": sha, "text": made["text"], "accept": made["accept"], "output": output, "warnings": warnings}}


def report(c, lid):
    """What the newest passed briefcheck of loop lid saw, a dict: head (the commit it checked), text, accept, output (of the
    second run of each command) and warnings. None without one; a check that had no brief to look at does not count."""
    for u in c.execute("SELECT dir FROM loop_units WHERE loop=? AND role='briefcheck' AND outcome='ok' ORDER BY seq DESC", (lid,)):
        out = collect.loop_json(store.loop_read(u["dir"], "out.json") or "") or {}
        if out.get("event") == "pass" and out.get("report"):
            return out["report"]
    return None


def _clear_run_dirs(trial):
    """Remove RUN_DIRS. A folder in them that ACCEPT locked would stay, and with it the trial."""
    for top in (os.path.join(trial, name) for name in RUN_DIRS):
        if os.path.isdir(top) and not os.path.islink(top):
            os.chmod(top, 0o700)
            for folder, dirs, _ in os.walk(top):
                for path in (p for p in (os.path.join(folder, d) for d in dirs) if not os.path.islink(p)):
                    os.chmod(path, 0o700)
            shutil.rmtree(top)
        elif os.path.lexists(top):
            os.remove(top)


def _patched(trial, tree):
    """The files that the index changes against tree, without the __pycache__ beside them: Python knows a compiled file by the size
    and the second of its source, so it could run the code of another patch, or of SETUP."""
    changed = _paths(trial, "diff", "--cached", "--name-only", "--no-renames", "-z", tree)
    for folder in {posixpath.dirname(name) for name in changed}:
        shutil.rmtree(os.path.join(trial, folder, "__pycache__"), ignore_errors=True)
    return changed


def _as_before(trial, tree):
    """Bring the trial back to tree, the tracked files as SETUP left them, with empty RUN_DIRS. Files of SETUP that git does
    not track stay: a patch goes through the index, so git refuses one that would touch them."""
    _clear_run_dirs(trial)
    _patched(trial, tree)
    steps.step_git(trial, "read-tree", "--reset", "-u", tree)
    for name in RUN_DIRS:
        os.makedirs(os.path.join(trial, name), exist_ok=True)


def _not_counted(ctx, trial, tree, patch):
    """Apply patch to the trial, which is at tree: None, or why it does not count."""
    if len(patch) > PATCH_CHARS:
        return f"it has {len(patch)} characters, and {PATCH_CHARS} is the limit"
    path = os.path.join(ctx["unit"]["dir"], "patch.diff")
    with open(path, "w", encoding="utf-8", errors="replace") as f:
        f.write(patch if patch.endswith("\n") else patch + "\n")
    rc, words = verify._git_run(trial)("apply", "--index", "--whitespace=nowarn", path)
    if rc:
        return f"git does not apply it: {failure._clip(' '.join(words.replace(path, 'the patch').split()), 300)}"
    changed = _patched(trial, tree)
    for what, globs in (("test", ctx["cfg"]["loop.test_globs"]), ("protected", ctx["cfg"]["loop.protected_globs"]),
                        ("reserved", ", ".join(f"/{d}{end}" for d in RUN_DIRS for end in ("", "/**")))):
        for name in changed:
            if match_globs(name, verify._globs(globs)):
                return f"it touches the {what} file {failure._clip(name, 200)}"
    return None if changed else "it changes nothing"


def _accept(ctx, trial, cmd, patched=True):
    """(whether verify would let ACCEPT pass, what it showed without times and addresses, its output) of one run. A run with a
    patch that the kernel killed at its own memory limit is caught; any other kill says nothing about the patch and fails the step."""
    try:
        k, rc = redphase.step_cmd(ctx, "suite", trial, cmd)
    except core.Failed:
        killed = systemd.memory_kill(os.path.join(ctx["unit"]["dir"], f"c{ctx['k']}")) or ""
        if not patched or " at its limit of " not in killed:
            raise
        return False, None, killed
    out, d = _output(ctx, k, rc), os.path.join(ctx["unit"]["dir"], f"c{k}")
    empty = any(verify.RAN_ZERO.search(store.loop_read(d, name) or "") for name in ("out.json", "err.log"))
    return rc == 0 and not empty, (rc, UNSTEADY.sub("", proof.ANSI.sub("", out))), out


def _tried(ctx, trial, seen, known, new):
    """(findings, reasons to refuse the round) of the wrong solutions known and new, each alone in the trial after its SETUP. A
    round that owes no new ones (None) is never refused."""
    steps.step_git(trial, "add", "-u")
    tree, cmd = steps.step_git(trial, "write-tree").strip(), seen["accept"].strip()
    ctx = dict(ctx, cfg=_for_one_run(ctx["cfg"])[1])
    _as_before(trial, tree)
    passes, plain, out = _accept(ctx, trial, cmd, patched=False)
    if passes:
        return [inputs.accept_passed(seen["head"], out)], []
    if plain[0] in (124, 137):
        raise core.Failed("ACCEPT reached the time limit without a patch, and it did not in the briefcheck")
    found, left_out, results = [], [], []
    for n, wrong in enumerate([*known, *(new or ())]):
        _as_before(trial, tree)
        why = _not_counted(ctx, trial, tree, wrong["patch"])
        if why is None:
            passes, shown, out = _accept(ctx, trial, cmd)
            found += [inputs.accept_passed(seen["head"], out, wrong)] if passes else []
        if n >= len(known):
            told = failure._clip(" ".join(f"{wrong['breaks']}, case: {wrong['case']}".split()), 200)
            left_out += [f"{wrong['id']} does not count: {why} (it breaks {told})"] if why else []
            results += [] if why else [shown]
    if found or new is None:
        return found, []
    if len(results) < LEAST_WRONG:
        return [], [f"{len(results)} wrong solution(s) in `wrong` count, and at least {LEAST_WRONG} must", *left_out]
    return [], [UNREAD] if all(shown == plain for shown in results) else []


def step_wrong(c, ctx):
    """After the collect step of a challenge without a blocking finding: apply each of its wrong solutions alone to the commit that
    the newest briefcheck saw and run ACCEPT, with a finding only the known ones. One that passes is a finding too (inputs.checked).
    Refuse (exit 3) wrong solutions that prove nothing (after.red_refused). What is no fault of the round fails the step."""
    loop, rnd = ctx["loop"], start.held_round(c, ctx["unit"])
    result, seen = verify._structured(rnd), report(c, loop["id"])
    if not result:
        raise core.Failed(f"the result of the challenge round u{rnd['seq']} cannot be read; see {rnd['dir']}")
    if inputs.blocking(result["findings"]):
        return {"event": "pass", "detail": "no wrong solution was tried: the challenge has a blocking finding of its own"}
    if not seen:
        raise core.Failed("no report of a briefcheck that passed, so ork does not know on which commit to run ACCEPT")
    new = [] if result["findings"] else [dict(w, id=f"u{rnd['seq']}-{w['id']}") for w in result.get("wrong", ())[:MOST_WRONG]]
    known = [w for w in inputs.known_wrong(c, loop["id"], rnd["seq"]) if w["patch"] not in [n["patch"] for n in new]]
    with verify.trial(core.get_job(c, loop["job"])["repo"], loop["id"], seen["head"]) as t:
        broken = redphase.setup_trial(c, ctx, t)
        if broken:
            raise core.Failed(f"{broken}; see {ctx['unit']['dir']}")
        try:
            found, reasons = _tried(ctx, t, seen, known, None if result["findings"] else new)
        finally:
            _clear_run_dirs(t)
    if reasons:
        raise core.Refused(_refusal(reasons, WRONG_REFUSAL))
    verify._write_json(os.path.join(rnd["dir"], inputs.WRONG_FILE), {"findings": found})
    return {"event": "pass", "detail": f"{len(found)} finding(s) from {len(new)} new and {len(known)} known wrong solution(s)"}


def refused(c, lid, retry):
    """For the prompt of a brief round: the newest brief of loop lid when briefcheck refused it, else "". Only that check makes
    a round invalid whose brief the commit step left. The reasons come along unless the round retries that one and gets
    them as its errors."""
    for u in c.execute("SELECT id, seq, dir, outcome, error FROM loop_units WHERE loop=? AND role='brief' AND outcome IN"
                       " ('ok', 'invalid') ORDER BY seq DESC", (lid,)):
        made = _made(u)
        if made and u["outcome"] == "ok":
            return ""
        if made:
            why = [] if retry is not None and retry["id"] == u["id"] else [f"Why:\n{u['error']}"]
            return "\n\n".join([OLD_BRIEF.format(seq=u["seq"]), made["text"].strip(), *why])
    return ""
