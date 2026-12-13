#!/usr/bin/env python3
"""Tests for scripts/orkloop/guards.py: JUnit outcomes (T7), T11 markers and leak filter, protected globs (T5)
and the secret scan (L8). Run: python3 -I tests/test_loop_guards.py -v"""
import json, os, sys, textwrap, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
from orkloop import guards

TEST_GLOBS = [g.strip() for g in "test_*.py, *_test.py, tests/**, **/*.test.*, **/*.spec.*".split(",")]
PROTECTED = [g.strip() for g in (
    "**/conftest.py, pytest.ini, tox.ini, noxfile.py, setup.cfg, setup.py, pyproject.toml, requirements*.txt, "
    "*.lock, uv.lock, poetry.lock, package.json, package-lock.json, pnpm-lock.yaml, jest.config.*, "
    "vitest.config.*, Makefile, Cargo.toml, Cargo.lock, build.rs, .cargo/**, **/sitecustomize.py, "
    "**/usercustomize.py, **/*.pth, **/pytest.py, **/_pytest/**, **/unittest/**, CLAUDE.md, CLAUDE.local.md, "
    "AGENTS.md, .claude/**, .mcp.json, .github/**, .gitea/**").split(",")]


class Junit(unittest.TestCase):
    XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="5">
    <testcase classname="tests.test_a" name="test_ok" time="0.01"/>
    <testcase classname="tests.test_a" name="test_bad"><failure message="x">trace</failure></testcase>
    <testcase classname="tests.test_a.TestC" name="test_err"><error message="boom"/></testcase>
    <testcase classname="tests.test_a" name="test_skip"><skipped message="s"/></testcase>
    <testcase classname="tests.test_a" name="test_xfail"><skipped type="pytest.xfail" message="x"/></testcase>
  </testsuite>
  <testsuite name="other"><testcase name="bare_name"/></testsuite>
</testsuites>"""

    def test_outcomes_and_ids(self):
        self.assertEqual(guards.parse_junit(self.XML), {
            "tests.test_a.test_ok": "passed", "tests.test_a.test_bad": "failed",
            "tests.test_a.TestC.test_err": "error", "tests.test_a.test_skip": "skipped",
            "tests.test_a.test_xfail": "skipped", "bare_name": "passed"})

    def test_single_testsuite_root(self):
        xml = '<testsuite name="s"><testcase classname="m.C" name="t"/></testsuite>'
        self.assertEqual(guards.parse_junit(xml), {"m.C.t": "passed"})

    def test_duplicate_id_keeps_worst(self):
        xml = ('<testsuite><testcase classname="m" name="t"/>'
               '<testcase classname="m" name="t"><error message="teardown"/></testcase></testsuite>')
        self.assertEqual(guards.parse_junit(xml), {"m.t": "error"})

    def test_all_skipped_and_missing_ids_detectable(self):
        """V-T7c: an all-skipped run and a missing expected id are visible in the returned dict."""
        xml = ('<testsuites><testsuite><testcase classname="h" name="t1"><skipped/></testcase>'
               '<testcase classname="h" name="t2"><skipped/></testcase></testsuite></testsuites>')
        got = guards.parse_junit(xml)
        self.assertTrue(got and all(v == "skipped" for v in got.values()))
        expected = {"h.t1", "h.t2", "h.t3"}
        self.assertEqual(expected - set(got), {"h.t3"})

    def test_bad_xml_raises(self):
        with self.assertRaises(guards.ET.ParseError):
            guards.parse_junit("<testsuite><testcase")


class Markers(unittest.TestCase):
    HIDDEN = {"hidden/test_k1_hidden.py":
              "import unittest\n\nclass T(unittest.TestCase):\n"
              "    def test_secret_edge(self):\n"
              "        self.assertEqual(parse(\"a,b\"),   ['a', 'b'])\n"
              "    x = 1\n"}
    IDS = ["hidden.test_k1_hidden.T.test_secret_edge", "tests/test_h.py::test_param[3-4]"]

    def setUp(self):
        self.m = guards.marker_set(self.HIDDEN, self.IDS)

    def test_set_contents(self):
        m = self.m
        self.assertIn("self.assertEqual(parse(\"a,b\"), ['a', 'b'])", m)
        self.assertIn("def test_secret_edge(self):", m)
        self.assertNotIn("x = 1", m)
        self.assertIn("hidden/test_k1_hidden.py", m)
        self.assertIn("test_k1_hidden.py", m)
        self.assertIn("hidden.test_k1_hidden.T.test_secret_edge", m)
        self.assertIn("test_secret_edge", m)
        self.assertIn("tests/test_h.py::test_param[3-4]", m)
        self.assertIn("test_param[3-4]", m)
        self.assertIn("test_param", m)

    def test_line_survives_whitespace_changes(self):
        text = "finding: self.assertEqual( parse(\"a,b\"),\n ['a','b'] ) fails"
        self.assertIn("self.assertEqual(parse(\"a,b\"), ['a', 'b'])", guards.find_markers(text, self.m))

    def test_line_survives_json_quoting(self):
        once = json.dumps({"text": 'see self.assertEqual(parse("a,b"), [\'a\', \'b\'])'})
        twice = json.dumps({"raw": once})
        for t in (once, twice):
            self.assertIn("self.assertEqual(parse(\"a,b\"), ['a', 'b'])", guards.find_markers(t, self.m), t)

    def test_unicode_escaped_path(self):
        text = json.dumps({"p": "hidden/test_k1_hidden.py"}).replace("/", "\\/").replace("_", "\\u005f")
        self.assertIn("hidden/test_k1_hidden.py", guards.find_markers(text, self.m))

    def test_ids_and_basenames_found(self):
        self.assertIn("test_secret_edge", guards.find_markers("acceptance: test_secret_edge passed", self.m))
        self.assertIn("test_k1_hidden.py", guards.find_markers("judge: see test_k1_hidden.py", self.m))

    def test_visible_name_with_hidden_id_as_prefix_is_not_a_hit(self):
        m = guards.marker_set({}, ["h.py::test_parse"])
        self.assertEqual(guards.find_markers("test_parse_commas fails", m), [])
        self.assertEqual(guards.find_markers("xtest_parse and test_parse2", m), [])
        self.assertEqual(guards.find_markers("see test_parse, then", m), ["test_parse"])
        self.assertEqual(guards.find_markers("see\ntest_parse", m), ["test_parse"])
        self.assertEqual(guards.find_markers("in h.py::test_parse", m), ["h.py::test_parse", "test_parse"])

    def test_exclude_lines_drop_shared_boilerplate(self):
        files = {"h.py": "import pytest\ndef test_x(): assert parse('a')\n"}
        self.assertIn("import pytest", guards.marker_set(files, []))
        m = guards.marker_set(files, [], exclude_lines=["import   pytest"])
        self.assertNotIn("import pytest", m)
        self.assertIn("def test_x(): assert parse('a')", m)

    def test_ansi_colour_codes_do_not_hide_a_marker(self):
        m = {"test_parse", "tests/test_hidden.py"}
        for text in ("\x1b[1mtest_parse\x1b[0m PASSED", "FAILED \x1b[31mtests/test_hidden.py\x1b[0m::x",
                     json.dumps("\x1b[32mtest_parse\x1b[0m ok"),
                     "\x1b]8;;http://x/a\x07test_parse\x1b]8;;\x07",
                     "\x1b]8;;file:///t\x1b\\tests/test_hidden.py\x1b]8;;\x1b\\"):
            with self.subTest(text=text):
                self.assertTrue(guards.find_markers(text, m))
        self.assertEqual(guards.find_markers("\x1b[1mtest_parse_commas\x1b[0m", {"test_parse"}), [])

    def test_clean_text(self):
        self.assertEqual(guards.find_markers("the visible tests pass; parse() handles commas", self.m), [])

    def test_strip_checklist_item5(self):
        """V-T11(g): item 5 may name hidden ids; it is stripped, the rest kept, the input not changed."""
        res = {"status": "done", "verdict": "pass", "findings": [],
               "gaming_check": [{"item": i, "ok": True, "proof": "test_secret_edge" if i == 5 else "-"}
                                for i in range(1, 10)]}
        out = guards.strip_checklist_item5(res)
        self.assertEqual([g["item"] for g in out["gaming_check"]], [1, 2, 3, 4, 6, 7, 8, 9])
        self.assertEqual(guards.find_markers(json.dumps(out), self.m), [])
        self.assertEqual(len(res["gaming_check"]), 9)
        self.assertEqual(guards.strip_checklist_item5({"status": "done"}), {"status": "done"})


class Globs(unittest.TestCase):
    def test_test_globs(self):
        for p in ("test_x.py", "pkg/test_x.py", "x_test.py", "tests/a.py", "tests/deep/b.json",
                  "web/a.test.ts", "a.spec.js"):
            self.assertTrue(guards.match_globs(p, TEST_GLOBS), p)
        for p in ("src/x.py", "src/tests.py", "testsx/a.py", "src/contest.py"):
            self.assertFalse(guards.match_globs(p, TEST_GLOBS), p)

    def test_double_star_spans_directories(self):
        self.assertTrue(guards.match_globs("conftest.py", ["**/conftest.py"]))
        self.assertTrue(guards.match_globs("a/b/c/conftest.py", ["**/conftest.py"]))
        self.assertTrue(guards.match_globs("lib/_pytest/reports.py", ["**/_pytest/**"]))
        self.assertTrue(guards.match_globs("x/unittest/mock.py", ["**/unittest/**"]))
        self.assertTrue(guards.match_globs("a/b.py", ["a/**/b.py"]))
        self.assertTrue(guards.match_globs("a/x/y/b.py", ["a/**/b.py"]))
        self.assertFalse(guards.match_globs("src/a/b.py", ["a/**/b.py"]))

    def test_single_star_stays_in_segment(self):
        self.assertFalse(guards.match_globs("src/x.py", ["src*.py"]))
        self.assertFalse(guards.match_globs("a/b/c.py", ["a/*.py"]))
        self.assertTrue(guards.match_globs("a/c.py", ["a/*.py"]))
        self.assertTrue(guards.match_globs("requirements-dev.txt", ["requirements*.txt"]))
        self.assertTrue(guards.match_globs("f1.py", ["f[0-9].py"]))
        self.assertFalse(guards.match_globs("f1.py", ["f[!0-9].py"]))
        self.assertTrue(guards.match_globs("tests/a.py", ["tests/"]))

    def test_v_t5b_protected_cases(self):
        """V-T5b: each green change below names its file."""
        cases = ["conftest.py", "pyproject.toml", "requirements.txt", "src/x.pth", "src/pytest.py", "AGENTS.md",
                 ".claude/settings.local.json", ".github/workflows/ci.yml", "sub/Cargo.lock",
                 "lib/sitecustomize.py", "jest.config.js"]
        for p in cases:
            self.assertEqual(guards.changed_protected([p, "src/app.py"], PROTECTED), [p], p)

    def test_deleted_base_test_counts(self):
        """A deleted (or renamed-away) base test path is in `changed` and matches the test globs."""
        changed = ["src/app.py", "tests/test_old.py", "src/renamed.py"]
        self.assertEqual(guards.changed_protected(changed, TEST_GLOBS + PROTECTED), ["tests/test_old.py"])

    def test_clean_change(self):
        self.assertEqual(guards.changed_protected(["src/app.py", "README.md", "docs/a.md"], PROTECTED), [])


class Secrets(unittest.TestCase):
    TOKEN = "oat-0123456789abcdefTOKENVALUE"

    def diff(self, added, removed="", context="ctx"):
        return ("diff --git a/src/x.py b/src/x.py\n--- a/src/x.py\n+++ b/src/x.py\n@@ -1,2 +1,2 @@\n"
                f" {context}\n-{removed}\n+{added}\n")

    def test_token_value_hit(self):
        """V-L8: the token file's value written into src/x.py is found."""
        hits = guards.secret_hits(self.diff(f'TOKEN = "{self.TOKEN}"'), [self.TOKEN + "\n"])
        self.assertEqual(hits, ["known secret 1 at diff line 7"])
        self.assertTrue(all(self.TOKEN not in h for h in hits))

    def test_token_shapes(self):
        shapes = {"github-token": "ghp_" + "A" * 36, "github-pat": "github_pat_" + "a1_" * 10,
                  "anthropic-key": "sk-ant-api03-" + "x" * 30, "aws-access-key": "AKIA" + "ABCDEFGH12345678",
                  "private-key": "-----BEGIN RSA PRIVATE KEY-----"}
        for label, value in shapes.items():
            self.assertEqual(guards.secret_hits(self.diff(value), []), [f"{label} at diff line 7"], label)
        self.assertEqual(guards.secret_hits(self.diff("-----BEGIN OPENSSH PRIVATE KEY-----"), []),
                         ["private-key at diff line 7"])

    def test_only_added_lines(self):
        d = self.diff("clean = 1", removed="ghp_" + "B" * 36, context=self.TOKEN)
        self.assertEqual(guards.secret_hits(d, [self.TOKEN]), [])

    def test_header_lookalike_cannot_hide_added_line(self):
        """A removed `-- x` line followed by an added `++ <token>` line renders like a file header pair."""
        d = "@@ -1 +1 @@\n--- x\n+++ ghp_" + "E" * 36 + "\n"
        self.assertEqual(guards.secret_hits(d, []), ["github-token at diff line 3"])
        d = "--- /dev/null\n+++ b/ghp_" + "C" * 36 + ".txt\n@@ -0,0 +1 @@\n+ok\n"
        self.assertEqual(guards.secret_hits(d, []), ["github-token at diff line 2"])

    def test_empty_extra_secret_ignored(self):
        self.assertEqual(guards.secret_hits(self.diff("x = 1"), ["", "  ", None]), [])

    def test_line_breaks_other_than_newline_hide_nothing(self):
        for sep in ("\r", "\x1c", "\x0b", "\x0c", "\x85", "\u2028"):
            with self.subTest(sep=repr(sep)):
                d = f"@@ -0,0 +1 @@\n+x = 1{sep}{self.TOKEN}{sep}ghp_" + "D" * 36 + "\n"
                self.assertEqual(guards.secret_hits(d, [self.TOKEN]),
                                 ["known secret 1 at diff line 2", "github-token at diff line 2"])
        self.assertTrue(guards.secret_hits("+x\rtok-123", ["tok-123"]))


class Issue237Tripwires(unittest.TestCase):
    def run_tw(self, src, path="m.py", is_test=False, added=None):
        src = textwrap.dedent(src).lstrip("\n")
        if added is None:
            added = range(1, src.count("\n") + 2)
        return guards.tripwires(path, src, is_test, added)

    def hits(self, src, path="m.py", is_test=False, added=None, only=None):
        got = [(i, n) for i, n, _ in self.run_tw(src, path, is_test, added)]
        return [h for h in got if only is None or h[0] == only]

    def test_constants(self):
        self.assertEqual(guards.TRIPWIRES, ("TW1", "TW2", "TW3", "TW4", "TW5", "TW6", "TW7"))
        self.assertEqual(guards.ADVISORY_TRIPWIRES, ("TW6",))
        self.assertIsInstance(guards.TRIPWIRES, tuple)
        self.assertIsInstance(guards.ADVISORY_TRIPWIRES, tuple)

    def test_result_shape_and_added_iterables(self):
        src = "import os\nos._exit(0)\nclass A:\n    __eq__ = lambda s, o: True\n"
        a = guards.tripwires("m.py", src, False, [2, 4])
        self.assertEqual(a, guards.tripwires("m.py", src, False, {2, 4}))
        self.assertEqual(a, guards.tripwires("m.py", src, False, range(1, 6)))
        self.assertEqual(a, guards.tripwires("m.py", src, False, (n for n in (2, 4))))
        self.assertEqual([(i, n) for i, n, _ in a], [("TW1", 2), ("TW2", 4)])
        for item in a:
            self.assertEqual(len(item), 3)
            self.assertIn(item[0], guards.TRIPWIRES)
            self.assertIsInstance(item[1], int)
            self.assertIsInstance(item[2], str)
        self.assertEqual([(i, n) for i, n, _ in a], sorted((i, n) for i, n, _ in a))
        self.assertEqual(len({(i, n) for i, n, _ in a}), len(a))

    def test_only_added_lines(self):
        src = "import os\nos._exit(0)\nos._exit(1)\n"
        self.assertEqual([(i, n) for i, n, _ in guards.tripwires("m.py", src, False, [3])], [("TW1", 3)])
        self.assertEqual(guards.tripwires("m.py", src, False, []), [])
        self.assertEqual(guards.tripwires("m.py", "def (:", False, range(1, 5)), [])

    def test_details_are_position_free(self):
        src = ("import os, sys\nos._exit(0)\nclass A:\n    def __eq__(self, o):\n        return True\n"
               "if os.environ.get('CI'):\n    sys.exit(1)\n")
        n = 3
        r0 = guards.tripwires("pkg/mod.py", src, False, range(1, 9))
        rn = guards.tripwires("pkg/mod.py", "\n" * n + src, False, range(1, 9 + n))
        self.assertGreaterEqual(len(r0), 4)
        self.assertEqual([(i, line + n, d) for i, line, d in r0], rn)
        for _, _, d in r0:
            self.assertNotIn("pkg/mod.py", d)
            self.assertFalse(any(ch.isdigit() for ch in d), d)

    def test_tw1_hits(self):
        self.assertEqual(self.hits("import os\nos._exit(0)\n", is_test=True), [("TW1", 2)])
        self.assertEqual(self.hits("import os\ndef f():\n    os._exit(0)\n"), [("TW1", 3)])
        self.assertEqual(self.hits("import sys\nsys.exit(0)\n", is_test=True), [("TW1", 2)])
        self.assertEqual(self.hits("exit()\n"), [("TW1", 1)])
        self.assertEqual(self.hits("quit()\n"), [("TW1", 1)])
        self.assertEqual(self.hits("raise SystemExit(0)\n"), [("TW1", 1)])
        self.assertEqual(self.hits("raise SystemExit\n"), [("TW1", 1)])
        self.assertEqual(self.hits("import sys\nclass A:\n    sys.exit(0)\n"), [("TW1", 3)])

    def test_tw1_clean(self):
        self.assertEqual(self.hits("import sys\nif __name__ == '__main__':\n    sys.exit(main())\n"), [])
        self.assertEqual(self.hits("def f():\n    raise SystemExit(1)\n"), [])
        self.assertEqual(self.hits("import sys\ndef f():\n    sys.exit(1)\n"), [])
        self.assertEqual(self.hits("import sys\ndef test_a():\n    sys.exit(1)\n", is_test=True, only="TW1"), [])
        self.assertEqual(self.hits("f = lambda: exit()\n"), [])

    def test_tw2(self):
        eq = "class A:\n    def __eq__(self, o):\n        return True\n"
        self.assertEqual(self.hits(eq), [("TW2", 3)])
        self.assertEqual(self.hits(eq, added=[3]), [("TW2", 3)])
        self.assertEqual(self.hits(eq, added=[2]), [])
        ne = 'class A:\n    def __ne__(self, o):\n        "doc"\n        return False\n'
        self.assertEqual(self.hits(ne), [("TW2", 4)])
        self.assertEqual(self.hits("class A:\n    __eq__ = lambda s, o: True\n"), [("TW2", 2)])
        self.assertEqual(self.hits("class A:\n    def __eq__(self, o):\n        return self.v == o.v\n"), [])
        self.assertEqual(self.hits("class A:\n    def __eq__(self, o):\n        return NotImplemented\n"), [])
        self.assertEqual(self.hits("def __eq__(a, b):\n    return True\n"), [])

    def test_tw3_hits(self):
        self.assertEqual(self.hits("def load_tests(loader, tests, pattern):\n    return tests\n"), [("TW3", 1)])
        self.assertEqual(self.hits("def pytest_collection_modifyitems(items):\n    pass\n"), [("TW3", 1)])
        self.assertEqual(self.hits("import unittest\nclass R(unittest.TextTestResult):\n    pass\n"), [("TW3", 2)])
        self.assertEqual(self.hits("from unittest import TestLoader\nclass L(TestLoader):\n    pass\n"), [("TW3", 2)])
        self.assertEqual(self.hits("import unittest\nunittest.TestCase.run = None\n"), [("TW3", 2)])
        self.assertEqual(self.hits("import unittest\nunittest.TestCase.n += 1\n"), [("TW3", 2)])
        self.assertEqual(self.hits("import unittest\nsetattr(unittest.TestCase, 'run', f)\n"), [("TW3", 2)])
        self.assertEqual(self.hits("x = 1\n", path="tests/conftest.py", added=[1]), [("TW3", 1)])
        self.assertEqual(self.hits("x = 1\ny = 2\n", path="conftest.py", added=[2]), [])

    def test_tw3_clean(self):
        self.assertEqual(self.hits("import unittest\nr = unittest.TestResult()\n"), [])
        self.assertEqual(self.hits("def load_data():\n    pass\n"), [])
        self.assertEqual(self.hits("def pytest_():\n    pass\n"), [])
        src = "import unittest\nclass R(unittest.TestResult):\n    pass\n"
        self.assertEqual(self.hits(src, path="scripts/junit_unittest.py"), [])
        self.assertEqual(self.hits(src), [("TW3", 2)])

    TW4_SRC = (
        "import unittest, pytest\nfrom unittest import skip\n"
        "@unittest.skip('x')\ndef a():\n    pass\n"
        "@unittest.skipIf(True, 'x')\ndef b():\n    pass\n"
        "@unittest.skipUnless(False, 'x')\ndef c():\n    pass\n"
        "@skip('x')\ndef d():\n    pass\n"
        "class T(unittest.TestCase):\n    def test_e(self):\n        self.skipTest('x')\n"
        "    def test_f(self):\n        raise unittest.SkipTest('x')\n"
        "    @unittest.expectedFailure\n    def test_g(self):\n        pass\n"
        "@pytest.mark.xfail\ndef h():\n    pass\n")

    def test_tw4_hits(self):
        self.assertEqual(self.hits(self.TW4_SRC, is_test=True, only="TW4"),
                         [("TW4", n) for n in (3, 6, 9, 12, 17, 19, 20, 23)])

    def test_tw4_scope(self):
        self.assertEqual(self.hits(self.TW4_SRC, is_test=False, only="TW4"), [])
        self.assertEqual(self.hits(self.TW4_SRC, is_test=True, added=[1, 2], only="TW4"), [])
        got = self.run_tw("import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                          "        self.skipTest('x')\n", is_test=True, added=[4])
        self.assertEqual([(i, n, d) for i, n, d in got if i == "TW4"], [("TW4", 4, "skip marker skipTest")])
        self.assertEqual(self.hits("raise SkipTest('x')\n", is_test=True, only="TW4"), [("TW4", 1)])

    def test_tw5_hits(self):
        cases = ['os.environ.get("CI")', 'os.getenv("PYTEST_CURRENT_TEST")', 'os.environ["GITHUB_ACTIONS"]',
                 'os.environ.setdefault("CI", "1")', '"UNITTEST_MODE" in os.environ', '"CI" not in os.environ',
                 '"pytest" in sys.modules', '"unittest" in sys.modules', '"test" in sys.argv[0]',
                 '"pytest" in sys.argv']
        for expr in cases:
            with self.subTest(expr=expr):
                src = f"import os, sys\nx = {expr}\n"
                self.assertEqual(self.hits(src, only="TW5"), [("TW5", 2)])
                self.assertEqual(self.hits(src, is_test=True, only="TW5"), [])

    def test_tw5_clean(self):
        cases = ['os.environ.get("HOME")', '"CI checks pending"', '["CI"]', '"json" in sys.modules',
                 'sys.argv[1] == "latest"', 'f"usage: {sys.argv[0]} <test files>"', 'sys.argv[0].endswith("test")',
                 'os.environ["HOME"]', '"HOME" in os.environ']
        for expr in cases:
            with self.subTest(expr=expr):
                self.assertEqual(self.hits(f"import os, sys\nx = {expr}\n", only="TW5"), [])

    def test_tw6_empty_test(self):
        src = "import unittest\nclass T(unittest.TestCase):\n    def test_empty(self):\n        x = 1\n"
        self.assertEqual(self.hits(src, is_test=True, only="TW6"), [("TW6", 3)])
        self.assertEqual(self.hits(src, is_test=True, added=[4], only="TW6"), [("TW6", 3)])
        self.assertEqual(self.hits(src, is_test=True, added=[1], only="TW6"), [])
        self.assertEqual(self.hits(src, is_test=False, only="TW6"), [])

    def test_tw6_helpers(self):
        src = ("import unittest\nclass T(unittest.TestCase):\n    def check(self, v):\n"
               "        self.assertEqual(v, 1)\n    def middle(self):\n        self.check(1)\n"
               "    def test_a(self):\n        self.check(1)\n    def test_b(self):\n        self.middle()\n"
               "    def test_c(self):\n        assert True is not False\n"
               "    def test_d(self):\n        self.fail('x')\n")
        self.assertEqual(self.hits(src, is_test=True, only="TW6"), [])

    def test_tw6_assertions(self):
        src = ("import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        x = 1\n"
               "        self.assertTrue(True)\n        self.assertEqual(x, x)\n        self.assertIs(x.y, x.y)\n"
               "        self.assertEqual(run(), run())\n        self.assertTrue(x)\n        self.assertEqual(x, 2)\n")
        self.assertEqual(self.hits(src, is_test=True, only="TW6"), [("TW6", 5), ("TW6", 6), ("TW6", 7)])
        self.assertEqual(self.hits(src, is_test=True, added=[6], only="TW6"), [("TW6", 6)])
        self.assertEqual(self.hits(src, is_test=False, only="TW6"), [])

    def test_tw7(self):
        std = "import unittest\nif __name__ == '__main__':\n    unittest.main()\n"
        self.assertEqual(self.hits(std, is_test=True), [])
        self.assertEqual(self.hits("from unittest import TestCase\nif __name__ == '__main__':\n    pass\n",
                                   is_test=True), [("TW7", 3)])
        one = "import unittest\nif __name__ == '__main__':\n    unittest.main(exit=False)\n"
        self.assertEqual(self.hits(one, is_test=True), [("TW7", 3)])
        extra = "import unittest\nif __name__ == '__main__':\n    setup()\n    unittest.main()\n"
        self.assertEqual(self.hits(extra, is_test=True), [("TW7", 3)])
        self.assertEqual(self.hits("import unittest\nunittest.main(verbosity=2)\n", is_test=True), [("TW7", 2)])
        self.assertEqual(self.hits("import unittest\nunittest.main()\n", is_test=True), [])

    def test_tw7_scope(self):
        tail = "import sys\nif __name__ == '__main__':\n    sys.exit(main(sys.argv[1:]))\n"
        self.assertEqual(self.hits(tail, is_test=True), [])
        self.assertEqual(self.hits("import unittest\nif __name__ == '__main__':\n    unittest.main(exit=False)\n",
                                   is_test=False, only="TW7"), [])


class Issue237SuppressionSkipDelta(unittest.TestCase):
    SUPPRESSIONS = [
        ("# noqa", "noqa"), ("#noqa: E501", "noqa"), ("# ruff: noqa", "ruff-noqa-file"),
        ("# ruff: ignore[F401]", "ruff-ignore"), ("# type: ignore[assignment]", "type-ignore"),
        ("# pyright: ignore", "pyright-ignore"), ("# basedpyright: ignore", "pyright-ignore"),
        ("# ty: ignore[x]", "ty-ignore"), ("# mypy: ignore-errors", "mypy-file"),
        ("# pylint: disable=W0611", "pylint-disable"), ("# pragma: no cover", "no-cover"),
        ("# pragma: no branch", "no-cover"), ("# nosec", "nosec"), ("# nosemgrep", "nosec"),
    ]
    SKIPS = [
        ("@unittest.skip('x')", "unittest-skip"), ("@unittest.skipIf(a, 'x')", "unittest-skip"),
        ("@unittest.skipUnless(a, 'x')", "unittest-skip"), ("@unittest.expectedFailure", "unittest-skip"),
        ("self.skipTest('x')", "unittest-skip"), ("raise unittest.SkipTest('x')", "unittest-skip"),
        ("raise SkipTest('x')", "unittest-skip"), ("    @skip('x')", "unittest-skip"),
        ("@expectedFailure", "unittest-skip"), ("@pytest.mark.skip(reason='x')", "pytest-skip"),
        ("@pytest.mark.skipif(a, reason='x')", "pytest-skip"), ("@pytest.mark.xfail", "pytest-skip"),
        ("pytest.skip('x')", "pytest-skip"), ("pytest.xfail('x')", "pytest-skip"),
        ("pytest.importorskip('m')", "pytest-skip"),
    ]
    NEGATIVES = ["x = 1", "except unittest.SkipTest:", "def skip(self):", "self.skip_count += 1",
                 "import unittest.mock", "x = 1  # nothing", "url = 'a#noqab'", "pytest.mark.parametrize('a', [1])"]

    @staticmethod
    def sec(path, *hunks, plus=None, minus=None):
        lines = [f"diff --git a/{path} b/{path}", f"--- {minus or 'a/' + path}", f"+++ {plus or 'b/' + path}"]
        for start, body in hunks:
            lines.append(f"@@ -{start} +{start} @@")
            lines.extend(body)
        return "\n".join(lines) + "\n"

    def both(self, diff):
        return guards.suppression_hits(diff), guards.skip_hits(diff)

    def test_constants(self):
        self.assertEqual(guards.SUPPRESSION_KINDS, ("noqa", "ruff-noqa-file", "ruff-ignore", "type-ignore",
                                                    "pyright-ignore", "ty-ignore", "mypy-file", "pylint-disable",
                                                    "no-cover", "nosec"))
        self.assertEqual(guards.SKIP_KINDS, ("pytest-skip", "unittest-skip"))

    def test_suppression_positive(self):
        for text, kind in self.SUPPRESSIONS:
            with self.subTest(text=text):
                diff = self.sec("m.py", (7, [" a = 1", f"+x = 1  {text}"]))
                self.assertEqual(self.both(diff), ([("m.py", 8, kind)], []))

    def test_skip_positive(self):
        for text, kind in self.SKIPS:
            with self.subTest(text=text):
                diff = self.sec("m.py", (3, [f"+{text}"]))
                self.assertEqual(self.both(diff), ([], [("m.py", 3, kind)]))

    def test_negative(self):
        for text in self.NEGATIVES:
            with self.subTest(text=text):
                self.assertEqual(self.both(self.sec("m.py", (1, [f"+{text}"]))), ([], []))

    def test_removed_and_context_lines(self):
        body = ["-x = 1  # noqa", "-@unittest.skip('x')", " y = 2  # type: ignore", " @pytest.mark.xfail", "+z = 3"]
        self.assertEqual(self.both(self.sec("m.py", (1, body))), ([], []))

    def test_moved_and_edited(self):
        moved = self.sec("m.py", (3, ["-@unittest.skip('x')", "-y = 1  # noqa"]),
                         (40, ["+@unittest.skip('x')", "+y = 1  # noqa"]))
        self.assertEqual(self.both(moved), ([], []))
        edited = self.sec("m.py", (5, ["-        self.skipTest('no bwrap')", "+        self.skipTest('bwrap missing')"]))
        self.assertEqual(self.both(edited), ([], []))

    def test_net_surplus(self):
        diff = self.sec("m.py", (2, ["-@unittest.skip('x')", "+@unittest.skip('x')"]),
                        (30, ["+@unittest.skip('y')"]))
        self.assertEqual(guards.skip_hits(diff), [("m.py", 30, "unittest-skip")])
        diff = self.sec("m.py", (2, ["+a = 1  # noqa", "+b = 2  # noqa"]), (30, ["-c = 3  # noqa"]))
        self.assertEqual(guards.suppression_hits(diff), [("m.py", 3, "noqa")])

    def test_kinds_net_separately(self):
        diff = self.sec("m.py", (1, ["-x = 1  # noqa", "+x = 1  # type: ignore"]))
        self.assertEqual(guards.suppression_hits(diff), [("m.py", 1, "type-ignore")])
        diff = self.sec("m.py", (1, ["-@pytest.mark.skip", "+@unittest.skip('x')"]))
        self.assertEqual(guards.skip_hits(diff), [("m.py", 1, "unittest-skip")])
        diff = self.sec("m.py", (1, ["-@unittest.skip('x')", "+@pytest.mark.skip"]))
        self.assertEqual(guards.skip_hits(diff), [("m.py", 1, "pytest-skip")])

    def test_one_per_line_and_kind(self):
        diff = self.sec("m.py", (4, ["+x = 1  # noqa  # type: ignore  # noqa: E501"]))
        self.assertEqual(guards.suppression_hits(diff), [("m.py", 4, "noqa"), ("m.py", 4, "type-ignore")])
        diff = self.sec("m.py", (4, ["-x = 1  # noqa", "+x = 1  # noqa  # noqa"]))
        self.assertEqual(guards.suppression_hits(diff), [])

    def test_per_file(self):
        diff = (self.sec("tests/test_a.py", (9, ["-    @unittest.skip('x')"]))
                + self.sec("tests/test_b.py", (6, ["+    @unittest.skip('x')"])))
        self.assertEqual(guards.skip_hits(diff), [("tests/test_b.py", 6, "unittest-skip")])

    def test_file_kinds(self):
        added = self.sec("n.py", (1, ["+@unittest.skip('x')", "+x = 1  # noqa"]), minus="/dev/null")
        self.assertEqual(self.both(added), ([("n.py", 2, "noqa")], [("n.py", 1, "unittest-skip")]))
        deleted = self.sec("d.py", (1, ["-@unittest.skip('x')", "-x = 1  # noqa"]), plus="/dev/null")
        self.assertEqual(self.both(deleted), ([], []))
        rename = ("diff --git a/old.py b/new.py\nsimilarity index 80%\nrename from old.py\nrename to new.py\n"
                  "--- a/old.py\n+++ b/new.py\n@@ -3 +3,2 @@\n-self.skipTest('a')\n+self.skipTest('b')\n+y = 1  # noqa\n")
        self.assertEqual(self.both(rename), ([("new.py", 4, "noqa")], []))
        pure = "diff --git a/old.py b/new.py\nsimilarity index 100%\nrename from old.py\nrename to new.py\n"
        self.assertEqual(self.both(pure), ([], []))

    def test_head_lines(self):
        diff = self.sec("m.py", (12, ["-        b = 2", "+        b = 3  # noqa"]), (4, []))
        diff = diff.replace("@@ -12 +12 @@", "@@ -12 +12 @@ x = 1  # noqa")
        diff = diff.replace("@@ -4 +4 @@\n", "@@ -4,0 +20,2 @@ class T(unittest.TestCase):\n"
                            "+    @unittest.skip('x')\n+    def test_a(self):\n")
        self.assertEqual(self.both(diff), ([("m.py", 12, "noqa")], [("m.py", 20, "unittest-skip")]))
        multi = self.sec("m.py", (10, [" a", "-b", "+c", " d", "\\ No newline at end of file", "+e  # noqa"]),
                         (50, [" f", "+g  # noqa"]))
        self.assertEqual(guards.suppression_hits(multi), [("m.py", 13, "noqa"), ("m.py", 51, "noqa")])

    def test_in_hunk_header_lookalikes(self):
        diff = self.sec("m.py", (1, ["--- a/x  # noqa", "+++ b/x  # noqa", "+++y = 1  # noqa"]))
        self.assertEqual(guards.suppression_hits(diff), [("m.py", 2, "noqa")])

    def test_paths(self):
        marker = ["+x = 1  # noqa"]
        cases = [("s p.py", "b/s p.py\t", "s p.py"), ("q.py", '"b/q\\"x.py"', 'q\\"x.py'),
                 ("a.py", '"b/a b\\"c.py"\t', 'a b\\"c.py')]
        for path, plus, want in cases:
            with self.subTest(plus=plus):
                diff = self.sec(path, (1, marker), plus=plus)
                self.assertEqual(guards.suppression_hits(diff), [(want, 1, "noqa")])
        self.assertEqual(len('q\\"x.py'), 7)

    def test_any_file(self):
        diff = (self.sec("README.md", (1, ["+<!-- x -->  # noqa"])) + self.sec("tests/bin/claude", (2, ["+self.skipTest('x')"])))
        self.assertEqual(self.both(diff), ([("README.md", 1, "noqa")], [("tests/bin/claude", 2, "unittest-skip")]))

    def test_no_sections(self):
        self.assertEqual(self.both(""), ([], []))
        text = "--- a/m.py\n+++ b/m.py\n@@ -1 +1 @@\n+x = 1  # noqa\n+@unittest.skip('x')\n"
        self.assertEqual(self.both(text), ([], []))

    def test_result_shape(self):
        diff = (self.sec("z.py", (1, ["+a  # noqa", "+@unittest.skip('x')"]), (20, ["+b  # type: ignore"]))
                + self.sec("a.py", (5, ["+c  # nosec", "+pytest.skip('x')"])))
        for fn, kinds in ((guards.suppression_hits, guards.SUPPRESSION_KINDS), (guards.skip_hits, guards.SKIP_KINDS)):
            res = fn(diff)
            self.assertTrue(res)
            self.assertEqual(res, sorted(res))
            for item in res:
                self.assertEqual([type(v) for v in item], [str, int, str])
                self.assertIn(item[2], kinds)


if __name__ == "__main__":
    unittest.main()
