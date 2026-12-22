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
