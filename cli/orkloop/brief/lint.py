"""Ork brief-check and its rules for ACCEPT, SUITE and denied commands."""
import fnmatch
import os
import re
import shlex

from ..attempt import tree as tree_mod
from ..state import core, schema
from ..attempt.prepare import in_fresh_worktree, path_problems, run_setup
from ..attempt.tree import base_ref
from .impact import brief_changes, pinned_tests, test_folders
from ..guards.guards import match_globs
from ..state.briefs import brief_hash, brief_key, brief_paths, file_problems, in_scope, limit_problems
from ..state.config import loop_config
from ..state.core import Usage, get_job, git, record_check, sh, tail


BRIEF_FIELDS = {"implement": ("ROLE", "TASK", "EDIT", "CREATE", "ACCEPT"),
                "design": ("ROLE", "TASK", "EDIT", "CREATE", "ACCEPT")}
TEST_NAME = re.compile(r"(^|[/_.-])(tests?|specs?)([/_.-]|$)|_test\.|\.test\.|_spec\.|\.spec\.")
ALLOW_PROTECTED = re.compile(r"^ALLOW-PROTECTED:[ \t]*(\S.*?)[ \t]*$", re.M)
EDIT_WARNINGS = 5
LAND_TEXT_GIT = ("log", "show", "shortlog", "rev-list")
LAND_TEXT_OPTS = ("--format", "--pretty", "--oneline", "--grep")


def split_commands(text):
    parts, buf, quote, i, text = [], [], None, 0, text.strip()
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == "\\" and i + 1 < len(text):
            buf.append(text[i:i + 2])
            i += 1
        elif text[i:i + 2] in ("&&", "||") or ch in ";|\n":
            sep = text[i:i + 2] if text[i:i + 2] in ("&&", "||") else ch
            parts += [" ".join("".join(buf).split()), sep]
            buf = []
            i += len(sep)
            continue
        else:
            buf.append(ch)
        i += 1
    parts.append(" ".join("".join(buf).split()))
    return parts


def command_tokens(parts):
    out = []
    for cmd in parts[::2]:
        try:
            out.append(shlex.split(cmd))
        except ValueError:
            continue
    return out


def deny_hits(cmd, rules):
    cmd = (cmd or "").strip()
    if not cmd:
        return []
    parts = [" ".join(cmd.split())] + [p for p in split_commands(cmd)[::2] if p]
    hits = []
    for rule in rules:
        body = rule[len("Bash("):-1]
        if body.endswith(":*"):
            hit = any(p.startswith(body[:-2]) for p in parts)
        else:
            hit = any(fnmatch.fnmatchcase(p, body) for p in parts)
        if hit and rule not in hits:
            hits.append(rule)
    return hits


def land_text_part(cmd):
    for part in split_commands(cmd or "")[::2]:
        toks = command_tokens([part])
        if not toks:
            continue
        words = toks[0]
        names = [os.path.basename(w) for w in words]
        for i, name in enumerate(names):
            if name == "gh" and words[i + 1:i + 2] == ["pr"]:
                return part
            if name == "git" and any(w in LAND_TEXT_GIT for w in words[i + 1:]) \
                    and any(w.startswith(LAND_TEXT_OPTS) for w in words[i + 1:]):
                return part
    return None


def go_test_hides_skips(cmd):
    """True when cmd has a `go test` whose output does not show its skipped tests."""
    for words in command_tokens(split_commands(cmd)):
        for i, word in enumerate(words):
            if os.path.basename(word) != "go":
                continue
            at = i + 3 if words[i + 1:i + 2] == ["-C"] else i + 1
            if words[at:at + 1] == ["test"]:
                args = set(words[at + 1:])
                if not args & {"-v", "-v=true", "-test.v", "-test.v=true"} \
                        or args & {"-json", "--json", "-json=true", "--json=true"}:
                    return True
    return False


def accept_repeats(accept, suite):
    accept, suite = (accept or "").strip(), (suite or "").strip()
    if not accept or not suite:
        return []
    a_parts, s_parts = split_commands(accept), split_commands(suite)
    n = len(s_parts)
    for i in range(0, len(a_parts) - n + 1, 2):
        if a_parts[i:i + n] == s_parts:
            return [f"the SUITE command `{suite}`"]
    s_tokens = {t for toks in command_tokens(s_parts) for t in toks}
    a_cmds = command_tokens(a_parts)
    a_tokens = {t for toks in a_cmds for t in toks}
    is_glob = lambda t: len(t) > 1 and any(ch in t for ch in "*?[") and not t.startswith("-")
    globs = sorted(t for t in s_tokens if is_glob(t))
    found = [f"`{g}`" for g in globs if g in a_tokens]
    for toks in a_cmds:
        for i, tok in enumerate(toks):
            if tok.startswith("-") or ("/" not in tok and "." not in tok) or any(ch in tok for ch in "*?[") \
                    or not TEST_NAME.search(tok) or not all(x.startswith("-") for x in toks[i + 1:]):
                continue
            if (tok in s_tokens or any(fnmatch.fnmatch(tok, g) for g in globs)) and f"`{tok}`" not in found:
                found.append(f"`{tok}`")
    return found


def edit_warnings(c, job, n, repo, tree, edited, target):
    """One warning per file of tree with edited(file) that the proof of a built promise of the repository names, for the
    promises that task <job> T<n> does not cover itself. target: see proof.named_files."""
    from ..guards import proof
    from ..plan import recheck, spec
    own, named = spec.stored_covers(c, job, n), {}
    for _, promises in spec.promises_in(c, repo):
        for p, word, _ in promises:
            if word != "built" or p["id"] in own:
                continue
            command = recheck.holding(c, p)[1]["proof"]
            for path in filter(edited, proof.named_files(command, tree, target)):
                named.setdefault(path, []).append(f"the proof of {p['id']} (built) runs {command}")
    out = [f"EDIT {path}: {'; '.join(named[path])}; keep those tests under the same names" for path in sorted(named)]
    more = len(out) - EDIT_WARNINGS
    return out[:EDIT_WARNINGS] + ([f"{more} more EDIT files are named by proofs of built promises"] if more > 0 else [])


def text_problems(text, *, role, title, accept, suite, step_path, protected, tree, where):
    """(problems, warnings) of the rules that need only the text of a brief: no job, database or process. protected
    is a list of globs, tree the set of paths of the base (None without a repository: no path rule applies) and where
    the name of the base in messages."""
    from ..guards import gaming
    from ..round.settings import ORK_BASH_DENY
    problems, warnings = [], []
    keys = {m.group(1) for m in re.finditer(r"^([A-Z][A-Z ]*[A-Z]):", text, re.M)}
    for k in BRIEF_FIELDS.get(role, ()):
        if k not in keys:
            problems.append(f"the brief has no {k}: line")
    if re.search(r"co-authored-by|generated with", text, re.I):
        problems.append("the brief asks for an attribution line; worker-rules rule 11 forbids it")
    problems += gaming.unread_allows(text)
    if tree is not None:
        dirs = set()
        for p in tree:
            d = os.path.dirname(p)
            while d not in dirs:
                dirs.add(d)
                d = os.path.dirname(d)
        scope = brief_paths(text)
        allow = ALLOW_PROTECTED.search(text)
        for line in text.splitlines():
            m = re.match(r"^(EDIT|CREATE):\s*(.*)$", line)
            if not m:
                continue
            for e in (x for x in brief_paths(line) if x):
                globby = any(ch in e for ch in "*?[")
                hits = sorted(p for p in tree if match_globs(p, [e])) if globby else [e]
                for p in hits:
                    g = next((g for g in protected if match_globs(p, [g])), None)
                    if g:
                        hit = f"{m.group(1)} {p} matches loop.protected_globs ({g}): a loop round cannot edit it"
                        if allow:
                            warnings.append(f"{hit}; allowed by ALLOW-PROTECTED: {allow.group(1)}")
                        else:
                            problems.append(f"{hit}; do this change outside the loop, drop it, or add a line "
                                            "ALLOW-PROTECTED: <reason>")
                if m.group(1) == "EDIT":
                    if globby and not any(match_globs(p, [e]) for p in tree):
                        warnings.append(f"EDIT {e} matches nothing on the base")
                    elif not globby and e not in tree and e.rstrip("/") not in dirs:
                        problems.append(f"EDIT {e} does not exist on {where} (stale brief, "
                                        "or it belongs under CREATE)")
                elif not globby and e in tree:
                    warnings.append(f"CREATE {e} already exists on the base")
        for e in scope:
            if any(ch in e for ch in "*?[") or e not in tree:
                continue
            d = os.path.dirname(e)
            for p in sorted(tree):
                if os.path.dirname(p) == d and p != e and TEST_NAME.search(os.path.basename(p)) \
                        and not in_scope(p, scope):
                    warnings.append(f"{p} sits beside EDIT {e} and is out of scope: if the change breaks or must "
                                    "cover it, add it to EDIT")
    repeats = accept_repeats(accept, suite)
    if repeats:
        warnings.append("ACCEPT repeats the SUITE: " + ", ".join(repeats) + "; keep only the new test class in ACCEPT")
    for label, cmd in (("ACCEPT", accept), ("SUITE", suite)):
        hits = deny_hits(cmd, ORK_BASH_DENY)
        if hits:
            warnings.append(f"{label} matches the round Bash deny {', '.join(hits)}: green cannot run it in a "
                            "round (ork's verify step runs it outside the round); give green a command it can "
                            "run under PITFALLS")
    warnings += path_problems({"ACCEPT": accept, "SUITE": suite}, step_path)
    part = land_text_part(accept)
    if part:
        problems.append(f"ACCEPT reads commit or PR text (`{part}`): ork writes that text when it lands, after "
                        "verify ran ACCEPT; test the code that writes it instead")
    problems += limit_problems(title, text)
    return problems, warnings


def cmd_brief_check(a):
    """Lint one task's brief before dispatch: the fields the protocol needs, EDIT paths that
    exist on the base and CREATE paths that do not, every --uses decision present in the plan
    and named in the brief, test files beside EDIT paths that are out of scope (warning), tests
    outside the scope that pin the EDIT files' names or the CHANGES: tokens (warning), and
    ACCEPT failing on the newest base (a passing ACCEPT proves nothing). An ALLOW: line that
    allows nothing is a problem. EDIT/CREATE paths that match loop.protected_globs are a problem
    unless the brief has an ALLOW-PROTECTED: <reason> line, a brief file that is not the stored
    brief is a problem (#414), an ACCEPT or SUITE that matches the round
    Bash deny is a warning, as is one with a program that no loop would find on its PATH, and an ACCEPT that
    reads commit or PR text is a problem. The brief
    carries the PROOF line of every promise the task
    covers and no other PROOF line of a promise, and each proof command runs alone on the base and
    must not pass or only skip there (recorded as proof-red); one that reaches PROOF_LIMIT_S counts as failing. An EDIT
    path that the proof of another built promise names is a warning (#432)."""
    from ..attempt import proofs as proofs_mod
    from ..attempt.preflight import report
    from ..guards import proof
    from ..loop import queue
    from ..plan import spec
    from ..round.settings import ORK_BASH_DENY
    c = schema.db()
    job = get_job(c, a.job)
    t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (a.job, a.n)).fetchone()
    if not t:
        raise Usage(f"no task T{a.n} in {a.job}")
    cfg = loop_config(c, a.job, a.n)
    text, problems, warnings = t["brief_text"] or "", [], []
    if not text:
        problems.append("no brief stored: ork task-add ... --brief <file>")
    problems += file_problems(a.job, a.n, t["brief"], text)
    base = tree_mod.fresh_base(job) if job["repo"] else ""
    tree = set(git(job["repo"], "ls-tree", "-r", "-z", "--name-only", base).split("\0")) - {""} if base else None
    found, noted = text_problems(
        text, role=t["role"], title=t["title"], accept=t["accept"], suite=job["suite"],
        step_path=cfg["loop.step_path"][0],
        protected=[g.strip() for g in cfg["loop.protected_globs"][0].split(",") if g.strip()],
        tree=tree, where=f"{base_ref(job)} {base[:12]}" if base else "")
    problems += found
    warnings += noted
    scope = brief_paths(text)
    if base:
        edited = [e for line in text.splitlines() if line.startswith("EDIT:") for e in brief_paths(line) if e]
        warnings += edit_warnings(c, a.job, a.n, spec.repo_key(job["repo"]), tree, lambda p: in_scope(p, edited),
                                  lambda p: git(job["repo"], "show", f"{base}:{p}", check=False))
    plan_ds = {f"D{r['n']}" for r in c.execute("SELECT n FROM decisions WHERE job=?", (a.job,))}
    if job["program"]:
        plan_ds |= {f"P{r['n']}" for r in c.execute("SELECT n FROM decisions WHERE job=?", (job["program"],))}
    for u in [x for x in (t["uses"] or "").split(",") if x]:
        if u not in plan_ds:
            problems.append(f"--uses {u}: no such decision in {a.job}" + (f" or {job['program']}" if job["program"] else ""))
        elif not re.search(rf"\b{u}\b", text):
            warnings.append(f"the task uses {u} but the brief does not carry it under DECISIONS")
    problems += proof.problems(c, a.job, a.n, text)
    proofs = proof.proofs(c, a.job, a.n)
    for pid, cmd in proofs:
        part = land_text_part(cmd)
        if part:
            problems.append(f"the proof of {pid} reads commit or PR text (`{part}`): ork writes that text when it "
                            "lands, after the proof ran; test the code that writes it instead")
        if go_test_hides_skips(cmd):
            problems.append(f"the proof of {pid}: go test without -v does not show skipped tests (and -json hides "
                            "the summary)")
        hits = deny_hits(cmd, ORK_BASH_DENY)
        if hits:
            warnings.append(f"PROOF {pid} matches the round Bash deny {', '.join(hits)}: green cannot run it in a "
                            "round; give green a command it can run under PITFALLS")
    if t["role"] == "implement" and job["repo"] and not spec.stored_covers(c, a.job, a.n) \
            and c.execute("SELECT 1 FROM specs").fetchone() \
            and c.execute("SELECT 1 FROM specs WHERE repo=?", (spec.root_of(job["repo"]),)).fetchone():
        warnings.append(f"the task builds no promise, and {job['repo']} has specs: tie it with ork task-add --covers")
    changes = brief_changes(text)
    clean, setup_failed, red = not problems, [], []
    run_accept = bool(clean and t["accept"])
    scan = bool(base and (changes or any(e.endswith(".py") and not any(ch in e for ch in "*?[")
                                         for e in scope)))
    if base and (run_accept or scan):
        def go(wt):
            if scan:
                for p, n, why in pinned_tests(wt, scope, changes, test_folders(cfg["loop.test_globs"][0])):
                    warnings.append(f"pinned: {p}:{n} ({why})")
            if not run_accept:
                return []
            err = run_setup(job, wt)
            if err:
                setup_failed.append(err)
                return [err]
            code, out = sh(t["accept"], cwd=wt, check=False)
            if code == 0:
                return [f"ACCEPT passes on the base {base[:12]} before any change, so it proves nothing:\n"
                        f"$ {t['accept']}\n{tail(out, 5)}"]
            print(f"BEFORE on {base[:12]}: $ {t['accept']} -> exit {code}\n{tail(out, 5)}")
            return []
        problems += in_fresh_worktree(job, base, go)
    if base and clean and not setup_failed:
        for pid, cmd in proofs:
            try:
                err, code, out = proofs_mod.proof_run(job, base, cmd, limit=proofs_mod.PROOF_LIMIT_S)
            except core.Stopped as e:
                red.append((proof.key(pid, cmd), True))
                print(f"PROOF {pid} on {base[:12]}: $ {cmd} -> {e}")
                continue
            if err:
                problems.append(f"the proof of {pid} did not run: {err}")
                break
            word = proof.result(code, out)
            red.append((proof.key(pid, cmd), word in ("failed", "no test")))
            shown = f"\n$ {cmd}\n{tail(out, 5)}"
            if word == "passed":
                problems.append(f"the proof of {pid} passes on the base {base[:12]} before any change, so it proves "
                                f"nothing:{shown}")
            elif word == "skipped":
                problems.append(f"the proof of {pid} has only skipped tests on the base {base[:12]}, so ork cannot "
                                f"tell whether it failed:{shown}")
            else:
                print(f"PROOF {pid} on {base[:12]}: $ {cmd} -> exit {code}"
                      + (", no test ran" if word == "no test" else ""))
                if code in (126, 127):
                    warnings.append(f"the proof of {pid} could not start (exit {code}): check the command")
    with core.locked():
        c = schema.db()
        for key, ok in red:
            record_check(c, a.job, a.n, "proof-red", key, ok, base)
        record_check(c, a.job, a.n, "brief", brief_key(text, t["accept"]), not problems,
                     "; ".join(p.splitlines()[0] for p in problems) or "ok")
        if not problems:
            queue.record_seen(c, a.job, a.n, brief_key(text, t["accept"]), queue.gate_values(job, cfg))
        c.commit()
    report(problems, warnings, f"BRIEF OK {a.job} T{a.n} | hash {brief_hash(text)} | ork dispatch can use it",
           f"BRIEF CHECK FAILED {a.job} T{a.n}")


def args_brief_check(s):
    x = s.add_parser("brief-check", help="lint a task's brief; ACCEPT must fail on the base (dispatch needs it)")
    x.add_argument("job"); x.add_argument("n", type=int); x.set_defaults(f=cmd_brief_check)
