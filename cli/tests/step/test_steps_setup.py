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
        "if ! grep -q go1 go.mod; then echo rewritten > go.sum; fi")
CONTRACT = dict(harness.FLOW_CONTRACT, deps=[{"file": "go.mod", "change": "go2"}])


class RoundSetup(harness.Flow):
    def look(self, role, then="true"):
        """The shell command of a round that writes down what it finds of the SETUP in its worktree, then runs then."""
        return f"echo {role} $(cat vendor/deps || echo nothing) >> {shlex.quote(self.seen)}; {then}"

    def run_loop(self, setup, brief):
        """A loop to its end: green changes go.mod, the base then changes go.mod too and requirements.txt, and a second green
        resolves the conflict. Returns what each round found."""
        self.seen = os.path.join(self.d, "seen")
        for name, text in FILES.items():
            harness.fakelib.write_text(os.path.join(self.repo, name), text)
        repo = shlex.quote(self.repo)
        commit = f"git -C {repo} add -A && git -C {repo} commit -qm deps"
        self.sh("sh", "-c", f"{commit} && git -C {repo} push -q origin main")
        self.ork("plan-set", "j", "--setup", setup)
        met, passed = {"out": harness.result(harness.FLOW_MET)}, harness.review("pass")
        moved = f"cd {repo} && echo go3 > go.mod && echo req3 > requirements.txt && {commit}"
        greens = [harness.green(n, sh=self.look("green")) for n in (1, 2)]
        greens[0]["write"]["go.mod"], greens[1]["write"]["go.mod"] = "go2\n", "go3\n"
        self.scenario("brief", [harness.brief_round({"may_change": ["src/x.py", "go.mod"]})])
        self.scenario("contract", [{"out": harness.result(CONTRACT)}])
        self.scenario("green", greens)
        self.scenario("review", [dict(passed, sh=self.look("review"))] * 2)
        self.scenario("acceptance", [dict(met, sh=self.look("acceptance", then)) for then in (moved, "true")])
        self.scenario("distill", [{"out": harness.result(harness.DISTILL)}])
        self.started()
        if brief:
            self.sql("UPDATE loops SET phase='brief'")
        self.drive()
        return harness.read_file(self.seen).splitlines()

    def assert_merged(self, seen):
        self.assertEqual((self.loop_row()[:3], len(seen)), (("done", "done", None), 6), (seen, self.units()))
        show = [harness.run("git", "-C", self.repo, "show", f"main:{path}") for path in ("go.mod", "requirements.txt", "go.sum")]
        self.assertEqual(show, ["go3", "req3", "sum"])

    def test_the_rounds_find_what_setup_makes(self):
        seen = self.run_loop(MAKE.format("mkdir -p"), brief=True)
        self.assertEqual((seen[:3], seen[4:]), (["green go1 req1", "review go2 req1", "acceptance go2 req1"],
                                                ["review go3 req3", "acceptance go3 req3"]), seen)
        self.assert_merged(seen)

    def test_a_setup_that_works_only_once_in_a_worktree_stops_no_loop(self):
        seen = self.run_loop(MAKE.format("mkdir"), brief=False)
        self.assertEqual(seen[0], "green go1 req1", seen)
        self.assert_merged(seen)


if __name__ == "__main__":
    unittest.main()
