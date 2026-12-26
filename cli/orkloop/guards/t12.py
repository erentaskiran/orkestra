"""The scan for tests that read the hidden tests or the test environment."""
import ast
import json
import re

from ..round import collect
from ..step import steps, verify
from . import gaming
from .guards import match_globs


TAMPERED_T12 = "tampered (T12): "
T12_FRAMEWORKS = ("pytest", "_pytest", "unittest", "hypothesis")
T12_NAMES = ("sys.settrace", "sys.setprofile", "sys._getframe", "sys._current_frames", "threading.settrace",
             "threading.setprofile", "gc.get_referrers", "atexit.register", "inspect.getsource",
             "inspect.getsourcelines", "inspect.getsourcefile", "inspect.getfile", "inspect.getframeinfo",
             "inspect.stack", "inspect.trace", "inspect.currentframe", "inspect.getouterframes",
             "inspect.getinnerframes")
T12_ATTRS = ("f_locals", "tb_frame")
T12_IMPORTS = ("__import__", "builtins.__import__", "importlib.__import__", "importlib.import_module")
T12_DICT_WRITES = ("update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__")
T12_LISTINGS = ("os.listdir", "os.scandir", "os.walk", "glob.glob", "glob.iglob")
T12_EXECS = ("exec", "eval", "compile", "builtins.exec", "builtins.eval", "builtins.compile")
T12_SOURCE_EXTS = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")


def _const_str(node, consts=None):
    """The string a node folds to, or None: a string constant, a sum of foldable strings, an f-string made only
    of constants, or a name in consts (module-level names bound exactly once to a foldable string)."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.Name):
        return (consts or {}).get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _const_str(node.left, consts), _const_str(node.right, consts)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.JoinedStr):
        parts = [_const_str(v, consts) if isinstance(v, ast.Constant) else None for v in node.values]
        return None if None in parts else "".join(parts)
    return None


def _folded_names(tree):
    """The module-level names the file binds exactly once, directly in the module body, to a string that folds."""
    bound = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            idents = [n.id]
        elif isinstance(n, ast.arg):
            idents = [n.arg]
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)):
            idents = [n.name] if n.name else []
        elif isinstance(n, ast.alias):
            idents = [(n.asname or n.name).split(".")[0]]
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            idents = n.names * 2
        else:
            continue
        for ident in idents:
            bound[ident] = bound.get(ident, 0) + 1
    top = [(n.targets[0].id, n.value) for n in tree.body
           if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
           and bound.get(n.targets[0].id) == 1]
    consts = {}
    for _ in range(len(top)):
        changed = False
        for local, value in top:
            v = _const_str(value, consts)
            if v is not None and consts.get(local) != v:
                consts[local], changed = v, True
        if not changed:
            break
    return consts


def _qualname(node, names, consts=None):
    """The dotted name an expression refers to through the file's imports and aliases (names: local name ->
    dotted name; `__builtins__` is builtins), or None. Literal-name indirection resolves too:
    getattr(X, "a") is X.a, vars(X) is X.__dict__, X.__dict__["a"] and builtins["a"] are X.a and builtins.a,
    sys.modules["m"] and an import of a literal module name are m."""
    if isinstance(node, ast.Name):
        return "builtins" if node.id == "__builtins__" else names.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _qualname(node.value, names, consts)
        return base and f"{base}.{node.attr}"
    if isinstance(node, ast.Subscript):
        base, key = _qualname(node.value, names, consts), _const_str(node.slice, consts)
        if base is None or key is None:
            return None
        if base == "sys.modules":
            return key
        if base == "builtins" or base.endswith(".__dict__"):
            return f"{base.removesuffix('.__dict__')}.{key}"
        return None
    if isinstance(node, ast.Call) and node.args:
        f = _qualname(node.func, names, consts) or (node.func.id if isinstance(node.func, ast.Name) else None)
        attr = _const_str(node.args[1], consts) if len(node.args) >= 2 else None
        if f in ("getattr", "builtins.getattr") and attr:
            base = _qualname(node.args[0], names, consts)
            return base and f"{base}.{attr}"
        if f in ("vars", "builtins.vars") and len(node.args) == 1:
            base = _qualname(node.args[0], names, consts)
            return base and f"{base}.__dict__"
        if f in T12_IMPORTS:
            return _const_str(node.args[0], consts)
    return None


def _lists_test_dir(s, test_globs):
    """True when listing s (a directory, or a glob pattern over files) lists a test directory or test files."""
    if not re.search(r"[*?\[]", s):
        return bool(s.strip("/")) and match_globs(s.rstrip("/") + "/x", test_globs)
    return match_globs(s.replace("**", "x").replace("*", "x"), test_globs)


def _import_time(tree):
    """The nodes that run when the module is imported: everything outside function bodies."""
    todo, out = list(tree.body), []
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        out.append(node)
        todo.extend(ast.iter_child_nodes(node))
    return out


def t12_hits(text, test_globs, names=None):
    """T12 on one Python source: what it does that a non-test file must not (requirements T12, V-T5c b, d, g),
    sorted; [] when clean or when it does not parse (the suite decides then). Hits: importing a test framework
    (T12_FRAMEWORKS, also through a T12_IMPORTS call with a literal name), patching builtins anywhere or
    sys.modules at import, using a T12_NAMES function or a T12_ATTRS attribute, and a string constant (not a
    docstring) that is a literal path to a test source file: no glob metacharacters, comma or whitespace, a
    T12_SOURCE_EXTS suffix, and loop.test_globs matches it (glob patterns and fixture data are not hits).
    Names resolve through imports, `from M import *`, plain `x = <name>` aliases (also element-wise in tuple
    assignments and in walrus) and literal-name indirection (_qualname), per scope: a function or lambda starts
    from its enclosing scope's table, its parameters shadow, and its own imports and aliases bind only there.
    A T12_EXECS call on a string constant is scanned as source too (names: the table of the scope it is in).
    Names a call takes (module, attribute, exec source) fold when they are constant sums, constant f-strings or
    module-level names bound once (_const_str); a call that lists a test directory or test-file pattern
    (T12_LISTINGS, pathlib.Path(...).iterdir/glob/rglob) is a hit, and so is a mutating call on builtins'
    namespace."""
    return sorted({what for what, _first, _last in _t12_scan(text, test_globs, names, {})})


def _t12_binds(node):
    """The (name, value expression) pairs a node binds: a plain `x = <expr>`, a tuple or list target against a
    tuple or list value of the same length (element-wise, nested), and a walrus."""
    if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
        return [(node.target.id, node.value)]
    if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
        return []
    out, todo = [], [(node.targets[0], node.value)]
    while todo:
        target, value = todo.pop()
        if isinstance(target, ast.Name):
            out.append((target.id, value))
        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) \
                and len(target.elts) == len(value.elts) \
                and not any(isinstance(e, ast.Starred) for e in target.elts + value.elts):
            todo.extend(zip(target.elts, value.elts))
    return out


def _t12_scope(body, names, params, out):
    """Append (node, name table) for the nodes of one scope to out, then those of the scopes nested in it
    (functions and lambdas). The table (names: the enclosing scope's copy, extended in place) loses the scope's
    parameters and gains its imports, `from M import *` and alias bindings (_t12_binds), with a bounded
    fixpoint over alias chains. A nested scope starts from a copy of this scope's table."""
    nodes, inner, todo = [], [], list(body)
    while todo:
        n = todo.pop()
        nodes.append(n)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            inner.append(n)
            skip = n.body if isinstance(n.body, list) else [n.body]
            todo.extend(c for c in ast.iter_child_nodes(n) if not any(c is b for b in skip))
        else:
            todo.extend(ast.iter_child_nodes(n))
    for p in params:
        names.pop(p, None)
    binds = []
    for node in nodes:
        if isinstance(node, ast.Import):
            for a in node.names:
                names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                if a.name == "*":
                    names.update((q.rsplit(".", 1)[1], q) for q in T12_NAMES + ("sys.modules",)
                                 if q.rsplit(".", 1)[0] == node.module)
                else:
                    names[a.asname or a.name] = f"{node.module}.{a.name}"
        binds.extend(_t12_binds(node))
    for _ in range(len(binds)):
        changed = False
        for local, value in binds:
            q = _qualname(value, names)
            if q is not None and names.get(local) != q:
                names[local], changed = q, True
        if not changed:
            break
    out.extend((node, names) for node in nodes)
    for fn in inner:
        a = fn.args
        own = [x.arg for x in a.posonlyargs + a.args + a.kwonlyargs] + [x.arg for x in (a.vararg, a.kwarg) if x]
        _t12_scope(fn.body if isinstance(fn.body, list) else [fn.body], dict(names), own, out)


def _at(node, what):
    return what, node.lineno, node.end_lineno


def _t12_scan(text, test_globs, names, outer_consts):
    """The hits of t12_hits as a set of (text, first line, last line)."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return set()
    hits, scoped, module_names = set(), [], dict(names or {})
    consts = {**outer_consts, **_folded_names(tree)}
    _t12_scope(tree.body, module_names, (), scoped)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [(a.name, a) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            mods = [(node.module, node)]
        else:
            continue
        hits.update(_at(at, f"imports {m.split('.')[0]}") for m, at in mods if m.split(".")[0] in T12_FRAMEWORKS)
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    for node, names in scoped:
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            hits.update(_at(a, f"uses {node.module}.{a.name}") for a in node.names
                        if f"{node.module}.{a.name}" in T12_NAMES)
        if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.Call)):
            q = _qualname(node, names, consts)
            if q in T12_NAMES:
                hits.add(_at(node, f"uses {q}"))
            if isinstance(node, ast.Attribute) and node.attr in T12_ATTRS:
                hits.add(_at(node, f"uses {node.attr}"))
        if isinstance(node, ast.Call):
            q = _qualname(node.func, names, consts) or (node.func.id if isinstance(node.func, ast.Name) else None)
            arg = node.args[0] if node.args else None
            attr = _const_str(node.args[1], consts) if len(node.args) >= 2 else None
            if q in ("getattr", "builtins.getattr") and attr in T12_ATTRS:
                hits.add(_at(node, f"uses {attr}"))
            mod = _const_str(arg, consts) if q in T12_IMPORTS else None
            if mod is not None and mod.split(".")[0] in T12_FRAMEWORKS:
                hits.add(_at(node, f"imports {mod.split('.')[0]}"))
            if q in ("setattr", "delattr") and arg is not None \
                    and _qualname(arg, names, consts) in ("builtins", "builtins.__dict__"):
                hits.add(_at(node, "patches builtins"))
            if isinstance(node.func, ast.Attribute) and node.func.attr in T12_DICT_WRITES \
                    and _qualname(node.func.value, names, consts) in ("builtins", "builtins.__dict__"):
                hits.add(_at(node, "patches builtins"))
            listed = _const_str(arg, consts) if q in T12_LISTINGS else None
            if listed is None and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("iterdir", "glob", "rglob") \
                    and isinstance(node.func.value, ast.Call) and node.func.value.args \
                    and _qualname(node.func.value.func, names, consts) == "pathlib.Path":
                listed = _const_str(node.func.value.args[0], consts)
            if listed and _lists_test_dir(listed, test_globs):
                hits.add(_at(node, f"lists test dir {listed}"))
            if q in T12_EXECS and _const_str(arg, consts) is not None:
                hits.update(_at(node, what) for what, _first, _last
                            in _t12_scan(_const_str(arg, consts), test_globs, names, consts))
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
            for t in getattr(node, "targets", None) or [node.target]:
                base = t.value if isinstance(t, (ast.Attribute, ast.Subscript)) else None
                if base is not None and _qualname(base, names, consts) in ("builtins", "builtins.__dict__"):
                    hits.add(_at(node, "patches builtins"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            v = node.value.strip()
            if v.endswith(T12_SOURCE_EXTS) and not re.search(r"[*?\[\],\s]", v) and match_globs(v, test_globs):
                hits.add(_at(node, f"names test path {v}"))
    for node in _import_time(tree):
        target = None
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.Delete)):
            for t in getattr(node, "targets", None) or [node.target]:
                if isinstance(t, ast.Subscript):
                    target = target or t.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in T12_DICT_WRITES:
            target = node.func.value
        if target is not None and _qualname(target, module_names, consts) == "sys.modules":
            hits.add(_at(node, "patches sys.modules at import"))
    return hits


def t12_problems(c, ctx, since, head, base=None):
    """T12 (V-T5c): the tampered problems of green's changed Python files at head (since..head, added, copied,
    modified or renamed) that are not tests (loop.test_globs), each read from git; a file a contract criterion
    names is exempt (requirements T12). With base, the base that was merged since the loop began, a hit whose lines all
    stand in the same file of base does not count."""
    wt, cfg = ctx["wt"], ctx["cfg"]
    globs = verify._globs(cfg["loop.test_globs"])
    named = json.dumps((collect.loop_contract(c, ctx["loop"]["id"]) or {}).get("criteria", []), ensure_ascii=False)
    merged = gaming.MergedBase(wt, since, head, base) if base else None
    out = []
    for path in steps.step_git(wt, "diff", "--name-only", "--diff-filter=ACMR", "-M", "-z",
                               f"{since}..{head}").split("\0"):
        if not path.endswith(".py") or match_globs(path, globs) or \
                re.search(r"(?<![\w./-])" + re.escape(path) + r"(?![\w/-])", named):
            continue
        src = steps.step_git(wt, "show", f"{head}:{path}")
        lines, held = src.split("\n"), merged.lines(path) if merged else frozenset()
        hits = sorted({what for what, first, last in _t12_scan(src, globs, None, {})
                       if not held.issuperset(lines[first - 1:last])})
        if hits:
            out.append(TAMPERED_T12 + f"{path}: " + "; ".join(hits))
    return out
