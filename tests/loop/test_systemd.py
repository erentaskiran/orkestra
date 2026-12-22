#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/systemd.py.
Run: python3 -I tests/loop/test_systemd.py -v"""
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.step import after


class Issue116WaitingJob(harness.Rounds):
    """#116: a unit lost because systemd never ran its start job says so, and a -twice park carries the reason."""

    JOB = {"unit": "ork-L1-u1.scope", "type": "start", "state": "waiting"}

    def stop(self, unit):
        self.assertEqual(self.sh(self.bin("fake_systemctl.py"), "--user", "stop", unit).returncode, 0)

    def launched(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}, {"hang": True}])
        self.tick()
        self.active("ork-L1-u1")

    def lose(self, unit):
        self.stop(unit)
        self.advance(16)
        self.tick()

    def error(self, seq=1):
        [(outcome, error)] = self.sql("SELECT outcome, error FROM loop_units WHERE seq=?", seq)
        return outcome, error

    def list_jobs_calls(self):
        return [c for c in self.calls("systemctl") if c["command"] == ["list-jobs"]]

    def test_waiting_start_job_is_named_in_the_error(self):
        self.launched()
        self.put("jobs.json", {"7": self.JOB})
        self.lose("ork-L1-u1")
        outcome, error = self.error()
        self.assertEqual(outcome, "lost")
        for part in ("systemd start job 7", "ork-L1-u1.scope", "waiting", "systemctl --user daemon-reexec"):
            self.assertIn(part, error)

    def test_bare_unit_name_job_is_recognised(self):
        self.launched()
        self.put("jobs.json", {"9": {"unit": "ork-L1-u1", "type": "start", "state": "waiting"}})
        self.lose("ork-L1-u1")
        outcome, error = self.error()
        self.assertEqual(outcome, "lost")
        self.assertIn("systemd start job 9", error)
        self.assertIn("daemon-reexec", error)

    def test_no_waiting_job_keeps_the_plain_error(self):
        cases = {
            "no jobs.json": None,
            "empty": {},
            "another unit": {"3": {"unit": "ork-L9-u9.scope", "type": "start", "state": "waiting"}},
            "running": {"4": dict(self.JOB, state="running")},
            "stop job": {"5": dict(self.JOB, type="stop")},
        }
        for name, jobs in cases.items():
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                self.launched()
                if jobs is not None:
                    self.put("jobs.json", jobs)
                self.lose("ork-L1-u1")
                self.assertEqual(self.error(), ("lost", "no rc and the scope is gone"))

    def test_list_jobs_only_when_classified_lost(self):
        self.launched()
        self.advance(5)
        self.tick()
        self.advance(30)
        self.tick()
        self.assertEqual(self.list_jobs_calls(), [])
        self.lose("ork-L1-u1")
        self.assertTrue(self.list_jobs_calls())

    def test_park_detail_carries_the_waiting_job(self):
        self.launched()
        self.put("jobs.json", {"7": self.JOB})
        self.lose("ork-L1-u1")
        self.active("ork-L1-u2")
        self.put("jobs.json", {"8": dict(self.JOB, unit="ork-L1-u2.scope")})
        self.lose("ork-L1-u2")
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='parked' ORDER BY rowid DESC LIMIT 1")
        self.assertTrue(detail.startswith("lost-twice: u2 green: "), detail)
        self.assertIn("systemd start job 8", detail)
        self.assertIn("daemon-reexec", detail)

    def test_launch_writes_systemd_run_err(self):
        self.launched()
        self.assertTrue(os.path.exists(os.path.join(self.udir(1, 1), "systemd-run.err")))

    def test_systemd_run_err_tail_is_appended(self):
        self.launched()
        err = os.path.join(self.udir(1, 1), "systemd-run.err")
        with open(err, "w") as f:
            f.write("l1\nl2\nl3\nl4\n")
        self.lose("ork-L1-u1")
        outcome, error = self.error()
        self.assertEqual(outcome, "lost")
        self.assertTrue(error.startswith("no rc and the scope is gone"))
        for part in ("l2", "l3", "l4"):
            self.assertIn(part, error)
        self.assertNotIn("l1", error)

    def test_empty_systemd_run_err_appends_nothing(self):
        self.launched()
        with open(os.path.join(self.udir(1, 1), "systemd-run.err"), "w"):
            pass
        self.lose("ork-L1-u1")
        self.assertEqual(self.error(), ("lost", "no rc and the scope is gone"))

    def test_step_lost_twice_carries_the_unit_error(self):
        self.launched()
        self.stop("ork-L1-u1")
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        c.row_factory = sqlite3.Row
        c.execute("UPDATE loop_units SET kind='step', role='commit', outcome='lost', error='first' WHERE seq=1")
        c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome, error, retry_of)"
                  " SELECT loop, 2, 'step', 'commit', phase, 'ork-L1-u2', dir, started, 'lost',"
                  " 'no rc and the scope is gone', id FROM loop_units WHERE seq=1")
        c.commit()
        u = c.execute("SELECT * FROM loop_units WHERE seq=2").fetchone()
        after.step_after(c, 1, u, "lost", None)
        c.commit()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='parked' ORDER BY rowid DESC LIMIT 1")
        self.assertTrue(detail.startswith("lost-twice: u2 commit: no rc and the scope is gone"), detail)
        c.close()


if __name__ == "__main__":
    unittest.main()
