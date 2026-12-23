#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/tick.py.
Run: python3 -I tests/loop/test_tick.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import store, tick
from orkloop.round import launch
from orkloop.state import schema


class RunnerRecovery(harness.Rounds):
    """V-Q3: lost and timed-out units after the runner died; V-Q8: one loop's error never stops the others."""

    def stop(self, unit):
        self.assertEqual(self.sh(self.bin("fake_systemctl.py"), "--user", "stop", unit).returncode, 0)

    def test_lost_twice(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}, {"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        self.stop("ork-L1-u1")
        self.advance(16)
        self.tick()
        u1, u2 = self.show()["units"]
        self.assertEqual((u1["outcome"], u2["outcome"]), ("lost", None))
        self.assertNotEqual(u1["session"], u2["session"])
        self.assertEqual(self.sql("SELECT retry_of FROM loop_units WHERE seq=2"), [(1,)])
        self.active("ork-L1-u2")
        self.stop("ork-L1-u2")
        self.advance(16)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        self.assertEqual([u["outcome"] for u in self.show()["units"]], ["lost", "lost"])
        self.assertFalse(os.path.exists(os.path.join(self.udir(1, 1), "rc")))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='parked' ORDER BY rowid DESC LIMIT 1")
        self.assertTrue(detail.startswith("lost-twice: u2 green: no rc and the scope is gone"), detail)

    def test_timeout_resets_the_scope(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        self.stop("ork-L1-u1")
        self.edit_units(lambda u: u["ork-L1-u1"].update(ActiveState="failed", Result="timeout"))
        self.advance(16)
        self.tick()
        u1, u2 = self.show()["units"]
        self.assertEqual((u1["outcome"], u2["outcome"]), ("timeout", None))
        resets = [c["args"] for c in self.calls("systemctl") if c["command"] == ["reset-failed"]]
        self.assertIn(["ork-L1-u1"], resets)
        self.assertNotIn("ork-L1-u1", self.state("units.json"))

    def test_timeout_ignores_a_waiting_start_job(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        self.stop("ork-L1-u1")
        self.edit_units(lambda u: u["ork-L1-u1"].update(ActiveState="failed", Result="timeout"))
        self.put("jobs.json", {"7": {"unit": "ork-L1-u1.scope", "type": "start", "state": "waiting"}})
        self.advance(16)
        self.tick()
        [(outcome, error)] = self.sql("SELECT outcome, error FROM loop_units WHERE seq=1")
        self.assertEqual((outcome, error), ("timeout", "no rc and the scope is failed with Result=timeout"))
        resets = [c["args"] for c in self.calls("systemctl") if c["command"] == ["reset-failed"]]
        self.assertIn(["ork-L1-u1"], resets)
        self.assertNotIn(["list-jobs"], [c["command"] for c in self.calls("systemctl")])

    def test_not_yet_visible_is_not_lost(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.env["ORK_SYSTEMD_RUN"] = "true"
        self.tick()
        self.env["ORK_SYSTEMD_RUN"] = self.bin("fake_systemd_run.py")
        self.advance(5)
        self.tick()
        [u] = self.show()["units"]
        self.assertIsNone(u["outcome"])
        self.assertEqual(self.calls("systemd_run"), [])
        self.advance(11)
        self.tick()
        self.assertEqual([u["outcome"] for u in self.show()["units"]], ["lost", None])

    def test_corrupt_config_parks_only_that_loop(self):
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.start(1)
        self.start(2)
        self.sql("UPDATE loops SET config='{not json' WHERE id=1")
        out = self.tick()
        self.assertIn("L1: parked loop-error", out)
        self.assertEqual(self.loop_row(1)[:3], ("contract", "parked", "loop-error"))
        self.assertEqual(self.loop_row(2)[:2], ("contract", "running"))
        self.assertEqual(self.sql("SELECT loop, seq FROM loop_units"), [(2, 1)])
        self.until(lambda: self.calls("systemd_run"), "L2 launched")
        self.assertEqual([c["unit"] for c in self.calls("systemd_run")], ["ork-L2-u1"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE ref='L1' AND kind='loop-error'"), [(1,)])

    def in_process(self):
        from unittest import mock
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        return harness.load_ork()

    def patch_start_next(self, ork, fn):
        """loop_tick lives in orkloop.runner, cached across load_ork() calls: patch it there, undo on cleanup."""
        from unittest import mock
        patch = mock.patch.object(launch, "loop_start_next", fn)
        patch.start()
        self.addCleanup(patch.stop)

    def test_database_locked_is_retried_next_tick(self):
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.ork("task-add", "j", "3", "--title", "t3", "--accept", "true")
        for n in (1, 2, 3):
            self.start(n)
        ork = self.in_process()
        self.seed_check()
        real, failed = launch.loop_start_next, []

        def flaky(c, lid, prof):
            if lid == 3 and len(failed) < 2:
                failed.append(lid)
                raise schema.sqlite3.OperationalError("database is locked")
            return real(c, lid, prof)
        self.patch_start_next(ork, flaky)
        tick.loop_tick()
        self.until(lambda: len(self.calls("systemd_run")) == 2, "L1 and L2 launched")
        tick.loop_tick()
        self.assertEqual(self.loop_row(3)[:2], ("contract", "running"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=3"), [(0,)])
        tick.loop_tick()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=3"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='loop-error'"), [(0,)])

    def test_transient_error_parks_after_three_ticks(self):
        self.start(1)
        ork = self.in_process()
        self.seed_check()

        def locked_db(c, lid, prof):
            raise schema.sqlite3.OperationalError("database is locked")
        self.patch_start_next(ork, locked_db)
        for _ in range(3):
            tick.loop_tick()
            self.assertEqual(self.loop_row()[:2], ("contract", "running"))
        tick.loop_tick()
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "loop-error"))

    def test_park_failing_too_does_not_stop_the_runner(self):
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.start(2)
        ork = self.in_process()
        self.seed_check()
        real = launch.loop_start_next
        from unittest import mock

        def locked_db(*a):
            raise schema.sqlite3.OperationalError("database is locked")

        def start_next(c, lid, prof):
            if lid == 1:
                locked_db()
            return real(c, lid, prof)
        self.patch_start_next(ork, start_next)
        patch = mock.patch.object(store, "loop_park", locked_db)
        patch.start()
        self.addCleanup(patch.stop)
        for _ in range(4):
            tick.loop_tick()
        self.assertEqual(self.loop_row(1)[:2], ("contract", "running"))
        self.assertEqual(self.sql("SELECT loop, seq FROM loop_units"), [(2, 1)])
        patch.stop()
        tick.loop_tick()
        self.assertEqual(self.loop_row(1)[:3], ("contract", "parked", "loop-error"))


class UnreadableTask(harness.Queue):
    def test_a_queued_loop_whose_task_cannot_be_read_parks_alone(self):
        bad, good = self.enqueue(2, "--prio", "5"), self.enqueue(3)
        self.sql("UPDATE tasks SET after='x' WHERE n=2")
        out = self.tick(post=False)
        self.assertIn(f"L{bad}: parked loop-error: ValueError: invalid literal for int()", out)
        self.assertEqual(self.loop_row(bad)[1:3], ("parked", "loop-error"))
        self.assertEqual(self.unit_loops(), [good])

    def test_every_unreadable_queued_loop_parks_once(self):
        self.hold_start_steps()
        first, good, last = self.enqueue(2), self.enqueue(3), self.enqueue(4)
        self.sql("UPDATE tasks SET after='x' WHERE n IN (2, 4)")
        self.tick(post=False)
        later = self.tick(post=False)
        self.assertEqual([self.loop_row(lid)[1:3] for lid in (first, last)], [("parked", "loop-error")] * 2)
        self.assertNotEqual(self.loop_row(good)[1], "parked")
        self.assertNotIn("parked loop-error", later)


class Issue91GateClosedWithoutCheck(harness.Queue):
    """Issue #91 (design §7.5): with no runner check recorded the tick starts no unit and says why."""

    def tick_unseeded(self):
        return self.ork("loop", "runner", "--once")

    def check_path(self):
        return os.path.join(self.env["ORK_STATE"], "runner-check.json")

    def assert_closed(self, out):
        self.assertIn("ork loop runner --check", out)
        self.assertIn("no unit starts this tick", out)
        self.assertNotIn("did not pass", out)
        self.assertEqual(self.unit_loops(), [])
        self.assertEqual(self.calls("systemd_run"), [])
        self.assertFalse(os.path.exists(self.check_path()))
        self.assertEqual(self.loop_row()[1], "queued")

    def test_missing_check_starts_no_unit_then_passing_check_starts_it(self):
        self.enqueue(1)
        self.assertFalse(os.path.exists(self.check_path()))
        self.assert_closed(self.tick_unseeded())
        with open(self.check_path(), "w") as f:
            json.dump({"ok": True, "failed": [], "cli": self.cli_identity(), "enableWeakerNestedSandbox": False}, f)
        self.tick_unseeded()
        self.assertEqual(self.unit_loops(), [1])

    def test_malformed_check_starts_no_unit(self):
        self.enqueue(1)
        os.makedirs(os.path.dirname(self.check_path()), exist_ok=True)
        with open(self.check_path(), "w") as f:
            f.write("{not json")
        out = self.tick_unseeded()
        self.assertIn("ork loop runner --check", out)
        self.assertIn("no unit starts this tick", out)
        self.assertNotIn("did not pass", out)
        self.assertEqual(self.unit_loops(), [])
        self.assertEqual(self.calls("systemd_run"), [])
        with open(self.check_path()) as f:
            self.assertEqual(f.read(), "{not json")


if __name__ == "__main__":
    unittest.main()
