#!/usr/bin/env python3
"""Cases of `ork loop resume --allow-file` beside cli/tests/loop/test_control_allowfile.py.
Run: python3 -I cli/tests/loop/test_control_allowfile_cases.py -v"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
import orkfork
from orkloop.loop import store
from orkloop.round import launch
from orkloop.state import core, schema

FIXED, UNTOUCHED = "tests/test_fixed.py", "src/m.txt"
ROLES = ("brief", "challenge", "judge")


class AllowFileCases(harness.Flow):
    def setUp(self):
        super().setUp()
        _, wt = self.started("loop.protected_globs=ci/**")[:2]
        fakelib.write_text(os.path.join(wt, FIXED), "fixed\n")
        harness.run("git", "-C", wt, "add", "-A")
        harness.run("git", "-C", wt, "commit", "-qm", "brief")
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'brief')",
                 harness.run("git", "-C", wt, "rev-parse", "HEAD"))
        self.sql("UPDATE loops SET phase='green', state='parked', park_reason='question'")

    def kept(self):
        return [self.sql(f"SELECT * FROM {table} ORDER BY rowid") for table in ("loops", "events", "dossier", "tasks", "loop_allowed")]

    def told(self):
        with mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            c = schema.db()
        self.addCleanup(c.close)
        loop = c.execute("SELECT * FROM loops WHERE id=1").fetchone()
        cfg = store.loop_cfg(c, loop)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            return {role: UNTOUCHED in launch.loop_prompt(c, store.loop_state(c, loop, cfg), cfg, role, 9, None)
                    for role in ROLES}

    def test_another_spelling_does_not_get_past_a_refusal(self):
        before = self.kept()
        for path in ("./.mcp.json", "./.claude/settings.json", "./.git/config", "./CLAUDE.local.md", f"./{FIXED}"):
            with self.subTest(path=path):
                got = orkfork.run(["loop", "resume", "L1", "--allow-file", path], self.env)
                self.assertEqual((got.returncode, self.kept() == before), (3, True), got.stdout + got.stderr)

    def test_brief_challenge_and_judge_are_told(self):
        self.assertEqual(self.told(), dict.fromkeys(ROLES, False))
        self.ork("loop", "resume", "L1", "--allow-file", UNTOUCHED)
        self.assertEqual(self.told(), dict.fromkeys(ROLES, True))


if __name__ == "__main__":
    unittest.main()
