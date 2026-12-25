#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/control.py, `ork loop answer` and --since.
Run: python3 -I cli/tests/loop/test_control_answer.py -v"""
import contextlib
import fcntl
import io
import json
import os
import sqlite3
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.loop import control, store
from orkloop.state import core

TEXT = "--by L1\nsays \"yes\" and 'no', $(id), Grüße"
EARLIER, LATER = "2001-01-01 10:00", "2031-01-01 10:00"


class Stdin:
    def __init__(self, data, on_read=None):
        self.buffer = io.BytesIO(data)
        if on_read:
            read = self.buffer.read
            self.buffer.read = lambda *a: (on_read(), read(*a))[1]


class InProcess:
    def call(self, *args, data=b"yes", on_read=None):
        out, err = io.StringIO(), io.StringIO()
        env = dict(self.env)
        env.pop("ORK_ROUND", None)
        env.pop("ORK_ROUND_STATE", None)
        try:
            with mock.patch.dict(os.environ, env, clear=True):
                core.load_env(core.ORK_SCRIPT)
                with mock.patch.object(sys, "stdin", Stdin(data, on_read)), contextlib.redirect_stdout(out), \
                        contextlib.redirect_stderr(err):
                    try:
                        code = cli.main(list(args))
                    except SystemExit as e:
                        code = e.code
        finally:
            core.load_env(core.ORK_SCRIPT)
        return code, out.getvalue(), err.getvalue()

    def since(self, lid=1):
        [(updated,)] = self.sql("SELECT updated FROM loops WHERE id=?", lid)
        return store.since(updated, [e for (e,) in self.sql("SELECT ended FROM loop_units WHERE loop=?", lid)])

    def answer(self, *more, since=None, **kw):
        return self.call("loop", "answer", "L1", "--since", str(self.since() if since is None else since), *more, **kw)

    def resume(self, *more, since=None):
        return self.call("loop", "resume", "L1", "--since", str(self.since() if since is None else since), *more)

    def kept(self):
        return [self.sql(f"SELECT * FROM {t} ORDER BY rowid")
                for t in ("dossier", "outbox", "events", "reviews", "loops", "attempts")]

    def refused(self, got, *needles, code=3):
        self.assertEqual(got[0], code, got)
        for needle in needles:
            self.assertIn(needle, got[2])
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"), timeout=0)) as c:
            c.execute("BEGIN IMMEDIATE")
            c.rollback()


class AnswerNote(InProcess, harness.Rounds):
    def setUp(self):
        super().setUp()
        self.start(1, "green", "--set", "loop.tdd=off")
        self.park()

    def park(self, state="parked", phase="green"):
        self.sql("UPDATE loops SET state=?, phase=?, park_reason=?", state, phase,
                 "max-rounds" if state == "parked" else None)

    def notes(self):
        return self.sql("SELECT loop, section, author, text, external FROM dossier WHERE author='user'")

    def limits(self):
        [(config,)] = self.sql("SELECT config FROM loops")
        config = json.loads(config)
        return [int(config[k]["value"]) for k in ("loop.max_rounds", "loop.max_total_rounds")]

    def test_one_note_and_the_resume(self):
        for state in ("parked", "paused"):
            with self.subTest(state):
                self.sql("DELETE FROM dossier")
                self.sql("DELETE FROM outbox")
                self.park(state)
                got = self.answer(data=f"  \n{TEXT}\n\n".encode())
                self.assertEqual(got[:2], (0, "L1 resumed\n"), got)
                self.assertEqual(self.notes(), [(1, "Decisions", "user", TEXT, 0)])
                self.assertEqual(self.sql("SELECT kind, loop FROM outbox"), [("render", 1)])
                self.assertEqual(self.loop_row()[1], "running")
                self.park(state)
                self.assertEqual(self.call("loop", "resume", "L1")[:2], got[:2])

    def test_add_rounds(self):
        before = self.limits()
        self.assertEqual(self.answer("--add-rounds", "2")[0], 0)
        self.assertEqual(self.limits(), [n + 2 for n in before])
        self.park()
        kept = self.kept()
        self.refused(self.answer("--add-rounds", "0"), code=2)
        self.assertEqual(self.kept(), kept)

    def test_usage(self):
        kept = self.kept()
        self.refused(self.call("loop", "answer", "L1"), "--since", code=2)
        self.refused(self.call("loop", "answer", "L1", "--since", str(self.since()), "text"), code=2)
        for data in (b"", b" \n", b"a\x00b", b"a\xffb"):
            with self.subTest(data=data):
                self.refused(self.answer(data=data), "stdin", code=2)
        self.assertEqual(self.kept(), kept)

    def test_stdin_is_read_without_the_state_lock(self):
        free = []

        def probe():
            with open(os.path.join(self.env["ORK_STATE"], core.lock_name("state")), "w") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    free.append(True)
                except BlockingIOError:
                    free.append(False)
        self.assertEqual(self.answer(on_read=probe)[0], 0)
        self.assertEqual(free, [True])

    def test_a_resume_that_fails_leaves_no_note(self):
        def refuse(*_):
            raise core.Refused("not verified")

        def fail(*_):
            raise core.Failed("late")
        kept = self.kept()
        for target, name, effect, code, needle in ((control, "refuse_unverified", refuse, 3, "not verified"),
                                                   (control.core, "event", fail, 1, "late")):
            with self.subTest(name), mock.patch.object(target, name, effect):
                self.refused(self.answer("--add-rounds", "2"), needle, code=code)
                self.assertEqual(self.kept(), kept)

    def test_the_same_answer_twice(self):
        since = self.since()
        self.assertEqual(self.answer(since=since)[0], 0)
        self.refused(self.answer(since=since))
        self.assertEqual(len(self.notes()), 1)
        self.sql("UPDATE loops SET state='running'")
        self.refused(self.answer(), "only a paused or parked loop")
        self.assertEqual(len(self.notes()), 1)


class AnswerGuard(InProcess, harness.RepairRedCI):
    def setUp(self):
        super().setUp()
        self.aid, _, self.head = self.approved()
        self.sql("UPDATE attempts SET state='verified'")
        self.sql("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, 'pass', 'L1 u1', ?)",
                 self.aid, self.head)
        self.park()

    def park(self, state="parked"):
        self.sql("UPDATE loops SET phase='land', state=?, park_reason=?", state,
                 "failed-twice" if state == "parked" else None)

    def block(self):
        self.sql("INSERT INTO dispatches(attempt, role, round, head) VALUES(?, 'review', 1, ?)", self.aid, self.head)
        self.ork("review", self.aid, "--verdict", "block", "--blockers", "2")
        self.ork("verify", self.aid)

    def commands(self):
        return (("answer", self.answer), ("resume", self.resume))

    def test_the_since_of_an_earlier_park(self):
        self.sql("UPDATE loops SET updated=?", EARLIER)
        self.sql("UPDATE loop_units SET ended=NULL")
        old = self.since()
        self.sql("UPDATE loops SET updated=?", LATER)
        for name, command in self.commands():
            with self.subTest(name):
                kept = self.kept()
                self.refused(command(since=old), "has moved", "look at it")
                self.assertEqual(self.kept(), kept)

    def test_the_end_of_a_unit_counts(self):
        self.sql("UPDATE loops SET updated=?", EARLIER)
        self.sql("UPDATE loop_units SET ended=NULL")
        updated = self.since()
        self.sql("UPDATE loop_units SET ended=?", LATER)
        self.assertGreater(self.since(), updated)
        for name, command in self.commands():
            with self.subTest(name):
                self.park()
                self.sql("UPDATE loops SET updated=?", EARLIER)
                self.refused(command(since=updated), "has moved")
                self.assertEqual(command()[0], 0)

    def test_nothing_is_written_before_the_look(self):
        for state in ("parked", "paused", "running", "waiting:merge", "queued"):
            for args in (("--set", "loop.round_timeout_min=7"), ("--take-job-suite",)):
                with self.subTest(state, args=args):
                    self.park(state)
                    kept = self.kept()
                    self.refused(self.resume(*args, since=self.since() - 60), "has moved")
                    self.assertEqual(self.kept(), kept)

    def test_a_block_is_not_overridden(self):
        self.block()
        for name, command in self.commands():
            for args in ((), ("--add-rounds", "2")):
                with self.subTest(name, args=args):
                    kept = self.kept()
                    self.refused(command(*args), "ork loop resume L1 --phase land")
                    self.assertEqual(self.kept(), kept)

    def test_phase_land_overrides_it(self):
        self.block()
        got = self.resume("--phase", "land")
        self.assertEqual(got[0], 0, got)
        self.assertEqual(len(self.sql("SELECT 1 FROM reviews WHERE verdict='skipped'")), 1)
        self.assertEqual(len(self.events("review-skipped")), 1)

    def test_without_since_resume_is_as_before(self):
        self.block()
        code, out, err = self.call("loop", "resume", "L1")
        self.assertEqual(code, 0, err)
        self.assertIn("ork loop resume L1 --phase land overrides", out)
        self.assertTrue(out.endswith("L1 resumed\n"), out)
        self.assertEqual(len(self.sql("SELECT 1 FROM reviews WHERE verdict='skipped'")), 1)

    def test_a_passed_head_goes_on(self):
        for name, command in self.commands():
            with self.subTest(name):
                self.park()
                got = command()
                self.assertEqual(got[0], 0, got)
                self.assertEqual(self.loop_row()[:2], ("land", "running"))
                self.assertEqual(self.sql("SELECT 1 FROM reviews WHERE verdict='skipped'"), [])


if __name__ == "__main__":
    unittest.main()
