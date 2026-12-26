"""The hunks of a merged change as pieces of code, for ork loose (#757): bytes in, bytes out."""
import io
import re
import tokenize


DOCUMENTS = (".md", ".markdown", ".rst", ".adoc")
PYTHON = (".py", ".pyi")
HEREDOC = (".sh", ".bash", ".zsh", ".rb")
SLASH = (".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp", ".java", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
         ".go", ".rs", ".swift", ".kt", ".cs", ".scala", ".dart")
DASH = (".sql",)
HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def document(path):
    return path.lower().endswith(DOCUMENTS)


def split_lines(data):
    """The lines of data with their ends, split at newlines only, as git counts them."""
    parts = data.split(b"\n")
    return [p + b"\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def comment_lines(path, data):
    """The numbers of the lines that hold only a comment of the language that the name of the file gives."""
    name, lines = path.lower(), split_lines(data)
    if name.endswith(PYTHON):
        try:
            found = {t.start[0] for t in tokenize.tokenize(io.BytesIO(data).readline)
                     if t.type == tokenize.COMMENT and not t.line[:t.start[1]].strip()}
        except (SyntaxError, ValueError, LookupError, tokenize.TokenError):
            return set()
    else:
        if name.endswith(HEREDOC):
            mark, end = b"#", next((n for n, line in enumerate(lines) if b"<<" in line), len(lines))
        elif name.endswith(SLASH):
            mark, end = b"//", len(lines)
        elif name.endswith(DASH):
            mark, end = b"--", len(lines)
        else:
            return set()
        found = {n for n, line in enumerate(lines[:end], 1) if line.strip().startswith(mark)}
    if lines and lines[0].startswith(b"#!"):
        found.discard(1)
    return found


def hunks(patch):
    """((old start, old count, new start, new count), body) of each hunk of a unified diff."""
    out, lines, i = [], patch.split(b"\n"), 0
    while i < len(lines):
        m = HUNK.match(lines[i])
        i += 1
        if not m:
            continue
        at = tuple(1 if g is None else int(g) for g in m.groups())
        old, new, body = at[1], at[3], []
        while old > 0 or new > 0:
            line = lines[i]
            i += 1
            if line.startswith(b"\\"):
                continue
            body.append(line)
            old -= not line.startswith(b"+")
            new -= not line.startswith(b"-")
        out.append((at, body))
    return out


def positions(at, body):
    """The numbers in the new file of the added lines of a hunk, and for each place where lines were only removed the
    line after which they stood (0 at the top)."""
    number = at[2] if at[3] else at[2] + 1
    found, anchor, added = set(), None, False
    for line in [*body, b" "]:
        if line.startswith(b"+"):
            found.add(number)
            added = True
        elif line.startswith(b"-"):
            anchor = number - 1 if anchor is None else anchor
            continue
        else:
            if anchor is not None and not added:
                found.add(anchor)
            anchor, added = None, False
        number += 1
    return found


def noise(at, body, old_comments, new_comments):
    """Whether every changed line of the hunk is blank or a comment."""
    old, new = at[0], at[2]
    for line in body:
        sign = line[:1]
        if sign == b"-" and line[1:].strip() and old not in old_comments:
            return False
        if sign == b"+" and line[1:].strip() and new not in new_comments:
            return False
        old += sign != b"+"
        new += sign != b"-"
    return True


def undone(new, old, at):
    """The new content with the old lines of one hunk back."""
    new_lines, old_lines = split_lines(new), split_lines(old)
    a, b, c, d = at
    start, first = c - 1 if d else c, a - 1 if b else a
    return b"".join(new_lines[:start] + old_lines[first:first + b] + new_lines[start + d:])
