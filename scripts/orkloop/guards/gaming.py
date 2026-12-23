"""What a diff may not do: conflict markers, tripwires, skips, suppressions."""
import os
import re
from collections import Counter

from ..state import briefs
from ..step import steps
from .guards import (ADVISORY_TRIPWIRES, SKIP_KINDS, SUPPRESSION_KINDS, TRIPWIRES, _diff_lines, match_globs, skip_hits,
                     suppression_hits, tripwires)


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


def _since_paths(wt, since, head):
    """Each path of since..head as it is at head, mapped to its path at since (None when added)."""
    parts = steps.step_git(wt, "diff", "--name-status", "-z", "-M", "--no-ext-diff", f"{since}..{head}").split("\0")
    out, i = {}, 0
    while i + 1 < len(parts):
        if parts[i].startswith("R") and i + 2 < len(parts):
            out[parts[i + 2]] = parts[i + 1]
            i += 3
        else:
            out[parts[i + 1]] = None if parts[i] == "A" else parts[i + 1]
            i += 2
    return out


def _blob(wt, sha, path):
    return steps.step_git(wt, "cat-file", "blob", f"{sha}:{path}", check=False)


def _tripwire_counts(path, src, globs):
    full = tripwires(path, src, match_globs(path, globs), range(1, src.count("\n") + 2))
    return Counter((tid, detail) for tid, _line, detail in full)


def _file_tripwires(wt, since, head, path, old, globs, added):
    """The (id, line, detail) tripwire hits of one file at head on added lines, less the hits of the same id and
    detail that the file had at since (under its old path): the last ones in line order are kept."""
    src = _blob(wt, head, path)
    hits = tripwires(path, src, match_globs(path, globs), added)
    if not hits:
        return []
    net = _tripwire_counts(path, src, globs)
    if old is not None:
        net.subtract(_tripwire_counts(old, _blob(wt, since, old), globs))
    out = []
    for key in sorted({(tid, detail) for tid, _line, detail in hits}):
        mine = [h for h in hits if (h[0], h[2]) == key]
        out += mine[len(mine) - min(max(0, net[key]), len(mine)):]
    return sorted(out, key=lambda h: (h[0], h[1]))


def _tripwire_hits(wt, since, head, globs, added):
    names = _since_paths(wt, since, head)
    quoted, hits = [], []
    for path in sorted(p for p in added if p.endswith(".py")):
        if path in names:
            hits += [(path, *h) for h in _file_tripwires(wt, since, head, path, names[path], globs, added[path])]
        else:
            quoted.append(f"tripwires not run on a path git quotes: {path}")
    return quoted, sorted(hits, key=lambda h: (h[0], h[1], h[2]))


def _hit_lists(wt, since, head, globs, diff):
    quoted, tws = _tripwire_hits(wt, since, head, globs, _added_lines(diff))
    skips = [h for h in skip_hits(diff) if match_globs(h[0], globs)]
    sups = [h for h in suppression_hits(diff) if h[0].endswith((".py", ".pyi"))]
    seen = {(p, line) for p, line, _kind in skips}
    return quoted, [h for h in tws if h[1] != "TW4" or (h[0], h[2]) not in seen], sups, skips


def gaming_problems(wt, since, head, globs, text, ignore, advisory):
    """The test-gaming problems of the diff since..head: tripwires and suppression and skip markers that green
    added, less the hits the base had and the ones an `ALLOW: <id> <path>` brief line covers; each names the line
    that would allow it. TW6 hits are appended to advisory, never returned."""
    diff = steps.step_git(wt, *GAMING_DIFF, f"{since}..{head}")
    quoted, tws, sups, skips = _hit_lists(wt, since, head, globs, diff)
    allows = allow_lines(text)
    advisory += [f"tripwire {t}: {p}:{n} {d}" for p, t, n, d in tws if t in ADVISORY_TRIPWIRES and p not in ignore]
    out = quoted + [f"tripwire {t}: {p}:{n} {d}{allow_hint(p, t)}" for p, t, n, d in tws
                    if t not in ADVISORY_TRIPWIRES and p not in ignore and not _allowed(p, t, allows)]
    out += [f"suppression added: {p}:{n} {k}{allow_hint(p, k)}" for p, n, k in sups
            if p not in ignore and not _allowed(p, k, allows)]
    return out + [f"skip added: {p}:{n} {k}{allow_hint(p, k)}" for p, n, k in skips
                  if p not in ignore and not _allowed(p, k, allows)]
