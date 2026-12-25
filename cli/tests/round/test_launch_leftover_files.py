#!/usr/bin/env python3
"""Tests for scripts/orkloop/round/launch.py: nothing that an earlier unit left in its folder, whatever its name, reaches a new unit,
also when ork is killed while it starts one (#675).
Run: python3 -I tests/round/test_launch_leftover_files.py -v"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import orkfork
from orkloop.claims import claimflow
from orkloop.state import core


MARK = "of-an-earlier-unit"
NAMES = ("verify.json", "commit.json", "wrong.json", "checks.json", "brief.json", "unknown.bin", "rc", "out.json", "err.log",
         "prompt.txt", "handled", "rows.json", "gate_closed", "peak", "memory", "systemd-run.err",
         os.path.join("c1", "rc"), os.path.join("c1", "peak"), os.path.join("junit", "old.xml"),
         os.path.join("unknown.d", "file"))
KILLED = """import os, sys
sys.path.insert(0, sys.argv.pop(1))
import ork
from orkloop import cli
from orkloop.state import core
real = core.event
def event(c, job, ref, kind, *rest):
    if kind == "unit-start":
        os._exit(9)
    return real(c, job, ref, kind, *rest)
core.event = event
sys.exit(cli.main(sys.argv[1:]))
"""


class Issue675LeftFiles(harness.Claims):
    def nothing_runs(self):
        self.env["ORK_SYSTEMD_RUN"] = "/bin/false"

    def unlock(self):
        for top, folders, _ in os.walk(os.path.join(self.env["ORK_STATE"], "loops")):
            for path in (os.path.join(top, name) for name in folders):
                if not os.path.islink(path):
                    os.chmod(path, 0o700)

    def claim_due(self):
        self.start()
        self.sql("UPDATE loops SET state='paused'")
        self.sql("INSERT INTO claims(loop, kind, target, title, body, evidence, state, ts)"
                 " VALUES(1, 'issue', 'project', 't', 'b', 'src/m.txt:1', 'verifying', 'x')")
        with mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            claimflow._write_json(1, claimflow.CONTEXT, {"forge": "github", "repo": "o/r", "visibility": "PRIVATE", "issues": [],
                                                         "files": []})

    def leave(self, owner, name, locked=None):
        folder = os.path.join(self.env["ORK_STATE"], "loops", owner, name)
        for file in NAMES:
            path = os.path.join(folder, file)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if not os.path.exists(path):
                with open(path, "w") as f:
                    f.write(MARK)
        self.addCleanup(self.unlock)
        if locked is not None:
            os.chmod(os.path.join(folder, "unknown.d"), locked)

    def assert_nothing_old(self, role):
        [(folder, outcome)] = self.sql("SELECT dir, outcome FROM loop_units WHERE role=?", role)
        self.assertIsNone(outcome)
        for file in NAMES:
            path = os.path.join(folder, file)
            if os.path.exists(path):
                self.assertNotIn(MARK, harness.read_file(path), file)
        for name in ("verify.json", "commit.json", "wrong.json", "checks.json", "brief.json", "unknown.bin", "unknown.d", "c1", "junit"):
            self.assertFalse(os.path.exists(os.path.join(folder, name)), name)

    def post_due(self):
        self.orks(["config-set", "notify.cmd", "true"])
        self.sql("INSERT INTO outbox(kind, payload, state, attempts, next_at, ts) VALUES('notify', ?, 'pending', 0, '', 'x')",
                 json.dumps({"reason": "r"}))

    def killed_tick(self):
        self.seed_check()
        p = orkfork.run([os.path.dirname(harness.ORK), "loop", "runner", "--once"], self.env, code=KILLED)
        self.assertEqual(p.returncode, 9, p.stdout + p.stderr)

    def test_a_post_step_gets_nothing_old(self):
        self.nothing_runs()
        self.post_due()
        self.leave("L0", "u1")
        self.tick()
        self.assert_nothing_old("post")

    def test_a_step_of_a_loop_gets_nothing_old(self):
        self.nothing_runs()
        self.start(phase="start")
        self.leave("L1", "u1")
        self.tick(post=False)
        self.tick(post=False)
        self.assert_nothing_old("start")

    def test_a_round_gets_nothing_old(self):
        self.nothing_runs()
        self.start()
        self.leave("L1", "u1")
        self.tick(post=False)
        self.assert_nothing_old("contract")

    def test_a_claim_check_gets_nothing_old(self):
        self.nothing_runs()
        self.claim_due()
        self.leave("L1", "claim1-1")
        self.tick(post=False)
        self.assert_nothing_old("claim_verify")

    def test_a_post_step_starts_anew_after_ork_was_killed_in_a_start(self):
        for mode in (0, 0o500):
            with self.subTest(mode=mode):
                self.nothing_runs()
                self.sql("DELETE FROM loop_units")
                self.sql("DELETE FROM outbox")
                self.post_due()
                self.leave("L0", "u1", locked=mode)
                self.killed_tick()
                self.assertEqual(self.sql("SELECT * FROM loop_units"), [])
                self.leave("L0", "u1")
                self.tick()
                self.assert_nothing_old("post")

    def test_a_round_starts_anew_after_ork_was_killed_in_a_start(self):
        self.nothing_runs()
        self.start()
        self.leave("L1", "u1", locked=0o500)
        self.killed_tick()
        self.assertEqual(self.sql("SELECT * FROM loop_units"), [])
        self.leave("L1", "u1")
        self.tick(post=False)
        self.assert_nothing_old("contract")


if __name__ == "__main__":
    unittest.main()
