#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/control.py, `ork loop cancel` with --queued and --since.
Run: python3 -I cli/tests/loop/test_control_cancel.py -v"""
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.state import core

EARLIER, LATER = "2001-01-01 10:00", "2031-01-01 10:00"
STARTED, MOVED = "L1 has started", "L1 has moved since"


class CancelGuard(harness.Queue):
    def setUp(self):
        super().setUp()
        self.enqueue(1)

    def put(self, state, unit=None):
        """L1 in this state; unit None: it never had one, "open": its start step runs, "ended": that has ended."""
        self.sql("DELETE FROM loop_units")
        self.sql("DELETE FROM loop_queue")
        self.sql("UPDATE loops SET state=?, updated=?", state, EARLIER)
        if state == "queued":
            self.sql("INSERT INTO loop_queue(job, n, prio, ts) VALUES('j', 1, 0, ?)", EARLIER)
        if unit:
            self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome)"
                     " VALUES(1, 1, 'step', 'start', 'start', 'ork-L1-u1', ?, ?, ?, ?)", self.d, EARLIER,
                     *((LATER, "ok") if unit == "ended" else (None, None)))

    def kept(self):
        return [self.sql(f"SELECT * FROM {table} ORDER BY rowid")
                for table in ("loops", "loop_queue", "loop_units", "events", "outbox")] + [self.calls("systemctl")]

    def since(self):
        return json.loads(self.ork("snapshot", "L1"))["since"]

    def call(self, *args):
        env = {key: value for key, value in self.env.items() if key not in ("ORK_ROUND", "ORK_ROUND_STATE")}
        err = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(core, "STATE", env["ORK_STATE"]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["loop", "cancel", "L1", *args])
            except SystemExit as e:
                code = e.code
        return code, err.getvalue()

    def test_what_each_option_lets_through(self):
        for state, unit, queued, moved, refusal in (
                ("queued", None, True, None, None),
                ("running", None, True, 0, None),
                ("parked", "ended", True, 0, STARTED),
                ("parked", "ended", False, 0, None),
                ("queued", None, True, 60, MOVED)):
            with self.subTest(state=state, unit=unit, queued=queued, moved=moved):
                self.put(state, unit)
                args = ["--queued"] * queued + ([] if moved is None else ["--since", str(self.since() - moved)])
                kept = self.kept()
                code, err = self.call(*args)
                if refusal:
                    self.assertEqual(code, 3, err)
                    self.assertRegex(err, f"(?m)^REFUSED: .*{refusal}")
                    self.assertEqual(self.kept(), kept)
                else:
                    self.assertEqual((code, self.loop_row()[1]), (0, "cancelled"), err)
                    self.assertEqual(self.sql("SELECT * FROM loop_queue"), [])

    def test_a_start_beside_the_command_is_not_cancelled(self):
        """The runner starts the loop just before the command has the state lock, or as soon as it gives it back."""
        real, starts = core.locked, []

        def start():
            if self.loop_row()[1] == "queued":
                self.put("running", "open")
                self.sql("UPDATE loops SET updated=?", LATER)
                starts.append(1)

        for option in ("--queued", "--since"):
            for moment in ("before", "after"):
                with self.subTest(option, moment=moment):
                    self.put("queued")
                    args = [option] + [str(self.since())] * (option == "--since")
                    starts.clear()

                    @contextlib.contextmanager
                    def locked(key="state", moment=moment):
                        if key == "state" and moment == "before":
                            start()
                        with real(key):
                            yield
                        if key == "state" and moment == "after":
                            start()
                    with mock.patch.object(core, "locked", locked):
                        code, err = self.call(*args)
                    self.assertTrue(starts or moment == "after", "the command took no state lock")
                    self.assertEqual((code, self.loop_row()[1]), (3, "running") if starts else (0, "cancelled"), err)

    def test_the_reference_describes_both(self):
        with open(os.path.join(harness.ROOT, "docs", "cli.md"), encoding="utf-8") as f:
            text = "".join(line for line in f if "ork loop cancel" in line)
        for option in ("--queued", "--since"):
            self.assertIn(option, text)


if __name__ == "__main__":
    unittest.main()
