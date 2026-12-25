#!/usr/bin/env python3
"""Tests for tools/ratchet.py.
Run: python3 -I cli/tests/scripts/test_ratchet.py -v"""
import ast
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


SPEC = importlib.util.spec_from_file_location("ratchet", os.path.join(harness.ROOT, "tools", "ratchet.py"))
ratchet = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ratchet)
RUN = ratchet.run


def fun(name, branches, *body):
    """A function with this many branches; its complexity is one more."""
    return "\n".join([f"def {name}(x):", *body, *["    if x: x = 1"] * branches, "    return x", ""])


def fake_ruff(argv, **kw):
    """ratchet.run with a small ruff: C901 above the number in the --config file, F821 for each use of `nope`, and no code for
    a syntax error, as ruff 0.17.8 prints it."""
    if argv[0] != "ruff":
        return RUN(argv, **kw)
    if argv[1] == "--version":
        return f"ruff {ratchet.VERSION}\n".encode()
    with open(argv[argv.index("--config") + 1]) as f:
        limit = int(f.read())
    out = []
    for top, _, names in (x for path in argv[argv.index("json") + 1:] for x in os.walk(os.path.join(kw["cwd"], path))):
        for name in names:
            path = os.path.join(top, name)
            with open(path, "rb") as f:
                text = f.read()
            try:
                tree = ast.parse(text.decode())
            except UnicodeDecodeError:
                out += [(path, "E902", "stream did not contain valid UTF-8", 1)] * ("E902" in argv)
                continue
            except SyntaxError as e:
                out.append((path, None, "Expected `)`, found newline", e.lineno))
                continue
            for n in ast.walk(tree):
                if isinstance(n, ast.FunctionDef):
                    value = 1 + sum(isinstance(x, ast.If) for x in ast.walk(n))
                    if value > limit:
                        out.append((path, "C901", f"`{n.name}` is too complex ({value} > {limit})", n.lineno))
                if isinstance(n, ast.Pass):
                    out.append((path, "F811", f"Redefinition of `x` from line {n.lineno - 1}", n.lineno))
                if isinstance(n, ast.Name) and n.id == "nope":
                    out.append((path, "F821", "Undefined name `nope`", n.lineno))
    return json.dumps([{"filename": p, "code": c, "name": "x" if c else "invalid-syntax", "message": m, "location": {"row": r}} for p, c, m, r in out]).encode()


class RatchetAgainstCommit(unittest.TestCase):
    """The tree here against a base commit, with a real git and fake_ruff."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="rt-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.d)
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)

    def tree(self, files):
        for folder in ("tools", "scripts", "cli"):
            shutil.rmtree(folder, True)
        for name, text in {"ruff.toml": "3", **files}.items():
            path = name if name == "ruff.toml" or name.startswith(("scripts/", "cli/")) else os.path.join("tools", name)
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "wb") as f:
                f.write(text if isinstance(text, bytes) else text.encode())

    def base(self, files):
        self.tree(files)
        self.git("add", "-A")
        self.git("commit", "-qm", "base", "--allow-empty")

    def check(self, files=None, run=fake_ruff, tree=()):
        """(exit code, stdout, stderr) of the ratchet against HEAD, with files as the tree here."""
        if files is not None:
            self.tree(files)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ratchet, "run", run), mock.patch.object(shutil, "which", lambda name: name if name == "ruff" else None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ratchet.main(["ratchet.py", "HEAD", *tree])
        return code, out.getvalue(), err.getvalue()

    def test_what_is_worse_and_what_is_not(self):
        old = {"a.py": fun("long", 6) + fun("short", 2)}
        self.base(old)
        for files in (old, {"a.py": fun("long", 5) + fun("short", 0)}, {}, {"a.py": fun("first", 1) + old["a.py"]}):
            with self.subTest(files=files):
                self.assertEqual(self.check(files), (0, "", ""))
        cases = (({"a.py": fun("long", 7) + fun("short", 2)}, "tools/a.py:1 long: complexity 7 -> 8 (limit 3)"),
                 ({"a.py": fun("long", 6) + fun("short", 3)}, "tools/a.py:9 short: complexity at most 3 -> 4 (limit 3)"),
                 ({**old, "b.py": fun("made", 4)}, "tools/b.py:1 made: complexity new function -> 5 (limit 3)"),
                 ({**old, "b.py": fun("long", 6)}, "tools/b.py:1 long: complexity new function -> 7 (limit 3)"))
        for files, line in cases:
            with self.subTest(line=line):
                self.assertEqual(self.check(files), (0, f"SIZE {line}\n{ratchet.INFO}\n", ""))

    def test_the_size_of_a_function_stops_nothing_and_hides_nothing(self):
        self.assertEqual(set(ratchet.WORDS), {"C901", "PLR0912", "PLR0915"})
        self.base({"a.py": fun("f", 6)})
        self.assertEqual(self.check({"a.py": fun("f", 7, "    nope")}),
                         (1, f"FAILED tools/a.py:2 f: F821 Undefined name `nope`, 0 -> 1\n{ratchet.FIX}\n"
                             f"SIZE tools/a.py:1 f: complexity 7 -> 8 (limit 3)\n{ratchet.INFO}\n", ""))
        with mock.patch.dict(ratchet.WORDS, clear=True):
            self.assertEqual(self.check({"a.py": fun("f", 7)}),
                             (1, f"FAILED tools/a.py:1 f: C901 7 -> 8 (limit 3)\n{ratchet.FIX}\n", ""))

    def test_a_moved_function_keeps_its_number(self):
        self.base({"a.py": fun("run", 6), "b.py": fun("run", 9), "c.py": fun("stays", 1) + fun("goes", 5, "    nope")})
        moved = {"x/a.py": fun("run", 9), "x/b.py": fun("run", 6), "c.py": fun("stays", 1), "x/c.py": fun("goes", 5, "    nope")}
        self.assertEqual(self.check(moved), (0, "", ""))
        self.assertEqual(self.check({**moved, "x/c.py": fun("goes", 6, "    nope")})[1].splitlines()[0],
                         "SIZE tools/x/c.py:1 goes: complexity 6 -> 7 (limit 3)")
        self.assertEqual(self.check({**moved, "x/d.py": fun("run", 6)})[1].count("SIZE tools"), 1)
        self.assertEqual(self.check({**moved, "x/d.py": fun("goes", 0, "    nope")})[0], 1)

    def test_counted_findings_belong_to_their_function(self):
        self.base({"a.py": "nope\n" + fun("f", 0, "    nope")})
        self.assertEqual(self.check({"a.py": "x = 1\nnope\n" + fun("f", 0, "    nope")}), (0, "", ""))
        self.base({"a.py": "pass\n"})
        self.assertEqual(self.check({"a.py": "x = 1\npass\n"}), (0, "", ""))
        self.base({"a.py": "nope\n" + fun("f", 0, "    nope")})
        self.assertEqual(self.check({"a.py": fun("f", 0, "    nope", "    nope")}),
                         (1, f"FAILED tools/a.py:3 f: F821 Undefined name `nope`, 1 -> 2\n{ratchet.FIX}\n", ""))
        self.assertIn(" f.g: F821", self.check({"a.py": fun("f", 0, "    def g():", "        nope")})[1])

    def test_a_tree_is_checked_instead_of_the_files_here(self):
        self.base({"a.py": fun("f", 1)})
        self.tree({"a.py": fun("f", 1, "    nope")})
        self.git("add", "-A")
        tree = subprocess.run(["git", "write-tree"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(self.check({"a.py": fun("f", 1)}, tree=[tree])[0], 1)
        self.assertEqual(self.check({"a.py": fun("f", 1, "    nope")}, tree=["HEAD"])[0], 0)

    def test_the_change_cannot_weaken_the_check(self):
        self.base({"a.py": fun("f", 1)})
        seen = []

        def run(argv, **kw):
            seen.extend(argv)
            return fake_ruff(argv, **kw)
        self.assertIn("(limit 3)", self.check({"a.py": fun("f", 4), "ruff.toml": "99"}, run)[1])
        for option in ("--ignore-noqa", "--no-respect-gitignore"):
            self.assertEqual(seen.count(option), 2)

    def test_a_syntax_error_is_a_finding(self):
        """#561: exit 2 would say that the check itself is broken, and a loop would park instead of repairing the file."""
        broken = "x = 1\ndef g(:\n    pass\n"
        self.base({"a.py": fun("f", 6), "b.py": broken})
        failed = "FAILED tools/{}:2 outside a function: syntax Expected `)`, found newline, {} -> 1\n"
        for files, said in (({"a.py": broken}, failed.format("a.py", 0)), ({"a.py": fun("f", 6), "b.py": "", "new/c.py": broken}, failed.format("new/c.py", 0)),
                            ({"a.py": fun("f", 6), "b.py": broken}, failed.format("b.py", 1))):
            with self.subTest(files=files):
                self.assertEqual(self.check(files), (1, said + ratchet.FIX + "\n", ""))
        self.assertEqual(self.check({"a.py": fun("f", 6), "b.py": "x = 1\n"}), (0, "", ""))
        self.assertEqual(self.check({"a.py": fun("f", 6), "b.py": b'x = "\xff"\n'}), (
            1, f"FAILED tools/b.py:1 outside a function: syntax stream did not contain valid UTF-8, 0 -> 1\n{ratchet.FIX}\n", ""))

    def test_a_broken_file_has_not_lost_its_functions(self):
        """#561: nobody can tell what a file with a syntax error holds, so nothing has moved out of it."""
        moved = fun("f", 0, "    nope")
        self.base({"a.py": moved})
        code, out, _ = self.check({"a.py": "def g(:\n", "b.py": moved})
        self.assertEqual(code, 1)
        self.assertIn("FAILED tools/b.py:2 f: F821 Undefined name `nope`, 0 -> 1\n", out)

    def test_a_base_from_before_the_move(self):
        self.base({"scripts/orkloop/a.py": fun("f", 6, "    nope")})
        self.assertEqual(self.check({"cli/orkloop/a.py": fun("f", 6, "    nope")}), (0, "", ""))
        code, out, _ = self.check({"cli/orkloop/a.py": fun("f", 6, "    nope", "    nope"), "a.py": fun("g", 0, "    nope")})
        self.assertEqual((code, out.count("FAILED")), (1, 2), out)

    def test_a_file_that_only_python_cannot_read_is_no_finding(self):
        self.base({"a.py": ""})

        def run(argv, **kw):
            row = {"filename": "tools/a.py", "code": "F821", "name": "undefined-name", "message": "m", "location": {"row": 1}}
            return json.dumps([row]).encode() if argv[:2] == ["ruff", "check"] else fake_ruff(argv, **kw)
        code, out, err = self.check({"a.py": "def (:\n"}, run)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("SyntaxError", err)

    def test_a_long_list_is_cut(self):
        self.base({"a.py": ""})
        code, out, _ = self.check({"a.py": "".join(fun(f"f{i}", 4, "    nope") for i in range(12))})
        self.assertEqual((code, len(out.splitlines())), (1, 26))
        self.assertNotIn("more", out)
        code, out, _ = self.check({"a.py": "".join(fun(f"f{i}", 4, "    nope") for i in range(24))})
        self.assertEqual((code, len(out.splitlines())), (1, 44))
        self.assertIn("\nFAILED 4 more\n", out)
        self.assertIn("\nSIZE 4 more\n", out)

    def test_a_check_that_did_not_work_exits_2(self):
        self.base({"a.py": fun("f", 4)})

        def broken(result):
            return lambda argv, **kw: result(argv) if argv[:2] == ["ruff", "check"] else fake_ruff(argv, **kw)
        crash, unread = ({"filename": "tools/a.py", "code": code, "name": name, "message": message, "location": {"row": 1}} for code, name, message in (
            (None, "panic", "Fatal error while linting"), ("E902", "io-error", "Too many open files")))
        for run, said in ((broken(lambda _: b"no json"), "JSONDecodeError"),
                          (broken(lambda _: json.dumps([crash]).encode()), "ruff did not check tools/a.py: Fatal error"),
                          (broken(lambda _: json.dumps([unread]).encode()), "ruff did not check tools/a.py: Too many"),
                          (broken(lambda _: RUN(["no-such-ruff"])), "cannot run no-such-ruff"),
                          (broken(lambda _: RUN(["sh", "-c", "echo bad config >&2; exit 2"])), "exit 2: bad config")):
            code, out, err = self.check(run=run)
            self.assertEqual((code, out), (2, ""))
            self.assertIn(said, err)
        with mock.patch.object(ratchet, "VERSION", "9.9.9"):
            self.assertIn("uv tool install ruff==", self.check(run=lambda argv, **kw: b"ruff 1.0" if argv[0] == "ruff" else RUN(argv, **kw))[2])
        with contextlib.redirect_stderr(io.StringIO()):
            for args in ([], ["a", "b", "c"], ["--help"], ["no-such-commit"]):
                self.assertEqual(ratchet.main(["ratchet.py", *args]), 2)


if __name__ == "__main__":
    unittest.main()
