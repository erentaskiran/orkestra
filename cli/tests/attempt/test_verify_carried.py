#!/usr/bin/env python3
"""Tests for which files of a loop's attempt `ork verify` by hand accepts outside EDIT and CREATE: the fixed test on a
synced base or with another mode, a done loop, and a finding of the step wrong.
Run: python3 -I cli/tests/attempt/test_verify_carried.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib


FIXED, NEW = "tests/test_x.py", "tests/test_zero.py"
FINDING = {"id": "F1", "blocks": False, "text": "x = 0 is wrong", "if_ignored": "a division by zero", "evidence": "e"}


class Carried(harness.Steps):
    def git(self, repo, *args):
        return harness.run("git", "-C", repo, *args).strip()

    def commit(self, repo, role):
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", role)
        sha = self.git(repo, "rev-parse", "HEAD")
        self.sql("INSERT OR REPLACE INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, ?)", sha, role)
        return sha

    def challenge(self, found, wrong):
        self.sql("DELETE FROM loop_units")
        for seq, role in enumerate(("brief", "challenge"), 1):
            d = self.udir(1, seq)
            findings = found if role == "challenge" else []
            fakelib.write_text(os.path.join(d, "out.json"),
                               json.dumps(harness.result({"status": "done", "findings": findings})))
            if role == "challenge":
                fakelib.write_text(os.path.join(d, "wrong.json"), json.dumps({"findings": wrong}))
            self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, outcome) VALUES(1, ?, 'round', ?, ?, ?, 'ok')",
                     seq, role, role, d)

    def test_what_the_scope_line_names(self):
        aid, wt, base = self.started()[:3]
        self.sql("UPDATE tasks SET brief_text=?", f"ROLE: implement\nEDIT: src/x.py\nCREATE: none\nFIXED TESTS: {FIXED}\n")
        fakelib.write_text(os.path.join(wt, FIXED), "brief")
        start = self.commit(wt, "brief")

        def new_test():
            fakelib.write_text(os.path.join(wt, NEW), "green")
            self.commit(wt, "green")

        def executable():
            os.chmod(os.path.join(wt, FIXED), 0o755)
            self.commit(wt, "green")

        def synced():
            branch = self.git(wt, "branch", "--show-current")
            self.git(wt, "checkout", "-q", "--detach", base)
            fakelib.write_text(os.path.join(wt, FIXED), "of the base")
            self.git(wt, "add", "-A")
            self.git(wt, "commit", "-qm", "base")
            newer = self.git(wt, "rev-parse", "HEAD")
            self.git(wt, "checkout", "-q", branch)
            self.git(wt, "merge", "-q", "--no-ff", "-s", "ours", "-m", "sync", newer)
            self.sql("UPDATE attempts SET base_sha=?", newer)

        for name, change, found, wrong, state, refused in (
                ("the base has another fixed test", synced, [FINDING], [], "parked", [FIXED]),
                ("another file mode", executable, [FINDING], [], "parked", [FIXED]),
                ("a done loop", new_test, [FINDING], [], "done", [FIXED, NEW]),
                ("a finding of the step wrong", new_test, [], [FINDING], "parked", [])):
            with self.subTest(name=name):
                self.git(wt, "reset", "-q", "--hard", start)
                self.sql("UPDATE attempts SET base_sha=?, state='live'", base)
                change()
                self.challenge(found, wrong)
                self.sql("UPDATE loops SET state=?", state)
                out = self.ork("verify", aid, code=1 if refused else 0)
                said = [line for line in out.splitlines() if line.startswith("- ")]
                self.assertEqual(said, ["- files outside EDIT/CREATE: " + ", ".join(refused)] if refused else [], out)
                self.assertEqual(self.sql("SELECT state FROM attempts"), [("live" if refused else "verified",)])


if __name__ == "__main__":
    unittest.main()
