#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/byhand.py.
Run: python3 -I tests/loop/test_byhand.py -v"""
import contextlib
import fcntl
import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.loop import byhand, places, store
from orkloop.state import core


class Issue343Heavy(harness.Rounds):
    """#343: `ork heavy` in this process, on the fake clock: a sleep moves the clock and runs self.meanwhile."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        self.addCleanup(harness.load_ork)
        self.sql("DELETE FROM config WHERE key='loop.max_heavy'")
        self.dir, self.log = os.path.join(self.env["ORK_STATE"], "heavy"), os.path.join(self.d, "log")
        self.meanwhile = []
        for s in byhand.SIGNALS:
            self.addCleanup(signal.signal, s, signal.signal(s, signal.SIG_DFL))

    def slept(self, seconds):
        """The state lock is free while the command waits: the runner needs it for its ticks."""
        with open(os.path.join(core.STATE, core.lock_name("state")), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.advance(seconds)
        if self.meanwhile:
            self.meanwhile.pop(0)()

    def heavy(self, *argv):
        """(exit code, stderr) of ork heavy."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(byhand, "time", mock.Mock(sleep=self.slept)), \
                self.assertRaises(SystemExit) as end:
            raise SystemExit(cli.main(["heavy", *argv]))
        return end.exception.code, err.getvalue()

    def note(self, text):
        return "--", "sh", "-c", f"echo {text} >> {self.log}"

    def ran(self):
        return harness.read_file(self.log).split() if os.path.exists(self.log) else []

    def other(self, state, order):
        """Another command in the queue, of this process."""
        e = {"boot": places.boot(), "pid": os.getpid(), "pid_start": places.pid_start(os.getpid()), "name": "make",
             "unit": "ork-heavy-x", "state": state, "asked": 0, "order": order, "until": 2_000_000, "started": None}
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, f"0-{order}.json")
        with open(path, "w") as f:
            json.dump(e, f)
        return path

    def taken(self):
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            return places.taken(c, {})

    def test_it_runs_in_the_slice_with_the_limits_and_gives_its_code(self):
        seen = os.path.join(self.d, "seen")
        self.assertEqual(self.heavy("--run-max", "3", "--", "sh", "-c",
                                    f"cat {self.dir}/*.json > {seen}; echo $ORK_HEAVY > {self.log}; exit 7", "secret"), (7, ""))
        self.assertEqual(self.ran(), [os.path.realpath(self.env["ORK_STATE"])])
        entry = json.loads(harness.read_file(seen))
        self.assertEqual((entry["state"], entry["name"], entry["until"] - entry["started"]), ("running", "sh", 240))
        self.assertNotIn("secret", harness.read_file(seen))
        [call] = self.calls("systemd_run")
        self.assertEqual((call["slice"], call["unit"]), ("ork.slice", entry["unit"]))
        self.assertEqual((call["properties"]["RuntimeMaxSec"], call["properties"]["MemoryMax"]), ("240", "25%"))
        self.assertEqual(os.listdir(self.dir), [])

    def test_it_waits_for_a_place_and_for_those_before_it(self):
        running, first = self.other("running", 1), self.other("waiting", 2)
        self.meanwhile = [lambda: self.assertEqual([e["name"] for e in places.waiting({})], ["make", "sh"]),
                          lambda: os.remove(running), lambda: self.assertEqual(self.ran(), []), lambda: os.remove(first)]
        code, err = self.heavy(*self.note("mine"))
        self.assertEqual((code, self.ran(), self.meanwhile), (0, ["mine"], []))
        self.assertEqual(err.splitlines(), ["ork heavy: waits for ork heavy make (ork-heavy-x)",
                                            "ork heavy: waits for ork heavy make, which came first"])

    def test_a_waiting_loop_goes_next(self):
        lid = self.start()
        self.sql("UPDATE loops SET heavy_since='x' WHERE id=?", lid)
        self.assertEqual(self.heavy(*self.note("one"))[0], 0)
        self.meanwhile = [lambda: self.assertEqual(self.ran(), ["one"]), places.end_turn]
        code, err = self.heavy(*self.note("two"))
        self.assertEqual((code, self.ran(), self.meanwhile), (0, ["one", "two"], []))
        self.assertIn("waits for a loop, which has the next turn", err)

    def test_the_limit_is_read_again_while_it_waits(self):
        self.other("running", 1)
        self.meanwhile = [lambda: cli.main(["config-set", "loop.max_heavy", "none"])]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual((self.heavy(*self.note("mine"))[0], self.ran(), self.meanwhile), (0, ["mine"], []))

    def test_a_scope_that_does_not_end_keeps_its_place(self):
        with mock.patch.object(places, "scope_active", return_value=True):
            self.assertEqual(self.heavy("--", "true")[0], 0)
        self.assertEqual([e["state"] for _, e in places.read_entries()], ["running"])

    def test_the_time_to_wait_ends(self):
        self.other("running", 1)
        code, err = self.heavy("--wait-max", "1", *self.note("never"))
        self.assertEqual((code, self.ran(), os.listdir(self.dir)), (75, [], ["0-1.json"]))
        self.assertIn("the command did not run", err)
        self.assertEqual(store.loop_clock(), 1_000_060)

    def test_no_answer_from_systemctl_gives_no_place(self):
        with mock.patch.object(places, "taken", side_effect=places.Unknown):
            code, err = self.heavy("--wait-max", "0", *self.note("never"))
        self.assertEqual((code, self.ran()), (75, []))
        self.assertIn("systemctl, which gives no answer", err)

    def test_a_long_command_and_a_signal_end_it_and_free_the_place(self):
        real, units = subprocess.Popen.wait, os.path.join(self.fake, "units.json")

        def wait(p, timeout=None):
            if "--scope" not in p.args or timeout is None:
                return real(p, timeout)
            self.assertEqual(timeout, 180)
            self.assertIn("--description=ork heavy sleep", p.args)
            self.until(lambda: self.state("units.json"), "the scope")
            self.assertRegex(" ".join(self.taken()), r"^ork heavy sleep \(ork-heavy-\d+-1\)$")
            raise subprocess.TimeoutExpired(p.args, timeout)

        with mock.patch.object(subprocess.Popen, "wait", wait):
            self.assertEqual(self.heavy("--run-max", "3", "--", "sleep", "20")[0], 124)
        self.assertEqual(os.listdir(self.dir), [])
        code, _ = self.heavy("--", "sh", "-c", f"until grep -q '\"active' {units}; do sleep 0.01; done; "
                             f"kill -HUP {os.getpid()}; sleep 20")
        self.assertEqual((code, os.listdir(self.dir)), (129, []))
        self.assertEqual([u for u in self.state("units.json").values() if u["ActiveState"] == "active"], [])

    def test_under_nohup_a_closed_terminal_changes_nothing(self):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.assertEqual(self.heavy("--", "sh", "-c", f"kill -HUP {os.getpid()}; exit 4")[0], 4)

    def test_inside_itself_it_runs_at_once(self):
        self.other("running", 1)
        with mock.patch.dict(os.environ, {byhand.INSIDE: os.path.realpath(self.env["ORK_STATE"])}), \
                mock.patch.object(os, "execvp", side_effect=SystemExit(5)) as ran:
            self.assertEqual(self.heavy("--", "true", "x")[0], 5)
            with mock.patch.dict(os.environ, {byhand.INSIDE: "/another/state"}):
                self.assertEqual(self.heavy("--wait-max", "0", *self.note("never"))[0], 75)
        ran.assert_called_once_with("true", ["true", "x"])

    def test_wrong_use_and_a_round_are_refused(self):
        self.assertEqual([self.heavy()[0], self.heavy("--", "no-such-command")[0]], [2, 2])
        with mock.patch.dict(os.environ, ORK_ROUND="x", ORK_ROUND_STATE=self.env["ORK_STATE"]):
            self.assertEqual(self.heavy(*self.note("never"))[0], 3)
        self.assertEqual((self.ran(), os.path.exists(self.dir)), ([], False))

    def test_a_stopped_process_keeps_no_place_for_ever(self):
        self.other("running", 1)
        self.assertEqual(len(self.taken()), 1)
        self.set_clock(2_000_001)
        self.assertEqual(self.taken(), [])


if __name__ == "__main__":
    unittest.main()
