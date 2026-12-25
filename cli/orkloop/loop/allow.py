"""The files and the single changes a person allowed one loop beside its brief (ork loop resume --allow-file and
--allow-change)."""
import difflib
import json
import os
import posixpath
import re
import subprocess

from ..guards.guards import match_globs
from ..sandbox.isolation import git_safe_args
from ..state.core import Failed, Refused

NEVER = (".claude", "CLAUDE.local.md", ".mcp.json")
TOLD = {"brief", "challenge", "contract", "red", "green", "review", "acceptance", "judge"}
HEAD = ("## FILES A PERSON ALLOWED\nA person allowed this loop, and no other one, to change these files in addition to the brief "
        "(`ork loop resume --allow-file`), including a test file named here. Each file is allowed by its exact name, and nothing "
        "below it. The fixed tests of the brief round stay fixed.")
FOR_ROLE = {
    "brief": "Do not ask for these files again. The rules about what this round may write stay as they are.",
    "challenge": "That EDIT and CREATE leave one of them out is no finding.",
    "contract": "The criteria may need changes in them.",
    "red": "This gives you no leave to change them: the rules about what the red round may write stay as they are.",
    "green": "You may change them, although your role forbids changes to test files: verify accepts them.",
    "review": ("That such a file lies outside the brief or is a test file is no finding. Still read what changed in each of them "
               "and judge it like every other change."),
    "acceptance": "That one of them changed is no gap. Still judge what changed in them.",
    "judge": "A change of one of them is not out of scope.",
}


def files(c, lid):
    return [r[0] for r in c.execute("SELECT path FROM loop_allowed WHERE loop=? ORDER BY rowid", (lid,))]


def add(c, lid, paths):
    c.executemany("INSERT OR IGNORE INTO loop_allowed(loop, path) VALUES(?, ?)", [(lid, p) for p in paths])


MOST_LINES = 20
MOST_RESULTS = 4096
MOST_NAMED = 10
CHANGE_HEAD = ("## CHANGES A PERSON ALLOWED\nA person allowed this loop, and no other one, to make exactly these changes "
               "(`ork loop resume --allow-change`), including in a test file named here. The rest of the file is not allowed: "
               "this permission covers no other line, no other line end and no other file mode. A line number is the one at "
               "the time of the permission.")
CHANGE_FOR_ROLE = {
    "brief": "Do not ask for these changes again. The rules about what this round may write stay as they are.",
    "challenge": "That EDIT and CREATE leave such a file out is no finding.",
    "contract": "The criteria may need these changes.",
    "red": "This gives you no leave to make them: the rules about what the red round may write stay as they are.",
    "green": "You may make them, although your role forbids changes to test files: verify accepts them and nothing beyond.",
    "review": "That such a change lies outside the brief or in a test file is no finding. Still judge it like every other change.",
    "acceptance": "That such a change was made is no gap. Still judge it.",
    "judge": "Such a change is not out of scope.",
}


def changes(c, lid):
    """{path: [allowed change]} of loop lid, in the order in which they were allowed."""
    out = {}
    for r in c.execute("SELECT * FROM loop_changes WHERE loop=? ORDER BY id", (lid,)):
        out.setdefault(r["path"], []).append({"id": r["id"], "line": r["line"], "before": json.loads(r["before"]),
                                              "after": json.loads(r["after"]), "seen": bytes(r["seen"])})
    return out


def add_change(c, lid, path, change, seen):
    """Store change, shown on the file text seen. An earlier permission for the same change that is not made yet is
    replaced, so that it does not count twice."""
    now, i = _bare(_lines(seen)), change["line"] - 1
    after = [s.encode() for s in change["after"]]
    for old in changes(c, lid).get(path, ()):
        if (old["before"], old["after"]) != (change["before"], change["after"]):
            continue
        at = _positions(_bare(_lines(old["seen"])), now, old["line"] - 1, len(old["before"]))
        k = len(after)
        made = not old["before"] and any(now[p:p + k] == after or p >= k and now[p - k:p] == after for p in at)
        if old["seen"] == seen and old["line"] == change["line"] or i in at and not made:
            c.execute("DELETE FROM loop_changes WHERE id=?", (old["id"],))
    c.execute("INSERT INTO loop_changes(loop, path, line, before, after, seen) VALUES(?,?,?,?,?,?)",
              (lid, path, change["line"], json.dumps(change["before"]), json.dumps(change["after"]), seen))


def read_work(wt, path):
    """The bytes of the regular file path of worktree wt, reached through no link, else None."""
    parts = path.split("/")
    if os.path.isabs(path) or ".." in parts or ".git" in parts:
        return None
    try:
        full = os.path.join(os.path.realpath(wt), posixpath.normpath(path))
        if os.path.realpath(full) != full or not os.path.isfile(full):
            return None
        with open(full, "rb") as f:
            return f.read()
    except (OSError, ValueError):
        return None


def change_in(data, entry):
    """{line, before, after} of entry when it fits the file text data, else None."""
    line, before, after = entry.get("line"), entry.get("before"), entry.get("after")
    if data is None or type(line) is not int or line < 1:
        return None
    for side in (before, after):
        if not isinstance(side, list) or len(side) > MOST_LINES \
                or not all(isinstance(s, str) and "\n" not in s and "\r" not in s for s in side):
            return None
    try:
        data.decode("utf-8")
        old, _ = [s.encode() for s in before], [s.encode() for s in after]
    except UnicodeError:
        return None
    lines, i = _lines(data), line - 1
    if not (before or after) or i > len(lines) or _bare(lines[i:i + len(old)]) != old:
        return None
    return {"line": line, "before": before, "after": after}


def _lines(data):
    return re.findall(rb"[^\n]*\n|[^\n]+", data)


def _end(line):
    return b"\r\n" if line.endswith(b"\r\n") else b"\n" if line.endswith(b"\n") else b""


def _bare(lines):
    return [line[:len(line) - len(_end(line))] for line in lines]


def _positions(seen, now, i, n):
    """Where in now the change of n lines of seen at index i stands: the place moves with the lines around it."""
    where = {}
    for a, b, size in difflib.SequenceMatcher(None, seen, now, autojunk=False).get_matching_blocks():
        where.update((a + k, b + k) for k in range(size))
    if n:
        p = where.get(i)
        return [p] if p is not None and all(where.get(i + k) == p + k for k in range(n)) else []
    out = set()
    if i == 0:
        out.add(0)
    elif i - 1 in where:
        out.add(where[i - 1] + 1)
    if i == len(seen):
        out.add(len(now))
    elif i in where:
        out.add(where[i])
    return sorted(out)


def _applied(now, p, n, after):
    """The texts, as tuples of lines, that have the n lines of now at p replaced by after."""
    near = now[p] if n else now[p - 1] if p else now[0] if now else b""
    end = _end(near) or b"\n"
    head, new, tail = list(now[:p]), [s.encode() + end for s in after], list(now[p + n:])
    if head and new and not _end(head[-1]):
        head[-1] += end
    out = head + new + tail
    yield tuple(out)
    if now and out and not tail and not _end(now[-1]):
        yield (*out[:-1], _bare(out[-1:])[0])


def _beyond(base, head, allowed):
    """None when head is base with some of the allowed changes, each at most once and at its place; else what differs
    from the nearest such text."""
    results = {tuple(_lines(base)): None}
    for change in allowed:
        seen, n = _bare(_lines(change["seen"])), len(change["before"])
        for now in list(results):
            if len(results) > MOST_RESULTS:
                break
            for p in _positions(seen, _bare(now), change["line"] - 1, n):
                results.update(dict.fromkeys(_applied(now, p, n, change["after"])))
    want = tuple(_lines(head))
    if want in results:
        return None

    def differs(now):
        ops = difflib.SequenceMatcher(None, now, want, autojunk=False).get_opcodes()
        return ([line for tag, _, _, a, b in ops if tag != "equal" for line in want[a:b]],
                [line for tag, a, b, _, _ in ops if tag != "equal" for line in now[a:b]])

    added, removed = min((differs(now) for now in results), key=lambda d: len(d[0]) + len(d[1]))

    def named(lines):
        shown = ", ".join(repr(line.decode("utf-8", "replace").removesuffix("\n")) for line in lines[:MOST_NAMED])
        return shown + (f" and {len(lines) - MOST_NAMED} more" if len(lines) > MOST_NAMED else "")

    return "; ".join(f"{what} {named(lines)}" for what, lines in (("added", added), ("removed", removed)) if lines)


def _git(wt, *args):
    p = subprocess.run(["git", *git_safe_args(), "-C", wt, "--literal-pathspecs", *args], capture_output=True)
    if p.returncode:
        raise Failed(f"git {args[0]} failed ({p.returncode}) in {wt}\n{p.stderr.decode('utf-8', 'replace')}")
    return p.stdout


def _committed(wt, ref, path):
    """(mode, bytes) of the file path in commit ref, (None, b"") without one."""
    entry = _git(wt, "ls-tree", "-z", ref, "--", path).split(b"\t", 1)[0].split()
    if not entry or entry[1] != b"blob":
        return None, b""
    return entry[0].decode(), _git(wt, "cat-file", "blob", entry[2].decode())


def judge(c, lid, wt, base, head, paths):
    """(accepted, {path: problem}) for those of paths that have allowed changes: what head differs from base in them."""
    ok, held, allowed = set(), {}, changes(c, lid)
    for path in sorted(set(paths) & set(allowed)):
        (old_mode, old), (mode, new) = (_committed(wt, ref, path) for ref in (base, head))
        if mode is None:
            why = "the file is gone"
        elif mode != (old_mode or "100644"):
            why = f"file mode {old_mode or '100644'} -> {mode}"
        else:
            why = _beyond(old, new, allowed[path])
        if why is None:
            ok.add(path)
        else:
            held[path] = f"{path} goes beyond the changes a person allowed: {why}"
    return ok, held


def note(c, role, lid):
    """The sections of a round's prompt about the allowed files and changes; "" without any and for a role that is not
    told."""
    if role not in TOLD:
        return ""
    out, named, allowed = "", files(c, lid), changes(c, lid)
    if named:
        out += "\n\n" + "\n".join([f"{HEAD} {FOR_ROLE[role]}", *(f"- `{p}`" for p in named)])
    if allowed:
        rows = [f"- `{path}`, line {x['line']}: replace {json.dumps(x['before'], ensure_ascii=False)} with "
                f"{json.dumps(x['after'], ensure_ascii=False)}" for path, found in allowed.items() for x in found]
        out += "\n\n" + "\n".join([f"{CHANGE_HEAD} {CHANGE_FOR_ROLE[role]}", *rows])
    return out


def checked(typed, wt, trees, fixed, protected, option="--allow-file"):
    """The path of the repository that typed names exactly, or Refused. wt is the loop's worktree, trees(path) says
    whether a commit of the loop holds a folder there, fixed are the fixed tests of the brief round."""
    def refuse(why):
        raise Refused(f"{option} {typed}: {why}; no file is allowed and nothing is changed")

    if not typed or not typed.isprintable() or typed != typed.strip() or any(ch in typed for ch in "*?["):
        refuse("name one file exactly, without a pattern, a blank at either end or a control character")
    parts = typed.split("/")
    if typed.startswith("/") or ".." in parts:
        refuse("give the path inside the repository from its root, without `..`")
    path = posixpath.normpath(typed)
    hit = next((g for g in protected if match_globs(path, [g])), None)
    if hit:
        refuse(f"it matches loop.protected_globs ({hit}), so a loop never changes it")
    if ".git" in path.split("/") or path.split("/")[0] in NEVER:
        refuse("ork never lets a loop change it")
    if path in fixed:
        refuse("it is a fixed test of the brief round")
    names = path.split("/")
    if any(os.path.islink(os.path.join(wt, *names[:i])) for i in range(1, len(names))):
        refuse("a symbolic link leads to it: name the file by its own path")
    on_disk = os.path.join(wt, path)
    if parts[-1] in ("", ".") or path == "." or os.path.isdir(on_disk) and not os.path.islink(on_disk) or trees(path):
        refuse("it is a folder; name each file")
    return path
