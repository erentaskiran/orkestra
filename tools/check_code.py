#!/usr/bin/env python3
"""Checks of our own for the Python code, for defects we had and no ruff rule sees. Each one is a function in CHECKS.

  check_code.py            every tracked file
  check_code.py --staged   the staged version of every added, copied, modified or renamed file
  check_code.py PATH ...   these files

A check gets the ast of a file and yields the lines it objects to. The first line of its docstring is
`<name> (#<issue>): <what is wrong>; <what to do>`, and that is its message. BAD and GOOD are one example each. To add a check,
write these three; to remove one, delete them.
Code that is right although a check objects goes into ALLOWED: (check, file, function): reason. ork runs this file as it is at the
base of a change, so a change cannot excuse itself: the entry counts once it is merged."""
import ast
import subprocess
import sys

ALLOWED = {}
CODE = ("cli/ork.py", "cli/orkloop/", "tools/", "scripts/")
STARTS = ("run", "Popen", "check_output")


def decode(tree):
    """decode (#380): one byte of output that is not UTF-8 raises here; add errors="replace", or read bytes"""
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in STARTS and ast.unparse(n.func.value) == "subprocess":
            given = {k.arg for k in n.keywords}
            if given & {"text", "encoding", "universal_newlines"} and not given & {"errors", None}:
                yield n.lineno


CHECKS = (decode,)
BAD = {
    "decode": "p = subprocess.run(cmd, capture_output=True, text=True, timeout=5)\n",
}
GOOD = {
    "decode": "p = subprocess.run(cmd, capture_output=True, text=True, errors='replace')\nq = subprocess.run(cmd, capture_output=True)\n",
}


def place(tree, line):
    """The innermost function or class around a line, "" outside of them."""
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    inside = [(n.lineno, n.name) for n in ast.walk(tree) if isinstance(n, kinds) and n.lineno <= line <= n.end_lineno]
    return max(inside)[1] if inside else ""


def look(path, text, allowed=ALLOWED):
    """One text for each finding in a file of CODE."""
    if not (path.startswith(CODE) and path.endswith(".py")):
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    return [f"FAILED {path}:{line} {place(tree, line)}: {check.__doc__.splitlines()[0]}" for check in CHECKS
            for line in check(tree) if (check.__name__, path, place(tree, line)) not in allowed]


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True, errors="replace").stdout


def texts(argv):
    if argv == ["--staged"]:
        for path in filter(None, git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split("\0")):
            yield path, git("show", f":{path}")
        return
    for path in argv or filter(None, git("ls-files", "-z", *CODE).split("\0")):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                yield path, f.read()
        except (FileNotFoundError, IsADirectoryError):
            continue


def main(argv):
    found = [line for path, text in texts(argv) for line in look(path, text)]
    print(*found, sep="\n", end="\n" if found else "")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
