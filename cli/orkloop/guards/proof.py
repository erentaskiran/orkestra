"""The proofs of the promises a task covers (#364): what a proof run showed, the lines the brief must carry and
the gate on proofs not seen failing on the base. `ork brief-check` runs each proof on the base and records it in
`checks` as proof-red with the base sha; an `ork verify` that passes records proof-green with the head sha (#365).
A passed trial merge records proof-trial with its tree, and proof-merged says whether the proof passed at the merge
commit (#385).
spec imports this module too, so neither uses the other's names while it loads."""
import hashlib
import posixpath
import re
import shlex

from ..plan import spec


ANSI = re.compile(r"\x1b(?:\[[0-9;]*m|\(B)")
UNITTEST = re.compile(r"^Ran (\d+) tests? in [^\n]*\n+(OK|FAILED|NO TESTS RAN)[ \t]*(?:\((.*)\))?", re.M)
UNITTEST_SKIPPED = re.compile(r"(?:skipped|expected failures)=(\d+)")
UNITTEST_FAILED = re.compile(r"(?<!expected )(?:failures|errors|unexpected successes)=(\d+)")
PYTEST = re.compile(r"^(?:=+ )?((?:\d+ [a-z]+(?: [a-z]+)?, )*\d+ [a-z]+(?: [a-z]+)?|no tests ran) in \d[\d.]*s\b", re.M)
CARGO = re.compile(r"^test result: (\w+)\. (\d+) passed; (\d+) failed; (\d+) ignored;", re.M)
CARGO_NO_TARGET = re.compile(r"^warning: target filter .* this is a no-op$", re.M)
GO = re.compile(r"^(?:ok[ \t]+\S+[ \t]+(?:\d[\d.]*s|\(cached\)).*|\?[ \t]+\S+[ \t]+\[no test files\]|FAIL[ \t]+\S+.*)$",
                re.M)
GO_COVER_NO_FILES = re.compile(r"^[ \t]+\S+[ \t]+coverage: 0\.0% of statements$", re.M)
GO_PASS = re.compile(r"--- PASS: [^/\s]+ \(")
GO_SKIP = re.compile(r"--- SKIP: [^/\s]+ \(")
GO_FAIL = re.compile(r"--- FAIL: [^/\s]+ \(")
GO_VERBOSE = "=== RUN"
PROOF_LINE = re.compile(r"^- [A-Z][A-Z0-9]*-\d+ .* PROOF: ")
MERGE = " merge "
OLD_FORM = re.compile(r"(?:[0-9a-f]{12})?")
UNKNOWN = "unknown"


def unittest_summaries(out):
    found = []
    for m in UNITTEST.finditer(out):
        skipped = sum(int(n) for n in UNITTEST_SKIPPED.findall(m.group(3) or ""))
        found.append((max(int(m.group(1)) - skipped, 0), skipped, m.group(2) == "FAILED"))
    return found


def summaries_of_pytest(out):
    found = []
    for m in PYTEST.finditer(out):
        passed = skipped = failed = 0
        for number, word in re.findall(r"(\d+) ([a-z]+(?: [a-z]+)?)", m.group(1)):
            if word == "passed":
                passed += int(number)
            elif word in ("skipped", "xfailed", "xpassed"):
                skipped += int(number)
            elif word in ("failed", "error", "errors"):
                failed += int(number)
        found.append((passed, skipped, failed))
    return found


def cargo_summaries(out):
    found = [(int(m.group(2)), int(m.group(4)), m.group(1) != "ok") for m in CARGO.finditer(out)]
    return found + [(0, 0, False) for _ in CARGO_NO_TARGET.finditer(out)]


def go_summaries(out):
    found, start = [], 0
    for m in GO.finditer(out):
        block, start = out[start:m.end()], m.end()
        ran = "no tests to run" not in block
        found.append((len(GO_PASS.findall(block)) if ran else 0, len(GO_SKIP.findall(block)) if ran else 0,
                      m.group(0).startswith("FAIL")))
    return found + [(0, 0, False) for _ in GO_COVER_NO_FILES.finditer(out)]


def _plain(out):
    return ANSI.sub("", out or "").replace("\r\n", "\n")


def counts(out):
    """(passed, failed, skipped), added up over every test summary in out; None without one, and when a summary says
    that tests failed but not how many. An error counts as failed. Go gives counts only with -v."""
    text = _plain(out)
    found = []
    for m in UNITTEST.finditer(text):
        words = m.group(3) or ""
        failed = sum(int(n) for n in UNITTEST_FAILED.findall(words))
        skipped = sum(int(n) for n in UNITTEST_SKIPPED.findall(words))
        if m.group(2) == "FAILED" and not failed:
            return None
        found.append((max(int(m.group(1)) - failed - skipped, 0), failed, skipped))
    found += [(passed, failed, skipped) for passed, skipped, failed in summaries_of_pytest(text)]
    found += [(int(m.group(2)), int(m.group(3)), int(m.group(4))) for m in CARGO.finditer(text)]
    if GO_VERBOSE in text and GO.search(text):
        found.append(tuple(len(rx.findall(text)) for rx in (GO_PASS, GO_FAIL, GO_SKIP)))
    return tuple(map(sum, zip(*found))) if found else None


def result(rc, out):
    """What a proof run with exit code `rc` and output `out` showed: passed, failed, skipped or no test. An
    output without a known test summary counts by its exit code."""
    text = _plain(out)
    found = unittest_summaries(text) + summaries_of_pytest(text) + cargo_summaries(text) + go_summaries(text)
    if rc != 0 or any(failed for _, _, failed in found):
        return "failed"
    if not found or any(passed for passed, _, _ in found):
        return "passed"
    if any(skipped for _, skipped, _ in found):
        return "skipped"
    return "no test"


def passed(rc, out):
    return result(rc, out) == "passed"


def proofs(c, job, n):
    """(promise id, command) of every proof of task <job> T<n> that is a command."""
    return [(pid, proof) for pid, proof in spec.stored_covers(c, job, n).items()
            if proof not in (spec.PART, spec.MANUAL)]


def key(promise, command):
    return f"{promise} {hashlib.sha256(command.encode()).hexdigest()[:16]}"


def line_of(p, proof):
    return f"- {p['id']} {p['text']} PROOF: {proof}"


def problems(c, job, n, text):
    """Where the brief `text` and the promises of task <job> T<n> do not match its covers."""
    lines = (text or "").splitlines()
    whole = {line.rstrip() for line in lines}
    out, wanted = [], set()
    for pid, proof in spec.stored_covers(c, job, n).items():
        p = spec.promise_row(c, pid)
        line = line_of(p, proof)
        wanted.add(line)
        if p["ask"] or p["state"] != "active":
            out.append(f"{pid}: {spec.status(c, p)[0]}; a task builds approved promises only")
        elif line not in whole:
            out.append(f"the brief does not carry this line: {line}")
    return out + [f"the brief has a PROOF line that no --covers of the task matches: {line.rstrip()}"
                  for line in lines if PROOF_LINE.match(line) and line.rstrip() not in wanted]


def named_files(command, tree, target=lambda path: ""):
    """The files of `tree` that a word of the command names, each once: as a path, without ./ in front and ::... behind,
    or as a dotted Python name whose longest beginning is a file. target gives the text of a file of `tree`: a path
    below a file goes through a link, and the text is where the link leads."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    found = []
    for word in words:
        path = word.removeprefix("./").partition("::")[0]
        names = [path]
        if re.fullmatch(r"\w+(?:\.\w+)+", word):
            parts = word.split(".")
            names += ["/".join(parts[:k]) + ".py" for k in range(len(parts), 0, -1)]
        for link in (path[:m.start()] for m in re.finditer("/", path)):
            if link in tree:
                names.append(posixpath.normpath(posixpath.join(posixpath.dirname(link), target(link), path[len(link) + 1:])))
        hit = next((name for name in names if name in tree), None)
        if hit and hit not in found:
            found.append(hit)
    return found


def unseen(c, job, n):
    """The proofs of task <job> T<n> whose newest proof-red row is missing or not ok."""
    out = []
    for pid, command in proofs(c, job, n):
        row = c.execute("SELECT ok FROM checks WHERE job=? AND n=? AND kind='proof-red' AND key=?"
                        " ORDER BY rowid DESC LIMIT 1", (job, n, key(pid, command))).fetchone()
        if not row or not row["ok"]:
            out.append(f"the proof of {pid} was not seen failing on the base: run ork brief-check {job} {n}")
    return out


def recorded(c, job, n, kind, promise, command):
    """True when a run of this proof is recorded as `kind` for task <job> T<n>, on any commit."""
    return c.execute("SELECT 1 FROM checks WHERE job=? AND n=? AND kind=? AND key=?",
                     (job, n, kind, key(promise, command))).fetchone() is not None


def seen(c, job, n, kind, promise, command, sha):
    """Whether the newest run recorded as `kind` for this proof of task <job> T<n> at `sha` is ok; None when none is
    recorded there."""
    row = c.execute("SELECT ok FROM checks WHERE job=? AND n=? AND kind=? AND key=? AND detail=?"
                    " ORDER BY rowid DESC LIMIT 1", (job, n, kind, key(promise, command), sha)).fetchone()
    return bool(row["ok"]) if row else None


def evidence(c, job, n, promise, command, base, head):
    """"" when this proof was seen failing at `base` and passing at `head`, else what is missing."""
    if not base or not seen(c, job, n, "proof-red", promise, command, base):
        return "its proof was not seen failing on the base"
    if not head or not seen(c, job, n, "proof-green", promise, command, head):
        return "its proof was not seen passing at the merged head"
    return ""


def merge_commit(detail):
    """The merge commit a merged event names: its id, or "unknown" when the forge gave none. None for the form of an
    older ork (12 characters of the id, or nothing) and for a detail that names no merge."""
    _, found, commit = (detail or "").rpartition(MERGE)
    return None if not found or OLD_FORM.fullmatch(commit) else commit


def commit_owed(c, job, n, promise, command, detail):
    """The merge commit at which this proof of task <job> T<n> must have passed, or None when an older ork merged the
    task. A proof-trial row shows that this version tried the merge, so then an event in the old form names the commit
    too (D29)."""
    commit = merge_commit(detail)
    if commit is None and MERGE in (detail or "") and recorded(c, job, n, "proof-trial", promise, command):
        return detail.rpartition(MERGE)[2] or UNKNOWN
    return commit


def merge_evidence(c, job, n, promise, command, commit):
    """"" when this proof was seen passing at the merge commit or none is needed (None), else what is missing."""
    if commit is None:
        return ""
    ok = seen(c, job, n, "proof-merged", promise, command, commit)
    if ok:
        return ""
    if commit == UNKNOWN:
        return "its merge commit is not known, so its proof cannot run there"
    if ok is None:
        return f"its proof was not run at the merge commit {commit[:12]}: run ork reconcile {job}"
    return f"its proof did not pass at the merge commit {commit[:12]}"
