#!/usr/bin/env python3
"""Tests for the scope check of `ork verify` by hand on the attempt of a loop with open challenge findings.
Run: python3 -I cli/tests/attempt/test_verify_findings.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib


FIXED, OLD, RED, NEW = "tests/test_x.py", "tests/test_old.py", "tests/test_red.py", "tests/test_zero.py"
FINDING = {"id": "F1", "blocks": False, "text": "x = 0 is wrong", "if_ignored": "a division by zero", "evidence": "e"}
FORBIDDEN = ["src/y.py", "tests/latest.py", "tests/sub/test_y.py", "tests/test_kept.py", "tests/test_y.txt", OLD, FIXED]


class OpenFindings(harness.Steps):
    def commit(self, repo, role, *paths):
        """Commit paths in repo as a round of L1 with this role would; the commit."""
        for path in paths:
            fakelib.write_text(os.path.join(repo, path), role)
        for args in (("add", "-A"), ("commit", "-qm", role)):
            harness.run("git", "-C", repo, *args)
        sha = harness.run("git", "-C", repo, "rev-parse", "HEAD")
        self.sql("INSERT OR REPLACE INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, ?)", sha, role)
        return sha

    def rounds(self, *rounds):
        """The accepted rounds of L1, each a role and its findings."""
        self.sql("DELETE FROM loop_units")
        for seq, (role, *findings) in enumerate(rounds, 1):
            d = self.udir(1, seq)
            fakelib.write_text(os.path.join(d, "out.json"), json.dumps(harness.result({"status": "done", "findings": findings})))
            self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, outcome) VALUES(1, ?, 'round', ?, ?, ?, 'ok')",
                     seq, role, role, d)

    def test_which_files_need_no_line_in_edit_or_create(self):
        self.commit(self.repo, "base", OLD)
        aid, wt = self.started("loop.protected_globs=tests/test_kept*")[:2]
        self.ork("plan-set", "j", "--loop", "loop.protected_globs=other")
        self.sql("UPDATE tasks SET brief_text=?", f"ROLE: implement\nEDIT: src/x.py\nCREATE: none\nFIXED TESTS: {FIXED}\n")
        start = self.commit(wt, "brief", FIXED)
        brief, quiet, found, green = ("brief",), ("challenge",), ("challenge", FINDING), ("green", "src/x.py", NEW)
        for name, rounds, state, commits, refused in (
                ("an open finding", (brief, found, quiet), "parked", [green], []),
                ("a brief round after the finding", (brief, found, brief, quiet), "parked", [green], [NEW]),
                ("a cancelled loop", (brief, found), "cancelled", [green], [FIXED, NEW]),
                ("other files", (brief, found), "parked", [("red", RED), (*green, *FORBIDDEN)], [RED, *FORBIDDEN])):
            with self.subTest(name=name):
                harness.run("git", "-C", wt, "reset", "-q", "--hard", start)
                for commit in commits:
                    self.commit(wt, *commit)
                self.rounds(*rounds)
                self.sql("UPDATE loops SET state=?", state)
                self.sql("UPDATE attempts SET state='live'")
                out = self.ork("verify", aid, code=1 if refused else 0)
                said = [line for line in out.splitlines() if line.startswith("- ")]
                self.assertEqual(said, ["- files outside EDIT/CREATE: " + ", ".join(sorted(refused))] if refused else [], out)
                self.assertEqual(self.sql("SELECT state FROM attempts"), [("live" if refused else "verified",)])


if __name__ == "__main__":
    unittest.main()
