#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/postfolders.py: a tick with nothing to remove stays cheap when ork.db has many old
post rows (#664). Run: python3 -I cli/tests/loop/test_post_folders_idle.py -v"""
import contextlib
import json
import os
import sqlite3
import statistics
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
import orkfork
from orkloop.loop import store


DAY = 86400
NOW = 100
OLD, YOUNG = 38600, 1400
TICKS = """import json, sys, time
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import tick
took = []
for _ in range(7):
    start = time.process_time()
    tick.loop_tick()
    took.append(time.process_time() - start)
print("TOOK " + json.dumps(took))
"""


class IdleTick(harness.Rounds):
    def setUp(self):
        super().setUp()
        self.env["ORK_SYSTEMD_RUN"] = "/bin/false"
        self.set_clock(NOW * DAY)
        self.folder = os.path.join(self.env["ORK_STATE"], "loops", "L0")

    def rows(self, role):
        rows = [(seq, role, f"ork-L0-u{seq}", os.path.join(self.folder, f"u{seq}"),
                 store.loop_ts((NOW - (60 if seq <= OLD else 2)) * DAY)) for seq in range(1, OLD + YOUNG + 1)]
        self.sql("DELETE FROM loop_units")
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c, c:
            c.executemany("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started, ended, outcome)"
                          " VALUES(NULL, ?, 'step', ?, ?, ?, ?5, ?5, 'ok')", rows)

    def median_tick(self):
        self.seed_check()
        p = orkfork.run([os.path.dirname(harness.ORK)], self.env, code=TICKS)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("runs detached", p.stdout + p.stderr)
        [took] = [json.loads(line[5:]) for line in p.stdout.splitlines() if line.startswith("TOOK ")]
        return statistics.median(took)

    def test_a_tick_with_nothing_to_remove_stays_cheap(self):
        self.seed_check()
        self.ork("loop", "runner", "--once")
        self.rows("recheck")
        without = self.median_tick()
        self.rows("post")
        young = [os.path.join(self.folder, f"u{seq}") for seq in range(OLD + 1, OLD + YOUNG + 1)]
        for path in young:
            os.makedirs(path)
            fakelib.write_text(os.path.join(path, "rc"), "0\n")
        self.assertLessEqual(self.median_tick() - without, 0.05)
        self.assertEqual([path for path in young if not os.path.exists(path)], [])


if __name__ == "__main__":
    unittest.main()
