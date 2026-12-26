"""What a diff may not do: conflict markers, tripwires, skips, suppressions."""
import os
import re
from collections import Counter

from ..state import briefs
from ..step import steps
from .guards import (ADVISORY_TRIPWIRES, SECRET_PATTERNS, SKIP_KINDS, SUPPRESSION_KINDS, TRIPWIRES, _diff_lines, cancelling, match_globs,
                     skip_hits, suppression_hits, tripwires)


def has_conflict_marker(data):
    """True when a text file's bytes hold a line that starts with `<<<<<<< ` or `>>>>>>> `; a binary file (a
    NUL byte) has none. A line that is only `=======` is not a marker on its own: it is also the setext
    heading underline of a 7-character title in Markdown or reStructuredText, and every real conflict block
    has the other two marker lines."""
    if b"\0" in data:
        return False
    return any(ln.startswith((b"<<<<<<< ", b">>>>>>> ")) for ln in data.split(b"\n"))


def conflict_marker_files(wt, names):
    """The sorted names among the worktree files names that exist, are regular files and hold a conflict marker."""
    out = []
    for name in sorted(set(names)):
        p = os.path.join(wt, name)
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        try:
            with open(p, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if has_conflict_marker(data):
            out.append(name)
    return out


def diff_names(wt, a, b):
    """Every path that differs between a and b, both sides of a rename, as it is: without -z git quotes a name that is not
    ASCII, and `".github/\\303\\274.yml"` matches no glob (#599)."""
    return set(filter(None, steps.step_git(wt, "diff", "--name-only", "--no-renames", "-z", f"{a}..{b}").split("\0")))


def base_only_files(wt, since, base, head):
    """The files a merged base brought in that head left as the base has them: changed in
    merge-base(since, base)..base and the same at base and head. Empty when base is an ancestor of since (no
    base merged after since)."""
    fork = steps.step_git(wt, "merge-base", since, base, check=False).strip()
    if not fork or fork == base:
        return set()
    return diff_names(wt, fork, base) - diff_names(wt, base, head)


class MergedBase:
    """What a merged base holds of the files of head, for a diff since..head: a line in the same file of the base (under
    its old name too, when the branch renamed it before or after since) is not one that the loop wrote."""

    def __init__(self, wt, since, head, base):
        self.wt, self.base = wt, base
        self.fork = steps.step_git(wt, "merge-base", since, base).strip()
        self.in_base = _since_paths(wt, base, head)
        self.in_since = _since_paths(wt, since, head)
        self.in_fork = _since_paths(wt, self.fork, since)
        self._lines = {}

    def _read(self, sha, path):
        if (sha, path) not in self._lines:
            self._lines[sha, path] = Counter(_blob(self.wt, sha, path).split("\n")) if path else Counter()
        return self._lines[sha, path]

    def _at_fork(self, path):
        old = self.in_since.get(path, path)
        return self.in_fork.get(old, old)

    def lines(self, path):
        return frozenset(self._counts(path))

    def _counts(self, path):
        """How often the file of path at the base holds each line."""
        held = Counter()
        for name in {path, self.in_base.get(path), self._at_fork(path)}:
            held |= self._read(self.base, name)
        return held

    def gone(self, path, texts):
        """How many of texts, lines of the file of path at since that head no longer has, the base removed or changed."""
        by_base = self._read(self.fork, self._at_fork(path)) - self._counts(path)
        return (Counter(texts) & by_base).total()


QUOTED = ("-c", "core.quotePath=true")


def _tree_blobs(wt, sha):
    """The object id of each file of the commit sha, by its path as git quotes it."""
    entries = (e.split("\t") for e in steps.step_git(wt, *QUOTED, "ls-tree", "-r", sha).split("\n") if e)
    return {path: meta.split()[2] for meta, path in entries if meta.split()[1] == "blob"}


def _staged_blobs(wt):
    """The (path as git quotes it, object id) of each staged file that differs from HEAD, without submodules."""
    raw = steps.step_git(wt, *QUOTED, "diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "--diff-filter=d")
    entries = (e.split("\t") for e in raw.split("\n") if e)
    return [(path, meta.split()[3]) for meta, path in entries if meta.split()[1] != "160000"]


def merge_secret_hits(wt, theirs):
    """The known key formats in the staged lines that neither the branch nor the merged commit theirs has in the same
    file, under its old name too when the other side renamed it. Files are read by object id and matched by their quoted
    path, so that a name that is not UTF-8 hides nothing."""
    fork = steps.step_git(wt, "merge-base", "HEAD", theirs).strip()
    sides = [(_tree_blobs(wt, sha), _since_paths(wt, fork, other, quoted=True))
             for sha, other in (("HEAD", theirs), (theirs, "HEAD"))]
    hits = []
    for path, oid in _staged_blobs(wt):
        found = [(n, line, label) for n, line in enumerate(_read_oid(wt, oid).split("\n"), 1)
                 for label, rx in SECRET_PATTERNS if rx.search(line)]
        if not found:
            continue
        held = set()
        for blobs, names in sides:
            for name in {path, names.get(path)} & blobs.keys():
                held.update(_read_oid(wt, blobs[name]).split("\n"))
        where = "a file" if any(rx.search(path) for _label, rx in SECRET_PATTERNS) else path
        hits += [f"{label} at line {n} of {where}" for n, line, label in found if line not in held]
    return hits


GAMING_DIFF = ("-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff", "--no-textconv",
               "--src-prefix=a/", "--dst-prefix=b/", "-M")
ALLOW_IDS = {**{k: ("suppression",) for k in SUPPRESSION_KINDS}, **{k: ("skip",) for k in SKIP_KINDS},
             **{t: (t,) for t in TRIPWIRES}, "TW4": ("TW4", "skip")}
ALLOW_LINE = re.compile(r"ALLOW: (\S+) (\S+)[ \t]*$")


def allow_lines(text):
    """The (id, path) of each `ALLOW: <id> <path>` line of a brief text; the line starts at column 0 and the
    path has surrounding backticks stripped. Unknown ids are kept and match nothing (unread_allows)."""
    found = (ALLOW_LINE.match(line) for line in (text or "").splitlines())
    return [(m.group(1), m.group(2).strip("`")) for m in found if m]


def unread_allows(text):
    """A problem for each `ALLOW:` line of a brief text that allows nothing: an unknown id or not one id and one
    path."""
    ids = sorted({i for known in ALLOW_IDS.values() for i in known})
    return [f"`{line}` allows nothing: write `ALLOW: <id> <path>` with one path a line; the ids are {', '.join(ids)}"
            for line in (text or "").splitlines() if line.startswith("ALLOW:")
            and not any(i in ids for i, _path in allow_lines(line))]


def allow_hint(path, kind):
    """The end of a problem text: the brief line that allows a hit of this kind in path. A character that such a
    line cannot hold as itself (white space, a backtick, `[`) is written as the glob `?`."""
    entry = re.sub(r"[\s`\[]", "?", path)
    return f" (a brief allows it with the line ALLOW: {ALLOW_IDS[kind][0]} {entry})"


def _allowed(path, kind, allows):
    return any(i in ALLOW_IDS[kind] and briefs.in_scope(path, [entry]) for i, entry in allows)


def _added_lines(diff):
    added = {}
    for _sec, path, line, sign, _text in _diff_lines(diff):
        if sign == "+":
            added.setdefault(path, []).append(line)
    return added


def _since_paths(wt, since, head, quoted=False):
    """Each path of since..head as it is at head, mapped to its path at since (None when added). quoted gives the paths
    as git quotes them."""
    git, form = (QUOTED, ()) if quoted else ((), ("-z",))
    text = steps.step_git(wt, *git, "diff", "--name-status", *form, "-M", "--no-ext-diff", f"{since}..{head}")
    parts = re.split(r"[\t\n]", text) if quoted else text.split("\0")
    out, i = {}, 0
    while i + 1 < len(parts):
        if parts[i].startswith("R") and i + 2 < len(parts):
            out[parts[i + 2]] = parts[i + 1]
            i += 3
        else:
            out[parts[i + 1]] = None if parts[i] == "A" else parts[i + 1]
            i += 2
    return out


def _read_oid(wt, oid):
    return steps.step_git(wt, "cat-file", "blob", oid)


def _blob(wt, sha, path):
    return steps.step_git(wt, "cat-file", "blob", f"{sha}:{path}", check=False)


def _tripwire_lines(path, src, globs):
    lines = src.split("\n")
    full = tripwires(path, src, match_globs(path, globs), range(1, len(lines) + 1))
    return [((tid, detail), lines[n - 1]) for tid, n, detail in full]


def _file_tripwires(wt, since, head, path, old, globs, added, merged):
    """The (id, line, detail) tripwire hits of one file at head on added lines, less the hits of the same id and
    detail that the file had at since (under its old path): the last ones in line order are kept. With a merged base,
    a hit in a line of that base does not count, and a line that the base removed cancels no other hit."""
    src = _blob(wt, head, path)
    lines, held = src.split("\n"), merged.lines(path) if merged else frozenset()
    hits = [h for h in tripwires(path, src, match_globs(path, globs), added) if lines[h[1] - 1] not in held]
    if not hits:
        return []
    now = _tripwire_lines(path, src, globs)
    before = _tripwire_lines(old, _blob(wt, since, old), globs) if old is not None else []
    new, gone = Counter(now) - Counter(before), Counter(before) - Counter(now)
    out = []
    for key in sorted({(tid, detail) for tid, _line, detail in hits}):
        mine = [h for h in hits if (h[0], h[2]) == key]
        fresh = [line for k, line in new.elements() if k == key]
        old = [line for k, line in gone.elements() if k == key]
        brought = sum(1 for line in fresh if line in held)
        net = len(fresh) - brought - cancelling(len(old), merged.gone(path, old) if merged else 0, brought)
        out += mine[len(mine) - min(max(0, net), len(mine)):]
    return sorted(out, key=lambda h: (h[0], h[1]))


def _tripwire_hits(wt, since, head, globs, added, merged):
    names = _since_paths(wt, since, head)
    quoted, hits = [], []
    for path in sorted(p for p in added if p.endswith(".py")):
        if path in names:
            hits += [(path, *h) for h in _file_tripwires(wt, since, head, path, names[path], globs, added[path],
                                                             merged)]
        else:
            quoted.append(f"tripwires not run on a path git quotes: {path}")
    return quoted, sorted(hits, key=lambda h: (h[0], h[1], h[2]))


def _hit_lists(wt, since, head, globs, diff, merged):
    quoted, tws = _tripwire_hits(wt, since, head, globs, _added_lines(diff), merged)
    skips = [h for h in skip_hits(diff, merged) if match_globs(h[0], globs)]
    sups = [h for h in suppression_hits(diff, merged) if h[0].endswith((".py", ".pyi"))]
    seen = {(p, line) for p, line, _kind in skips}
    return quoted, [h for h in tws if h[1] != "TW4" or (h[0], h[2]) not in seen], sups, skips


def gaming_problems(wt, since, head, globs, text, ignore, advisory, base=None):
    """The test-gaming problems of the diff since..head: tripwires and suppression and skip markers that green
    added, less the hits the base had and the ones an `ALLOW: <id> <path>` brief line covers; each names the line
    that would allow it. TW6 hits are appended to advisory, never returned. base is the base that was merged since the
    loop began, else None."""
    diff = steps.step_git(wt, *GAMING_DIFF, f"{since}..{head}")
    merged = MergedBase(wt, since, head, base) if base else None
    quoted, tws, sups, skips = _hit_lists(wt, since, head, globs, diff, merged)
    allows = allow_lines(text)
    advisory += [f"tripwire {t}: {p}:{n} {d}" for p, t, n, d in tws if t in ADVISORY_TRIPWIRES and p not in ignore]
    out = quoted + [f"tripwire {t}: {p}:{n} {d}{allow_hint(p, t)}" for p, t, n, d in tws
                    if t not in ADVISORY_TRIPWIRES and p not in ignore and not _allowed(p, t, allows)]
    out += [f"suppression added: {p}:{n} {k}{allow_hint(p, k)}" for p, n, k in sups
            if p not in ignore and not _allowed(p, k, allows)]
    return out + [f"skip added: {p}:{n} {k}{allow_hint(p, k)}" for p, n, k in skips
                  if p not in ignore and not _allowed(p, k, allows)]
