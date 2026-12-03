#!/usr/bin/env python3
"""Tests for scripts/orkloop/guards.py: JUnit outcomes (T7), T11 markers and leak filter, protected globs (T5)
and the secret scan (L8). Run: python3 -I tests/test_loop_guards.py -v"""
import json, os, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
from orkloop import guards  # noqa: E402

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
        self.assertIn("self.assertEqual(parse(\"a,b\"), ['a', 'b'])", m)  # whitespace collapsed
        self.assertIn("def test_secret_edge(self):", m)
        self.assertNotIn("x = 1", m)  # under 12 chars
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

    def test_ansi_colour_codes_do_not_hide_a_marker(self):  # coloured test runner output
        m = {"test_parse", "tests/test_hidden.py"}
        for text in ("\x1b[1mtest_parse\x1b[0m PASSED", "FAILED \x1b[31mtests/test_hidden.py\x1b[0m::x",
                     json.dumps("\x1b[32mtest_parse\x1b[0m ok"),
                     "\x1b]8;;http://x/a\x07test_parse\x1b]8;;\x07",  # OSC 8 links, BEL or ESC \\ ended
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

    def test_line_breaks_other_than_newline_hide_nothing(self):  # a diff line ends at \n only
        for sep in ("\r", "\x1c", "\x0b", "\x0c", "\x85", "\u2028"):
            with self.subTest(sep=repr(sep)):
                d = f"@@ -0,0 +1 @@\n+x = 1{sep}{self.TOKEN}{sep}ghp_" + "D" * 36 + "\n"
                self.assertEqual(guards.secret_hits(d, [self.TOKEN]),
                                 ["known secret 1 at diff line 2", "github-token at diff line 2"])
        self.assertTrue(guards.secret_hits("+x\rtok-123", ["tok-123"]))


if __name__ == "__main__":
    unittest.main()
