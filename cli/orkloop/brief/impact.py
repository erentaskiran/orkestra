"""Pure `ast` scan for test files outside a brief's scope that pin what a task changes (#240).

pinned_tests(root, edit_paths, changes, folders) walks every Python file under the checkout's test directories and returns
sorted (test_path, line, why) tuples, at most one per (test_path, why), keeping the smallest line. It only reports;
it never refuses, prints or raises on a finding.

Names: each literal EDIT `.py` file outside the test directories defines its module-level def, async def, class and
assignment-target names (minus `__` names); a test file hits one when it imports it (`from M import n`, M a dotted
suffix of the file path) or reaches it as an attribute of a name bound by `import M [as A]` or `from P import m`.
why: `name <defname> from <edit path>`.

CHANGES tokens (each stripped, empties dropped):
- `-?\\d+` is an integer: it hits every expression whose value, folded through int constants, unary +/- and the
  binary + - * // % ** (exponent 0..64), equals it, sub-expressions included, f-string expressions too; bools,
  floats, non-foldable operands and digits inside strings never match. why: `value <int>: <expression>`.
- any other token is a string. A str constant is a kind hit when it is the value of a `kind=` keyword or of a
  `"kind"` dict entry and equals the token, or contains `kind='<tok>'` / `kind="<tok>"`: why `kind <tok>`.
  Otherwise it is a string hit when it contains the token with a string edge or a character outside
  `[A-Za-z0-9_.-]` on both sides: why `string <tok>`. Docstrings never hit.
- a string token that is a Python identifier also hits a Name, an Attribute attr and a `from ... import <tok>`
  alias equal to it: why `name <tok>`.

The brief line `CHANGES: <comma list>` feeds `changes`, parsed by `brief_changes`; a token cannot contain a comma.
"""
import ast
import os
import re

from ..guards import guards


_GLOB_CHARS = "*?["
_BOUND = "A-Za-z0-9_.-"
_MAX_BITS = 4096
_INT_TOKEN = re.compile(r"-?[0-9]+")
_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.Pow)
_SKIP = (OSError, UnicodeDecodeError, SyntaxError, ValueError, RecursionError)


def _is_str(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _apply(op, a, b):
    if isinstance(op, ast.Add):
        return a + b
    if isinstance(op, ast.Sub):
        return a - b
    if isinstance(op, ast.Mult):
        return a * b
    if isinstance(op, ast.Pow):
        if b < 0 or b > 64 or abs(a).bit_length() * b > _MAX_BITS:
            return None
        return a ** b
    if b == 0:
        return None
    if isinstance(op, ast.FloorDiv):
        return a // b
    return a % b


def _fold(node, memo):
    key = id(node)
    if key in memo:
        return memo[key]
    val = None
    if isinstance(node, ast.Constant):
        if type(node.value) is int:
            val = node.value
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _fold(node.operand, memo)
        if v is not None:
            val = -v if isinstance(node.op, ast.USub) else v
    elif isinstance(node, ast.BinOp) and isinstance(node.op, _BINOPS):
        a = _fold(node.left, memo)
        b = _fold(node.right, memo)
        if a is not None and b is not None:
            val = _apply(node.op, a, b)
    if val is not None and val.bit_length() > _MAX_BITS:
        val = None
    memo[key] = val
    return val


def _targets(node, out):
    if isinstance(node, ast.Name):
        out.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for e in node.elts:
            _targets(e, out)
    elif isinstance(node, ast.Starred):
        _targets(node.value, out)


def _defined(tree):
    out = set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                _targets(t, out)
        elif isinstance(n, ast.AnnAssign):
            _targets(n.target, out)
    return {x for x in out if not x.startswith("__")}


def _module_names(path):
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return [".".join(parts[i:]) for i in range(len(parts))]


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return None if base is None else base + "." + node.attr
    return None


def _edit_modules(root, edit_paths, folders):
    defs = {}
    modules = {}
    for p in edit_paths:
        if not p.endswith(".py") or any(c in p for c in _GLOB_CHARS):
            continue
        parts = p.split("/")
        if p.startswith("/") or ".." in parts or any(p.startswith(f + "/") for f in folders) or p in defs:
            continue
        full = os.path.join(root, *parts)
        try:
            if not os.path.isfile(full):
                continue
            with open(full, encoding="utf-8") as f:
                names = _defined(ast.parse(f.read()))
        except _SKIP:
            continue
        defs[p] = names
        for m in _module_names(p):
            modules.setdefault(m, []).append(p)
    return defs, modules


def _in_scope(rel, edit_paths):
    if guards.match_globs(rel, edit_paths):
        return True
    for e in edit_paths:
        e = e.strip()
        if e and not any(c in e for c in _GLOB_CHARS) and rel.startswith(e.rstrip("/") + "/"):
            return True
    return False


def _bindings(nodes, modules):
    bound = {}
    for n in nodes:
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name in modules:
                    bound.setdefault(a.asname or a.name, []).extend(modules[a.name])
        elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
            for a in n.names:
                full = n.module + "." + a.name
                if full in modules:
                    bound.setdefault(a.asname or a.name, []).extend(modules[full])
    return bound


def _scan(tree, defs, modules, ints, strs):
    found = []
    nodes = list(ast.walk(tree))
    docs = set()
    kind_vals = set()
    for n in nodes:
        if isinstance(n, ast.Expr) and _is_str(n.value):
            docs.add(id(n.value))
        elif isinstance(n, ast.keyword) and n.arg == "kind":
            kind_vals.add(id(n.value))
        elif isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if k is not None and _is_str(k) and k.value == "kind":
                    kind_vals.add(id(v))
    bound = _bindings(nodes, modules) if defs else {}
    memo = {}
    for n in nodes:
        line = getattr(n, "lineno", 1)
        if isinstance(n, ast.ImportFrom):
            if defs and n.level == 0 and n.module in modules:
                for a in n.names:
                    for p in modules[n.module]:
                        if a.name in defs[p]:
                            found.append((n.lineno, "name %s from %s" % (a.name, p)))
            for a in n.names:
                if a.name in strs and a.name.isidentifier():
                    found.append((getattr(a, "lineno", line), "name " + a.name))
        elif isinstance(n, ast.Attribute):
            if bound:
                base = _dotted(n.value)
                for p in bound.get(base, ()):
                    if n.attr in defs[p]:
                        found.append((line, "name %s from %s" % (n.attr, p)))
            if n.attr in strs and n.attr.isidentifier():
                found.append((line, "name " + n.attr))
        elif isinstance(n, ast.Name):
            if n.id in strs and n.id.isidentifier():
                found.append((line, "name " + n.id))
        if ints and isinstance(n, (ast.Constant, ast.UnaryOp, ast.BinOp)):
            val = _fold(n, memo)
            if val is not None and val in ints:
                found.append((line, "value %d: %s" % (val, ast.unparse(n))))
        if strs and _is_str(n) and id(n) not in docs:
            text = n.value
            for tok, kind_rx, bound_rx in strs.values():
                if (id(n) in kind_vals and text == tok) or kind_rx.search(text):
                    found.append((line, "kind " + tok))
                elif bound_rx.search(text):
                    found.append((line, "string " + tok))
    return found


def _tokens(changes):
    ints = set()
    strs = {}
    for tok in changes:
        tok = tok.strip()
        if not tok:
            continue
        if _INT_TOKEN.fullmatch(tok):
            try:
                ints.add(int(tok))
            except ValueError:
                pass
            continue
        e = re.escape(tok)
        kind_rx = re.compile(r"kind\s*=\s*(['\"])" + e + r"\1")
        bound_rx = re.compile("(?<![%s])%s(?![%s])" % (_BOUND, e, _BOUND))
        strs[tok] = (tok, kind_rx, bound_rx)
    return ints, strs


def brief_changes(text):
    out = []
    for m in re.finditer(r"^CHANGES:[ \t\f\v]*(.*)$", text, re.M):
        for entry in m.group(1).split(","):
            entry = entry.strip(" ").strip("`").strip(" ")
            if entry and entry != "none":
                out.append(entry)
    return out


def test_folders(globs):
    """The test directories of a project: tests, and the <dir> of each `<dir>/**` in the text of loop.test_globs."""
    return sorted({"tests", *re.findall(r"(?:^|,)\s*/?([^*?\[\],]+)/\*\*\s*(?=,|$)", globs)})


def pinned_tests(root, edit_paths, changes, folders=("tests",)):
    """Return sorted (test_path, line, why) for test files outside `edit_paths` that pin the edit's names or the CHANGES tokens.
    A folder that is a link counts as the folder it leads to."""
    root = os.path.realpath(root)
    real = {os.path.relpath(os.path.realpath(os.path.join(root, f)), root).replace(os.sep, "/") for f in folders}
    folders = sorted(f for f in real if f.split("/")[0] != "..")
    edit_paths = [p for p in edit_paths if isinstance(p, str)]
    defs, modules = _edit_modules(root, edit_paths, folders)
    ints, strs = _tokens(changes)
    if not defs and not ints and not strs:
        return []
    best = {}
    for dirpath, dirnames, filenames in (x for f in folders for x in os.walk(os.path.join(root, *f.split("/")))):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if _in_scope(rel, edit_paths):
                continue
            try:
                with open(full, encoding="utf-8") as f:
                    tree = ast.parse(f.read())
                found = _scan(tree, defs, modules, ints, strs)
            except _SKIP:
                continue
            for line, why in found:
                key = (rel, why)
                if key not in best or line < best[key]:
                    best[key] = line
    return sorted((path, line, why) for (path, why), line in best.items())
