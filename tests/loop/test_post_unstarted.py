#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/post.py: post steps that systemd never started.
Run: python3 -I tests/loop/test_post_unstarted.py -v"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import store, tick


class Issue541NeverStarted(harness.Rounds):
    """#541: a post step that systemd never started is no attempt of its rows."""

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.d, "notify.log")
        self.ork("config-set", "notify.cmd", f'echo "$ORK_NOTIFY_REASON" >> {self.log}')
        self.sql("INSERT INTO outbox(kind, payload, state, attempts, next_at, ts) VALUES('notify', ?, 'pending', 0, ?, 'x')",
                 json.dumps({"reason": "L1 parked"}), store.loop_ts(1_000_000))
        self.seed_check()
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()

    def tick_at(self, t):
        """A tick t seconds after the notification was written; the number of post steps so far."""
        self.set_clock(1_000_000 + t)
        tick.loop_tick()
        return self.sql("SELECT COUNT(*) FROM loop_units")[0][0]

    def rows(self):
        return self.sql("SELECT state, attempts FROM outbox ORDER BY id")

    def test_a_notification_waits_until_systemd_starts_units_again(self):
        with mock.patch.dict(os.environ, ORK_SYSTEMD_RUN="/bin/false"):
            for n, minute in enumerate((0, 1, 3, 7, 15, 31, 61, 91, 121), 1):
                if minute:
                    self.assertEqual(self.tick_at(minute * 60 - 1), n - 1, minute)
                self.assertEqual(self.tick_at(minute * 60), n, minute)
                self.assertEqual(self.rows(), [("pending", 1)])
        self.assertEqual(self.tick_at(48 * 3600), 10)
        self.wait_rc(0, 10)
        self.tick_at(48 * 3600 + 20)
        self.assertEqual(harness.read_file(self.log), "L1 parked\n")
        self.assertEqual(self.rows(), [("done", 1)])

    def test_a_step_that_ran_and_was_lost_still_counts(self):
        """The fourth of six steps never starts: it takes back its own attempt and none of the others."""
        with mock.patch.dict(os.environ, ORK_SYSTEMD_RUN="/bin/false"):
            for n, (minute, attempts) in enumerate(((0, 1), (1, 2), (3, 3), (7, 4), (15, 4), (23, 5)), 1):
                self.assertEqual(self.tick_at(minute * 60), n)
                self.assertEqual(self.rows(), [("pending", attempts)])
                if minute != 7:
                    with open(os.path.join(self.udir(0, n), "out.json"), "w"):
                        pass
            self.tick_at(24 * 60)
        self.assertEqual(self.rows()[0], ("failed", 5))


if __name__ == "__main__":
    unittest.main()
