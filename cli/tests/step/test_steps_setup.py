#!/usr/bin/env python3
"""Tests for what the SETUP of a job makes in the worktree of the rounds of a loop without TDD (#627).
Run: python3 -I cli/tests/step/test_steps_setup.py -v"""
import os
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


FILES = {".gitignore": "vendor/\n", "go.mod": "go1\n", "go.sum": "sum\n", "requirements.txt": "req1\n"}
MAKE = ("! grep -q '<<<' go.mod && {} vendor && cat go.mod requirements.txt > vendor/deps && "
        "if ! grep -q go1 go.mod; then echo rewritten > go.sum; echo new > go.lock; fi")
SUITE = "! grep -q req4 requirements.txt || grep -qx 'x = 3' src/x.py"
CONTRACT = dict(harness.FLOW_CONTRACT, deps=[{"file": "go.mod", "change": "go2"}])
MERGED = {".gitignore": "vendor/", "go.mod": "go3", "go.sum": "sum", "requirements.txt": "req4", "src/x.py": "x = 3",
          "src/kept.txt": "kept"}


class RoundSetup(harness.Flow):
    def look(self, role, then="true"):
        """The shell command of a round that writes down what it finds of the SETUP in its worktree, then runs then."""
        return f"echo {role} $(cat vendor/deps || echo nothing) >> {shlex.quote(self.seen)}; {then}"

    def run_loop(self, setup, brief):
        """A loop to its end. A first green round times out and leaves a file; its retry changes go.mod. The base then changes
        go.mod too and requirements.txt, and a second green resolves the conflict. The base then changes only
        requirements.txt, without a conflict but with a red SUITE, and a third green repairs it. Returns what each round
        that ended found."""
        self.seen, self.later = os.path.join(self.d, "seen"), os.path.join(self.d, "later")
        for name, text in FILES.items():
            harness.fakelib.write_text(os.path.join(self.repo, name), text)
        repo = shlex.quote(self.repo)
        commit = f"git -C {repo} add -A && git -C {repo} commit -qm deps"
        self.sh("sh", "-c", f"{commit} && git -C {repo} push -q origin main")
        self.ork("plan-set", "j", "--setup", setup.replace("LATER", shlex.quote(self.later)), "--suite", SUITE)
        met, passed = {"out": harness.result(harness.FLOW_MET)}, harness.review("pass")
        moves = [f"cd {repo} && {change} && {commit}" for change in
                 ("echo go3 > go.mod && echo req3 > requirements.txt", "echo req4 > requirements.txt")]
        greens = [harness.green(n, sh=self.look("green")) for n in (1, 2, 3)]
        greens[0]["write"]["go.mod"], greens[1]["write"]["go.mod"] = "go2\n", "go3\n"
        self.scenario("brief", [harness.brief_round({"may_change": ["src/x.py", "src/kept.txt", "go.mod"]})])
        self.scenario("contract", [{"out": harness.result(CONTRACT)}])
        self.scenario("green", [{"write": {"src/kept.txt": "kept\n"}, "rc": 124}, *greens])
        self.scenario("review", [dict(passed, sh=self.look("review"))] * 3)
        self.scenario("acceptance", [dict(met, sh=self.look("acceptance", then)) for then in (*moves, "true")])
        self.scenario("distill", [{"out": harness.result(harness.DISTILL)}])
        self.started()
        harness.fakelib.write_text(self.later, "")
        if brief:
            self.sql("UPDATE loops SET phase='brief'")
        self.drive()
        return harness.read_file(self.seen).splitlines()

    def assert_merged(self, seen):
        self.assertEqual((self.loop_row()[:3], len(seen)), (("done", "done", None), 9), (seen, self.units()))
        names = harness.run("git", "-C", self.repo, "ls-tree", "-r", "--name-only", "main").splitlines()
        self.assertEqual([n for n in names if n.startswith("vendor/") or n == "go.lock"], [])
        self.assertEqual({n: harness.run("git", "-C", self.repo, "show", f"main:{n}") for n in MERGED if n in names}, MERGED)

    def test_the_rounds_find_what_setup_makes(self):
        seen = self.run_loop(MAKE.format("mkdir -p"), brief=True)
        self.assertEqual((seen[:3], seen[4:]), (
            ["green go1 req1", "review go2 req1", "acceptance go2 req1"],
            ["review go3 req3", "acceptance go3 req3", "green go3 req4", "review go3 req4", "acceptance go3 req4"]), seen)
        self.assert_merged(seen)

    def test_a_setup_that_fails_in_the_worktree_stops_no_loop(self):
        """After the start step SETUP fails until green has changed go.mod, and it works only once in a worktree."""
        self.assert_merged(self.run_loop("{ ! test -e LATER || ! grep -q go1 go.mod; } && " + MAKE.format("mkdir"), brief=False))


if __name__ == "__main__":
    unittest.main()
