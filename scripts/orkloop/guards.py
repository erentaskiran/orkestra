"""ork loop guards: JUnit outcomes (T7), the T11 hidden-test marker set and leak filter, protected-file
globs (T5) and the pre-commit secret scan (L8). Standard library only; pure functions, no ork.db access."""
import posixpath
import re
import xml.etree.ElementTree as ET

# --- JUnit (design.md §6, T7) ------------------------------------------------------------------------------

_RANK = {"passed": 0, "skipped": 1, "failed": 2, "error": 3}


def parse_junit(xml_text):
    """Map each JUnit testcase id (`classname.name`, or `name`) to passed|failed|error|skipped (§6, T7)."""
    root = ET.fromstring(xml_text)
    out = {}
    for case in root.iter("testcase"):
        name = case.get("name", "")
        cls = case.get("classname", "")
        tid = f"{cls}.{name}" if cls else name
        if case.find("error") is not None:
            outcome = "error"
        elif case.find("failure") is not None:
            outcome = "failed"
        elif case.find("skipped") is not None:
            outcome = "skipped"
        else:
            outcome = "passed"
        if tid not in out or _RANK[outcome] > _RANK[out[tid]]:
            out[tid] = outcome
    return out


# --- T11 marker set and leak filter (design.md §6, §8, T11) ------------------------------------------------

_WS = re.compile(r"\s+")
_JSON_ESC = re.compile(r'\\(?:u([0-9a-fA-F]{4})|(["\\/bfnrt]))')
_JSON_CHR = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
# OSC sequences with their payload (hyperlinks; ended by BEL or ESC \), CSI sequences (colours), two-byte escapes
_ANSI = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])")
MIN_LINE = 12


def _collapse(s):
    return _WS.sub(" ", s).strip()


def _squash(s):
    return _WS.sub("", s)


def _json_unescape(s):
    s = _JSON_ESC.sub(lambda m: chr(int(m.group(1), 16)) if m.group(1) else _JSON_CHR[m.group(2)], s)
    return s.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _func_names(tid):
    base, bracket, param = tid.partition("[")
    func = re.split(r"::|\.|/", base)[-1]
    return {func, func + bracket + param} if func else set()


def _squash_map(s):
    """(s without whitespace, index in s of each kept character)."""
    idx = [i for i, c in enumerate(s) if not c.isspace()]
    return "".join(s[i] for i in idx), idx


def _found(needle, text, hay):
    """True when needle occurs in the squashed text at a token boundary: a word character at either end of the
    needle must not touch a word character of the original text, so `test_parse` is not in `test_parse_commas`."""
    squashed, idx = hay
    start = squashed.find(needle)
    while start >= 0:
        end = start + len(needle) - 1
        before = text[idx[start] - 1] if idx[start] > 0 else ""
        after = text[idx[end] + 1] if idx[end] + 1 < len(text) else ""
        head_ok = not (needle[0].isalnum() or needle[0] == "_") or not (before.isalnum() or before == "_")
        tail_ok = not (needle[-1].isalnum() or needle[-1] == "_") or not (after.isalnum() or after == "_")
        if head_ok and tail_ok:
            return True
        start = squashed.find(needle, start + 1)
    return False


def marker_set(hidden_files, test_ids, exclude_lines=()):
    """Build the per-loop T11 marker set: source lines >= 12 chars, test ids, function names, paths (§6).

    exclude_lines are lines of the visible and base files; a hidden line equal to one of them (after whitespace
    collapse) is shared boilerplate, not a marker."""
    skip = {_collapse(x) for x in exclude_lines}
    markers = set()
    for path, text in hidden_files.items():
        for p in (path, posixpath.basename(path)):
            if p:
                markers.add(p)
        for line in text.splitlines():
            line = _collapse(line)
            if len(line) >= MIN_LINE and line not in skip:
                markers.add(line)
    for tid in test_ids:
        if tid:
            markers.add(tid)
            markers |= _func_names(tid)
    return markers


def find_markers(text, markers):
    """Return the T11 markers found in text, ignoring whitespace, ANSI escape sequences and JSON string escaping
    (T11, §8). Escapes go before the token-boundary check: `\\x1b[1mtest_x` must not read as `mtest_x`."""
    variants = [_ANSI.sub("", text)]
    while len(variants) < 4:
        nxt = _ANSI.sub("", _json_unescape(variants[-1]))
        if nxt == variants[-1]:
            break
        variants.append(nxt)
    hay = [_squash_map(v) for v in variants]
    hits = []
    for m in markers:
        needle = _squash(m)
        if needle and any(_found(needle, v, h) for v, h in zip(variants, hay)):
            hits.append(m)
    return sorted(hits)


def strip_checklist_item5(result):
    """Return a copy of a review result without gaming_check item 5, the only place hidden ids may appear (§8)."""
    out = dict(result)
    if isinstance(out.get("gaming_check"), list):
        out["gaming_check"] = [g for g in out["gaming_check"] if not (isinstance(g, dict) and g.get("item") == 5)]
    return out


# --- protected and test-file globs (design.md §13, T5) -----------------------------------------------------

_GLOB_CACHE = {}


def _glob_re(glob):
    g = glob.strip()
    if g.endswith("/"):
        g += "**"
    if g.startswith("/"):
        g = g[1:]
    elif "/" not in g:
        g = "**/" + g
    i, n, parts = 0, len(g), []
    while i < n:
        if g.startswith("**/", i):
            parts.append("(?:.*/)?")
            i += 3
        elif g.startswith("**", i):
            parts.append(".*")
            i += 2
        elif g[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif g[i] == "?":
            parts.append("[^/]")
            i += 1
        elif g[i] == "[" and "]" in g[i + 2:]:
            j = g.index("]", i + 2)
            body = g[i + 1:j]
            if body.startswith("!"):
                body = "^" + body[1:]
            parts.append("[" + body.replace("\\", "\\\\") + "]")
            i = j + 1
        else:
            parts.append(re.escape(g[i]))
            i += 1
    return re.compile("".join(parts) + r"\Z")


def match_globs(path, globs):
    """True when a repo-relative POSIX path matches any glob; gitignore style, `**` spans directories (§13, T5)."""
    for g in globs:
        if not g.strip():
            continue
        rx = _GLOB_CACHE.get(g)
        if rx is None:
            rx = _GLOB_CACHE[g] = _glob_re(g)
        if rx.match(path):
            return True
    return False


def changed_protected(changed, globs):
    """Return the changed paths (added, edited, deleted or either side of a rename) that match a glob (T5)."""
    return [p for p in changed if match_globs(p, globs)]


# --- secret scan before commit (L8) ------------------------------------------------------------------------

SECRET_PATTERNS = (
    ("github-token", re.compile(r"ghp_[A-Za-z0-9]{36}")),
    ("github-pat", re.compile(r"github_pat_[A-Za-z0-9_]{22,}")),
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("aws-access-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
)


def secret_hits(diff_text, extra_secrets):
    """Scan every `+` line of a unified diff (headers too) for known secret values and token shapes; hits name no value (L8).
    Lines end at \\n only, as git writes them: str.splitlines would also break at \\r, \\x0b, \\x1c and more, and a
    secret after one of those would sit on a piece that does not start with `+`."""
    secrets = [s.strip() for s in extra_secrets if s and s.strip()]
    hits = []
    for k, line in enumerate(diff_text.split("\n"), 1):
        if not line.startswith("+"):
            continue
        body = line[1:]
        for idx, s in enumerate(secrets, 1):
            if s in body:
                hits.append(f"known secret {idx} at diff line {k}")
        for label, rx in SECRET_PATTERNS:
            if rx.search(body):
                hits.append(f"{label} at diff line {k}")
    return hits
