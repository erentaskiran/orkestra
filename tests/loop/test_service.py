#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/service.py.
Run: python3 -I tests/loop/test_service.py -v"""
import os
import socket
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib


class RunnerStart(harness.Land):
    def test_trial_leftovers_removed_at_runner_start(self):
        self.approved()
        root = os.path.join(self.state_dir, "trial")
        dead = subprocess.Popen(["true"])
        dead.wait()
        for name in ("L1", "L7", f"p{dead.pid}-x", f"p{os.getpid()}-y"):
            os.makedirs(os.path.join(root, name, "src"))
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started) VALUES(1, 9, 'step', 'land',"
                 " 'land', 'ork-L1-u9', ?, '2100-01-01T00:00:00Z')", self.udir(1, 9))
        self.seed_check()
        runner = subprocess.Popen([sys.executable, harness.ORK, "loop", "runner"], env=self.env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(runner.wait)
        self.addCleanup(fakelib.kill_tree, runner.pid)
        self.until(lambda: self.events("runner-start"), "runner start")
        self.assertEqual(sorted(os.listdir(root)), ["L1", f"p{os.getpid()}-y"])
        self.assertIn(f"trial leftovers removed: L7, p{dead.pid}-x", self.events("runner-start")[0])


class Service(harness.Queue):
    def test_units(self):
        self.ork("config-set", "notify.cmd", "notify-send ork \"$ORK_NOTIFY_REASON\" 100%")
        out = self.ork("loop", "runner", "--units")
        runner, notify = out.split("# ~/.config/systemd/user/ork-notify@.service\n")
        self.assertTrue(runner.startswith("# ~/.config/systemd/user/ork-loop-runner.service\n"))
        for line in ("Type=notify", "WatchdogSec=300", "Restart=on-failure", "OnFailure=ork-notify@%n.service",
                     f"Environment=PATH={self.env['PATH'].replace('%', '%%')}", "Environment=XDG_RUNTIME_DIR="):
            self.assertIn("\n" + line, runner)
        self.assertIn(" loop runner\n", runner)
        self.assertNotIn("Slice=", out)
        self.assertNotIn("--once", out)
        self.assertIn("\nType=oneshot\n", notify)
        self.assertIn("\nEnvironment=PATH=", notify)
        self.assertIn("\nEnvironment=XDG_RUNTIME_DIR=", notify)
        self.assertIn("\nExecStart=/bin/sh -c 'notify-send ork \"$$ORK_NOTIFY_REASON\" 100%%'\n", notify)

    def test_environment_keeps_dollar(self):
        self.env["ORK_STATE"] = os.path.join(self.d, "st$te%")
        out = self.ork("loop", "runner", "--units")
        self.assertIn(f"\nEnvironment=ORK_STATE='{self.d}/st$te%%'\n", out)

    def notify_socket(self):
        path = os.path.join(self.d, "notify.sock")
        s = harness.unix_socket(self, socket.SOCK_DGRAM)
        self.addCleanup(s.close)
        s.bind(path)
        s.settimeout(harness.WAIT)
        self.env["NOTIFY_SOCKET"] = path
        return s

    def test_forever_runner_notifies(self):
        s = self.notify_socket()
        self.ork("config-set", "loop.tick_s", "0.05")
        self.hold_start_steps()
        self.enqueue(1)
        self.seed_check()
        p = self.spawn(sys.executable, harness.ORK, "loop", "runner")
        self.assertEqual(s.recv(256), b"READY=1")
        self.assertEqual(s.recv(256), b"WATCHDOG=1")
        self.assertEqual(s.recv(256), b"WATCHDOG=1")
        self.assertIsNone(p.poll())
        self.assertEqual(self.loop_row()[:2], ("start", "running"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-start'"), [(1,)])


if __name__ == "__main__":
    unittest.main()
