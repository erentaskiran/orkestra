#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/control.py: `ork loop resume --allow-file` lets one loop change the named files.
Run: python3 -I cli/tests/loop/test_control_allowfile.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
import orkfork
from orkloop.loop import store

COLD_STARTS = 1, "loop answer reads the answer from stdin, which self.ork cannot give"

OLD, FIXED, UNTOUCHED = "tests/test_old.py", "tests/test_fixed.py", "src/m.txt"
ACCEPT = "test -f src/x.py"
BRIEF = f"ROLE: implement\nTASK: set x\nEDIT: none\nCREATE: src/x.py\nACCEPT: {ACCEPT}"
ANSWER = f"Yes: --allow-file a.txt --allow-file {OLD}\nEDIT: a.txt, {OLD}"
ALLOW = ("--allow-file", "a.txt", "--allow-file", OLD, "--allow-file", UNTOUCHED)
BOTH = (f"(T5): {OLD}\n", f"files outside EDIT/CREATE: a.txt, {OLD}")


class AllowFile(harness.Flow):
    def begin(self, *settings):
        for path in (OLD, "ci/x.yml"):
            fakelib.write_text(os.path.join(self.repo, path), "old\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "more files")
        self.git("push", "-q", "origin", "main")
        self.sql("UPDATE tasks SET brief_text=?, accept=?", BRIEF, ACCEPT)
        return self.started(*settings)[:2]

    def start(self, *args):
        self.ork("brief-check", "j", "1")
        return super().start(*args)

    def git(self, *args, wt=None):
        return harness.run("git", "-C", wt or self.repo, *args)

    def green(self, i, sh=""):
        return dict(harness.green(i), sh=f"echo {i} >> {OLD}; {sh or f'echo {i} >> a.txt'}")

    def resume(self, *args, code=0):
        return self.ork("loop", "resume", "L1", *args, code=code)

    def kept(self):
        return [self.sql(f"SELECT * FROM {table} ORDER BY rowid") for table in ("loops", "events", "dossier", "tasks")]

    def drive_on(self, units, lid=1):
        """Run the next units of the loop, and no more than these."""
        [(last,)] = self.sql("SELECT COALESCE(MAX(seq), 0) FROM loop_units WHERE loop=?", lid)
        self.drive(stop_at=last + units + 1, lid=lid)

    def refused_by_verify(self, units, *needles, lid=1):
        self.drive_on(units, lid)
        said = self.rounds()[-1] + "\n" if self.rounds() else "no verify failed"
        self.assertEqual(self.loop_row(lid)[:3], ("verify", "parked", "max-rounds"), f"verify must refuse here; the last refusal: {said}")
        for needle in needles:
            self.assertIn(needle, said)
        return said

    def test_only_the_option_lets_this_loop_change_the_files(self):
        self.begin("loop.max_rounds=1")
        self.scenario("contract", [{"out": harness.result(harness.FLOW_CONTRACT)}] * 3)
        self.scenario("green", [self.green(1), self.green(2, "rm a.txt; mkdir a.txt; echo 2 > a.txt/x"),
                                self.green(3, "rm -r a.txt; echo 3 > a.txt"), self.green(4)])
        self.scenario("review", [harness.review("pass")])
        self.scenario("acceptance", [{"hang": True}])
        self.refused_by_verify(5, *BOTH)
        [(updated,)] = self.sql("SELECT updated FROM loops")
        since = store.since(updated, [ended for (ended,) in self.sql("SELECT ended FROM loop_units")])
        answered = self.sh(sys.executable, harness.ORK, "loop", "answer", "L1", "--since", str(since), stdin=ANSWER)
        self.assertEqual(answered.returncode, 0, answered.stderr)
        self.refused_by_verify(1, *BOTH)

        before = self.ork("log", "-n", "999").splitlines()
        self.resume("--phase", "contract", *ALLOW)
        logged = [line for line in self.ork("log", "-n", "999").splitlines()[len(before):] if " L1 " in line]
        for path in ("a.txt", OLD, UNTOUCHED):
            self.assertIn(path, "\n".join(logged))
        said = self.refused_by_verify(5, "files outside EDIT/CREATE: a.txt/x\n")
        self.assertNotIn("(T5)", said)
        self.resume("--phase", "green")
        self.drive_on(6)
        self.assertEqual(self.loop_row()[:2], ("acceptance", "running"), self.rounds()[-1])
        for role, first in (("contract", 1), ("green", 1), ("review", 0), ("acceptance", 0)):
            told = [UNTOUCHED in prompt for prompt in self.prompts(role)]
            self.assertEqual(told, [n >= first for n in range(len(told))], f"which {role} prompts name {UNTOUCHED}")

        self.ork("loop", "cancel", "L1")
        self.start(1, "start")
        self.refused_by_verify(6, *BOTH, lid=2)

    def test_with_tdd_on_and_a_file_in_a_later_call(self):
        self.begin("loop.tdd=on")
        self.sql("UPDATE loops SET phase='red', state='parked', park_reason='question'")
        dotted = orkfork.run(["loop", "resume", "L1", "--allow-file", UNTOUCHED, "--allow-file", "./a.txt"], self.env)
        self.assertIn(dotted.returncode, (0, 3), f"./a.txt must be allowed as a.txt or refused: {dotted.stderr}")
        if dotted.returncode:
            self.resume("--allow-file", UNTOUCHED, "--allow-file", "a.txt")
        self.scenario("red", [{"out": harness.result({})}] * 2)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("red", "parked", "invalid-twice"))
        self.assertEqual([UNTOUCHED in prompt for prompt in self.prompts("red")], [True] * 2, f"which red prompts name {UNTOUCHED}")
        self.sql("UPDATE loops SET phase='green'")
        self.resume("--allow-file", OLD)
        self.scenario("green", [self.green(1), {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive_on(3)
        self.assertEqual((self.loop_row()[0], self.rounds()), ("review", []), "the files of both calls are allowed")

    def test_what_is_refused_and_a_paused_loop(self):
        aid, wt = self.begin("loop.protected_globs=ci/**")
        fakelib.write_text(os.path.join(wt, FIXED), "fixed\n")
        self.git("add", "-A", wt=wt)
        self.git("commit", "-qm", "brief", wt=wt)
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'brief')", self.git("rev-parse", "HEAD", wt=wt))
        for path in ("a.txt", "src/x.py"):
            fakelib.write_text(os.path.join(wt, path), "by hand\n")
        self.git("add", "-A", wt=wt)
        self.git("commit", "-qm", "by hand", wt=wt)
        self.assertIn("files outside EDIT/CREATE: a.txt\n", self.ork("verify", aid, code=1))
        cases = [("parked", (), path, reason) for path, reason in (
            (FIXED, "fixed test"), ("ci/x.yml", "loop.protected_globs"), ("./ci/x.yml", ""), (".git/config", ""),
            (".claude/settings.json", ""), (".mcp.json", ""), ("CLAUDE.local.md", ""), ("src", ""), (".", ""),
            ("src/*.txt", ""), ("../a.txt", ""), ("/a.txt", ""))]
        cases += [("running", ("--set", "loop.round_timeout_min=7"), UNTOUCHED, "running"), ("queued", ("--take-job-suite",), UNTOUCHED, "queued")]
        for state, more, path, reason in cases:
            with self.subTest(state=state, path=path):
                self.sql("UPDATE loops SET phase='green', state=?, park_reason=NULL", state)
                before = self.kept()
                got = orkfork.run(["loop", "resume", "L1", *more, "--allow-file", "a.txt", "--allow-file", path], self.env)
                self.assertEqual((got.returncode, self.kept() == before), (3, True), f"(exit code, nothing changed): {got.stdout}{got.stderr}")
                self.assertIn(reason or path, got.stderr)
        self.sql("UPDATE loops SET state='paused'")
        self.resume("--allow-file", "a.txt")
        self.assertEqual(self.loop_row()[1], "running")
        self.assertIn("VERIFIED", self.ork("verify", aid))


if __name__ == "__main__":
    unittest.main()
