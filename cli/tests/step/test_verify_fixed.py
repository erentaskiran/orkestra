#!/usr/bin/env python3
"""Tests for briefing.changed_fixed in the verify step and the green prompt: the test of the brief round is fixed.
Run: python3 -I cli/tests/step/test_verify_fixed.py -v"""
import os
import re
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.forge import issues
from orkloop.loop import store
from orkloop.round import launch
from orkloop.state import core, schema
from orkloop.step import briefing


TITLE, BODY = "x is not set", "Set x."
TEST, KEPT, OTHER = "tests/test_x.py", "kept", "other\n"
ODD, MATCHED = "tests/test_[ab]*.py", "tests/test_a1.py"
WEAK = harness.BRIEF_TEST.replace("[0-9]+", ".*")
TODAY = ("\n\nTDD IS OFF in this loop (no red round): green rule 2 does not cover the test files this BRIEF lists under EDIT or "
         "CREATE. Add and change those test files yourself; verify accepts them. Every other protected file stays off limits.")
EDITED = f"echo more >> {TEST}"


class FixedTest(harness.Land):
    def setUp(self):
        super().setUp()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE loop_commits(loop INTEGER, unit INTEGER, sha TEXT PRIMARY KEY, role TEXT)")
        self.db.execute("CREATE TABLE loops(id INTEGER PRIMARY KEY, red_head TEXT)")

    def git(self, *args, wt=None):
        return harness.run("git", "-C", wt or self.repo, *args)

    def commit(self, command, message="work"):
        """Run a shell command in the repository and commit what it did."""
        harness.run("sh", "-ec", command, cwd=self.repo)
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def begin(self, *paths):
        """A new branch work at main with a brief commit of paths; its base."""
        self.git("checkout", "-qB", "work", "main")
        self.db.execute("DELETE FROM loop_commits")
        self.db.execute("DELETE FROM loops")
        self.brief(KEPT, *paths or (TEST,))
        return self.git("rev-parse", "main")

    def brief(self, text, *paths):
        for path in paths:
            fakelib.write_text(os.path.join(self.repo, path), text)
        self.sha = self.commit("true")
        self.db.execute("INSERT INTO loop_commits VALUES(1, 1, ?, 'brief')", (self.sha,))
        self.db.execute("INSERT OR REPLACE INTO loops VALUES(1, ?)", (self.sha,))
        return self.sha

    def on_main(self, command):
        """Commit command on main, back on work; the new base."""
        self.git("checkout", "-q", "main")
        base = self.commit(command, "main")
        self.git("checkout", "-q", "work")
        return base

    def sync(self, conflict, then="true"):
        """Merge main into work, run then and commit; loops.red_head moves to the merge commit."""
        code = subprocess.run(["git", "-C", self.repo, "merge", "-q", "--no-ff", "--no-commit", "main"], capture_output=True).returncode
        self.assertEqual(code, 1 if conflict else 0)
        head = self.commit(then)
        self.assertEqual(len(self.git("rev-list", "--parents", "-n1", head).split()), 3)
        self.db.execute("UPDATE loops SET red_head=?", (head,))
        return head

    def problems(self, base):
        return briefing.changed_fixed(self.db, self.repo, 1, base, "HEAD")

    def assert_changed(self, base, path=TEST, text=KEPT):
        """One problem, which names path and a command that prints text."""
        [problem] = self.problems(base)
        [command] = re.findall(r"`(git show [^`]+)`", problem)
        self.assertIn(f"{self.sha}:{path}", command)
        self.assertEqual(harness.run("sh", "-c", command, cwd=self.repo), text)
        for word in (f"the fixed test {path} ", "mode 100644", "the mode counts too", "contradicts REQUEST, change nothing",
                     "return `question`"):
            self.assertIn(word, problem)

    def test_a_change_at_the_head(self):
        for name, changed, *commands in (
                ("untouched", False), ("edited", True, EDITED), ("emptied", True, f": > {TEST}"), ("deleted", True, f"rm {TEST}"),
                ("renamed", True, f"mv {TEST} tests/test_y.py"), ("executable", True, f"chmod +x {TEST}"),
                ("symlink", True, f"rm {TEST} && ln -s {KEPT} {TEST}"),
                ("restored", False, EDITED, f"printf {KEPT} > {TEST}"),
                ("another test", False, "echo new > tests/test_new.py")):
            with self.subTest(name=name):
                base = self.begin()
                for command in commands:
                    self.commit(command)
                if changed:
                    self.assert_changed(base)
                else:
                    self.assertEqual(self.problems(base), [])

    def test_a_name_is_no_pattern(self):
        self.begin()
        self.on_main(f"mkdir -p tests && echo a > {MATCHED}")
        for command, changed in ((f"echo b > {MATCHED}", False), (f"echo b > '{ODD}'", True), (f"rm '{ODD}'", True)):
            with self.subTest(command=command):
                base = self.begin(ODD)
                self.commit(command)
                if changed:
                    self.assert_changed(base, ODD)
                else:
                    self.assertEqual(self.problems(base), [])

    def test_the_newest_brief_commit_counts(self):
        base = self.begin()
        self.brief("second", TEST)
        self.assertEqual(self.problems(base), [])
        self.commit(f"printf {KEPT} > {TEST}")
        self.assert_changed(base, text="second")

    def test_after_a_sync(self):
        start = self.git("rev-parse", "main")
        for conflict in (False, True):
            for edited in (False, True):
                with self.subTest(conflict=conflict, edited=edited):
                    self.git("checkout", "-qB", "main", start)
                    self.begin()
                    self.commit("echo mine > a.txt")
                    if edited:
                        self.commit(EDITED)
                    base = self.on_main("mkdir -p tests && echo o > tests/test_other.py"
                                        + (" && echo theirs > a.txt" if conflict else ""))
                    self.sync(conflict, "echo both > a.txt")
                    if edited:
                        self.assert_changed(base)
                    else:
                        self.assertEqual(self.problems(base), [])

    def test_the_base_has_a_file_of_that_name(self):
        start = self.git("rev-parse", "main")
        same = f"mkdir -p tests && printf {KEPT} > {TEST}"
        other = f"mkdir -p tests && printf '{OTHER}' > {TEST}"
        for name, on_base, at_head, want in (
                ("fixed text", other, same, "base"), ("text of the base", other, other, "base"),
                ("both", other, f"{same} && printf '{OTHER}' >> {TEST}", "base"),
                ("fixed mode", f"{same} && chmod +x {TEST}", f"{same} && chmod -x {TEST}", "base"),
                ("mode of the base", f"{same} && chmod +x {TEST}", f"{same} && chmod +x {TEST}", "base"),
                ("the same", same, same, None), ("the same, edited", same, f"{same} && {EDITED}", "head")):
            with self.subTest(name=name):
                self.git("checkout", "-qB", "main", start)
                self.begin()
                base = self.on_main(on_base)
                self.sync(on_base != same, at_head)
                if want == "head":
                    self.assert_changed(base)
                elif want is None:
                    self.assertEqual(self.problems(base), [])
                else:
                    [problem] = self.problems(base)
                    for word in (TEST, base, "only one of the two can stay", "change nothing and return `question`"):
                        self.assertIn(word, problem)
                    self.assertNotIn("git show", problem)
                    self.assertNotIn("must", problem)

    def test_no_brief_commit_and_one_that_is_gone(self):
        base = self.begin()
        self.commit(EDITED)
        self.db.execute("UPDATE loop_commits SET role='green'")
        self.assertEqual(self.problems(base), [])
        self.db.execute("INSERT INTO loop_commits VALUES(1, 2, ?, 'brief')", ("1" * 40,))
        with self.assertRaises(core.Failed):
            self.problems(base)

    def test_a_loop_without_a_brief_commit_keeps_its_prompt(self):
        self.started()
        brief = "ROLE: implement\nEDIT: src/x.py\nFIXED TESTS: tests/test_old.py"
        self.sql("UPDATE tasks SET brief_text=?", brief)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.state_dir):
            c = schema.db()
            self.addCleanup(c.close)
            loop = c.execute("SELECT * FROM loops WHERE id=1").fetchone()
            cfg = store.loop_cfg(c, loop)
            text = launch.loop_prompt(c, store.loop_state(c, loop, cfg), cfg, "green", 9, None)
        self.assertIn(f"\n## BRIEF\n{brief}{TODAY}\n\n## CONTRACT\n", text)

    def test_green_gets_the_finding_and_restores_the_test(self):
        self.scenario("brief", [harness.brief_round({"may_change": ["src/x.py", "tests/"]})])
        self.scenario("contract", [{"out": harness.result(harness.FLOW_CONTRACT)}])
        self.scenario("green", [dict(harness.green(i), write={"src/x.py": f"x = {i}\n", TEST: text})
                                for i, text in ((1, WEAK), (2, harness.BRIEF_TEST))])
        self.scenario("review", [{"hang": True}])
        self.preflight()
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN"}})
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, '2026-01-01 10:00')", BODY, issues.digest(TITLE, BODY))
        self.start(1, "start")
        self.drive(stop_at=13)
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        first, second = (harness.read_file(os.path.join(self.udir(1, seq), "prompt.txt")) for seq in (10, 13))
        [(sha,)] = self.sql("SELECT sha FROM loop_commits WHERE role='brief'")
        finding = f"the fixed test {TEST} is not as the brief round committed it"
        self.assertNotIn(finding, first)
        self.assertIn(finding, second)
        self.assertIn(f"`git show {sha}:{TEST}`", second)
        added = first.split("\nTDD IS OFF in this loop", 1)[1].split("\n## CONTRACT\n", 1)[0]
        for words in ("under EDIT or CREATE, except the fixed tests named below.", f"they are fixed: `{TEST}`.",
                      "for no other test file", "no right solution can pass a fixed test", "contradicts REQUEST",
                      "change nothing and return `question`, not `blocked`"):
            self.assertIn(words, added)
        self.drive(stop_at=16)
        self.assertEqual(self.loop_row()[:2], ("review", "running"))
        self.assertEqual([u[2] for u in self.units()][3:9], ["briefcheck", "challenge", "collect", "wrong", "contract", "collect"])
        self.assertEqual([u[2] for u in self.units()][9:], ["green", "commit", "verify"] * 2 + ["review"])
        [(base,)], [(brief,)] = self.sql("SELECT base_sha FROM attempts"), self.sql("SELECT brief_text FROM tasks WHERE n=1")
        told = harness.read_file(os.path.join(self.udir(1, 16), "prompt.txt")).split("\n## BRIEF\n", 1)[1].split("\n## CONTRACT\n", 1)[0]
        for words in (brief.strip(), launch.NO_BRIEF["review"].replace("{base}", base), f"`git show {base}:<path>`",
                      "An existing test that is gone or checks less than before", "`blocks: true`"):
            self.assertIn(words, told)


if __name__ == "__main__":
    unittest.main()
