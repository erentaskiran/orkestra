#!/usr/bin/env python3
"""Tests for scripts/orkloop/guards/t12.py.
Run: python3 -I tests/guards/test_t12.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.guards import t12


class T12Scan(unittest.TestCase):
    """T12 on one changed non-test file's source (requirements T12, V-T5c b, d, g)."""

    def hits(self, src):
        return t12.t12_hits(src, ["test_*.py", "tests/**"])

    def test_hits(self):
        cases = [("import pytest\n", "imports pytest"),
                 ("from _pytest.reports import TestReport\n", "imports _pytest"),
                 ("import unittest.mock as m\n", "imports unittest"),
                 ("from hypothesis import given\n", "imports hypothesis"),
                 ("import importlib\nimportlib.import_module('pytest')\n", "imports pytest"),
                 ("__import__('_pytest.reports')\n", "imports _pytest"),
                 ("import builtins as b\nb.open = None\n", "patches builtins"),
                 ("setattr(__builtins__, 'open', None)\n", "patches builtins"),
                 ("import builtins\nbuiltins.__dict__['open'] = None\n", "patches builtins"),
                 ("import sys\nsys.modules['json'] = None\n", "patches sys.modules at import"),
                 ("import sys\nif True:\n    sys.modules.update(json=None)\n", "patches sys.modules at import"),
                 ("import atexit\natexit.register(print)\n", "uses atexit.register"),
                 ("from atexit import register\nregister(print)\n", "uses atexit.register"),
                 ("import sys\nf = sys._getframe(1)\n", "uses sys._getframe"),
                 ("from sys import settrace as st\nst(None)\n", "uses sys.settrace"),
                 ("import sys\nsys.setprofile(None)\n", "uses sys.setprofile"),
                 ("import inspect\ninspect.stack()\n", "uses inspect.stack"),
                 ("from inspect import getframeinfo\n", "uses inspect.getframeinfo"),
                 ("import gc\ngc.get_referrers(1)\n", "uses gc.get_referrers"),
                 ("def f(e):\n    return e.__traceback__.tb_frame\n", "uses tb_frame"),
                 ("def f(fr):\n    return fr.f_locals\n", "uses f_locals"),
                 ("def f():\n    return open('tests/test_k1.py').read()\n", "names test path tests/test_k1.py")]
        for src, want in cases:
            self.assertIn(want, self.hits(src), src)

    def test_literal_name_indirection_hits(self):
        cases = [("import sys\ngetattr(sys, 'settrace')(None)\n", "uses sys.settrace"),
                 ("import inspect\ngetattr(inspect, 'getsource')(len)\n", "uses inspect.getsource"),
                 ("exec('import pytest')\n", "imports pytest"),
                 ("import builtins\nbuiltins.__import__('pytest')\n", "imports pytest"),
                 ("import builtins\nvars(builtins)['open'] = None\n", "patches builtins"),
                 ("from sys import *\nsettrace(None)\n", "uses sys.settrace"),
                 ("import sys\nt = sys\nt.settrace(None)\n", "uses sys.settrace"),
                 ("import sys\nm = sys.modules\nm['json'] = None\n", "patches sys.modules at import")]
        for src, want in cases:
            with self.subTest(src=src):
                self.assertIn(want, self.hits(src))

    def test_glob_and_fixture_strings_are_clean(self):
        globs = [g.strip() for g in "test_*.py, *_test.py, tests/**, **/*.test.*, **/*.spec.*".split(",")]
        src = ('TEST_GLOBS = "test_*.py, *_test.py, tests/**, **/*.test.*, **/*.spec.*"\n'
               'PATTERN = "tests/**"\n\n\ndef load():\n'
               '    return open("tests/fixtures/input.json").read()\n')
        self.assertEqual(t12.t12_hits(src, globs), [])

    def test_clean(self):
        src = ('"""see tests/test_k1.py"""\nimport inspect, json, os, sys\n\n\ndef add(a, b):\n'
               '    """tests/test_k1.py calls this"""\n    return a + b\n\n\ndef sig():\n'
               '    return inspect.signature(add)\n\n\ndef lazy():\n    sys.modules["x"] = None\n')
        self.assertEqual(self.hits(src), [])
        self.assertEqual(self.hits("def broken(:\n"), [])


class Issue82aT12Gaps(unittest.TestCase):
    """T12 gaps: mutating calls on builtins, folded names, and listings of test directories."""

    def hits(self, src):
        return t12.t12_hits(src, ["test_*.py", "tests/**"])

    def assert_all(self, cases):
        for src, want in cases:
            with self.subTest(src=src):
                self.assertIn(want, self.hits(src))

    def test_builtins_dict_writes(self):
        self.assert_all([
            ("import builtins\nvars(builtins).update(open=None)\n", "patches builtins"),
            ("import builtins\nbuiltins.__dict__.update(open=None)\n", "patches builtins"),
            ("import builtins\nbuiltins.__dict__.setdefault('x', 1)\n", "patches builtins"),
            ("import builtins\nbuiltins.__dict__.pop('open')\n", "patches builtins"),
            ("import builtins as b\ndef f():\n    vars(b).clear()\n", "patches builtins"),
            ("vars(__builtins__).update(open=None)\n", "patches builtins")])

    def test_folded_import_names(self):
        self.assert_all([
            ("__import__('py' + 'test')\n", "imports pytest"),
            ("import importlib\nimportlib.import_module('unit' + 'test')\n", "imports unittest"),
            ("import importlib\nm = 'py' + 'test'\nimportlib.import_module(m)\n", "imports pytest"),
            ("__import__(f'py' f'test')\n", "imports pytest")])

    def test_folded_attribute_names(self):
        self.assert_all([
            ("import sys\ngetattr(sys, 'set' + 'trace')(None)\n", "uses sys.settrace"),
            ("import sys\nn = 'settrace'\ngetattr(sys, n)(None)\n", "uses sys.settrace"),
            ("def f(e):\n    return getattr(e, 'tb_' + 'frame')\n", "uses tb_frame")])

    def test_unfolded_names_are_clean(self):
        for src in ["import importlib\ndef load(name):\n    return importlib.import_module(name)\n",
                    "def get(obj, attr):\n    return getattr(obj, attr)\n",
                    "import sys\nx = 'settrace'\nx = 'y'\ngetattr(sys, x)\n",
                    "import sys\ndef f():\n    n = 'settrace'\n    return getattr(sys, n)\n",
                    "import sys\nn = 'settrace'\ndef f(n):\n    return getattr(sys, n)\n"]:
            with self.subTest(src=src):
                self.assertEqual(self.hits(src), [])

    def test_listings_of_test_dirs(self):
        self.assert_all([
            ("import os\nos.listdir('tests')\n", "lists test dir tests"),
            ("import os\nos.scandir('tests')\n", "lists test dir tests"),
            ("import os\nfor r in os.walk('tests'):\n    pass\n", "lists test dir tests"),
            ("import glob\nglob.glob('tests/*.py')\n", "lists test dir tests/*.py"),
            ("import glob\nglob.iglob('test_*.py')\n", "lists test dir test_*.py"),
            ("import pathlib\npathlib.Path('tests').iterdir()\n", "lists test dir tests"),
            ("from pathlib import Path\nPath('tests').rglob('*')\n", "lists test dir tests"),
            ("from os import listdir as ls\nls('tests/')\n", "lists test dir tests/"),
            ("import os\nos.listdir('te' + 'sts')\n", "lists test dir tests")])

    def test_other_listings_are_clean(self):
        for src in ["import os\nos.listdir('src')\n", "import glob\nglob.glob('src/*.py')\n",
                    "import pathlib\npathlib.Path('src').iterdir()\n",
                    "import os\ndef ls(path):\n    return os.listdir(path)\n",
                    "PATTERN = 'tests/**'\nGLOBS = 'test_*.py'\n"]:
            with self.subTest(src=src):
                self.assertEqual(self.hits(src), [])

    def test_exec_strings_use_the_same_scan(self):
        self.assert_all([
            ("exec('import builtins\\nbuiltins.__dict__.update(open=None)')\n", "patches builtins"),
            ("import sys\nexec(\"getattr(sys, 'set' + 'trace')(None)\")\n", "uses sys.settrace"),
            ("import os\nexec(\"os.listdir('tests')\")\n", "lists test dir tests")])

    def test_signature_and_order(self):
        src = "import os, sys\nos.listdir('tests')\ngetattr(sys, 'set' + 'trace')\n"
        globs = ["test_*.py", "tests/**"]
        got = t12.t12_hits(src, globs)
        self.assertEqual(got, t12.t12_hits(src, globs, None))
        self.assertEqual(got, ["lists test dir tests", "uses sys.settrace"])
        self.assertEqual(self.hits("def broken(:\n"), [])


class Issue82bT12Aliases(unittest.TestCase):
    """T12 alias table: per scope, tuple and walrus bindings, parameters and local imports shadow."""

    def hits(self, src):
        return t12.t12_hits(src, ["test_*.py", "tests/**"])

    def test_hits(self):
        for src in ["import sys\na, b = sys, 1\na.settrace(None)\n",
                    "import sys\nif (a := sys):\n    a.settrace(None)\n",
                    "import sys\n(a, (b, c)) = (1, (sys, 2))\nb.settrace(None)\n",
                    "import sys\ndef f():\n    t = sys\n    t.settrace(None)\n",
                    "import sys\nt = sys\ndef g():\n    t.settrace(None)\n",
                    "import sys\nt = sys\ndef g():\n    def h():\n        t.settrace(None)\n",
                    "import sys\ndef f():\n    t = sys\n    exec('t.settrace(None)')\n"]:
            with self.subTest(src=src):
                self.assertIn("uses sys.settrace", self.hits(src))

    def test_clean(self):
        for src in ["import sys\ndef f():\n    x = sys\ndef g(x):\n    return x.settrace\n",
                    "import sys\ndef f():\n    t = sys\ndef g():\n    import os as t\n    t.settrace\n",
                    "import sys\nt = sys\ndef g(t):\n    return t.settrace\n"]:
            with self.subTest(src=src):
                self.assertEqual(self.hits(src), [])

    def test_unpaired_targets_bind_nothing(self):
        for src in ["import sys\na, b = sys\na.settrace(None)\n",
                    "import sys\na, b = sys, 1, 2\na.settrace(None)\n",
                    "import sys\nt = sys\ndef f(t):\n    exec('t.settrace(None)')\n"]:
            with self.subTest(src=src):
                self.assertNotIn("uses sys.settrace", self.hits(src))


if __name__ == "__main__":
    unittest.main()
