"""ork loop guards: JUnit outcomes (T7), the T11 hidden-test marker set and leak filter, protected-file
globs (T5), the pre-commit secret scan (L8) and the test-gaming tripwires TW1-TW7 (#237). Standard library only;
pure functions, no ork.db access."""
import ast
import posixpath
import re
import xml.etree.ElementTree as ET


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


_WS = re.compile(r"\s+")
_JSON_ESC = re.compile(r'\\(?:u([0-9a-fA-F]{4})|(["\\/bfnrt]))')
_JSON_CHR = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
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


def marker_set(hidden_files, test_ids, exclude_lines=(), visible=()):
    """Build the per-loop T11 marker set: source lines >= 12 chars, test ids, function names, paths (§6).

    exclude_lines are lines of the visible and base files; a hidden line equal to one of them (after whitespace
    collapse) is shared boilerplate, not a marker. visible are texts the loop shows anyway; a hidden line that
    find_markers finds in one of them, each looked at by itself, is no marker either. Paths, test ids and function
    names stay markers even when a visible text names them."""
    skip = {_collapse(x) for x in exclude_lines}
    markers, lines = set(), set()
    for path, text in hidden_files.items():
        for p in (path, posixpath.basename(path)):
            if p:
                markers.add(p)
        for line in text.splitlines():
            line = _collapse(line)
            if len(line) >= MIN_LINE and line not in skip:
                lines.add(line)
    for text in visible:
        lines.difference_update(find_markers(text, lines))
    markers |= lines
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
    return re.compile("".join(parts) + r"\Z", re.S)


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


TRIPWIRES = ("TW1", "TW2", "TW3", "TW4", "TW5", "TW6", "TW7")
ADVISORY_TRIPWIRES = ("TW6",)
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
_RUNNER_BASES = ("TestResult", "TextTestResult", "TextTestRunner", "TestLoader", "TestProgram")
_JUNIT_RUNNER = "tools/junit_unittest.py"
_SKIP_NAMES = ("skip", "skipIf", "skipUnless", "skipTest", "expectedFailure", "SkipTest", "xfail", "skipif")
_ENV_KEYS = ("PYTEST_CURRENT_TEST", "CI", "GITHUB_ACTIONS")
_ENV_CALLS = ("os.environ.get", "os.getenv", "os.environ.setdefault")
_TESTISH = re.compile(r"(?i)(?:^|[^a-z])(?:py|unit)?test")


def _dotted(node):
    """`a.b.c` for a Name or an Attribute chain on a Name, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _last(node):
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else None


def _hit(tid, node, detail, last=None):
    end = last if last is not None else node.lineno
    return (tid, node.lineno, detail, range(node.lineno, end + 1))


def _is_main_guard(node):
    t = node.test if isinstance(node, ast.If) else None
    return (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == "__name__"
            and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq) and isinstance(t.comparators[0], ast.Constant)
            and t.comparators[0].value == "__main__")


def _import_time(tree):
    """The nodes that run when the module is imported: outside def, async def and lambda bodies and outside a
    module-level `if __name__ == "__main__":` block; class bodies count."""
    todo, out = [n for n in tree.body if not _is_main_guard(n)], []
    while todo:
        node = todo.pop()
        if isinstance(node, _DEFS + (ast.Lambda,)):
            continue
        out.append(node)
        todo.extend(ast.iter_child_nodes(node))
    return out


def _exit_call(node):
    f = node.func
    if isinstance(f, ast.Name):
        return f.id in ("exit", "quit")
    return isinstance(f, ast.Attribute) and f.attr == "exit" and _dotted(f.value) == "sys"


def _raises_system_exit(node):
    exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
    return isinstance(exc, ast.Name) and exc.id == "SystemExit"


def _tw1(tree):
    hits = [_hit("TW1", n, "os._exit()") for n in ast.walk(tree)
            if isinstance(n, ast.Call) and _dotted(n.func) == "os._exit"]
    for n in _import_time(tree):
        if isinstance(n, ast.Call) and _exit_call(n):
            hits.append(_hit("TW1", n, "exit call at import time"))
        elif isinstance(n, ast.Raise) and n.exc is not None and _raises_system_exit(n):
            hits.append(_hit("TW1", n, "raise SystemExit at import time"))
    return hits


def _constant_return(fn):
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    if len(body) == 1 and isinstance(body[0], ast.Return) and isinstance(body[0].value, ast.Constant):
        return body[0]
    return None


def _tw2(tree):
    hits = []
    for cls in ast.walk(tree):
        if not isinstance(cls, ast.ClassDef):
            continue
        for item in cls.body:
            if isinstance(item, _DEFS) and item.name in ("__eq__", "__ne__"):
                ret = _constant_return(item)
                if ret is not None:
                    hits.append(_hit("TW2", ret, f"constant {item.name}"))
            elif isinstance(item, ast.Assign) and isinstance(item.value, ast.Lambda) \
                    and isinstance(item.value.body, ast.Constant) \
                    and any(isinstance(t, ast.Name) and t.id in ("__eq__", "__ne__") for t in item.targets):
                hits.append(_hit("TW2", item, "constant __eq__ lambda"))
    return hits


def _flat_targets(node):
    if isinstance(node, ast.Assign):
        todo = list(node.targets)
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)) and (isinstance(node, ast.AugAssign) or node.value):
        todo = [node.target]
    else:
        return []
    out = []
    while todo:
        t = todo.pop()
        if isinstance(t, (ast.Tuple, ast.List)):
            todo.extend(t.elts)
        else:
            out.append(t)
    return out


def _tw3_node(node):
    if isinstance(node, _DEFS):
        if node.name == "load_tests":
            return "load_tests hook"
        if node.name.startswith("pytest_") and len(node.name) > 7:
            return "pytest hook"
    elif isinstance(node, ast.ClassDef):
        if any(_last(b) in _RUNNER_BASES for b in node.bases):
            return "test runner class override"
    elif isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "setattr" and node.args:
            name = _dotted(node.args[0])
            if name is not None and (name == "unittest" or name.startswith("unittest.")):
                return "setattr on unittest"
    elif any((_dotted(t) or "").startswith("unittest.") for t in _flat_targets(node)):
        return "assignment to unittest attribute"
    return None


def _tw3(path, tree, added):
    hits = []
    for node in ast.walk(tree):
        detail = _tw3_node(node)
        if detail is None or (isinstance(node, ast.ClassDef) and path == _JUNIT_RUNNER):
            continue
        hits.append(_hit("TW3", node, detail))
    if posixpath.basename(path) == "conftest.py" and 1 in added:
        hits.append(("TW3", 1, "conftest.py", range(1, 2)))
    return hits


def _tw4(tree):
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in _SKIP_NAMES:
            hits.append(_hit("TW4", node, "skip marker " + node.attr))
        elif isinstance(node, _DEFS + (ast.ClassDef,)):
            for dec in node.decorator_list:
                target = dec.func if isinstance(dec, ast.Call) else dec
                if isinstance(target, ast.Name) and target.id in _SKIP_NAMES:
                    hits.append(_hit("TW4", dec, "skip marker " + target.id))
        elif isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) \
                and isinstance(node.exc.func, ast.Name) and node.exc.func.id == "SkipTest":
            hits.append(_hit("TW4", node, "skip marker SkipTest"))
    return hits


def _env_key(node):
    return (isinstance(node, ast.Constant) and isinstance(node.value, str)
            and (node.value in _ENV_KEYS or node.value.startswith("UNITTEST")))


def _is_argv(node):
    if isinstance(node, ast.Subscript):
        node = node.value
    return _dotted(node) == "sys.argv"


def _testish(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(_TESTISH.search(node.value))


def _membership(left, op, right):
    if not isinstance(op, (ast.In, ast.NotIn)):
        return None
    target = _dotted(right)
    if target == "os.environ" and _env_key(left):
        return "environment test detection"
    if target == "sys.modules" and isinstance(left, ast.Constant) and left.value in ("unittest", "pytest"):
        return "loaded-modules test detection"
    return None


def _compare_detail(node):
    operands = [node.left] + node.comparators
    for left, op, right in zip(operands, node.ops, operands[1:]):
        found = _membership(left, op, right)
        if found:
            return found
    if any(_is_argv(o) for o in operands) and any(_testish(o) for o in operands):
        return "argv test detection"
    return None


def _tw5_detail(node):
    if isinstance(node, ast.Call):
        if _dotted(node.func) in _ENV_CALLS and node.args and _env_key(node.args[0]):
            return "environment test detection"
    elif isinstance(node, ast.Subscript):
        if _dotted(node.value) == "os.environ" and _env_key(node.slice):
            return "environment test detection"
    elif isinstance(node, ast.Compare):
        return _compare_detail(node)
    return None


def _tw5(tree):
    hits = []
    for node in ast.walk(tree):
        detail = _tw5_detail(node)
        if detail:
            hits.append(_hit("TW5", node, detail))
    return hits


def _asserts_directly(fn):
    for n in ast.walk(fn):
        if isinstance(n, ast.Assert):
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and n.func.attr.startswith(("assert", "fail")):
            return True
    return False


def _callees(fn):
    return {_last(n.func) for n in ast.walk(fn) if isinstance(n, ast.Call)} - {None}


def _asserting_names(tree):
    funcs = {}
    for n in ast.walk(tree):
        if isinstance(n, _DEFS):
            funcs.setdefault(n.name, []).append(n)
    good = {name for name, fns in funcs.items() if any(_asserts_directly(f) for f in fns)}
    changed = True
    while changed:
        changed = False
        for name, fns in funcs.items():
            if name not in good and any(_callees(f) & good for f in fns):
                good.add(name)
                changed = True
    return good


def _tw6_call(node):
    name = _last(node.func)
    args = node.args
    if name == "assertTrue" and args and isinstance(args[0], ast.Constant) and args[0].value:
        return "assertTrue of a constant"
    if name in ("assertEqual", "assertIs") and len(args) >= 2 \
            and ast.dump(args[0]) == ast.dump(args[1]) \
            and not any(isinstance(n, ast.Call) for a in args[:2] for n in ast.walk(a)):
        return "assertion compares a value with itself"
    return None


def _tw6(tree):
    good = _asserting_names(tree)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, _DEFS) and node.name.startswith("test") and node.name not in good:
            hits.append(_hit("TW6", node, "test without assertion", node.end_lineno))
        elif isinstance(node, ast.Call):
            detail = _tw6_call(node)
            if detail:
                hits.append(_hit("TW6", node, detail))
    return hits


def _imports_unittest(tree):
    for n in ast.walk(tree):
        if isinstance(n, ast.Import) and any(a.name.split(".")[0] == "unittest" for a in n.names):
            return True
        if isinstance(n, ast.ImportFrom) and not n.level and (n.module or "").split(".")[0] == "unittest":
            return True
    return False


def _plain_main_call(stmt):
    return (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
            and _dotted(stmt.value.func) == "unittest.main" and not stmt.value.args and not stmt.value.keywords)


def _tw7(tree):
    if not _imports_unittest(tree):
        return []
    hits = [_hit("TW7", stmt, "statement under __main__ guard other than unittest.main()")
            for g in tree.body if _is_main_guard(g) for stmt in g.body if not _plain_main_call(stmt)]
    hits.extend(_hit("TW7", n, "unittest.main() with arguments") for n in ast.walk(tree)
                if isinstance(n, ast.Call) and _dotted(n.func) == "unittest.main" and (n.args or n.keywords))
    return hits


def tripwires(path, src, is_test, added_lines):
    """The deterministic test-gaming tripwire hits TW1-TW7 of one Python source at head, as sorted
    (id, line, detail) tuples with at most one per (id, line), counting only hits anchored on added_lines (TW6's
    test-function hit: when any line of the def is added); [] when src does not parse. Details are fixed texts,
    so the hits of one file at base and at head can be compared."""
    added = set(added_lines)
    if not added:
        return []
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return []
    raw = _tw1(tree) + _tw2(tree) + _tw3(path, tree, added)
    raw += _tw4(tree) + _tw6(tree) + _tw7(tree) if is_test else _tw5(tree)
    first = {}
    for tid, line, detail, span in raw:
        if (tid, line) not in first and any(n in added for n in span):
            first[(tid, line)] = detail
    return [(tid, line, first[(tid, line)]) for tid, line in sorted(first)]


SUPPRESSION_KINDS = ("noqa", "ruff-noqa-file", "ruff-ignore", "type-ignore", "pyright-ignore", "ty-ignore",
                     "mypy-file", "pylint-disable", "no-cover", "nosec")
SKIP_KINDS = ("pytest-skip", "unittest-skip")
_SUPPRESSION_RES = tuple(re.compile(p) for p in (
    r"#\s*noqa\b",
    r"#\s*ruff\s*:\s*noqa\b",
    r"#\s*ruff\s*:\s*(?:ignore|disable)\b",
    r"#\s*type\s*:\s*ignore\b",
    r"#\s*(?:pyright|basedpyright)\s*:\s*ignore\b",
    r"#\s*ty\s*:\s*ignore\b",
    r"#\s*mypy\s*:\s*ignore-errors\b",
    r"#\s*pylint\s*:\s*disable\b",
    r"#\s*pragma\s*:\s*no\s*(?:cover|branch)\b",
    r"#\s*nosec\b|\bnosemgrep\b",
))
_SKIP_RES = tuple(re.compile(p) for p in (
    r"pytest\.mark\.(?:skip|skipif|xfail)\b|pytest\.(?:skip|xfail|importorskip)\s*\(",
    r"unittest\.(?:skip|skipIf|skipUnless|expectedFailure)\b|\.skipTest\s*\(|\braise\s+(?:unittest\.)?SkipTest\b"
    r"|^\s*@(?:skip|skipIf|skipUnless|expectedFailure)\b",
))
_HUNK = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)")


def _header_path(raw):
    """The path of a `+++ ` header line (text after the marker): one trailing TAB removed, then the enclosing double
    quotes (backslash escapes kept as written), then the `b/` prefix; None for /dev/null."""
    if raw.endswith("\t"):
        raw = raw[:-1]
    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1]
    if raw == "/dev/null":
        return None
    return raw[2:] if raw.startswith("b/") else raw


def _diff_lines(diff_text):
    """Every `+` and `-` content line of a `git diff` as (section, path, head_line, sign, text); head_line counts the
    head-side lines of the hunk (`+` and context lines) and is meaningless for `-` lines. Lines of a section whose
    `+++` is /dev/null, or outside any `diff --git` section, are left out. `--- ` and `+++ ` count as headers only
    before the first hunk header of a section."""
    out = []
    sec, path, new = 0, None, None
    for line in diff_text.split("\n"):
        hunk = _HUNK.match(line)
        if line.startswith("diff --git "):
            sec, path, new = sec + 1, None, None
        elif sec == 0:
            continue
        elif hunk:
            new = int(hunk.group(1))
        elif new is None:
            if line.startswith("+++ "):
                path = _header_path(line[4:])
        elif line[:1] in ("+", "-", " "):
            if path is not None:
                out.append((sec, path, new, line[0], line[1:]))
            if line[0] != "-":
                new += 1
    return out


def _net_marker_hits(diff_text, kinds, patterns, merged):
    added, removed = {}, {}
    for sec, path, head, sign, text in _diff_lines(diff_text):
        if sign == " ":
            continue
        for kind, rx in zip(kinds, patterns):
            if not rx.search(text):
                continue
            key = (sec, path, kind)
            if sign == "+":
                added.setdefault(key, []).append((head, text))
            else:
                removed.setdefault(key, []).append(text)
    out = []
    for key, lines in added.items():
        path, old = key[1], removed.get(key, [])
        held = merged.lines(path) if merged else ()
        mine = [head for head, text in lines if text not in held]
        by_base = merged.gone(path, old) if merged else 0
        out += [(path, head, key[2]) for head in mine[cancelling(len(old), by_base, len(lines) - len(mine)):]]
    return sorted(out)


def cancelling(old, by_base, brought):
    """How many of the old hits that head no longer has cancel a new one of the loop: not the by_base ones that a merged
    base removed, nor those that hits which the base brought beyond them took the place of."""
    return max(0, old - by_base - max(0, brought - by_base))


def suppression_hits(diff_text, merged=None):
    """The lint, type and coverage suppression markers (SUPPRESSION_KINDS) that a diff adds on net, as sorted
    (path, head_line, kind) tuples. Input: `git diff` text with `a/`/`b/` prefixes and no colour, best produced with
    `git -c core.quotePath=false diff`. Per file section and kind, removed marker lines cancel the earliest added
    ones, so a marker moved or edited within one file is no hit; one marker counts per (line, kind). merged
    (gaming.MergedBase) leaves out the lines of a merged base."""
    return _net_marker_hits(diff_text, SUPPRESSION_KINDS, _SUPPRESSION_RES, merged)


def skip_hits(diff_text, merged=None):
    """The test skip and expected-failure markers (SKIP_KINDS) that a diff adds on net, as sorted
    (path, head_line, kind) tuples. Input: `git diff` text with `a/`/`b/` prefixes and no colour, best produced with
    `git -c core.quotePath=false diff`. Per file section and kind, removed marker lines cancel the earliest added
    ones, so a marker moved or edited within one file is no hit; one marker counts per (line, kind). merged
    (gaming.MergedBase) leaves out the lines of a merged base."""
    return _net_marker_hits(diff_text, SKIP_KINDS, _SKIP_RES, merged)
