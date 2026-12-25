#!/usr/bin/env python3
"""Fail when a Python, shell or YAML file has a comment line or a trailing comment.

A shebang on line 1 is not a comment. Python is read with tokenize, so a # inside a string never counts.
Shell and YAML are scanned with quote tracking: a # at the start of a word, outside quotes, starts a comment.

  check_comments.py            every tracked file
  check_comments.py --staged   the staged version of every added, copied, modified or renamed file
  check_comments.py PATH ...   these files
"""
import io
import subprocess
import sys
import tokenize

SHELLS = ("#!/bin/sh", "#!/bin/bash", "#!/usr/bin/env bash", "#!/usr/bin/env sh")


def kind(path, text):
    first = text.split("\n", 1)[0]
    if path.endswith(".py") or first.startswith("#!/usr/bin/env python"):
        return "py"
    if path.endswith((".sh", ".yml", ".yaml")) or first.startswith(SHELLS):
        return "sh"
    return None


def py_comments(text):
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT and not (tok.start[0] == 1 and tok.string.startswith("#!")):
                yield tok.start[0]
    except (tokenize.TokenError, SyntaxError, IndentationError) as e:
        sys.exit(f"cannot tokenize: {e}")


def sh_comments(text):
    for n, line in enumerate(text.split("\n"), 1):
        if n == 1 and line.startswith("#!"):
            continue
        quote, prev = None, " "
        for ch in line:
            if quote:
                if ch == quote:
                    quote = None
            elif ch in "'\"":
                quote = ch
            elif ch == "#" and prev in " \t":
                yield n
                break
            prev = ch


def check(path, text):
    k = kind(path, text)
    found = py_comments(text) if k == "py" else sh_comments(text) if k == "sh" else ()
    lines = text.split("\n")
    return [f"{path}:{n}: {lines[n - 1].strip()}" for n in found]


def git(*a):
    return subprocess.run(["git", *a], check=True, capture_output=True, text=True, errors="replace").stdout


def main(argv):
    if argv == ["--staged"]:
        paths = git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split("\0")
        files = [(p, git("show", f":{p}")) for p in paths if p]
    else:
        paths = argv or git("ls-files", "-z").split("\0")
        files = []
        for p in filter(None, paths):
            try:
                with open(p, encoding="utf-8") as f:
                    files.append((p, f.read()))
            except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
                continue
    bad = [hit for p, text in files for hit in check(p, text)]
    if bad:
        print("comment lines are not allowed:", *bad, sep="\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
