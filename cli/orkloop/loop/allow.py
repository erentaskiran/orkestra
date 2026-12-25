"""The files a person allowed one loop to change beside its brief (ork loop resume --allow-file)."""
import os
import posixpath

from ..guards.guards import match_globs
from ..state.core import Refused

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


def note(c, role, lid):
    """The section of a round's prompt about the allowed files; "" without one and for a role that is not told."""
    named = files(c, lid)
    if role not in TOLD or not named:
        return ""
    return "\n\n" + "\n".join([f"{HEAD} {FOR_ROLE[role]}", *(f"- `{p}`" for p in named)])


def checked(typed, wt, trees, fixed, protected):
    """The path of the repository that typed names exactly, or Refused. wt is the loop's worktree, trees(path) says
    whether a commit of the loop holds a folder there, fixed are the fixed tests of the brief round."""
    def refuse(why):
        raise Refused(f"--allow-file {typed}: {why}; no file is allowed and nothing is changed")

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
