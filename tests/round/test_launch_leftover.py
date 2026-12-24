#!/usr/bin/env python3
"""Tests for scripts/orkloop/round/launch.py: a new round or step of a loop beside the folders of later units, after an older ork.db
was put back (#675).
Run: python3 -I tests/round/test_launch_leftover.py -v"""
import json
import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.claims import claimflow
from orkloop.state import core


PASSED = {"event": "pass", "detail": "old"}
ROUND = harness.result(harness.CONTRACT, usd=7)


class Issue675LoopUnits(harness.Claims):
    """#675: the rows of ork.db end before the folders below loops/L<id> do. With /bin/false for systemd-run nothing runs, so
    a unit has only what its folder held before."""

    def leave(self, name, out, rc="0\n", locked=False):
        """The folder of a unit of L1 that ended after the copy of ork.db was made."""
        folder = os.path.join(self.env["ORK_STATE"], "loops", "L1", name)
        os.makedirs(os.path.join(folder, "junit", "sub"))
        for file, text in (("out.json", json.dumps(out)), ("err.log", "old error\n"), ("prompt.txt", "old prompt"), ("peak", "4096\n"),
                           ("memory", "1024\noom 1\noom_kill 1\n"), ("systemd-run.err", "old reason\n"), ("rc", rc),
                           (os.path.join("junit", "sub", "old.xml"), "<old/>")):
            with open(os.path.join(folder, file), "w") as f:
                f.write(text)
        if locked:
            inner = os.path.join(folder, "junit", "sub")
            os.chmod(inner, 0)
            self.addCleanup(self.unlock, inner)

    def unlock(self, inner):
        if os.path.exists(inner):
            os.chmod(inner, 0o700)
        shutil.rmtree(self.d, ignore_errors=True)

    def nothing_runs(self):
        self.env["ORK_SYSTEMD_RUN"] = "/bin/false"

    def units(self):
        return self.sql("SELECT role, outcome, error, peak_bytes FROM loop_units ORDER BY id")

    def loop(self):
        return self.sql("SELECT phase, state, park_reason, total_rounds, usd FROM loops WHERE id=1")[0]

    def stays_open(self, role):
        """Three ticks: the first starts the unit, the others find it running. The loop is where it was."""
        phase = self.loop()[0]
        said = "".join(self.tick(post=False) for _ in range(3))
        self.assertEqual(self.units(), [(role, None, None, None)], said)
        phase_now, state, reason, rounds, usd = self.loop()
        self.assertEqual((phase_now, state, reason, rounds or 0, usd or 0), (phase, "running", None, 0, 0), said)

    def test_a_running_step_of_a_loop_stays_open_beside_an_old_result(self):
        self.nothing_runs()
        self.start(phase="start")
        self.leave("u1", PASSED)
        self.stays_open("start")

    def test_a_running_round_stays_open_beside_an_old_result(self):
        self.nothing_runs()
        self.start()
        self.sql("UPDATE loops SET seq=2")
        self.leave("u2", ROUND)
        self.leave("u3", ROUND)
        self.stays_open("contract")
        kept = harness.read_file(os.path.join(self.udir(1, 2), "out.json"))
        self.assertEqual(kept, json.dumps(ROUND), "the folder of a unit that ork.db knows is left alone")

    def test_a_locked_folder_in_an_old_folder_does_not_keep_a_unit_from_its_start(self):
        self.nothing_runs()
        self.start(phase="start")
        self.leave("u1", PASSED, locked=True)
        self.stays_open("start")

    def test_a_locked_folder_in_an_old_folder_does_not_keep_a_round_from_its_start(self):
        self.nothing_runs()
        self.start()
        self.leave("u1", ROUND, locked=True)
        self.stays_open("contract")

    def test_a_round_that_never_started_is_lost_without_the_old_reasons(self):
        self.nothing_runs()
        self.start()
        self.leave("u1", ROUND)
        self.tick(post=False)
        self.advance(3600)
        self.tick(post=False)
        self.assertEqual(self.units()[0], ("contract", "lost", "no rc and the scope is gone", None))
        self.assertEqual(self.loop()[4] or 0, 0)

    def test_a_round_ends_with_its_own_result(self):
        self.start()
        self.leave("u1", ROUND)
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT, usd=0.5)}])
        self.tick(post=False)
        self.ork("loop", "pause", "L1")
        [(folder,)] = self.sql("SELECT dir FROM loop_units")
        self.until(lambda: harness.read_file(os.path.join(folder, "rc")).endswith("\n"), "rc of the new round")
        self.tick(post=False)
        self.assertEqual([(role, outcome) for role, outcome, _, _ in self.units()], [("contract", "ok")])
        self.assertEqual(self.loop()[3:], (1, 0.5))

    def test_a_running_claim_check_stays_open_beside_an_old_verdict(self):
        self.nothing_runs()
        self.start()
        self.sql("UPDATE loops SET state='paused'")
        self.sql("INSERT INTO claims(loop, kind, target, title, body, evidence, state, ts)"
                 " VALUES(1, 'issue', 'project', 't', 'b', 'src/m.txt:1', 'verifying', 'x')")
        with mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            claimflow._write_json(1, claimflow.CONTEXT, {"forge": "github", "repo": "o/r", "visibility": "PRIVATE", "issues": [],
                                                         "files": []})
        self.leave("claim1-1", harness.verdict("confirmed")["out"])
        said = "".join(self.tick(post=False) for _ in range(3))
        self.assertEqual(self.units(), [("claim_verify", None, None, None)], said)
        self.assertEqual(self.sql("SELECT state, verdict FROM claims"), [("verifying", None)], said)


if __name__ == "__main__":
    unittest.main()
