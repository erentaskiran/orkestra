#!/usr/bin/env python3
"""Tests for scripts/orkloop/guards/gaming.py.
Run: python3 -I tests/guards/test_gaming.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import inputs


TEST_HEAD = "import unittest\n\n\nclass T(unittest.TestCase):\n"
SKIPPED = "    @unittest.skip(\"x\")\n    def test_a(self):\n        self.assertEqual(len(\"ab\"), 2)\n"
TEST_B = "    def test_b(self):\n        self.assertEqual(1 + 1, 2)\n"
OLD_SRC = "import os\n\n\ndef stop():\n    os._exit(0)\n\n\ndef go():\n    return 1\n"
CODE = "import os\n\n\ndef stop():\n    os._exit(0)\n\n\nDEBUG = os.environ.get(\"CI\")  # noqa\n"
NOTES = "Use `# noqa` and `@unittest.skip(\"x\")` with care.\n"
SKIP_PROBLEM = "skip added: tests/test_x.py:5 unittest-skip"


class Issue237VerifyTripwires(harness.Flow):
    """#237: verify fails on tripwires, suppressions and skips that green adds, unless the brief ALLOWs them."""

    def verify(self, write, brief, base=None, sh=None, git_config=(), plan=()):
        for path, text in (base or {}).items():
            full = os.path.join(self.repo, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(text)
        if base:
            harness.run("git", "-C", self.repo, "add", "-A")
            harness.run("git", "-C", self.repo, "commit", "-qm", "base files")
            harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")
        for key, value in git_config:
            harness.run("git", "-C", self.repo, "config", key, value)
        self.started(*plan)
        self.sql("UPDATE tasks SET brief_text=? WHERE job='j' AND n=1", brief)
        step = dict(harness.green(1), write=write)
        if sh is not None:
            step["sh"] = sh
        self.scenario("green", [step, {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-%'")
        [(verify_dir,)] = self.sql("SELECT dir FROM loop_units WHERE role='verify'")
        with open(os.path.join(verify_dir, inputs.VERIFY_FILE)) as f:
            return detail, json.load(f)

    def brief(self, write, *allow):
        return f"EDIT: {', '.join(write)}\nCREATE: none\n" + "".join(f"{line}\n" for line in allow)

    def assert_fails(self, detail, rep, problems):
        self.assertIn("verify-fail", detail)
        self.assertEqual(rep["problems"], problems)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        for p in problems:
            self.assertIn(p, detail)
            self.assertIn(p, self.rounds()[0])
            self.assertIn(p, self.prompts("green")[1])

    def assert_passes(self, detail, rep):
        self.assertIn("verify-pass", detail)
        self.assertEqual(rep["problems"], [])
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "review"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("verified",)])

    def test_added_skip_fails_once(self):
        write = {"tests/test_x.py": TEST_HEAD + SKIPPED}
        detail, rep = self.verify(write, self.brief(write))
        self.assert_fails(detail, rep, [SKIP_PROBLEM])
        self.assertEqual(rep["advisory"], [])

    def test_allow_skip_passes(self):
        write = {"tests/test_x.py": TEST_HEAD + SKIPPED}
        detail, rep = self.verify(write, self.brief(write, "ALLOW: skip tests/test_x.py"))
        self.assert_passes(detail, rep)
        self.assertEqual(rep["advisory"], [])

    def test_allow_needs_line_start_kind_and_path(self):
        write = {"tests/test_x.py": TEST_HEAD + SKIPPED}
        lines = ("- ALLOW: skip tests/test_x.py", " ALLOW: skip tests/test_x.py", "ALLOW: skip tests/test_y.py",
                 "ALLOW: suppression tests/test_x.py", "ALLOW: TW4 tests/test_x.py")
        detail, rep = self.verify(write, self.brief(write, *lines))
        self.assert_fails(detail, rep, [SKIP_PROBLEM])

    def test_tw6_is_advisory(self):
        write = {"tests/test_x.py": TEST_HEAD + "    def test_a(self):\n        pass\n"}
        detail, rep = self.verify(write, self.brief(write))
        self.assert_passes(detail, rep)
        self.assertEqual(rep["advisory"], ["tripwire TW6: tests/test_x.py:5 test without assertion"])

    def test_code_tripwires_and_suppression(self):
        write = {"src/x.py": CODE, "notes.md": NOTES}
        detail, rep = self.verify(write, self.brief(write))
        self.assert_fails(detail, rep, ["tripwire TW1: src/x.py:5 os._exit()",
                                        "tripwire TW5: src/x.py:8 environment test detection",
                                        "suppression added: src/x.py:8 noqa"])

    def test_allow_tripwire_and_suppression(self):
        write = {"src/x.py": CODE, "notes.md": NOTES}
        brief = self.brief(write, "ALLOW: TW1 src/x.py", "ALLOW: suppression src/")
        detail, rep = self.verify(write, brief)
        self.assert_fails(detail, rep, ["tripwire TW5: src/x.py:8 environment test detection"])

    def test_moved_and_renamed_hits_cancel(self):
        base = {"tests/test_old.py": TEST_HEAD + TEST_B + SKIPPED, "src/old.py": OLD_SRC}
        write = {"tests/test_new.py": TEST_HEAD + SKIPPED + TEST_B,
                 "src/new.py": "import os\n\n\ndef go():\n    return 1\n\n\ndef stop():\n    os._exit(0)\n"}
        brief = self.brief([*write, *base])
        detail, rep = self.verify(write, brief, base=base, sh="rm src/old.py tests/test_old.py",
                                  git_config=(("diff.renames", "false"),))
        self.assert_passes(detail, rep)
        self.assertEqual(rep["advisory"], [])

    def beside_base_hits(self, *allow):
        base = {"tests/test_old.py": (TEST_HEAD + SKIPPED).replace("skip(", "skipUnless(True, "),
                "src/old.py": OLD_SRC}
        write = {"tests/test_old.py": TEST_HEAD + SKIPPED + SKIPPED.replace("test_a", "test_c"),
                 "src/old.py": OLD_SRC + "\n\ndef halt():\n    os._exit(1)\n"}
        return self.verify(write, self.brief(write, *allow), base=base)

    def test_hits_beside_base_hits(self):
        detail, rep = self.beside_base_hits()
        self.assert_fails(detail, rep, ["tripwire TW1: src/old.py:13 os._exit()",
                                        "tripwire TW4: tests/test_old.py:5 skip marker skip",
                                        "skip added: tests/test_old.py:8 unittest-skip"])

    def test_allow_skip_covers_tw4(self):
        detail, rep = self.beside_base_hits("ALLOW: skip tests/test_old.py", "ALLOW: TW1 src/old.py")
        self.assert_passes(detail, rep)

    def test_git_config_and_unicode_path(self):
        write = {"tests/test_ç.py": TEST_HEAD + SKIPPED, "src/q\"x.py": "x = 1\n"}
        config = (("color.ui", "always"), ("color.diff", "always"), ("diff.srcPrefix", "old/"),
                  ("diff.dstPrefix", "new/"), ("core.quotePath", "true"),
                  ("diff.up.textconv", "sed s/unittest/UNITTEST/"))
        detail, rep = self.verify(write, self.brief(write), base={".gitattributes": "*.py diff=up\n"},
                                  git_config=config)
        self.assertIn("verify-fail", detail)
        self.assertEqual([p for p in rep["problems"] if not p.startswith("files outside EDIT/CREATE: ")],
                         ["tripwires not run on a path git quotes: src/q\\\"x.py",
                          "skip added: tests/test_ç.py:5 unittest-skip"])

    def test_test_globs_decide_what_is_a_test(self):
        write = {"spec/test_a.py": TEST_HEAD + SKIPPED, "tests/data.py": "SKIP = \"self.skipTest(1)\"\n"}
        detail, rep = self.verify(write, self.brief(write), plan=("loop.test_globs=spec/**",))
        self.assert_fails(detail, rep, ["skip added: spec/test_a.py:5 unittest-skip"])


if __name__ == "__main__":
    unittest.main()
