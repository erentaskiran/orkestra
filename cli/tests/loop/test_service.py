#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/service.py.
Run: python3 -I cli/tests/loop/test_service.py -v"""
import argparse
import contextlib
import io
import os
import re
import socket
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.loop import service

COLD_STARTS = 2, "the loop runner is a service that runs on beside the test until it is stopped"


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


class CtrlC(unittest.TestCase):
    def test_it_ends_the_runner_without_a_traceback(self):
        said, end = io.StringIO(), None
        with (mock.patch.object(service.integrity, "refuse_damaged"), mock.patch.object(service.backup, "hold_restored"),
              mock.patch.object(service, "run_ticks", side_effect=KeyboardInterrupt), contextlib.redirect_stderr(said)):
            try:
                service.cmd_loop_runner(argparse.Namespace(units=False, check=False, once=False))
            except BaseException as e:
                end = e
        self.assertEqual(repr(end), "SystemExit(130)")
        self.assertEqual(said.getvalue(), "runner stopped; a round or step that runs goes on, and ork loop runner starts the runner again\n")


class Issue224UnitNames(harness.Rounds):
    """#224: two instances on one machine do not overwrite each other's services."""

    def names(self, **env):
        """The names of the runner and the notify unit; every other place of the text has the same ones."""
        for name in ("ORK_STATE", "ORK_UNIT_TAG"):
            self.env.pop(name, None)
        self.env.update(env)
        out = self.ork("loop", "runner", "--units")
        runner, notify = re.findall(r"(?m)^# ~/\.config/systemd/user/(\S+)$", out)
        self.assertIn(f"\nOnFailure={notify.removesuffix('.service')}%n.service\n", out)
        self.assertTrue(out.endswith(f" enable --now {runner}\n"), out)
        self.then = out.splitlines()[-1]
        return runner, notify

    def restore(self):
        """The services that the restore steps of a damaged ork.db stop and start."""
        with open(os.path.join(self.env["ORK_STATE"], "ork.db"), "r+b") as f:
            f.write(b"\xff" * 100)
        return re.findall(r"--user (?:stop|start) (\S+\.service)", self.ork("loops", code=65))

    def test_each_state_directory_has_its_own_names(self):
        one, two = (self.names(ORK_STATE=os.path.join(self.d, name)) for name in ("one", "two"))
        self.assertEqual(len({*one, *two}), 4)
        self.assertRegex(" ".join(two), r"^ork-([0-9a-f]{6})-loop-runner\.service ork-\1-notify@\.service$")
        self.assertEqual(self.restore(), [two[0]] * 2)
        self.assertEqual(self.names(ORK_STATE=os.path.join(self.d, "one"), ORK_UNIT_TAG="ab12"),
                         ("ork-ab12-loop-runner.service", "ork-ab12-notify@.service"))

    def test_a_service_installed_under_the_old_name_is_replaced(self):
        old = "ork-loop-runner.service"
        path = os.path.join(self.home, ".config", "systemd", "user", old)
        os.makedirs(os.path.dirname(path))
        for state, there in (("another", False), ("a 1%", True)):
            with open(path, "w") as f:
                f.write(f"[Service]\nEnvironment=ORK_STATE='{self.d}/{state.replace('%', '%%')}'\n")
            runner, _ = self.names(ORK_STATE=os.path.join(self.d, "a 1%"))
            self.assertNotEqual(runner, old)
            self.assertEqual(f"disable --now {old} && rm ~/.config/systemd/user/{old} && " in self.then, there)
        self.names(ORK_STATE=os.path.join(self.d, "a 1%"), ORK_UNIT_TAG="")
        self.assertNotIn("disable", self.then)
        self.env.pop("ORK_UNIT_TAG")
        self.assertEqual(self.restore(), [old] * 2)

    def test_the_default_state_directory_keeps_its_names(self):
        installed = ("ork-loop-runner.service", "ork-notify@.service")
        self.assertEqual(self.names(), installed)
        self.assertEqual(self.names(ORK_STATE=os.path.join(self.home, ".local", "state", "orkestra")), installed)
        self.assertEqual(self.names(ORK_UNIT_TAG="ab12"), installed)


if __name__ == "__main__":
    unittest.main()
