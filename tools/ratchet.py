#!/usr/bin/env python3
"""Lint ratchet: runs ruff on the Python code at a base commit and now, and names what got worse.
Usage: python3 tools/ratchet.py BASE [TREE]   (at the top of the repository; without TREE the files as they are here)
A finding belongs to the innermost function around it. A function that moved to another file keeps what it had there.
The size of a function (SIZE lines) is only reported: no study and no replay shows that a limit on it prevents defects.
ruff.toml comes from the base commit; take this file from it too, then a change cannot weaken its own check.
Exit 0: no FAILED line. Exit 1: a FAILED line for each function with a new finding, or for a syntax error. Exit 2: the check itself did not work."""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter

CODE = ("cli/ork.py", "cli/orkloop", "tools", "scripts")
VERSION = "0.17.8"
INSTALL = (f"ruff {VERSION} is not on PATH. Install it: uv tool install ruff=={VERSION} (or pipx install ruff=={VERSION}).\n"
           "The sandbox of ork loop follows no link into another folder, so its machine also needs a copy: "
           f'cp "$(readlink -f "$(command -v ruff)")" ~/.local/bin/ruff-{VERSION}')
MAX_LINES = 20
SYNTAX = "syntax"
MEASURE = re.compile(r"\((\d+) > (\d+)\)")
LINE = re.compile(r"\bline \d+")
WORDS = {"C901": "complexity", "PLR0912": "branches", "PLR0915": "statements"}
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
FIX = "To repair: correct the code at the line. A suppression comment does not count."
INFO = "SIZE lines are for information: they stop nothing and need no repair."


class Broken(Exception):
    pass


def run(argv, **kw):
    try:
        p = subprocess.run(argv, capture_output=True, **kw)
    except OSError as e:
        raise Broken(f"cannot run {argv[0]}: {e.strerror}") from e
    if p.returncode:
        raise Broken(f"{argv[0]} ended with exit {p.returncode}: {p.stderr.decode(errors='replace').strip()[:500]}")
    return p.stdout


def program():
    """The ruff of VERSION: ruff-<VERSION>, so that two versions can be there while loops of an older base run, or ruff."""
    for name in (f"ruff-{VERSION}", "ruff"):
        path = shutil.which(name)
        if path and run([path, "--version"]).split()[1:2] == [VERSION.encode()]:
            return path
    raise Broken(INSTALL)


def ruff(root, config):
    """ruff's findings for the code under root as (path from root, code, message, line). A syntax error has no code of its own,
    and neither has a crash of ruff. E902 is a file that ruff did not read: bytes that are not UTF-8 are a syntax error too."""
    top = os.path.realpath(root)
    there = [path for path in CODE if os.path.exists(os.path.join(top, path))]
    if not there:
        return []
    out = run([program(), "check", "--config", config, "--no-cache", "--no-respect-gitignore", "--ignore-noqa", "--exit-zero",
               "--extend-select", "E902", "--output-format", "json", *there], cwd=top)
    found = []
    for x in json.loads(out):
        path, code, message = os.path.relpath(os.path.realpath(os.path.join(top, x["filename"])), top), x["code"], x["message"]
        if code is None and x["name"] == "invalid-syntax" or code == "E902" and "UTF-8" in message:
            code = SYNTAX
        elif code in (None, "E902"):
            raise Broken(f"ruff did not check {path}: {message}")
        found.append((path, code, message, x["location"]["row"]))
    return found


def scopes_of(path):
    """(first line, last line, qualified name) of each function and class in the file at path."""
    with open(path, encoding="utf-8") as f:
        todo, found = [(ast.parse(f.read(), path), "")], []
    while todo:
        node, prefix = todo.pop()
        for child in ast.iter_child_nodes(node):
            name = prefix
            if isinstance(child, SCOPES):
                name = f"{prefix}.{child.name}".lstrip(".")
                found.append((child.lineno, child.end_lineno, name))
            todo.append((child, name))
    return found


class Tree:
    """The findings of one tree under the key (file, function, code, message): how many, and the measured value of a
    message such as "`f` is too complex (12 > 10)", whose key has the measure's name instead. No key holds a line number.
    A file with a syntax error has no functions: its findings stand outside of them, and no function counts as moved from it."""

    def __init__(self, root, findings):
        self.root = root
        self.broken = {path for path, code, _, _ in findings if code == SYNTAX}
        self.scopes = {path: [] for path in self.broken}
        self.counts, self.values, self.rows, self.limits = Counter(), {}, {}, {}
        for path, code, message, row in findings:
            measure = MEASURE.search(message)
            key = (path, self.scope(path, row), code, WORDS.get(code, code) if measure else LINE.sub("another line", message))
            self.counts[key] += 1
            self.rows[key] = row
            if measure:
                self.values[key] = max(self.values.get(key, 0), int(measure[1]))
                self.limits[key] = int(measure[2])

    def names(self, path):
        if path not in self.scopes:
            full = os.path.join(self.root, path)
            self.scopes[path] = scopes_of(full) if os.path.exists(full) else None
        return self.scopes[path]

    def scope(self, path, row):
        inside = [s for s in self.names(path) if s[0] <= row <= s[1]]
        return max(inside)[2] if inside else ""

    def has(self, path, name):
        found = self.names(path)
        return found is not None and (not name or any(s[2] == name for s in found))


def origin(key, base, head, used):
    """The key that key's function had in base: the same, or that of a file which lost the function since; of several
    the one with the nearest value, each once."""
    if base.has(*key[:2]):
        return key
    lost = [k for k in sorted(base.counts) if k[1:] == key[1:] and k not in used and k[0] not in head.broken and not head.has(*k[:2])]
    if not lost:
        return key
    old = min(lost, key=lambda k: abs(base.values.get(k, 0) - head.values.get(key, 0)))
    used.add(old)
    return old


def worse(base, head):
    """(whether it stops the change, place, what) of each finding that head has beyond base, and of each syntax error."""
    used, out = set(), []
    for key in sorted(head.counts):
        path, name, code, message = key
        old = origin(key, base, head, used)
        place = f"{path}:{head.rows[key]} {name or 'outside a function'}"
        if key in head.values:
            now, limit = head.values[key], head.limits[key]
            known = base.has(*old[:2])
            before = base.values.get(old, limit if known else 0)
            if now > max(before, limit):
                was = before if old in base.values else f"at most {limit}" if known else "new function"
                out.append((code not in WORDS, place, f"{message} {was} -> {now} (limit {limit})"))
        elif code == SYNTAX or head.counts[key] > base.counts[old]:
            out.append((True, place, f"{code} {message}, {base.counts[old]} -> {head.counts[key]}"))
    return out


def report(found):
    for mark, stops, how in (("FAILED", True, FIX), ("SIZE", False, INFO)):
        lines = {}
        for _, place, what in (x for x in found if x[0] == stops):
            lines.setdefault(place, []).append(what)
        for place in list(lines)[:MAX_LINES]:
            print(f"{mark} {place}: {'; '.join(lines[place])}")
        if len(lines) > MAX_LINES:
            print(f"{mark} {len(lines) - MAX_LINES} more")
        if lines:
            print(how)
    return 1 if any(stops for stops, _, _ in found) else 0


def extract(tree, folder):
    """The code of tree in folder. A base from before cli/ and tools/ has all of it in scripts/."""
    os.mkdir(folder)
    there = run(["git", "ls-tree", "--name-only", tree, "--", *CODE]).decode().splitlines()
    run(["tar", "x", "-C", folder], input=run(["git", "archive", tree, *there, "ruff.toml"]))
    return folder


def check(base, tree=None):
    with tempfile.TemporaryDirectory() as tmp:
        old = extract(base, os.path.join(tmp, "old"))
        new = extract(tree, os.path.join(tmp, "new")) if tree else "."
        config = os.path.join(old, "ruff.toml")
        return report(worse(Tree(old, ruff(old, config)), Tree(new, ruff(new, config))))


def main(argv):
    if len(argv) not in (2, 3) or argv[1].startswith("-"):
        print("usage: ratchet.py BASE [TREE]", file=sys.stderr)
        return 2
    try:
        return check(*argv[1:])
    except Exception as e:
        print(f"ratchet: {type(e).__name__}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
