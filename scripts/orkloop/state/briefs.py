"""The paths and keys of a brief: EDIT, CREATE, scope, hash, file."""
import hashlib
import os
import re

from . import core
from ..guards.guards import match_globs


def brief_hash(text):
    return hashlib.sha256((text or "").encode()).hexdigest()[:16]


def brief_key(text, accept):
    """The key of a brief-check: it counts only for the brief and the ACCEPT it ran."""
    return brief_hash(f"{text or ''}\0{accept or ''}")


def brief_file(job, n, text):
    """Write the task's brief from the database to the persistent briefs dir; its path."""
    path = os.path.join(core.BRIEFS, job, f"T{n}.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path) or open(path).read() != text:
        with open(path, "w") as f:
            f.write(text)
    return path


def file_problems(job, n, path, text):
    """At most one line: the brief file of task <job> T<n> was edited after task-add stored its text (#414). A file that
    is gone is no problem, dispatch writes it again."""
    try:
        with open(path or "", errors="replace") as f:
            same = f.read() == text
    except OSError:
        return []
    return [] if same else [f"{path} is not the stored brief: store it with ork task-add {job} {n} ... --brief {path}, or "
                            "delete the file to keep the stored brief"]


LIMIT = "NOT IN THIS TASK"
LIMIT_LINE = re.compile(rf"^{LIMIT}:[ \t]*(.*?)[ \t]*$", re.M)
LIMIT_LIKE = re.compile(rf"^[ \t>*`-]*{LIMIT}\b.*$", re.M | re.I)
WRAPPED = re.compile(rf"^{LIMIT}:.*\n[ \t]+(?!{LIMIT})\S.*$", re.M)
FENCED = re.compile(r"^(`{3,}(?!`)|~{3,}(?!~)).*?^\1", re.M | re.S)


def limits(text):
    """What a brief leaves out on purpose: the text of each line `NOT IN THIS TASK: <what>` at column 0 (#503). A line in
    a fenced block, such as an example or a diff, is no limit."""
    return [what for what in LIMIT_LINE.findall(FENCED.sub("", text or "")) if what]


def limit_problems(title, text):
    """Limit lines outside a fenced block that no round would read, or only in part, and limits below a title that
    closes its whole issue."""
    plain = FENCED.sub("", text or "")
    out = [f"`{line}` limits nothing: write `{LIMIT}: <what is left out>` on one line that starts with it"
           for line in LIMIT_LIKE.findall(plain) if not limits(line)]
    out += [f"`{both.splitlines()[1].strip()}` is lost: a limit is one line, so write all of it behind `{LIMIT}:`"
            for both in WRAPPED.findall(plain)]
    closes = re.match(r"#(\d+):", title or "")
    if closes and limits(text):
        out.append(f"the title closes #{closes.group(1)}, but the brief leaves something out ({LIMIT}): title the task "
                   f"without `#{closes.group(1)}:` in front and with `(part of #{closes.group(1)})` behind, or drop the line")
    return out


def brief_paths(text):
    out = []
    for line in text.splitlines():
        m = re.match(r"^(EDIT|CREATE):\s*(.*)$", line)
        if m:
            for e in m.group(2).split(","):
                e = re.sub(r":\d+(-\d+)?$", "", e.strip().strip("`").strip())
                if e and e != "none":
                    out.append(e)
    return out


def in_scope(path, entries):
    for e in entries:
        if any(ch in e for ch in "*?["):
            if match_globs(path, [e]):
                return True
        elif path == e or path.startswith(e.rstrip("/") + "/"):
            return True
    return False
