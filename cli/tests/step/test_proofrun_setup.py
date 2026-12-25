#!/usr/bin/env python3
"""Tests for the SETUP and the rule "did the command run" of the proofs step in cli/orkloop/step/proofrun.py (#626).
Run: python3 -I cli/tests/step/test_proofrun_setup.py -v"""
import json
import os
import shlex
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.step import proofrun, steps


TOOL = ".venv/bin/tool"
MAKE = f"mkdir -p .venv/bin && echo '*' > .venv/.gitignore && printf '#!/bin/sh\\necho tool-ran\\n' > {TOOL} && chmod +x {TOOL}"
K1 = dict(harness.FLOW_K1, how=f"run `{TOOL}` and see tool-ran")
STAND = {"S1": ("nope-626", "exit 127"), "S2": ("nope-626 2>&1 | tail -5", "sh: "), "S3": ("./src/x.py", "exit 126"),
         "S4": ("exit 124", "exit 124"), "S5": ("kill -9 $$", "exit 137"), "S6": ("if then", "sh: ")}
REFUTED = {"D1": "cat src/x.py", "D2": "grep nothing-like-it src/x.py"}


class ProofsSetup(harness.Proofs, harness.Flow):
    def begin(self, setup=None):
        """A started loop whose job has this SETUP and whose one `cmd` criterion calls the script that MAKE makes."""
        if setup:
            self.ork("plan-set", "j", "--setup", setup)
            self.scenario("contract", [{"out": harness.result(dict(harness.FLOW_CONTRACT, criteria=[K1, harness.K2]))}])
        self.started()
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])

    def verdicts(self):
        """The detail of each proofs step, in order."""
        found = []
        for (d,) in self.sql("SELECT dir FROM loop_units WHERE role='proofs' ORDER BY seq"):
            with open(os.path.join(d, "out.json"), encoding="utf-8") as f:
                found.append(json.load(f)["detail"])
        return found

    def ran(self, seq):
        """(command, whether it had network) of each step command of u<seq>, in order; each ran in the loop's trial."""
        argvs = [call["argv"] for call in self.calls("systemd_run")]
        argvs = [argv for argv in argvs if any(a.startswith("--unit=") and f"-u{seq}-c" in a for a in argv)]
        trial = os.path.join(self.state_dir, "trial", "L1")
        self.assertEqual({argv[argv.index("--chdir") + 1] for argv in argvs}, {trial})
        return [(argv[-1], "--unshare-net" not in argv) for argv in argvs]

    def proofs_ran(self):
        return [self.ran(seq) for (seq,) in self.sql("SELECT seq FROM loop_units WHERE role='proofs' ORDER BY seq")]

    def dismissed(self):
        return [d.split(":")[0].split()[1] for (d,) in
                self.sql("SELECT detail FROM events WHERE kind='proof-dismissed' ORDER BY rowid")]

    def assert_two_reviews(self):
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual([self.roles().count(r) for r in ("green", "review", "proofs")], [2, 2, 2])
        self.assertEqual(self.dismissed(), [])

    def test_the_commands_find_what_setup_makes(self):
        self.begin(MAKE)
        self.scenario("green", [harness.green(1), harness.green(2)])
        self.scenario("review", [harness.review("block", harness.finding("F1", cmd=TOOL, expect="tool-ran"),
                                                harness.finding("F2")), harness.review("pass")])
        self.drive()
        self.assert_two_reviews()
        self.assertIn(f"K1 $ {TOOL}\ntool-ran\nexit: 0", self.prompts("acceptance")[0])
        self.assertEqual(self.proofs_ran(), [[(MAKE, True), (TOOL, False)]] * 2)
        self.assertEqual(self.verdicts(), [
            "1 command proof(s) re-run, 0 proof(s) dismissed; 0 contract command(s) run",
            "0 command proof(s) re-run, 0 proof(s) dismissed; 1 contract command(s) run"])

    def test_a_failed_setup_dismisses_nothing_and_acceptance_is_told(self):
        counter = shlex.quote(os.path.join(self.d, "setups"))
        self.counter = os.path.join(self.d, "setups")
        setup = f"echo x >> {counter}; test $(( $(wc -l < {counter}) % 3 )) != 2 && {MAKE}"
        self.begin(setup)
        self.count_from_here()
        harness.fakelib.write_text(self.counter, "x\n")
        self.scenario("green", [harness.green(1), harness.green(2)])
        self.scenario("review", [harness.review("block", harness.finding("F1", cmd=TOOL, expect="tool-ran"),
                                                harness.finding("F2", cmd="cat src/x.py", expect="never printed")),
                                 harness.review("pass")])
        self.drive()
        self.assert_two_reviews()
        self.assertEqual(self.sql("SELECT verdict, blockers FROM reviews ORDER BY round"), [("block", 2), ("pass", 0)])
        failed = "SETUP failed in the trial worktree (exit 1)"
        told, output = self.prompts("acceptance")[0].split(f"\n\nK1 $ {TOOL}\n")
        self.assertTrue(told.splitlines()[-1].startswith(failed), told[-300:])
        self.assertIn("exit: 127", output)
        self.assertEqual(self.proofs_ran(), [[(setup, True)], [(setup, True), (TOOL, False)]])
        first, second = self.verdicts()
        self.assertIn("0 command proof(s) re-run, 0 proof(s) dismissed; 0 contract command(s) run", first)
        self.assertIn("1 contract command(s) run", second)
        for detail in (first, second):
            self.assertIn(failed, detail)

    def test_only_a_command_that_ran_dismisses(self):
        self.begin()
        commands = {**{fid: cmd for fid, (cmd, _) in STAND.items()}, **REFUTED}
        self.scenario("green", [harness.green(1), harness.green(2)])
        self.scenario("review", [harness.review("block", *(harness.finding(fid, cmd=cmd, expect="never printed")
                                                           for fid, cmd in commands.items())), harness.review("pass")])
        self.drive()
        self.assertEqual(self.dismissed(), list(REFUTED))
        self.assertEqual(self.sql("SELECT verdict, blockers, dismissed FROM reviews ORDER BY round"),
                         [("block", len(STAND), len(REFUTED)), ("pass", 0, 0)])
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        first = self.verdicts()[0]
        self.assertIn("2 command proof(s) re-run, 2 proof(s) dismissed; 0 contract command(s) run", first)
        for fid, (_, reason) in STAND.items():
            self.assertIn(f"{fid}: {reason}", first)
        for fid in REFUTED:
            self.assertNotIn(fid, first)
        self.assertEqual(self.proofs_ran()[0], [(cmd, False) for cmd in commands.values()])

    def judge(self, rc, expect="never printed", **files):
        """(stands, dismissed) of one finding whose command left this exit code and these files in its c<k>."""
        def step_command(ctx, k, *_):
            d = os.path.join(ctx["unit"]["dir"], f"c{k}")
            os.makedirs(d, exist_ok=True)
            for name, file in (("out", "out.json"), ("err", "err.log"), ("memory", "memory")):
                harness.fakelib.write_text(os.path.join(d, file), files.get(name, ""))
            return rc

        dismissed = {}
        with mock.patch.object(steps, "step_command", step_command):
            stands = proofrun._rerun_findings({"unit": {"dir": self.d}}, self.d,
                                              [harness.finding("F1", cmd="x", expect=expect)], dismissed)
        return stands, list(dismissed)

    def test_the_rule_without_a_loop(self):
        kill = "1073741824\nlow 0\nhigh 0\nmax 9\noom 1\noom_kill {}\n"
        for reason, rc, files in (("out of memory", 0, {"memory": kill.format(1)}), ("no exit code", None, {}),
                                  ("exit 124", 124, {}), ("bwrap: no userns", 1, {"err": "bwrap: no userns\n"}),
                                  ("sh: 1: x: not found", 0, {"out": "a\nsh: 1: x: not found\nb\n"}),
                                  ("sh: x: not found", 0, {"out": "no newline", "err": "sh: x: not found\n"})):
            with self.subTest(reason=reason, rc=rc):
                [stands], dismissed = self.judge(rc, **files)
                self.assertRegex(stands, f"^F1: .*{reason}")
                self.assertEqual(dismissed, [])
        for rc, files in ((0, {"memory": kill.format(0)}), (1, {}), (2, {}), (123, {}), (0, {"out": "push: a\n a sh: b\n"})):
            with self.subTest(rc=rc, files=files):
                self.assertEqual(self.judge(rc, **files), ([], ["F1"]))
        self.assertEqual(self.judge(0, "shown", out="shown\n"), ([], []))


if __name__ == "__main__":
    unittest.main()
