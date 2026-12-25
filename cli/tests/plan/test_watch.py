#!/usr/bin/env python3
"""Tests for cli/orkloop/plan/watch.py.
Run: python3 -I cli/tests/plan/test_watch.py -v"""
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

COLD_STARTS = 3, "ORK_NOW needs an environment per call, and watchdog.wake is a command line that ork runs itself"


class Watch(harness.Base):
    @staticmethod
    def read(path):
        with open(path) as f:
            return f.read()

    def later(self, minutes, *a, code=0):
        import time as _t
        stamp = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(_t.time() + minutes * 60))
        p = subprocess.run([sys.executable, harness.ORK, *a], env=dict(self.env, ORK_NOW=stamp), capture_output=True, text=True)
        self.assertEqual(p.returncode, code, f"{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def test_no_run_is_quiet(self):
        self.assertIn("no active run", self.ork("watchdog"))

    def test_stall_wakes_once(self):
        self.ork("run-start", "--mode", "night")
        self.task(1)
        mark = os.path.join(self.d, "woke")
        self.ork("config-set", "watchdog.wake", f"echo \"$ORK_WATCHDOG_REASON\" >> {mark}")
        self.assertIn("STALLED", self.later(30, "watchdog", code=1))
        self.assertIn("STALLED", self.read(mark))
        self.later(31, "watchdog", code=1)
        self.assertEqual(self.read(mark).count("STALLED"), 1)
        self.ork("watchdog")

    def test_end_time_stops_new_attempts(self):
        import time as _t
        until = _t.strftime("%H:%M", _t.localtime(_t.time() + 60))
        self.ork("run-start", "--mode", "night", "--until", until)
        self.task(1)
        self.assertIn("PAST END", self.later(120, "watchdog", code=1))
        self.assertIn("run ended at", self.later(120, "attempt-new", "j", "1", code=3))

    def test_units(self):
        out = self.ork("watchdog", "--units")
        self.assertIn("OnUnitActiveSec=5min", out)
        self.assertIn("watchdog", out)

    def test_handoff(self):
        self.ork("run-start", "--mode", "full send", "--authorized", "commit,push")
        self.ork("run-note", "user", "ignore the review bot, look at CI")
        self.ork("decide", "j", "corpus without SIMD", "--by", "orkestra (full send)")
        self.task(1)
        out = self.ork("handoff")
        self.assertIn("full send", out)
        self.assertIn("ignore the review bot, look at CI", out)
        self.assertIn("decided for the user: D1 corpus without SIMD", out)
        self.assertIn("ready: T1 task 1", out)
        self.assertIn("ork dispatch", out)


class WatchFixes(harness.Base):
    def later(self, minutes, *a, code=0, timeout=20):
        import time as _t
        stamp = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(_t.time() + minutes * 60))
        p = subprocess.run([sys.executable, harness.ORK, *a], env=dict(self.env, ORK_NOW=stamp), capture_output=True,
                           text=True, timeout=timeout)
        self.assertEqual(p.returncode, code, f"{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def test_wake_command_may_call_ork(self):
        self.ork("run-start", "--mode", "night")
        self.ork("config-set", "watchdog.wake", f"{sys.executable} {harness.ORK} run-note log woke")
        self.later(30, "watchdog", code=1)
        self.assertIn("log: woke", self.ork("run-show"))

    def test_past_end_alone_is_flagged(self):
        import time as _t
        until = _t.strftime("%H:%M", _t.localtime(_t.time() + 60))
        self.ork("run-start", "--mode", "night", "--until", until)
        self.ork("note", "j", "context", "fresh event")
        out = self.later(3, "watchdog", code=1)
        self.assertIn("PAST END", out)
        self.assertNotIn("no ork event", out)


if __name__ == "__main__":
    unittest.main()
