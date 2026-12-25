#!/usr/bin/env python3
"""Tests for cli/orkloop/brief/lint.py.
Run: python3 -I cli/tests/brief/test_lint.py -v"""
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.attempt import prepare
from orkloop.brief import impact, lint
from orkloop.guards import proof
from orkloop.state import core, schema


class Issue364BriefCheck(harness.ProofBase):
    def test_the_brief_carries_the_line(self):
        line = self.line("S-1", self.red_proof)
        wrong = ([], [f"- S-1 One PROOF: {self.red_proof}"], [self.line("S-1", "test -f src/t9.txt")],
                 ["CONTEXT: " + line], [line + " and more"])
        for lines in wrong:
            self.task(("S-1", self.red_proof), lines=lines)
            self.assertIn(f"the brief does not carry this line: {line}", self.check(code=1))
        self.task(("S-1", self.red_proof), lines=[line + "  \t"])
        self.check()

    def test_part_and_manual_need_the_line_and_run_nothing(self):
        for command in ("part", "manual"):
            self.task(("S-1", command), lines=[])
            self.assertIn(f"the brief does not carry this line: {self.line('S-1', command)}", self.check(code=1))
            self.task(("S-1", command))
            self.assertNotIn("PROOF S-1 on", self.check())
        self.assertEqual(self.red(), [])

    def test_a_proof_line_without_a_cover(self):
        extra = self.line("S-2", "true")
        message = f"the brief has a PROOF line that no --covers of the task matches: {extra}"
        self.task(("S-1", self.red_proof), lines=[self.line("S-1", self.red_proof), extra])
        self.assertIn(message, self.check(code=1))
        self.task(n=2, lines=[extra])
        self.assertIn(message, self.check(code=1, n=2))

    def test_only_approved_promises(self):
        self.task(("S-1", self.red_proof))
        self.ork("spec", "drop", "S-1", "--why", "r")
        self.assertIn("S-1: asks to drop; a task builds approved promises only", self.check(code=1))
        self.approve()
        self.assertIn("S-1: dropped; a task builds approved promises only", self.check(code=1))

    def test_the_row_of_a_failing_proof(self):
        self.task(("S-1", self.red_proof))
        out = self.check()
        self.assertIn(f"PROOF S-1 on {self.base()[:12]}: $ {self.red_proof} -> exit 1", out)
        self.assertEqual(self.red(), [(self.key("S-1", self.red_proof), 1, self.base())])

    def test_no_test_is_seen_failing_and_skipped_is_not(self):
        none = r"printf 'Ran 0 tests in 0.000s\n\nNO TESTS RAN\n'"
        self.task(("S-1", none))
        self.assertIn(f"PROOF S-1 on {self.base()[:12]}: $ {none} -> exit 0, no test ran", self.check())
        self.assertEqual(self.red()[-1], (self.key("S-1", none), 1, self.base()))
        skipped = r"printf 'Ran 1 test in 0.000s\n\nOK (skipped=1)\n'"
        self.task(("S-1", skipped))
        self.assertIn(f"the proof of S-1 has only skipped tests on the base {self.base()[:12]}", self.check(code=1))
        self.assertEqual(self.red()[-1], (self.key("S-1", skipped), 0, self.base()))

    def test_a_passing_proof(self):
        self.task(("S-1", "test -f a.txt"), accept="test -d src")
        out = self.check(code=1)
        self.assertIn("ACCEPT passes on the base", out)
        self.assertIn(f"the proof of S-1 passes on the base {self.base()[:12]} before any change", out)
        self.assertIn("$ test -f a.txt", out)
        self.assertEqual(self.red(), [(self.key("S-1", "test -f a.txt"), 0, self.base())])

    def test_every_run_has_its_own_worktree(self):
        covers = (("S-1", "test -f made"), ("S-2", "touch p2 && false"), ("S-3", "test -f p2"))
        self.task(*covers, accept="touch made && false")
        self.check()
        self.assertEqual([ok for _, ok, _ in self.red()], [1, 1, 1])

    def test_setup_runs_before_every_proof(self):
        self.ork("plan-set", "j", "--setup", "echo s > setup.txt")
        self.task(("S-1", "test ! -f setup.txt"), ("S-2", "! test -f setup.txt"), ("S-3", "test ! -e setup.txt"))
        self.check()
        self.assertEqual([ok for _, ok, _ in self.red()], [1, 1, 1])

    def test_failing_setup(self):
        self.ork("plan-set", "j", "--setup", "false")
        self.task(("S-1", self.red_proof))
        self.assertIn("SETUP failed", self.check(code=1))
        self.task(("S-2", self.red_proof), accept="", n=2)
        out = self.check(code=1, n=2)
        self.assertIn("the proof of S-2 did not run: SETUP failed", out)
        self.assertEqual(self.red(), [])

    def test_without_accept(self):
        self.task(("S-1", self.red_proof), accept="")
        self.check()
        self.assertEqual(self.red(), [(self.key("S-1", self.red_proof), 1, self.base())])

    def test_a_proof_that_cannot_start(self):
        self.task(("S-1", "no-such-command-364"))
        self.assertIn("warning: the proof of S-1 could not start (exit 127): check the command", self.check())
        self.assertEqual(self.red()[-1][1], 1)

    def test_go_test_needs_verbose_output(self):
        message = "go test without -v does not show skipped tests"
        for command in ("go test ./...", "go test -v -json ./...", "cd src && go -C . test ./..."):
            self.task(("S-1", command))
            self.assertIn(message, self.check(code=1), command)
        self.task(("S-1", "go test -v ./..."))
        self.assertNotIn(message, self.ork("brief-check", "j", "1"))

    def test_the_text_checks_of_accept(self):
        self.task(("S-1", "git log -1 --format=%B"))
        self.assertIn("the proof of S-1 reads commit or PR text", self.check(code=1))
        self.task(("S-1", "false && ork loops"))
        self.assertIn("warning: PROOF S-1 matches the round Bash deny", self.check())

    def test_warning_for_a_task_without_covers(self):
        message = "the task builds no promise, and "
        self.task()
        self.assertIn(message, self.check())
        self.task(("S-1", "part"), n=2)
        self.assertNotIn(message, self.check(n=2))
        self.q("UPDATE specs SET repo='/elsewhere'")
        self.assertNotIn(message, self.check())
        self.q("DELETE FROM specs")
        self.assertNotIn(message, self.check())

    def test_interface(self):
        self.task(("S-3", "make c"), ("S-2", "part"), ("S-4", "manual"), ("S-1", "make a"))
        c = self.connect()
        self.addCleanup(c.close)
        self.assertEqual(proof.proofs(c, "j", 1), [("S-3", "make c"), ("S-1", "make a")])
        self.assertEqual(proof.key("S-3", "make c"), self.key("S-3", "make c"))
        promise = c.execute("SELECT * FROM promises WHERE id='S-2'").fetchone()
        self.assertEqual(proof.line_of(promise, "part"), "- S-2 two PROOF: part")
        missing = [self.line(pid, command) for pid, command in
                   (("S-3", "make c"), ("S-2", "part"), ("S-4", "manual"), ("S-1", "make a"))]
        self.assertEqual(proof.problems(c, "j", 1, None),
                         [f"the brief does not carry this line: {line}" for line in missing])
        self.assertEqual(len(proof.unseen(c, "j", 1)), 2)


class BriefCheck(harness.Base):
    def add(self, brief, accept="test -f src/t1.txt", uses=""):
        path = os.path.join(self.d, "b.md")
        with open(path, "w") as f:
            f.write(brief)
        self.ork("task-add", "j", "1", "--title", "t", "--accept", accept, "--brief", path, "--uses", uses)

    def test_accept_that_passes_on_base_proves_nothing(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: none\nACCEPT: x\n", accept="test -f a.txt")
        self.assertIn("ACCEPT passes on the base", self.ork("brief-check", "j", "1", code=1))

    def test_fields_paths_decisions_and_attribution(self):
        self.ork("decide", "j", "keep it small")
        self.add("ROLE: implement\nEDIT: src/gone.txt\nCREATE: a.txt\nACCEPT: x\nEnd commits with Co-Authored-By: x\n",
                 uses="D1,D7")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("no TASK: line", out)
        self.assertIn("EDIT src/gone.txt does not exist", out)
        self.assertIn("--uses D7: no such decision", out)
        self.assertIn("attribution line", out)
        self.assertIn("CREATE a.txt already exists", out)
        self.assertIn("does not carry it", out)

    def test_test_file_beside_edit_is_a_warning(self):
        with open(os.path.join(self.repo, "src", "m_test.txt"), "w") as f:
            f.write("t\n")
        harness.run("git", "-C", self.repo, "add", "."); harness.run("git", "-C", self.repo, "commit", "-qm", "test file")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: src/m_test.txt sits beside EDIT src/m.txt", out)
        self.assertIn("BRIEF OK", out)


class Issue118AcceptRepeatsSuite(BriefCheck):
    SUITE = "printf '%s\\n' tests/test_a.py tests/test_b*.py | xargs -n 1 python3 -I"
    HEAD = "test -f src/t1.txt && "
    BRIEF = "ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n"
    TAIL = "; keep only the new test class in ACCEPT"

    def check(self, accept, suite=None, code=0):
        self.ork("plan-set", "j", "--suite", self.SUITE if suite is None else suite)
        self.add(self.BRIEF, accept=accept)
        return self.ork("brief-check", "j", "1", code=code)

    def warning(self, out):
        lines = [x for x in out.splitlines() if x.startswith("warning: ACCEPT repeats the SUITE:")]
        self.assertEqual(len(lines), 1, out)
        self.assertTrue(lines[0].endswith(self.TAIL), lines[0])
        return lines[0]

    def ok(self, out):
        self.assertIn("BRIEF OK", out)
        self.assertNotIn("BRIEF CHECK FAILED", out)
        self.assertIn("BEFORE on ", out)

    def test_verbatim_suite_warns(self):
        out = self.check(self.HEAD + self.SUITE)
        self.assertIn(self.SUITE, self.warning(out))
        self.ok(out)

    def test_glob_warns_and_names_the_glob_without_the_separator(self):
        out = self.check(self.HEAD + 'for f in tests/test_b*.py; do python3 -I "$f"; done')
        line = self.warning(out)
        self.assertIn("tests/test_b*.py", line)
        self.assertNotIn("tests/test_b*.py;", line)
        self.ok(out)

    def test_whole_suite_file_warns(self):
        out = self.check(self.HEAD + "python3 -I tests/test_a.py -v")
        self.assertIn("tests/test_a.py", self.warning(out))
        self.ok(out)

    def test_file_matching_a_suite_glob_warns(self):
        out = self.check(self.HEAD + "python3 -I tests/test_b2.py")
        self.assertIn("tests/test_b2.py", self.warning(out))
        self.ok(out)

    def test_single_class_does_not_warn(self):
        out = self.check(self.HEAD + "python3 -I tests/test_a.py SomeClass")
        self.assertNotIn("ACCEPT repeats the SUITE", out)
        self.ok(out)

    def test_real_suite_and_single_class_accepts_do_not_warn(self):
        suite = ("printf '%s\\n' tests/test_ork.py tests/test_version.py tests/test_loop*.py "
                 "| xargs -P 6 -n 1 python3 -I")
        for accept in ("python3 -I tests/test_loop.py Issue113PartialLogLine",
                       "python3 -I tests/test_loop_post.py A && python3 -I tests/test_loop_sandbox.py B"):
            self.assertNotIn("ACCEPT repeats the SUITE", self.check(self.HEAD + accept, suite=suite))

    def test_command_boundaries_not_substring(self):
        self.assertNotIn("ACCEPT repeats the SUITE", self.check(self.HEAD + "make test-foo", suite="make test"))
        self.assertIn("`make test`", self.warning(self.check(self.HEAD + "make test", suite="make test")))

    def test_file_after_or_is_split_and_reported_once(self):
        out = self.check("test -f src/t1.txt || python3 -I tests/test_a.py")
        self.assertIn("tests/test_a.py", self.warning(out))
        self.ok(out)
        out = self.check(self.HEAD + "python3 -I tests/test_a.py && python3 -I tests/test_a.py -v")
        self.assertEqual(self.warning(out).count("tests/test_a.py"), 1)
        self.ok(out)

    def test_empty_suite_and_unbalanced_quote_never_crash(self):
        out = self.check(self.HEAD + "python3 -I tests/test_a.py", suite="")
        self.assertNotIn("ACCEPT repeats the SUITE", out)
        self.ok(out)
        out = self.check(self.HEAD + 'echo "oops')
        self.assertNotIn("Traceback", out)
        self.assertTrue(out.strip().splitlines()[-1].startswith(("BRIEF OK", "BRIEF CHECK FAILED")), out)


class Issue190ProtectedEdit(BriefCheck):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, ".github", "workflows"))
        with open(os.path.join(self.repo, ".github", "workflows", "t.yml"), "w") as f:
            f.write("on: push\n")
        harness.run("git", "-C", self.repo, "add", "."); harness.run("git", "-C", self.repo, "commit", "-qm", "workflow")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")

    ALLOW = "ALLOW-PROTECTED: a person makes this change\n"

    def test_allowed_protected_edit_warns_and_the_brief_passes(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt, .github/workflows/t.yml\nCREATE: src/t1.txt\n"
                 + self.ALLOW + "ACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**)", out)
        self.assertIn(": a loop round cannot edit it; allowed by ALLOW-PROTECTED: a person makes this change", out)
        self.assertIn("BRIEF OK", out)
        self.assertNotIn("EDIT src/m.txt matches loop.protected_globs", out)

    def test_protected_create_fails(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: CLAUDE.md\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("- CREATE CLAUDE.md matches loop.protected_globs (CLAUDE.md)", out)
        self.assertIn("BRIEF CHECK FAILED", out)

    def test_unprotected_paths_do_not_warn(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.assertNotIn("matches loop.protected_globs", self.ork("brief-check", "j", "1"))

    def test_task_override_replaces_the_defaults(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.ork("plan-set", "j", "--loop", "loop.protected_globs=src/**")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("- EDIT src/m.txt matches loop.protected_globs (src/**)", out)
        self.assertIn("- CREATE src/t1.txt matches loop.protected_globs (src/**)", out)

    def test_globby_edit_warns_for_each_matching_base_file(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: .github/**\nCREATE: src/t1.txt\n" + self.ALLOW + "ACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**)", out)


class Issue240BriefCheckImpact(BriefCheck):
    def setUp(self):
        super().setUp()
        files = {
            "src/timer.py": "DEFAULT_WAIT = 30 * 60\n\n\ndef wait_for(seconds):\n    return seconds\n",
            "tests/test_timer.py": "import unittest\nfrom src.timer import wait_for\n\n\n"
                                   "class T(unittest.TestCase):\n    def test_a(self):\n"
                                   "        self.assertEqual(wait_for(1), 30 * 60 + 60)\n"
                                   "        self.assertIn(\"kind='merge-wait'\", self.id())\n",
            "tests/test_other.py": "X = 29 * 60\nY = \"merge-waiting\"\nZ = {\"kind\": \"merge\"}\n",
        }
        for name, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(self.repo, *name.split("/"))), exist_ok=True)
            with open(os.path.join(self.repo, *name.split("/")), "w") as f:
                f.write(text)
        harness.run("git", "-C", self.repo, "add", "."); harness.run("git", "-C", self.repo, "commit", "-qm", "timer")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")

    def pinned(self, out):
        return [x for x in out.splitlines() if x.startswith("warning: pinned: ")]

    def test_pinned_findings_are_warnings_and_the_brief_passes(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/timer.py\nCHANGES: `1860`, merge-wait\n"
                 "CREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.pinned(out), [
            "warning: pinned: tests/test_timer.py:2 (name wait_for from src/timer.py)",
            "warning: pinned: tests/test_timer.py:7 (value 1860: 30 * 60 + 60)",
            "warning: pinned: tests/test_timer.py:8 (kind merge-wait)"])
        self.assertNotIn("test_other.py", out)
        self.assertIn("BEFORE on ", out)
        self.assertIn("BRIEF OK", out)

    def test_every_changes_line_counts(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCHANGES: 1800\nCREATE: src/t1.txt\nACCEPT: x\n"
                 "CHANGES: `merge-wait`\n")
        self.assertEqual(self.pinned(self.ork("brief-check", "j", "1")), [
            "warning: pinned: tests/test_timer.py:7 (value 1800: 30 * 60)",
            "warning: pinned: tests/test_timer.py:8 (kind merge-wait)"])

    def in_scope(self, edit):
        self.add(f"ROLE: implement\nTASK: x\nEDIT: {edit}\nCHANGES: 1860, merge-wait\n"
                 "CREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.pinned(out), [])
        self.assertIn("BRIEF OK", out)

    def test_literal_test_file_in_scope_is_not_reported(self):
        self.in_scope("src/timer.py, tests/test_timer.py")

    def test_globbed_test_files_in_scope_are_not_reported(self):
        self.in_scope("src/timer.py, tests/*.py")

    def test_nothing_to_scan_prints_no_pinned_line(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertNotIn("pinned:", out)
        self.assertIn("BRIEF OK", out)
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCHANGES: none\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertNotIn("pinned:", out)
        self.assertIn("BRIEF OK", out)

    def test_findings_print_when_the_brief_fails(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/timer.py, src/gone.txt\nCHANGES: merge-wait\n"
                 "CREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("EDIT src/gone.txt does not exist", out)
        self.assertIn("warning: pinned: tests/test_timer.py:8 (kind merge-wait)", out)

    def test_findings_print_when_accept_passes_on_the_base(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/timer.py\nCHANGES: merge-wait\nCREATE: src/t1.txt\n"
                 "ACCEPT: x\n", accept="test -f a.txt")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("ACCEPT passes on the base", out)
        self.assertIn("warning: pinned: tests/test_timer.py:2 (name wait_for from src/timer.py)", out)

    def test_scan_reads_the_base_not_the_checkout(self):
        with open(os.path.join(self.repo, "tests", "test_local.py"), "w") as f:
            f.write("Z = 1860\n")
        harness.run("git", "-C", self.repo, "add", "."); harness.run("git", "-C", self.repo, "commit", "-qm", "local")
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCHANGES: 1860\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: pinned: tests/test_timer.py:7 (value 1860: 30 * 60 + 60)", out)
        self.assertNotIn("test_local.py", out)

    def test_brief_changes_parser(self):
        sys.path.insert(0, os.path.dirname(harness.ORK))
        text = ("TASK: x\nCHANGES: `1800`, merge-wait ,, loop.step_timeout_m\nEDIT: a\nCHANGES: none\n"
                "CHANGES:wait_for\n  CHANGES: indented\nNOTE CHANGES: x\nCHANGES: ` `\n")
        self.assertEqual(impact.brief_changes(text), ["1800", "merge-wait", "loop.step_timeout_m", "wait_for"])
        self.assertEqual(impact.brief_changes("TASK: x\n"), [])


class Issue241BriefContradiction(BriefCheck):
    PROBLEM = ": a loop round cannot edit it; do this change outside the loop, drop it, or add a line ALLOW-PROTECTED: <reason>"
    DENY_TAIL = (": green cannot run it in a round (ork's verify step runs it outside the round); "
                 "give green a command it can run under PITFALLS")
    W1_SUITE = "printf '%s\\n' tests/test_ork.py tests/test_version.py tests/test_loop*.py | xargs -P 6 -n 1 python3 -I"
    RULES = ["Bash(*/ork.py*)", "Bash(ork.py*)", "Bash(* ork.py*)", "Bash(ork:*)", "Bash(* ork *)"]

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, ".github", "workflows"))
        with open(os.path.join(self.repo, ".github", "workflows", "t.yml"), "w") as f:
            f.write("on: push\n")
        harness.run("git", "-C", self.repo, "add", "."); harness.run("git", "-C", self.repo, "commit", "-qm", "workflow")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")

    def deny_lines(self, out):
        return [x for x in out.splitlines() if "matches the round Bash deny" in x]

    def test_protected_paths_without_an_allow_line_fail(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt, .github/workflows/t.yml\nCREATE: CLAUDE.md\n"
                 "ACCEPT: x\n")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("BRIEF CHECK FAILED", out)
        self.assertIn("- EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**)" + self.PROBLEM, out)
        self.assertIn("- CREATE CLAUDE.md matches loop.protected_globs (CLAUDE.md)" + self.PROBLEM, out)
        self.assertNotIn("warning: EDIT .github/workflows/t.yml", out)
        self.assertNotIn("src/m.txt matches loop.protected_globs", out)
        self.assertNotIn("BEFORE on ", out)

    def test_allow_line_turns_the_problem_into_a_warning(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt, .github/workflows/t.yml\nCREATE: src/t1.txt\n"
                 "ALLOW-PROTECTED: a person edits the workflow by hand\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**): "
                      "a loop round cannot edit it; allowed by ALLOW-PROTECTED: a person edits the workflow by hand",
                      out)
        self.assertIn("BEFORE on ", out)
        self.assertIn("BRIEF OK", out)
        self.assertNotIn("BRIEF CHECK FAILED", out)

    def test_only_a_column_zero_line_with_a_reason_counts(self):
        for line in ("ALLOW-PROTECTED:", "ALLOW-PROTECTED:   ", "  ALLOW-PROTECTED: x", "NOTE ALLOW-PROTECTED: x"):
            with self.subTest(line=line):
                self.add(f"ROLE: implement\nTASK: x\nEDIT: .github/workflows/t.yml\n{line}\nACCEPT: x\n")
                out = self.ork("brief-check", "j", "1", code=1)
                self.assertIn("- EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**)"
                              + self.PROBLEM, out)

    def test_accept_matching_the_round_deny_warns_and_still_runs(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n",
                 accept="python3 -I scripts/ork.py x")
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.deny_lines(out), ["warning: ACCEPT matches the round Bash deny "
                                                "Bash(python3 -I scripts/ork.py*)" + self.DENY_TAIL])
        self.assertIn("BEFORE on ", out)
        self.assertIn("BRIEF OK", out)

    def test_suite_matching_the_round_deny_warns(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.ork("plan-set", "j", "--suite", "test -f a.txt && ork loops")
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.deny_lines(out), ["warning: SUITE matches the round Bash deny Bash(ork:*)"
                                                + self.DENY_TAIL])
        self.assertIn("BRIEF OK", out)

    def test_test_ork_accept_and_the_real_suite_do_not_warn(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n",
                 accept="python3 -I tests/test_ork.py Issue286FixesLine")
        self.ork("plan-set", "j", "--suite", self.W1_SUITE)
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.deny_lines(out), [])
        self.assertNotIn("commit or PR text", out)
        self.assertIn("BEFORE on ", out)
        self.assertIn("BRIEF OK", out)

    def test_deny_hits(self):
        one = ["Bash(*/ork.py*)"]
        cases = [("python3 scripts/ork.py loops", one), ("python3 -I scripts/ork.py loop show L1", one),
                 ("./scripts/ork.py loops", one), ("/abs/path/scripts/ork.py loops", one),
                 ("python3 ork.py loops", ["Bash(* ork.py*)"]), ("ork loops", ["Bash(ork:*)"]),
                 ("test -f a.txt && ork", ["Bash(ork:*)"]),
                 ("python3 -I tests/test_ork.py X && ork loops", ["Bash(ork:*)", "Bash(* ork *)"]),
                 ("python3 -I tests/test_ork.py", []), ("python3 -I tests/test_ork.py NoComments", []),
                 ("python3 foo_ork.py", []), ("git log --oneline", []), (self.W1_SUITE, []), ("", [])]
        for cmd, want in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(lint.deny_hits(cmd, self.RULES), want)
        self.assertEqual(lint.deny_hits(None, self.RULES), [])

    def test_accept_reading_commit_or_pr_text_fails(self):
        for accept in ("git log -1 --format=%B | grep -q 'Fixes #1'", "gh pr view 1 --json body",
                       "test -f src/t1.txt && git -C . show -s --pretty=%s HEAD",
                       "git log --grep 'Fixes #1' --oneline"):
            with self.subTest(accept=accept):
                self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n", accept=accept)
                out = self.ork("brief-check", "j", "1", code=1)
                self.assertIn("- ACCEPT reads commit or PR text (`", out)
                self.assertNotIn("BEFORE on ", out)

    def test_land_text_part(self):
        cases = [("git log -1 --format=%B | grep -q 'Fixes #1'", "git log -1 --format=%B"),
                 ("gh pr view 1 --json body", "gh pr view 1 --json body"),
                 ("test -f a && /usr/bin/git -C x show -s --pretty=%s HEAD", "/usr/bin/git -C x show -s --pretty=%s HEAD"),
                 ("git log --grep 'Fixes #1' --oneline", "git log --grep 'Fixes #1' --oneline"),
                 ("git shortlog --format=%s HEAD~1..", "git shortlog --format=%s HEAD~1.."),
                 ("python3 -I tests/test_ork.py Issue286FixesLine", None), ("git rev-list --count HEAD", None),
                 ("git show HEAD:src/m.txt", None), ("git diff --name-only HEAD~1 | grep -q src/t1.txt", None),
                 ("grep -q 'gh pr view' notes.txt", None), ("echo 'oops", None), ("", None)]
        for cmd, want in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(lint.land_text_part(cmd), want)


class Issue608Names(BriefCheck):
    def commit_names(self, *names):
        for name in names:
            path = os.path.join(os.fsencode(self.repo), os.fsencode(name))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("t\n")
        harness.run("git", "-C", self.repo, "add", "."); harness.run("git", "-C", self.repo, "commit", "-qm", "names")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")

    def test_names_that_git_quotes_or_that_hold_a_space_pass(self):
        self.commit_names("ü.txt", "ü/x.txt", "a b.txt", b"\xff.txt")
        self.add("ROLE: implement\nTASK: x\nEDIT: ü.txt, ü/x.txt, a b.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("BRIEF OK", out)
        self.assertNotIn("does not exist", out)

    def test_a_missing_non_ascii_name_is_still_refused(self):
        self.commit_names("ü.txt")
        self.add("ROLE: implement\nTASK: x\nEDIT: ü.txt, ö.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("EDIT ö.txt does not exist", out)
        self.assertNotIn("EDIT ü.txt does not exist", out)


class Issue450AllowLine(BriefCheck):
    def test_an_unknown_id_is_a_problem(self):
        brief = "ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nALLOW: {} src/m.txt\nACCEPT: x\n"
        self.add(brief.format("unittest-skip"))
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("- `ALLOW: unittest-skip src/m.txt` allows nothing: write `ALLOW: <id> <path>` with one path "
                      "a line; the ids are TW1, TW2, TW3, TW4, TW5, TW6, TW7, skip, suppression", out)
        self.add(brief.format("skip"))
        self.assertIn("BRIEF OK", self.ork("brief-check", "j", "1"))


class Issue432BriefCheck(harness.Issue365Base):
    """T1 has built S-1 and S-2; the proofs of both name src/t1.txt."""
    ONE, TWO = "test -f src/t1.txt", "cat ./src/t1.txt"

    def setUp(self):
        super().setUp()
        self.approved(("S-1", self.ONE), ("S-2", self.TWO))
        self.ork("land", self.aid)

    def warned(self, edit, *covers, create="none"):
        """The lines of brief-check for T2 with this EDIT that speak of built promises."""
        with open(self.brief, "w") as f:
            f.write(f"ROLE: implement\nTASK: add a file\nEDIT: {edit}\nCREATE: {create}\nACCEPT: see task\n")
        self.tracked(*covers, n=2)
        return [line for line in self.check(n=2).splitlines() if "(built)" in line or "built promises" in line]

    def test_the_warning(self):
        both = (f"EDIT src/t1.txt: the proof of S-1 (built) runs {self.ONE}; the proof of S-2 (built) runs {self.TWO}; "
                "keep those tests under the same names")
        for edit in ("src/t1.txt", "src/*", "src/", "a.txt, src/t1.txt"):
            with self.subTest(edit=edit):
                [line] = self.warned(edit)
                self.assertIn(both, line)
        self.assertEqual(self.warned("a.txt"), [])
        self.assertEqual(self.warned("a.txt", create="src/t1.txt"), [])

    def test_a_proof_that_goes_through_a_link(self):
        os.symlink("src", os.path.join(self.repo, "old"))
        self.commit_main("a.txt", "y\n")
        through = "test -f old/t1.txt"
        self.q("UPDATE task_promises SET proof=? WHERE n=1 AND promise='S-1'", through)
        self.q("UPDATE checks SET key=? WHERE key=?", self.key("S-1", through), self.key("S-1", self.ONE))
        [line] = self.warned("src/t1.txt")
        self.assertIn(f"the proof of S-1 (built) runs {through}", line)

    def test_own_open_and_many(self):
        [line] = self.warned("src/*", ("S-1", "test -f src/t2.txt"))
        self.assertNotIn("S-1", line)
        names = [f"src/n{i}.txt" for i in range(7)]
        for name in names:
            self.commit_main(name)
        self.q("UPDATE task_promises SET proof='true' WHERE n=1 AND promise='S-1'")
        self.q("UPDATE checks SET key=? WHERE key=?", self.key("S-1", "true"), self.key("S-1", self.ONE))
        many = "cat " + " ".join(names)
        self.q("UPDATE task_promises SET proof=? WHERE n=1 AND promise='S-2'", many)
        self.q("DELETE FROM task_promises WHERE n=2")
        self.assertEqual(self.warned("src/*"), [])
        self.q("UPDATE checks SET key=? WHERE key=?", self.key("S-2", many), self.key("S-2", self.TWO))
        lines = self.warned("src/*")
        self.assertEqual(len(lines), 6)
        for name, line in zip(names[:5], lines):
            self.assertIn(f"EDIT {name}: the proof of S-2 (built) runs {many}; keep", line)
        self.assertIn("2 more EDIT files are named by proofs of built promises", lines[5])

    def test_a_stopped_proof_was_seen_failing(self):
        self.tracked(("S-3", "sleep 600"), n=2)
        limits = []

        def stopped(cmd, cwd, limit):
            limits.append(limit)
            raise core.Failed("the proof ran longer than 10 minutes and was stopped")
        out = io.StringIO()
        with (mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(core, "STATE", self.env["ORK_STATE"]),
              mock.patch.object(core, "BRIEFS", self.env["ORK_BRIEFS"]), mock.patch.object(prepare, "sh_limited", stopped),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(out)):
            self.assertEqual(cli.main(["brief-check", "j", "2"]), 0, out.getvalue())
        self.assertEqual(limits, [600])
        self.assertIn(f"PROOF S-3 on {self.base()[:12]}: $ sleep 600 -> the proof ran longer than 10 minutes", out.getvalue())
        self.assertEqual(self.q("SELECT ok, detail FROM checks WHERE n=2 AND kind='proof-red'"), [(1, self.base())])


class TextProblems(unittest.TestCase):
    """The rules that need only the text of a brief, called in process."""
    GOOD = "ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/new.txt\nACCEPT: x\n"
    TREE = {"src/m.txt", "ci/run.txt", "lib/deep/a.py"}
    ARGS = {"role": "implement", "title": "t", "accept": "test -f src/new.txt", "suite": "",
            "step_path": "/usr/bin:/bin", "protected": ["ci/**"], "tree": TREE, "where": "origin/main 0123456789ab"}

    def call(self, text=GOOD, **args):
        return lint.text_problems(text, **{**self.ARGS, **args})

    def edit(self, entries):
        return self.GOOD.replace("EDIT: src/m.txt", f"EDIT: {entries}")

    def table(self):
        """(text, changed arguments, "problems" or "warnings", a part of the one message)"""
        good = self.GOOD
        guarded = self.edit("ci/run.txt")
        return [
            (good.replace("TASK: x\n", ""), {}, "problems", "the brief has no TASK: line"),
            (good + "Co-Authored-By: x\n", {}, "problems", "the brief asks for an attribution line"),
            (good + "ALLOW: nothing src/m.txt\n", {}, "problems", "`ALLOW: nothing src/m.txt` allows nothing"),
            (self.edit("src/gone.txt"), {}, "problems", "EDIT src/gone.txt does not exist on origin/main 0123456789ab"),
            (guarded, {}, "problems", "EDIT ci/run.txt matches loop.protected_globs (ci/**)"),
            (good.replace("src/new.txt", "ci/new.txt"), {}, "problems",
             "CREATE ci/new.txt matches loop.protected_globs (ci/**)"),
            (good, {"accept": "git log -1 --format=%B"}, "problems", "ACCEPT reads commit or PR text"),
            (good + "- NOT IN THIS TASK: y\n", {}, "problems", "limits nothing"),
            (good + "NOT IN THIS TASK: y\n  and z\n", {}, "problems", "`and z` is lost"),
            (good + "NOT IN THIS TASK: y\n", {"title": "#5: t"}, "problems", "the title closes #5"),
            (guarded + "ALLOW-PROTECTED: needed\n", {}, "warnings", "; allowed by ALLOW-PROTECTED: needed"),
            (self.edit("src/*.none"), {}, "warnings", "EDIT src/*.none matches nothing on the base"),
            (good.replace("src/new.txt", "src/m.txt"), {}, "warnings", "CREATE src/m.txt already exists on the base"),
            (good, {"tree": self.TREE | {"src/m_test.txt"}}, "warnings",
             "src/m_test.txt sits beside EDIT src/m.txt and is out of scope"),
            (good, {"accept": "make check", "suite": "make check"}, "warnings", "ACCEPT repeats the SUITE"),
            (good, {"accept": "true; ork loops"}, "warnings", "ACCEPT matches the round Bash deny"),
            (good, {"suite": "true; ork loops"}, "warnings", "SUITE matches the round Bash deny"),
            (good, {"accept": "no-such-program-u6"}, "warnings", "a loop does not find no-such-program-u6"),
            (good, {"suite": "no-such-program-u6"}, "warnings", "a program of SUITE"),
        ]

    def check_table(self):
        self.assertEqual(self.call(), ([], []))
        for text, args, kind, message in self.table():
            with self.subTest(message=message):
                found = dict(zip(("problems", "warnings"), self.call(text, **args)))
                [line] = found.pop(kind)
                self.assertIn(message, line)
                self.assertEqual(list(found.values()), [[]])

    def test_each_rule(self):
        self.check_table()

    def test_needs_no_database_and_no_process(self):
        refuse = AssertionError("not allowed here")
        with mock.patch.object(schema, "db", side_effect=refuse), \
                mock.patch.object(subprocess, "Popen", side_effect=refuse):
            self.check_table()

    def test_without_a_repository_no_path_rule_applies(self):
        text = self.edit("src/gone.txt, ci/run.txt, src/*.none").replace("TASK: x\n", "")
        self.assertEqual(self.call(text, tree=None, where=""), (["the brief has no TASK: line"], []))

    def test_a_folder_with_only_deeper_files_exists(self):
        for folder in ("lib/", "lib", "lib/deep/"):
            with self.subTest(folder=folder):
                self.assertEqual(self.call(self.edit(folder), tree={"lib/deep/a.py"}), ([], []))
        for folder in ("li/", "lib/de/", "other/"):
            with self.subTest(folder=folder):
                [line], warnings = self.call(self.edit(folder), tree={"lib/deep/a.py"})
                self.assertIn(f"EDIT {folder} does not exist", line)
                self.assertEqual(warnings, [])

    def test_a_step_module_can_import_lint(self):
        with tempfile.TemporaryDirectory() as d:
            package = os.path.dirname(os.path.dirname(os.path.abspath(lint.__file__)))
            shutil.copytree(package, os.path.join(d, "orkloop"), ignore=shutil.ignore_patterns("__pycache__"))
            step = os.path.join(d, "orkloop", "step", "verify.py")
            with open(step) as f:
                source = f.read()
            with open(step, "w") as f:
                f.write("from ..brief import lint\n" + source)
            code = f"import sys; sys.path.insert(0, {d!r}); import orkloop.guards.proof, orkloop.step.verify"
            done = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
