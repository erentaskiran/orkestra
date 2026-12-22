#!/usr/bin/env python3
"""Tests for the proofs of covered promises: how a proof run is read, brief-check and the loop gate (#364), the
proof runs of verify, land and reconcile, and what counts as built (#365).
Run: python3 -I tests/test_loop_proof.py"""
import hashlib, inspect, os, re, shlex, sqlite3, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ork
from test_ork import run
from test_loop_spec import SpecBase

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from orkloop import core, proof, spec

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


SKIPPED = r"printf 'Ran 1 test in 0.000s\n\nOK (skipped=1)\n'"
NO_TEST = r"printf 'Ran 0 tests in 0.000s\n\nNO TESTS RAN\n'"
NOT_RED = "its proof was not seen failing on the base"
NOT_GREEN = "its proof was not seen passing at the merged head"


class Issue365Rules(unittest.TestCase):
    base, head = "b" * 40, "c" * 40

    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.row_factory = sqlite3.Row
        self.c.execute("CREATE TABLE checks(job TEXT, n INTEGER, kind TEXT, key TEXT, ok INTEGER, detail TEXT,"
                       " ts TEXT)")
        self.c.execute("CREATE TABLE task_promises(job TEXT, n INTEGER, promise TEXT, proof TEXT)")

    def record(self, ok, kind="proof-red", sha=None, job="j", n=1, promise="S-1", command="make a"):
        self.c.execute("INSERT INTO checks VALUES(?,?,?,?,?,?,'')",
                       (job, n, kind, proof.key(promise, command), ok, sha or self.base))

    def seen(self):
        return proof.seen(self.c, "j", 1, "proof-red", "S-1", "make a", self.base)

    def evidence(self, base, head):
        return proof.evidence(self.c, "j", 1, "S-1", "make a", base, head)

    def test_a_go_package_without_test_files_under_cover(self):
        line = "\tx/n\t\tcoverage: 0.0% of statements"
        tested = ("=== RUN   TestP\n--- PASS: TestP (0.00s)\nPASS\ncoverage: 50.0% of statements\n"
                  "ok  \tx\t0.001s\tcoverage: 50.0% of statements")
        for text in (line, line + "\n", line + "\r\n" + line.replace("x/n", "x/m") + "\r\n"):
            self.assertEqual(proof.result(0, text), "no test", repr(text))
            self.assertEqual(proof.result(1, text), "failed", repr(text))
        for text in (f"{line}\n{tested}\n", f"{tested}\n{line}\n"):
            self.assertEqual(proof.result(0, text), "passed", repr(text))

    def test_coloured_cargo_output(self):
        colour = "test result: \x1b[32mok\x1b(B\x1b[m. {} passed; 0 failed; 0 ignored; 0 measured; 2 filtered out"
        self.assertEqual(proof.result(0, colour.format(0)), "no test")
        self.assertEqual(proof.result(0, colour.format(1)), "passed")
        self.assertEqual(proof.result(1, colour.format(0)), "failed")

    def test_seen_reads_the_newest_row_of_exactly_this_proof(self):
        self.assertIsNone(self.seen())
        others = ({"job": "k"}, {"n": 2}, {"kind": "proof-green"}, {"promise": "S-2"}, {"command": "make b"},
                  {"sha": self.head}, {"sha": self.base[:12]})
        for other in others:
            self.record(1, **other)
            self.assertIsNone(self.seen(), other)
        self.record(1)
        self.assertIs(self.seen(), True)
        for other in others:
            self.record(0, **other)
            self.assertIs(self.seen(), True, other)
        self.record(0)
        self.assertIs(self.seen(), False)
        self.record(1)
        self.assertIs(self.seen(), True)

    def test_unseen_ignores_another_job_or_task(self):
        self.c.execute("INSERT INTO task_promises VALUES('j',1,'S-1','make a')")
        message = ["the proof of S-1 was not seen failing on the base: run ork brief-check j 1"]
        self.record(1, job="k")
        self.record(1, n=2)
        self.assertEqual(proof.unseen(self.c, "j", 1), message)
        self.record(1)
        self.record(0, job="k")
        self.record(0, n=2)
        self.assertEqual(proof.unseen(self.c, "j", 1), [])

    def test_evidence(self):
        for red in (None, 0, 1):
            for green in (None, 0, 1):
                self.c.execute("DELETE FROM checks")
                if red is not None:
                    self.record(red)
                if green is not None:
                    self.record(green, kind="proof-green", sha=self.head)
                want = NOT_RED if not red else NOT_GREEN if not green else ""
                self.assertEqual(self.evidence(self.base, self.head), want, (red, green))
        for empty in ("", None):
            self.record(1, sha=empty)
            self.record(1, kind="proof-green", sha=empty)
            self.c.execute("UPDATE checks SET detail=? WHERE rowid > (SELECT MAX(rowid) - 2 FROM checks)", (empty,))
            self.assertEqual(self.evidence(empty, self.head), NOT_RED)
            self.assertEqual(self.evidence(self.base, empty), NOT_GREEN)
            self.assertEqual(self.evidence(empty, empty), NOT_RED)

    def test_statuses(self):
        self.assertEqual(spec.STATUSES[spec.STATUSES.index("in work") + 1], "built")
        self.assertEqual(spec.CLOSED, ("built", "accepted", "dropped", "queued", "in work"))


class Issue365Base(ProofBase):
    aid = "j/T1.1"

    def tracked(self, *covers, n=1):
        self.task(*covers, n=n, accept=f"test -f src/t{n}.txt")

    def ready(self, *covers):
        """T1 with these covers and an attempt whose commit is not verified yet."""
        self.tracked(*covers)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        return at

    def approved(self, *covers, n=1):
        self.tracked(*covers, n=n)
        return self.through_review(n)

    def verify(self, code=0):
        return self.ork("verify", self.aid, code=code)

    def suite(self, command):
        self.ork("plan-set", "j", "--suite", command)

    def commit_main(self, name, text="x\n"):
        return self.work(self.repo, name, text)

    def attempt(self, aid=None):
        return self.q("SELECT state, head FROM attempts WHERE id=?", aid or self.aid)[0]

    def green(self):
        return self.q("SELECT key, ok, detail FROM checks WHERE kind='proof-green' ORDER BY rowid")

    def events(self, kind=None):
        rows = self.q("SELECT kind, detail FROM events WHERE ref=? ORDER BY rowid", self.aid)
        return [r for r in rows if kind in (None, r[0])]

    def sql(self, statement, then="true"):
        """A shell command that changes ork.db and then runs `then`."""
        code = (f"import sqlite3; c = sqlite3.connect({self.path()!r}, timeout=10); c.execute({statement!r}); "
                "c.commit()")
        return f"{shlex.quote(sys.executable)} -I -c {shlex.quote(code)} && {then}"


class Issue365Verify(Issue365Base):
    def move_base(self, *covers, name="src/other.txt"):
        """The base gets a commit between brief-check and attempt-new; the attempt's row from attempt-new."""
        self.tracked(*covers)
        self.check()
        moved = self.commit_main(name)
        self.ork("attempt-new", "j", "1")
        self.ork("dispatch", self.aid)
        wt, base = self.q("SELECT wt, base_sha FROM attempts")[0]
        self.assertEqual(base, moved)
        self.work(wt, "src/t1.txt")
        return base

    def head(self):
        return run("git", "-C", self.q("SELECT wt FROM attempts")[0][0], "rev-parse", "HEAD")

    def test_a_passing_proof_is_recorded(self):
        self.ready(("S-1", self.red_proof))
        out, head = self.verify(), self.head()
        self.assertEqual(self.attempt(), ("verified", head))
        self.assertIn(f"PROOF S-1 at {head[:12]}: $ {self.red_proof} -> exit 0", out.splitlines())
        self.assertEqual(self.green(), [(self.key("S-1", self.red_proof), 1, head)])

    def test_two_passing_proofs(self):
        covers = (("S-1", self.red_proof), ("S-2", "grep x src/t1.txt"))
        self.ready(*covers)
        out, head = self.verify(), self.head()
        for pid, command in covers:
            self.assertIn(f"PROOF {pid} at {head[:12]}: $ {command} -> exit 0", out.splitlines())
        self.assertEqual(self.green(), [(self.key(*cover), 1, head) for cover in covers])

    def test_an_ignored_file_of_the_worker_does_not_count(self):
        self.commit_main(".gitignore", "*.ign\n")
        at = self.ready(("S-1", "test -f src/local.ign"))
        with open(os.path.join(at["wt"], "src", "local.ign"), "w") as f:
            f.write("x\n")
        self.assertIn("the proof of S-1 failed at the head (it runs in a fresh worktree after SETUP; git-ignored "
                      "files are not there)", self.verify(code=1))
        self.assertEqual(self.attempt()[0], "live")
        self.assertEqual(self.green(), [])

    def test_every_proof_must_pass(self):
        covers = (("S-1", "echo ran && test -f src/none.txt"), ("S-2", self.red_proof),
                  ("S-3", f"{self.red_proof} && {SKIPPED}"), ("S-4", f"{self.red_proof} && {NO_TEST}"))
        self.ready(*covers)
        out = self.verify(code=1)
        for (pid, command), code in zip(covers, (1, 0, 0, 0)):
            self.assertIn(f"PROOF {pid} at {self.head()[:12]}: $ {command} -> exit {code}", out)
        self.assertIn("the proof of S-1 failed at the head", out)
        self.assertIn("the proof of S-3 has only skipped tests at the head", out)
        self.assertIn("the proof of S-4 ran no test at the head", out)
        self.assertNotIn("the proof of S-2", out)
        self.assertEqual(self.attempt()[0], "live")
        self.assertEqual(self.green(), [])

    def test_one_proof_that_does_not_pass_is_enough(self):
        self.ready(("S-1", self.red_proof), ("S-2", f"{self.red_proof} && {SKIPPED}"))
        self.assertIn("the proof of S-2 has only skipped tests at the head", self.verify(code=1))
        self.assertEqual(self.green(), [])

    def test_no_proof_runs_after_an_earlier_failure(self):
        marker = os.path.join(self.d, "marker")
        self.tracked(("S-1", f"touch {marker} && {self.red_proof}"))
        at = self.start(1)
        os.remove(marker)

        def refused(message):
            self.assertIn(message, self.verify(code=1))
            self.assertFalse(os.path.exists(marker))
            self.assertEqual(self.green(), [])

        self.work(at["wt"], "src/other.txt")
        refused("ACCEPT failed")
        self.work(at["wt"], "src/t1.txt")
        self.suite("false")
        refused("SUITE failed")
        self.suite("touch left.txt")
        refused("left files behind")
        os.remove(os.path.join(at["wt"], "left.txt"))
        self.suite("true")
        self.verify()
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(len(self.green()), 1)

    def test_a_newer_base_is_checked_and_recorded(self):
        covers = (("S-1", self.red_proof), ("S-2", f"{self.red_proof} || {NO_TEST}"))
        base = self.move_base(*covers)
        self.assertNotIn(base, [detail for _, _, detail in self.red()])
        self.verify()
        self.assertEqual(self.red()[2:], [(self.key(*cover), 1, base) for cover in covers])
        self.assertEqual(self.green(), [(self.key(*cover), 1, self.head()) for cover in covers])

    def not_red_on_the_newer_base(self, command, words):
        base = self.move_base(("S-1", command))
        end = (f"; end the attempt (ork attempt-set {self.aid} --state failed), then change --covers or start a new "
               "attempt")
        out = self.verify(code=1)
        self.assertIn(f"- the proof of S-1 {words.format(base[:12])}{end}\n$ {command}\n", out)
        self.assertIn("shown", out.split(f"$ {command}\n")[1])
        self.assertEqual(self.red()[1:], [(self.key("S-1", command), 0, base)])
        out = self.verify(code=1)
        self.assertIn(f"- the proof of S-1 was not seen failing on the attempt's base {base[:12]}{end}",
                      out.splitlines())
        self.assertNotIn("PROOF S-1 at", out)
        self.assertEqual(len(self.red()), 2)
        self.assertEqual(self.green(), [])

    def test_a_newer_base_that_holds_the_promise(self):
        self.not_red_on_the_newer_base("test -f src/other.txt && echo shown",
                                       "passes on the attempt's base {} before any change")

    def test_a_newer_base_that_only_skips(self):
        self.not_red_on_the_newer_base(f"test -f src/other.txt && echo shown && {SKIPPED}",
                                       "has only skipped tests on the attempt's base {}")

    def test_a_proof_never_seen_failing(self):
        self.ready(("S-1", self.red_proof))
        self.q("DELETE FROM checks WHERE kind='proof-red'")
        out = self.verify(code=1)
        self.assertIn("- the proof of S-1 was never seen failing: run ork brief-check j 1", out.splitlines())
        self.assertNotIn("end the attempt", out)
        self.assertEqual((self.red(), self.green()), ([], []))

    def test_every_proof_has_its_own_worktree(self):
        self.ready(("S-1", f"touch src/left && {self.red_proof}"), ("S-2", f"! test -e src/left && {self.red_proof}"))
        self.verify()
        self.assertEqual(len(self.green()), 2)

    def test_part_and_manual_run_nothing(self):
        self.ready(("S-1", "part"), ("S-2", "manual"))
        self.assertNotIn("PROOF S-", self.verify())
        self.assertEqual(self.green(), [])

    def test_failing_setup(self):
        self.ready(("S-1", self.red_proof))
        self.ork("plan-set", "j", "--setup", "false")
        self.assertRegex(self.verify(code=1), r"the proof of S-1 .*SETUP failed")
        self.assertEqual(self.green(), [])

    def test_failing_setup_on_a_newer_base(self):
        self.move_base(("S-1", self.red_proof))
        self.ork("plan-set", "j", "--setup", "false")
        self.assertRegex(self.verify(code=1), r"the proof of S-1 .*SETUP failed")
        self.assertEqual((len(self.red()), self.green()), (1, []))

    def test_an_attempt_merged_meanwhile_is_left_alone(self):
        self.ready(("S-1", self.red_proof))
        before = self.events()
        for then in ("true", "false"):
            self.q("UPDATE attempts SET state='live'")
            self.suite(self.sql("UPDATE attempts SET state='merged', head='of the merge'", then))
            self.assertIn(f"{self.aid} is merged now; this verify is not recorded", self.verify(code=3))
            self.assertEqual(self.attempt(), ("merged", "of the merge"))
            self.assertEqual((self.events(), self.green()), (before, []))

    def test_an_attempt_that_became_pr_open(self):
        self.ready(("S-1", self.red_proof))
        self.suite(self.sql("UPDATE attempts SET state='pr_open'"))
        self.assertIn(f"{self.aid} is pr_open now; this verify is not recorded", self.verify(code=3))
        self.assertEqual((self.attempt()[0], self.events("verify-failed"), self.green()), ("pr_open", [], []))
        self.q("UPDATE attempts SET state='live'")
        self.suite(self.sql("UPDATE attempts SET state='pr_open'", "false"))
        self.verify(code=1)
        self.assertEqual((self.attempt()[0], len(self.events("verify-failed")), self.green()), ("live", 1, []))

    def test_covers_that_changed_meanwhile(self):
        self.ready(("S-1", self.red_proof))
        self.ork("attempt-set", self.aid, "--state", "kept")
        before = self.attempt()
        self.suite(self.sql("UPDATE task_promises SET proof='test -f src/m.txt'"))
        self.assertIn("what T1 covers changed while verify ran; run it again", self.verify(code=3))
        self.assertEqual((self.attempt(), self.green()), (before, []))


class Issue365Land(Issue365Base):
    PENDING = {"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}
    PASS = {"name": "CI", "state": "SUCCESS", "bucket": "pass"}
    gh = test_ork.Issue86ReconcileTrial.gh
    push_main = test_ork.Issue86ReconcileTrial.push_main

    def late(self, n, then):
        """A proof that does `then` once the base holds src/late<n>.txt beside the change of T<n>."""
        return f"test -f src/t{n}.txt && if test -f src/late{n}.txt; then echo late{n}; {then}; fi"

    def test_a_proof_that_a_newer_base_breaks(self):
        cases = (("false", "failed"), (SKIPPED, "has only skipped tests"), (NO_TEST, "ran no test"))
        for n, (then, words) in enumerate(cases, 1):
            command = self.late(n, then)
            aid = self.approved((f"S-{n}", command), n=n)["attempt"]
            before = self.commit_main(f"src/late{n}.txt")
            out = self.ork("land", aid, code=1)
            self.assertIn("TRIAL MERGE FAILED", out)
            self.assertIn(f"the proof of S-{n} {words} on the newest base:\n$ {command}\nlate{n}\n", out)
            self.assertEqual(self.attempt(aid)[0], "failed")
            self.assertEqual(self.base(), before)
        aid = self.approved(n=4)["attempt"]
        before = self.commit_main("src/late4.txt")
        self.ork("land", aid)
        self.assertEqual(self.attempt(aid)[0], "merged")
        self.assertNotEqual(self.base(), before)

    def test_what_the_suite_leaves_does_not_reach_a_proof(self):
        self.commit_main(".gitignore", "*.ign\n")
        self.suite("touch src/left.ign")
        self.approved(("S-1", f"{self.red_proof} && ! test -e src/left.ign"))
        self.ork("land", self.aid)
        self.assertEqual(self.attempt()[0], "merged")

    def test_what_the_suite_commits_does_not_reach_a_proof(self):
        marker = os.path.join(self.d, "marker")
        self.suite("git symbolic-ref -q HEAD || { touch src/extra.txt && git add src/extra.txt && "
                   f"git -c user.name=t -c user.email=t@t commit -qm extra && touch {marker}; }}")
        self.approved(("S-1", f"{self.red_proof} && ! test -e src/extra.txt"))
        self.assertFalse(os.path.exists(marker))
        self.ork("land", self.aid)
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(self.attempt()[0], "merged")

    def test_a_setup_failure_is_not_the_attempts_fault(self):
        self.approved(("S-1", self.red_proof))
        runs, before = os.path.join(self.d, "runs"), self.base()
        self.ork("plan-set", "j", "--setup", f"echo x >> {runs} && test $(wc -l < {runs}) -eq 1")
        out = self.ork("land", self.aid, code=1)
        self.assertIn("TRIAL MERGE FAILED (not the attempt's fault; it stays approved)", out)
        self.assertIn("SETUP failed", out)
        self.assertEqual((self.attempt()[0], self.base()), ("approved", before))

    def test_an_attempt_that_changed_while_the_trial_ran(self):
        self.approved(("S-1", self.red_proof))
        before, (_, head) = self.base(), self.attempt()
        for change, state, now in (("state='live'", "live", head), (f"head='{'0' * 40}'", "approved", "0" * 40)):
            self.q("UPDATE attempts SET state='approved', head=?", head)
            self.suite(self.sql(f"UPDATE attempts SET {change}"))
            self.assertIn(f"{self.aid} changed while the trial merge ran: {state} {now[:12]}",
                          self.ork("land", self.aid, code=3))
            self.assertEqual((self.attempt(), self.base()), ((state, now), before))

    def test_a_local_landing_records_the_merged_head(self):
        self.approved(("S-1", self.red_proof))
        head, marker = self.attempt()[1], os.path.join(self.d, "marker")
        hook = os.path.join(self.repo, ".git", "hooks", "post-merge")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w") as f:
            f.write("#!/bin/sh\ntest -d .git || exit 0\n"
                    + self.sql(f"UPDATE attempts SET head='{'0' * 40}'", f"touch {marker}") + "\n")
        os.chmod(hook, 0o755)
        self.ork("land", self.aid)
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(self.attempt(), ("merged", head))
        self.assertEqual(run("git", "-C", self.repo, "rev-parse", "main^2"), head)

    def pending(self, n, command):
        """T<n> covers S-<n>, and its GitHub PR waits for its checks."""
        self.gh(checks=[self.PENDING])
        aid = self.approved((f"S-{n}", command), n=n)["attempt"]
        self.assertIn("waiting for checks: CI", self.ork("land", aid))
        return aid

    def test_reconcile_runs_the_proofs(self):
        self.ork("plan-set", "j", "--landing", "pr")
        self.pending(1, self.late(1, "false"))
        self.push_main("src/late1.txt", "x\n")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("the proof of S-1 failed on the newest base:", out)
        self.assertEqual(self.attempt()[0], "failed")
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")

    def test_reconcile_goes_on_after_an_attempt_that_changed(self):
        self.ork("plan-set", "j", "--landing", "pr")
        for n in (1, 2):
            self.pending(n, f"test -f src/t{n}.txt")
        for n in (1, 2):
            self.gh(n, checks=[self.PASS])
        self.suite(self.sql(f"UPDATE attempts SET state='live' WHERE id='{self.aid}'"))
        out = self.ork("reconcile", "j")
        self.assertIn(f"{self.aid} changed while the trial merge ran: live", out)
        self.assertIn("MERGED j/T2.1 as PR #2", out)
        prs = self.gh()["prs"]
        self.assertEqual((prs["1"]["state"], prs["2"]["state"]), ("OPEN", "MERGED"))
        self.assertEqual(self.attempt()[0], "live")

    def test_interface_of_the_trial(self):
        import ork
        parameters = inspect.signature(ork.trial_merge).parameters
        self.assertEqual(list(parameters), ["job", "head", "proofs"])
        self.assertEqual(parameters["proofs"].default, ())
        self.ready(("S-1", self.red_proof))
        self.verify()
        c = self.connect()
        self.addCleanup(c.close)
        job, at, calls = ork.get_job(c, "j"), ork.get_attempt(c, self.aid), []

        def trial(*args):
            calls.append(args)
            return True, self.base(), None

        def changing(*args):
            self.q("UPDATE attempts SET state='live'")
            return trial(*args)

        ork.trial_gate(c, job, at, trial)
        with self.assertRaisesRegex(core.Refused, "changed while the trial merge ran: live"):
            ork.trial_gate(c, job, at, changing)
        self.assertEqual(calls, [(job, at["head"])] * 2)


class Issue365Built(Issue365Base):
    def shown(self, pid="S-1"):
        return self.block(pid)[-1]

    def landed(self, *covers):
        self.approved(*covers)
        self.ork("land", self.aid)

    def assertBuilt(self):
        self.assertEqual(self.shown(), "built: j T1")
        self.assertIn("4 promises: no task 3, built 1", self.show().splitlines())

    def test_built_after_a_local_landing(self):
        self.landed(("S-1", self.red_proof))
        self.assertBuilt()
        self.ork("clean", "--job", "j")
        self.assertBuilt()
        self.ork("close", "j")
        self.assertBuilt()

    def test_built_after_a_merged_pr(self):
        self.ork("plan-set", "j", "--landing", "pr")
        self.landed(("S-1", self.red_proof))
        self.assertEqual(self.attempt()[0], "merged")
        self.assertBuilt()
        self.ork("reconcile", "j")
        self.assertBuilt()

    def test_incomplete_evidence_is_unproven(self):
        self.landed(("S-1", self.red_proof))
        rows, head = self.q("SELECT * FROM checks ORDER BY rowid"), self.attempt()[1]
        changes = []
        for kind, reason in (("proof-red", NOT_RED), ("proof-green", NOT_GREEN)):
            changes += [(f"DELETE FROM checks WHERE kind='{kind}'", reason),
                        (f"UPDATE checks SET detail='{'0' * 40}' WHERE kind='{kind}'", reason),
                        (f"INSERT INTO checks SELECT job, n, kind, key, 0, detail, ts FROM checks WHERE kind='{kind}'",
                         reason)]
        changes += [("UPDATE attempts SET head=''", NOT_GREEN), ("UPDATE attempts SET head=NULL", NOT_GREEN)]
        for change, reason in changes:
            self.assertBuilt()
            self.q(change)
            self.assertEqual(self.shown(), f"unproven: j T1 merged, {reason}", change)
            self.assertNotIn("built", self.show(), change)
            self.q("DELETE FROM checks")
            for row in rows:
                self.q("INSERT INTO checks VALUES(?,?,?,?,?,?,?)", *row)
            self.q("UPDATE attempts SET head=?", head)

    def test_manual_and_part_are_never_built(self):
        self.landed(("S-1", "manual"), ("S-2", "part"))
        self.assertEqual(self.shown(), "needs a look: j T1")
        self.assertEqual(self.shown("S-2"), "no task: only preparation: j T1 merged")
        self.assertNotIn("built", self.show())

    def test_merge_of_gives_the_base(self):
        base = self.base()
        self.landed(("S-1", self.red_proof))
        c = self.connect()
        self.addCleanup(c.close)
        merge = spec.merge_of(c, "j", 1)
        self.assertEqual((merge["head"], merge["base_sha"]), (self.attempt()[1], base))
        self.assertEqual(set(merge.keys()), {"at", "head", "base_sha", "detail", "attempt"})


if __name__ == "__main__":
    unittest.main()
