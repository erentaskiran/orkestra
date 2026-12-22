#!/usr/bin/env python3
"""Tests for the proofs of covered promises (#364): how a proof run is read, brief-check and the loop gate.
Run: python3 -I tests/test_loop_proof.py"""
import hashlib, os, re, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ork import run
from test_loop_spec import SpecBase

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from orkloop import proof

CARGO_EMPTY = "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; {} filtered out; finished in 0.00s"

OUTPUTS = {
    "skipped": [
        "Ran 1 test in 0.000s\n\nOK (skipped=1)",
        "Ran 1 test in 0.000s\n\nOK (expected failures=1)",
        "Ran 0 tests in 0.000s\n\nOK (skipped=1)",
        "Ran 1 test in 0.000s\n\nOK (skipped=3)",
        "======= 1 skipped, 4 deselected in 0.01s =======",
        "======= 4 deselected, 1 xfailed in 0.01s =======",
        "test result: ok. 0 passed; 0 failed; 1 ignored; 0 measured; 1 filtered out; finished in 0.00s",
        "=== RUN   TestS\n--- SKIP: TestS (0.00s)\nPASS\nok  \tx\t0.001s",
    ],
    "no test": [
        "Ran 0 tests in 0.000s\n\nNO TESTS RAN",
        "===== 5 deselected in 0.01s =====",
        "===== no tests ran in 0.01s =====",
        "running 0 tests\n\n" + CARGO_EMPTY.format(2),
        "warning: target filter `bins` specified, but no targets matched; this is a no-op",
        "testing: warning: no tests to run\nPASS\nok  \tx\t0.001s",
        "ok  \tx\t0.001s [no tests to run]",
        "?   \tx/n\t[no test files]",
        "=== RUN   TestSub\n--- PASS: TestSub (0.00s)\ntesting: warning: no tests to run\nPASS\n"
        "ok  \ty\t0.001s [no tests to run]",
        "ok  \tx\t0.001s",
    ],
    "passed": [
        "Ran 2 tests in 0.000s\n\nOK (skipped=1)",
        "=== 1 passed, 1 skipped, 3 deselected in 0.01s ===",
        "1 passed, 3 subtests passed in 0.01s",
        "=== RUN   TestP\n=== RUN   TestP/sub\n--- PASS: TestP (0.00s)\n    --- SKIP: TestP/sub (0.00s)\nPASS\n"
        "ok  \tx\t(cached)",
        "=== RUN   TestNN\nhello--- PASS: TestNN (0.00s)\nPASS\nok  \ty\t0.001s",
        CARGO_EMPTY.format(0) + "\ntest result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; "
        "finished in 0.00s",
    ],
    "failed": [
        "Ran 1 test in 0.000s\n\nFAILED (failures=1)",
        "=== 1 failed, 1 passed in 0.02s ===",
        "test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s",
        "--- FAIL: TestBad (0.00s)\nFAIL\nFAIL\ty\t0.002s\nFAIL",
    ],
}


def coloured(text):
    text = re.sub(r"(\d+ [a-z]+)", "\x1b[1m\\1\x1b[0m", text)
    return "\n".join(f"\x1b[32m{line}\x1b[0m" if line else line for line in text.split("\n"))


class Issue364Passed(unittest.TestCase):
    def test_quoted_outputs(self):
        forms = (str, coloured, lambda x: x.replace("\n", "\r\n"), lambda x: "built 3 files\n" + x)
        for group, outputs in OUTPUTS.items():
            for output in outputs:
                for form in forms:
                    text = form(output)
                    self.assertEqual(proof.result(0, text), group, repr(text))
                    self.assertIs(proof.passed(0, text), group == "passed", repr(text))

    def test_exit_code_alone(self):
        for output in ("", None, "built 3 files"):
            self.assertEqual(proof.result(0, output), "passed", repr(output))
        for output in ("", None, "built 3 files", *(x for group in OUTPUTS.values() for x in group)):
            self.assertEqual(proof.result(1, output), "failed", repr(output))
            self.assertFalse(proof.passed(1, output))


class ProofBase(SpecBase):
    landing = "local"
    red_proof = "test -f src/t1.txt"

    def setUp(self):
        super().setUp()
        self.new()
        self.add("S", "one", "two", "three", "four")
        self.approve()

    def line(self, pid, command):
        return f"- {pid} {self.row(pid)['text']} PROOF: {command}"

    def task(self, *covers, lines=None, accept="test -f src/t1.txt", n=1, brief=True):
        if lines is None:
            lines = [self.line(pid, command) for pid, command in covers]
        args = ["task-add", "j", str(n), "--title", f"task {n}", "--accept", accept]
        if brief:
            path = os.path.join(self.d, "proof-brief.md")
            with open(self.brief) as f:
                text = f.read()
            with open(path, "w") as f:
                f.write(text + "".join(line + "\n" for line in lines))
            args += ["--brief", path]
        for pid, command in covers:
            args += ["--covers", f"{pid}={command}"]
        self.ork(*args)

    def check(self, code=0, n=1):
        return self.ork("brief-check", "j", str(n), code=code)

    def red(self):
        return self.q("SELECT key, ok, detail FROM checks WHERE kind='proof-red' ORDER BY rowid")

    def key(self, pid, command):
        return f"{pid} {hashlib.sha256(command.encode()).hexdigest()[:16]}"

    def base(self):
        return run("git", "-C", self.repo, "rev-parse", "main")


class Issue364BriefCheck(ProofBase):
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


class Issue364Gate(ProofBase):
    unseen = "the proof of S-1 was not seen failing on the base: run ork brief-check j 1"

    def refused(self, message, n=1):
        for verb in ("enqueue", "start"):
            self.assertIn(message, self.ork("loop", verb, "j", str(n), code=3))
        self.assertEqual(self.q("SELECT * FROM loops"), [])

    def checked(self):
        self.task(("S-1", self.red_proof))
        self.check()

    def add_row(self, ok, key=None):
        self.q("INSERT INTO checks VALUES('j',1,'proof-red',?,?,?,'2026-01-01 00:00')",
               key or self.key("S-1", self.red_proof), ok, self.base())

    def test_covers_without_a_brief(self):
        self.task(("S-1", self.red_proof), brief=False)
        self.refused(f"the brief does not carry this line: {self.line('S-1', self.red_proof)}")

    def test_proof_changed_after_the_brief(self):
        self.checked()
        self.ork("task-add", "j", "1", "--title", "task 1", "--accept", "test -f src/t1.txt", "--covers",
                 "S-1=test -f src/t9.txt")
        self.refused(f"the brief does not carry this line: {self.line('S-1', 'test -f src/t9.txt')}")

    def test_drop_request_after_the_check(self):
        self.checked()
        self.ork("spec", "drop", "S-1", "--why", "r")
        self.refused("S-1: asks to drop")

    def test_no_row(self):
        self.checked()
        self.q("DELETE FROM checks WHERE kind='proof-red'")
        self.refused(self.unseen)

    def test_newest_row_not_ok(self):
        self.checked()
        self.add_row(0)
        self.refused(self.unseen)

    def test_row_of_another_proof(self):
        self.checked()
        self.q("UPDATE checks SET key=? WHERE kind='proof-red'", self.key("S-1", "other"))
        self.refused(self.unseen)

    def test_enters_after_a_brief_check(self):
        self.checked()
        self.ork("loop", "enqueue", "j", "1")
        self.assertEqual(len(self.q("SELECT * FROM loops")), 1)

    def test_a_newer_ok_row_counts(self):
        self.checked()
        self.add_row(0)
        self.add_row(1)
        self.ork("loop", "enqueue", "j", "1")
        self.assertEqual(len(self.q("SELECT * FROM loops")), 1)

    def test_tasks_without_covers(self):
        self.task()
        self.check()
        self.ork("loop", "enqueue", "j", "1")
        self.task(n=2, brief=False)
        self.ork("loop", "enqueue", "j", "2")
        self.task(n=3, lines=[self.line("S-1", "true")])
        self.assertIn("the brief has a PROOF line that no --covers of the task matches",
                      self.ork("loop", "enqueue", "j", "3", code=3))


if __name__ == "__main__":
    unittest.main()
