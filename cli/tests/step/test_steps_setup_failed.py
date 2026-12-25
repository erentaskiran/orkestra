#!/usr/bin/env python3
"""Tests for a SETUP that fails in the worktree of the rounds and for a dependency file in a subfolder (#627).
Run: python3 -I cli/tests/step/test_steps_setup_failed.py -v"""
import os
import shlex
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


FILES = {".gitignore": "vendor/\n", "src/dep.txt": "one\n", "lock.txt": "kept\n", "api/requirements.txt": "api1\n"}


class FailedSetup(harness.Flow):
    def look(self, role, then="true"):
        """The shell command of a round that writes down what it finds of the SETUP in its worktree, then runs then."""
        return f"echo {role} $(cat vendor/deps || echo nothing) >> {shlex.quote(self.seen)}; {then}"

    def run_loop(self, setup, then="true"):
        """A loop with TDD off to its end; the first acceptance round runs then, a change of the base, and a second green
        follows when the suite is red after it. LATER exists after the start step, and RAN is a file that SETUP may
        write. Returns what each round found."""
        self.seen, later, self.ran = (os.path.join(self.d, n) for n in ("seen", "later", "ran"))
        for name, text in FILES.items():
            path = os.path.join(self.repo, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            harness.fakelib.write_text(path, text)
        repo = shlex.quote(self.repo)
        commit = f"git -C {repo} add -A && git -C {repo} commit -qm deps"
        self.sh("sh", "-c", f"{commit} && git -C {repo} push -q origin main")
        setup = setup.replace("LATER", shlex.quote(later)).replace("RAN", shlex.quote(self.ran))
        suite = "! grep -q api2 api/requirements.txt || grep -qx 'x = 2' src/x.py"
        self.ork("plan-set", "j", "--setup", setup, "--suite", suite)
        greens = [harness.green(n, sh=self.look("green")) for n in (1, 2)]
        greens[0]["write"]["src/dep.txt"] = "two\n"
        met = {"out": harness.result(harness.FLOW_MET)}
        moved = f"cd {repo} && {then} && {commit}" if then != "true" else then
        contract = dict(harness.FLOW_CONTRACT, deps=[{"file": "src/dep.txt", "change": "two"}])
        self.scenario("contract", [{"out": harness.result(contract)}])
        self.scenario("green", greens)
        self.scenario("review", [dict(harness.review("pass"), sh=self.look("review"))] * 2)
        self.scenario("acceptance", [dict(met, sh=self.look("acceptance", t)) for t in (moved, "true")])
        self.scenario("distill", [{"out": harness.result(harness.DISTILL)}])
        self.started()
        harness.fakelib.write_text(later, "")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("done", "done", None), self.units())
        return harness.read_file(self.seen).splitlines()

    def main(self, name):
        return harness.run("git", "-C", self.repo, "show", f"main:{name}")

    def test_what_a_failed_setup_wrote_stops_no_loop(self):
        """SETUP fails only in the worktree of the rounds, the one with a branch checked out."""
        self.run_loop("if test -e LATER && git symbolic-ref -q HEAD; then echo rewritten > lock.txt; echo new > new.lock; echo ran >> RAN; exit 1; fi")
        self.assertTrue(harness.read_file(self.ran))
        names = harness.run("git", "-C", self.repo, "ls-tree", "-r", "--name-only", "main").splitlines()
        self.assertEqual((self.main("lock.txt"), "new.lock" in names), ("kept", False))

    def test_what_setup_wrote_in_locked_folders_stops_no_loop(self):
        """SETUP leaves a tracked folder and one that git does not ignore without write permission."""
        self.run_loop("if test -e LATER && git symbolic-ref -q HEAD; then echo rewritten > api/requirements.txt; mkdir -p gomod/pkg; "
                      "echo x > gomod/pkg/f; echo ran >> RAN; chmod 555 api gomod/pkg gomod; fi")
        self.assertTrue(harness.read_file(self.ran))
        names = harness.run("git", "-C", self.repo, "ls-tree", "-r", "--name-only", "main").splitlines()
        self.assertEqual((self.main("api/requirements.txt"), "gomod/pkg/f" in names), ("api1", False))

    def test_what_two_dead_setup_steps_left_is_removed(self):
        """A fork of the test server has no command line of its own for SETUP to find, so ork starts cold here."""
        with unittest.mock.patch.dict(os.environ, ORK_TEST_SPAWN="1"):
            self.run_loop("if test -e LATER && git symbolic-ref -q HEAD; then echo ran >> RAN; n=$(grep -c ran RAN); "
                          "if test $n -le 2; then echo rewritten > lock.txt; echo new > new.lock; p=$PPID; "
                          "while ! tr '\\0' ' ' < /proc/$p/cmdline | grep -q ' loop [s]tep L'; do "
                          "p=$(awk '/^PPid:/ {print $2}' /proc/$p/status); done; "
                          "if test $n = 1; then kill -TERM $p; else kill -KILL $p; fi; fi; fi")
        setups = [r[0] for r in self.sql("SELECT outcome FROM loop_units WHERE role='setup' ORDER BY id")]
        self.assertEqual(setups[:3], ["failed", "timeout", "ok"])
        names = harness.run("git", "-C", self.repo, "ls-tree", "-r", "--name-only", "main").splitlines()
        self.assertEqual((self.main("lock.txt"), "new.lock" in names), ("kept", False))

    def test_a_changed_dependency_file_gets_a_new_try(self):
        seen = self.run_loop("{ ! test -e LATER || ! grep -q one src/dep.txt; } && mkdir -p vendor && cp src/dep.txt vendor/deps")
        self.assertEqual(seen, ["green nothing", "review two", "acceptance two"])

    def test_a_dependency_file_in_a_subfolder(self):
        seen = self.run_loop("mkdir -p vendor && cp api/requirements.txt vendor/deps", "echo api2 > api/requirements.txt")
        self.assertEqual(seen, ["green api1", "review api1", "acceptance api1", "green api2", "review api2",
                                "acceptance api2"])


if __name__ == "__main__":
    unittest.main()
