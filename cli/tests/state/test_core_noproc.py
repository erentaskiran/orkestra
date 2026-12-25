#!/usr/bin/env python3
"""Tests for a command with a time limit on a system without /proc, and for the limit of the watchdog.wake command.
Run: python3 -I cli/tests/state/test_core_noproc.py -v"""
import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.plan import watch
from orkloop.state import core


def without_proc(real):
    def call(path=".", *args, **kwargs):
        if str(path).startswith("/proc"):
            raise FileNotFoundError(2, "No such file or directory", path)
        return real(path, *args, **kwargs)
    return call


class Issue636NoProc(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = temp.name
        self.started = []
        popen = subprocess.Popen

        def start(*args, **kwargs):
            p = popen(*args, **kwargs)
            self.started.append(p.pid)
            return p

        self.patch(subprocess, "Popen", start)
        for name in ("listdir", "readlink", "scandir"):
            self.patch(os, name, without_proc(getattr(os, name)))
        self.patch(core, "open", without_proc(open), create=True)
        self.addCleanup(self.end_helper)

    def patch(self, target, name, value, **kwargs):
        patcher = mock.patch.object(target, name, value, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def path(self, name):
        return os.path.join(self.d, name)

    def end_helper(self):
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            with open(self.path("helper")) as f:
                os.kill(int(f.read()), signal.SIGKILL)

    @contextlib.contextmanager
    def soon(self):
        start = time.monotonic()
        yield
        self.assertLess(time.monotonic() - start, 2)

    def assert_gone(self):
        with self.assertRaises(ProcessLookupError):
            os.kill(self.started[-1], 0)

    def cut(self, shell):
        with self.soon():
            done = core.sh(["sh", "-c", shell], cwd=self.d, check=False, limit=0.5)
        self.assertEqual(done, (124, "sh gave no answer in 0.5 s"))
        self.assert_gone()

    def test_a_command_in_time_gives_its_code_and_output(self):
        self.assertEqual(core.sh("echo a; echo b >&2", check=False, limit=10), (0, "a\nb\n"))
        self.assertEqual(core.sh("echo a; echo b >&2; exit 3", check=False, limit=10), (3, "a\nb\n"))
        with self.assertRaisesRegex(core.Failed, r"command failed \(3\): exit 3"):
            core.sh("exit 3", limit=10)

    def test_a_command_has_time_to_act_on_sigterm(self):
        self.patch(core, "KILL_AFTER_S", 1.2)
        self.cut("trap 'sleep 0.2; echo x > got; exit' TERM; sleep 4 & echo $! > helper; wait")
        self.assertTrue(os.path.exists(self.path("got")))

    def test_a_command_that_ignores_sigterm_is_killed(self):
        self.patch(core, "KILL_AFTER_S", 0.3)
        self.cut("trap '' TERM; exec sleep 4")

    def test_a_cut_command_fails_with_check(self):
        with self.soon(), self.assertRaises(core.Failed) as caught:
            core.sh(["sh", "-c", "exec sleep 4"], limit=0.2)
        self.assertEqual(str(caught.exception), "sh gave no answer in 0.2 s")
        self.assert_gone()

    def test_nothing_waits_for_a_helper_that_holds_the_output(self):
        self.patch(core, "KILL_AFTER_S", 0.3)
        self.cut("sleep 4 & echo $! > helper")
        with open(self.path("helper")) as f:
            os.kill(int(f.read()), 0)

    def test_an_interrupt_ends_the_command(self):
        def interrupt(*_):
            if os.path.exists(self.path("ready")):
                signal.setitimer(signal.ITIMER_REAL, 0)
                raise KeyboardInterrupt

        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, interrupt))
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
        for trap, kill_after in (("", 5), ("trap '' TERM; ", 0.3)):
            with self.subTest(trap=trap), mock.patch.object(core, "KILL_AFTER_S", kill_after):
                signal.setitimer(signal.ITIMER_REAL, 0.05, 0.05)
                with self.soon(), self.assertRaises(KeyboardInterrupt):
                    core.sh(trap + "echo x > ready; exec sleep 4", cwd=self.d, limit=10)
                self.assert_gone()
                os.remove(self.path("ready"))

    def test_an_interrupt_right_after_the_start_ends_the_command(self):
        self.patch(os, "readlink", mock.Mock(side_effect=KeyboardInterrupt))
        with self.soon(), self.assertRaises(KeyboardInterrupt):
            core.sh("exec sleep 4", limit=10)
        self.assert_gone()

    def test_the_wake_command_may_run_for_six_hours(self):
        conn = mock.MagicMock()
        conn.execute.return_value.fetchone.side_effect = [{"value": "wake"}, [None]]
        with mock.patch.object(watch.schema, "db", return_value=conn), \
                mock.patch.object(core, "locked", contextlib.nullcontext), \
                mock.patch.object(watch, "stall_report", return_value=(["STALLED: x"], True)), \
                mock.patch.object(core, "event"), mock.patch.object(watch, "sh", return_value=(0, "")) as sh, \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(core.Failed, "orkestra run stalled"):
            watch.cmd_watchdog(mock.Mock(units=False, stale=15))
        self.assertEqual([(c.args[0], c.kwargs["limit"]) for c in sh.call_args_list], [("wake", 6 * 60 * 60)])


if __name__ == "__main__":
    unittest.main()
