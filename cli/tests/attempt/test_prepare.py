#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/prepare.py.
Run: python3 -I cli/tests/attempt/test_prepare.py -v"""
import os
import selectors
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import prepare
from orkloop.guards import proof
from orkloop.state import core


class Fixes(harness.Base):
    def test_setup_runs_in_fresh_worktrees(self):
        flag = "test -f $(git rev-parse --git-dir)/built"
        self.ork("plan-set", "j", "--setup", "touch $(git rev-parse --git-dir)/built", "--suite", flag,
                 "--done", flag)
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        subprocess.run("touch $(git rev-parse --git-dir)/built", shell=True, cwd=at["wt"], check=True)
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--round", "1", "--verdict", "pass")
        self.ork("land", at["attempt"])
        self.assertIn("Closed: j", self.ork("close", "j"))

    def test_merged_leftover_does_not_break_reconcile(self):
        self.task(1); self.task(2, after="1")
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        with open(os.path.join(at["wt"], "src", "wip.txt"), "w") as f:
            f.write("wip\n")
        out = self.ork("reconcile", "j")
        self.assertIn("keep   j/T1.1", out)
        self.assertIn("T2", self.ork("ready", "j"))
        self.assertNotIn("T1 ", self.ork("ready", "j"))

    def test_drop_task_then_close(self):
        self.task(1); self.task(2)
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        self.ork("close", "j", code=3)
        self.assertIn("1/2 merged", self.ork("plans"))
        self.ork("task-set", "j", "2", "cancelled", "--note", "user dropped it")
        self.assertIn("1/1 merged", self.ork("plans"))
        self.assertIn("j | 1/1 tasks merged", self.ork("status"))
        self.assertIn("Closed: j", self.ork("close", "j"))

    def test_brief_survives_missing_file(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "a.txt", "changed\n")
        os.remove(self.brief)
        self.assertIn("outside EDIT/CREATE: a.txt", self.ork("verify", at["attempt"], code=1))
        self.assertIn("EDIT: src/*", self.ork("attempt-show", at["attempt"], "--brief"))
        self.assertIn('"base_sha"', self.ork("attempt-show", at["attempt"]))


class Issue474SignalBeforeTheWait(unittest.TestCase):
    """#474: a stop signal that arrives just before sh_limited waits stops the command at the next look."""

    def test_the_command_is_stopped(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, signal.SIG_DFL))
        real, sent = selectors.PollSelector.select, []

        def select(selector, timeout=None):
            """The signal comes before the wait and does not end it: Python sees it when the wait is over."""
            if sent:
                return real(selector, timeout)
            sent.append(timeout)
            signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTERM])
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                return real(selector, timeout)
            finally:
                signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGTERM])

        with tempfile.TemporaryDirectory() as d, mock.patch.object(selectors.PollSelector, "select", select):
            with self.assertRaises(SystemExit) as caught:
                prepare.sh_limited("sleep 10; touch ended", d, 60)
            self.assertEqual((caught.exception.code, len(sent)), (143, 1))
            self.assertEqual(os.listdir(d), [], "sh_limited waited until the command ended by itself")

    def test_many_looks_lose_nothing(self):
        with mock.patch.object(prepare, "LOOK_S", 0.02):
            self.assertEqual(prepare.sh_limited("echo a; sleep 0.1; echo b >&2; exec >&- 2>&-; sleep 0.1; exit 3", harness.HERE, 30),
                             (3, "a\nb\n"))
            with self.assertRaisesRegex(core.Failed, "ran longer than 0.005 minutes"):
                prepare.sh_limited("sleep 60", harness.HERE, 0.3)


class Issue380LimitedOutput(unittest.TestCase):
    def test_a_byte_that_is_no_text_does_not_stop_a_proof(self):
        code, out = prepare.sh_limited(r"printf '\377\nRan 1 test in 0.000s\n\nOK\n'", harness.HERE, 30)
        self.assertEqual((code, out), (0, "\ufffd\nRan 1 test in 0.000s\n\nOK\n"))
        self.assertTrue(proof.passed(code, out))


if __name__ == "__main__":
    unittest.main()
