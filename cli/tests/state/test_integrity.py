#!/usr/bin/env python3
"""Tests for cli/orkloop/state/integrity.py.
Run: python3 -I cli/tests/state/test_integrity.py -v"""
import argparse
import contextlib
import errno
import fcntl
import io
import os
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import orkfork
from orkloop import cli
from orkloop.loop import service as service_mod, store, tick as tick_mod
from orkloop.sandbox import check, probe
from orkloop.state import core, integrity, schema

COLD_STARTS = 1, "a runner has to run on as a process while the test damages its database under it"


def args(**kw):
    return argparse.Namespace(**{"units": False, "check": False, "once": False, **kw})


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def write_bytes(path, data):
    with open(path, "wb") as f:
        f.write(data)


def add_filler(db):
    """A table that ork never reads, checkpointed into the database file; returns its root page's offset and size."""
    c = sqlite3.connect(db)
    try:
        c.execute("CREATE TABLE filler(x)")
        c.executemany("INSERT INTO filler VALUES(?)", [("x" * 500,)] * 2000)
        c.commit()
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = c.execute("PRAGMA page_size").fetchone()[0]
        root = c.execute("SELECT rootpage FROM sqlite_master WHERE name='filler'").fetchone()[0]
    finally:
        c.close()
    return (root - 1) * size, size


def damage_page(db):
    offset, size = add_filler(db)
    with open(db, "r+b") as f:
        f.seek(offset)
        f.write(b"\xff" * size)


def mismatch_index(db, name):
    c = sqlite3.connect(db)
    try:
        c.execute("CREATE TABLE pairs(a, b)")
        c.executemany("INSERT INTO pairs VALUES(?, ?)", [(i, -i) for i in range(50)])
        c.execute(f"CREATE INDEX {name} ON pairs(a)")
        c.execute("PRAGMA writable_schema=ON")
        c.execute("UPDATE sqlite_master SET sql=? WHERE name=?", (f"CREATE INDEX {name} ON pairs(b)", name))
        c.commit()
    finally:
        c.close()


class Issue390RefuseDamaged(harness.Rounds):
    def db(self):
        return os.path.join(self.env["ORK_STATE"], "ork.db")

    def enqueue(self):
        self.ork("loop", "enqueue", "j", "1")

    def refused(self, *texts, code=65):
        out = self.ork("loop", "runner", "--once", code=code)
        for text in ("runner-check-failed", self.db(), *texts):
            self.assertIn(text, out)
        self.assertNotIn("Traceback", out)
        return out

    def patched_state(self, path):
        return mock.patch.object(core, "STATE", path)

    def test_damaged_page_is_refused_and_nothing_is_written(self):
        self.enqueue()
        self.seed_check()
        damage_page(self.db())
        wal, gate = self.db() + "-wal", os.path.join(self.env["ORK_STATE"], "runner-check.json")
        c = sqlite3.connect(self.db())
        try:
            c.execute("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', NULL, 'r', 'k', 'd')")
            c.commit()
            before = read_bytes(self.db()), read_bytes(wal)
        finally:
            c.close()
        write_bytes(self.db(), before[0])
        write_bytes(wal, before[1])
        if os.path.exists(self.db() + "-shm"):
            os.remove(self.db() + "-shm")
        self.assertTrue(before[1])
        recorded = read_bytes(gate)
        self.refused("in database main")
        self.assertEqual((read_bytes(self.db()), read_bytes(wal)), before)
        self.assertEqual(read_bytes(gate), recorded)
        self.assertEqual(self.calls("systemd_run"), [])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units"), [(0,)])
        self.assertEqual(self.sql("SELECT state FROM loops"), [("queued",)])

    def test_service_refuses_before_lock_database_and_tick(self):
        damage_page(self.db())
        with self.patched_state(self.env["ORK_STATE"]), \
                mock.patch.object(schema, "db", side_effect=AssertionError) as db, \
                mock.patch.object(core, "locked", side_effect=AssertionError) as locked, \
                mock.patch.object(tick_mod, "loop_tick", side_effect=AssertionError) as tick:
            with self.assertRaises(core.Failed) as caught:
                service_mod.cmd_loop_runner(args())
        self.assertTrue(str(caught.exception).startswith("runner-check-failed: "), str(caught.exception))
        for patched in (db, locked, tick):
            patched.assert_not_called()

    def test_overwritten_header(self):
        add_filler(self.db())
        with open(self.db(), "r+b") as f:
            f.write(b"\xff" * 100)
        self.refused("could not run", "DatabaseError", "file is not a database")

    def test_truncated_file(self):
        add_filler(self.db())
        os.truncate(self.db(), os.path.getsize(self.db()) // 2)
        self.refused()

    def test_broken_link(self):
        empty = os.path.join(self.d, "empty")
        os.makedirs(empty)
        for suffix in ("", "-wal", "-shm"):
            if os.path.lexists(self.db() + suffix):
                os.remove(self.db() + suffix)
        os.symlink(os.path.join(empty, "ork.db"), self.db())
        self.refused("could not run", code=1)
        self.assertEqual(os.listdir(empty), [])

    def test_healthy_database_also_while_it_is_written(self):
        with self.patched_state(self.env["ORK_STATE"]):
            self.assertIsNone(integrity.refuse_damaged())
            c = sqlite3.connect(self.db())
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', NULL, 'r', 'k', 'd')")
                self.assertIsNone(integrity.refuse_damaged())
            finally:
                c.close()

    def test_no_database_file(self):
        empty = os.path.join(self.d, "empty")
        os.makedirs(empty)
        with self.patched_state(empty):
            self.assertIsNone(integrity.refuse_damaged())
        self.assertEqual(os.listdir(empty), [])

    def test_state_path_with_uri_characters(self):
        parent = os.path.join(self.d, "parent")
        state = os.path.join(parent, "a 100% sure?")
        os.makedirs(state)
        db = os.path.join(state, "ork.db")
        add_filler(self.db())
        shutil.copyfile(self.db(), db)
        with self.patched_state(state):
            self.assertIsNone(integrity.refuse_damaged())
            offset, size = self.filler_page(db)
            with open(db, "r+b") as f:
                f.seek(offset)
                f.write(b"\xff" * size)
            with self.assertRaises(core.Failed):
                integrity.refuse_damaged()
        self.assertEqual(os.listdir(parent), [os.path.basename(state)])

    def filler_page(self, db):
        c = sqlite3.connect(db)
        try:
            size = c.execute("PRAGMA page_size").fetchone()[0]
            root = c.execute("SELECT rootpage FROM sqlite_master WHERE name='filler'").fetchone()[0]
        finally:
            c.close()
        return (root - 1) * size, size

    def failure_text(self):
        with self.patched_state(self.env["ORK_STATE"]), self.assertRaises(core.Failed) as caught:
            integrity.refuse_damaged()
        message = str(caught.exception)
        start = f"runner-check-failed: the integrity check of {self.db()} failed: "
        end = "; the runner does not start"
        self.assertTrue(message.startswith(start), message)
        self.assertTrue(message.endswith(end), message)
        self.assertNotIn("\n", message)
        return message[len(start):-len(end)]

    def test_answer_is_joined_into_one_line(self):
        damage_page(self.db())
        text = self.failure_text()
        self.assertTrue(text.startswith("*** in database main ***; "), text)

    def test_long_answer_is_cut(self):
        mismatch_index(self.db(), "f" * 400)
        self.assertEqual(len(self.failure_text()), probe.ERR_TAIL_CHARS)

    def test_index_that_does_not_match_its_table(self):
        mismatch_index(self.db(), "fi")
        self.refused("missing from index fi")

    def test_healthy_database_starts_the_queued_loop(self):
        self.scenario("contract", [{"hang": True}])
        self.enqueue()
        self.tick()
        self.assertEqual(self.sql("SELECT loop, seq FROM loop_units"), [(1, 1)])

    def test_units_and_check_do_not_look(self):
        with mock.patch.object(integrity, "refuse_damaged", side_effect=AssertionError) as looked, \
                mock.patch.object(service_mod, "runner_units") as units, \
                mock.patch.object(check, "cmd_runner_check") as probes:
            service_mod.cmd_loop_runner(args(units=True))
            service_mod.cmd_loop_runner(args(check=True))
        units.assert_called_once_with()
        probes.assert_called_once()
        looked.assert_not_called()


class Issue394DamageInTheWal(harness.Rounds):
    def test_damage_that_is_only_in_the_wal_is_refused(self):
        source, state = os.path.join(self.d, "source.db"), os.path.join(self.d, "copied")
        db = os.path.join(state, "ork.db")
        os.makedirs(state)
        keep = sqlite3.connect(source)
        self.addCleanup(keep.close)
        keep.execute("PRAGMA journal_mode=WAL")
        keep.execute("CREATE TABLE t(x)")
        keep.commit()
        keep.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        mismatch_index(source, "fi")
        shutil.copyfile(source, db)
        with mock.patch.object(core, "STATE", state):
            self.assertIsNone(integrity.refuse_damaged())
            for suffix in ("-wal", "-shm"):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(db + suffix)
            shutil.copyfile(source + "-wal", db + "-wal")
            with self.assertRaisesRegex(core.Damaged, "missing from index fi"):
                integrity.refuse_damaged()


RUNNER = "ork-loop-runner.service"
READ_ERROR = "Tree 2 page 21: unable to get the page. error code=8458"
OTHER_ERROR = "row 1 missing from index fi"


def damaged_error():
    return sqlite3.DatabaseError("database disk image is malformed")


def raiser(error):
    def run(*_args):
        raise error
    return run


def advice(state):
    return ["To restore: run no ork command until the copy is in place.",
            f"1. Stop the runner, also when it seems to be off: systemctl --user stop {RUNNER}",
            f"2. Move ork.db out of {state} into a new folder, and ork.db-wal and ork.db-shm too when they are there; "
            "do not delete them.",
            f"3. Look again: if one of the three is in {state}, move it out too. Then copy the newest "
            f"{state}/backup/ork-<date>.db to {state}/ork.db.",
            "4. Run ork loops: it shows the loops as they were at the time of the copy; \"no loops\" means that the "
            "copy is not in place. Cancel each loop that you had cancelled after it: ork loop cancel L<id>. Only then "
            "run ork reconcile (it can merge open PRs), and cancel each loop whose task was merged after the copy.",
            f"5. Start the runner: systemctl --user start {RUNNER}. It drains the queue and pauses the loops of the copy: "
            "then ork loop resume L<id> for each loop that is to go on, and ork loop drain --off. If it stops with exit 65 "
            "again, repeat from step 1 with the next older copy."]


def unquoted(value):
    return shlex.split(re.sub(r"%%|%i|\$\$", lambda m: {"%%": "%", "%i": RUNNER, "$$": "$"}[m.group()], value))


class Issue393DamagedStops(harness.Rounds):
    def db(self):
        return os.path.join(self.env["ORK_STATE"], "ork.db")

    def overwrite_header(self):
        with open(self.db(), "r+b") as f:
            f.write(b"\xff" * 100)

    @contextlib.contextmanager
    def direct(self):
        state = self.env["ORK_STATE"]
        with mock.patch.object(core, "STATE", state), mock.patch.object(core, "STATE", state):
            yield

    @contextlib.contextmanager
    def connection(self):
        c = sqlite3.connect(self.db())
        c.row_factory = sqlite3.Row
        try:
            yield c
        finally:
            c.close()

    @contextlib.contextmanager
    def answer(self, *lines):
        conn = mock.MagicMock()
        conn.execute.return_value.fetchall.return_value = [("\n".join(lines),)]
        with self.direct(), mock.patch.object(integrity.sqlite3, "connect", return_value=conn):
            yield

    def units(self):
        out = self.ork("loop", "runner", "--units")
        service, notify = out.split("# ~/.config/systemd/user/ork-notify@.service\n")
        return service.splitlines(), notify.splitlines()

    def test_a_damaged_database_exits_65_and_says_how_to_restore(self):
        for damage in (lambda: damage_page(self.db()), self.overwrite_header):
            damage()
            p = orkfork.run(("loop", "runner", "--once"), self.env)
            self.assertEqual(p.returncode, 65, p.stdout + p.stderr)
            self.assertNotIn("Traceback", p.stderr)
            first, *rest = p.stderr.splitlines()
            self.assertTrue(first.startswith("runner-check-failed: "), first)
            self.assertIn(self.db(), first)
            self.assertEqual(rest, advice(self.env["ORK_STATE"]))

    def test_code_and_class(self):
        self.assertEqual(core.DAMAGED_EXIT, 65)
        self.assertTrue(issubclass(core.Damaged, core.Failed))
        self.assertIn("65", cli.main.__globals__["__doc__"].split("Exit codes")[1])

    def test_the_unit_is_not_restarted_after_exit_65(self):
        service, _ = self.units()
        [line] = [ln for ln in service if ln.startswith("RestartPreventExitStatus")]
        self.assertEqual(line, "RestartPreventExitStatus=65")
        self.assertLess(service.index("[Service]"), service.index(line))
        self.assertLess(service.index(line), service.index("[Install]"))
        for present in ("Restart=on-failure", "RestartSec=30", "OnFailure=ork-notify@%n.service"):
            self.assertIn(present, service)
        for absent in ("SuccessExitStatus", "StartLimitBurst", "StartLimitIntervalSec", "RestartMode"):
            self.assertEqual([ln for ln in service if ln.startswith(absent)], [])

    def test_the_notification_does_not_need_the_database(self):
        sent = os.path.join(self.d, "sent")
        self.ork("config-set", "notify.cmd", f"printf '%s\\n' \"$ORK_NOTIFY_REASON\" >> {shlex.quote(sent)}")
        _, notify = self.units()
        env = dict(token.split("=", 1) for ln in notify if ln.startswith("Environment=")
                   for token in unquoted(ln[len("Environment="):]))
        [start] = [ln[len("ExecStart="):] for ln in notify if ln.startswith("ExecStart=")]
        add_filler(self.db())
        self.overwrite_header()
        before = read_bytes(self.db())
        self.ork("loop", "runner", "--once", code=65)
        p = subprocess.run(unquoted(start), env=env, cwd=self.d, capture_output=True, text=True,
                           timeout=harness.WAIT)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(read_bytes(sent), f"runner failure: {RUNNER}\n".encode())
        self.assertEqual(read_bytes(self.db()), before)

    def test_a_check_that_cannot_run_is_not_damage(self):
        os.remove(self.db())
        os.symlink(os.path.join(self.d, "nowhere", "ork.db"), self.db())
        self.assertIn("could not run", self.ork("loop", "runner", "--once", code=1))

    def test_only_the_exact_database_error_is_damage(self):
        for error, damaged in ((sqlite3.OperationalError("database is locked"), False), (damaged_error(), True)):
            with self.subTest(error=type(error).__name__), self.direct(), \
                    mock.patch.object(integrity.sqlite3, "connect", side_effect=error):
                with self.assertRaises(core.Failed) as caught:
                    integrity.refuse_damaged()
                self.assertEqual(isinstance(caught.exception, core.Damaged), damaged)

    def test_pages_that_could_not_be_read_are_not_damage(self):
        header = "*** in database main ***"
        for lines, damaged in (((READ_ERROR,), False), ((header, READ_ERROR), False),
                               ((header, READ_ERROR, OTHER_ERROR), True), ((OTHER_ERROR,), True),
                               ((header, "Tree 2 page 21: unable to get the page. error code=11"), True)):
            with self.subTest(lines=lines), self.answer(*lines):
                with self.assertRaises(core.Failed) as caught:
                    integrity.refuse_damaged()
                self.assertEqual(isinstance(caught.exception, core.Damaged), damaged)

    def test_stop_if_damaged_looks_only_at_the_exact_database_error(self):
        with self.direct():
            self.assertIsNone(integrity.stop_if_damaged(damaged_error()))
            with mock.patch.object(integrity, "refuse_damaged", side_effect=AssertionError) as looked:
                for error in (ValueError(), sqlite3.OperationalError(), sqlite3.IntegrityError(),
                              sqlite3.ProgrammingError()):
                    self.assertIsNone(integrity.stop_if_damaged(error))
            looked.assert_not_called()
            err = io.StringIO()
            with mock.patch.object(integrity, "refuse_damaged", side_effect=core.Failed("cannot tell")), \
                    contextlib.redirect_stderr(err):
                self.assertIsNone(integrity.stop_if_damaged(damaged_error()))
            self.assertEqual(err.getvalue(), "cannot tell\n")
            damage_page(self.db())
            with self.assertRaises(core.Damaged):
                integrity.stop_if_damaged(damaged_error())

    def test_the_guards_stop_on_damage_and_park_nothing(self):
        self.ork("loop", "enqueue", "j", "1")
        damage_page(self.db())
        state = self.sql("SELECT state, park_reason FROM loops")
        with self.direct(), self.connection() as c:
            with self.assertRaises(core.Damaged):
                tick_mod.tick_guard(c, "x", raiser(damaged_error()))
            with self.assertRaises(core.Damaged):
                tick_mod.tick_guard(c, "x", raiser(core.Damaged("damaged")))
            with self.assertRaises(core.Damaged):
                tick_mod.post_guard(c, raiser(damaged_error()), None)
            with self.assertRaises(core.Damaged):
                tick_mod.loop_guard(c, 1, raiser(damaged_error()))
            with mock.patch.object(store, "loop_park", side_effect=damaged_error()) as park, \
                    self.assertRaises(core.Damaged):
                tick_mod.loop_guard(c, 1, raiser(ValueError("other")))
            park.assert_called_once()
        self.assertEqual(self.sql("SELECT state, park_reason FROM loops"), state)

    def guards_go_on(self, error):
        err = io.StringIO()
        with self.direct(), self.connection() as c, contextlib.redirect_stderr(err):
            self.assertEqual(tick_mod.tick_guard(c, "x", raiser(error), default="default"), "default")
            self.assertIsNone(tick_mod.post_guard(c, raiser(error), None))
            tick_mod.loop_guard(c, 1, raiser(error))
        name = type(error).__name__
        for line in (f"x: {name}: ", f"post: {name}: ", f"L1: parked loop-error: {name}: "):
            self.assertIn(line, err.getvalue())
        self.assertEqual(self.sql("SELECT state, park_reason FROM loops"), [("parked", "loop-error")])

    def test_the_guards_go_on_after_a_database_error_on_a_healthy_database(self):
        self.ork("loop", "enqueue", "j", "1")
        self.guards_go_on(damaged_error())

    def test_the_guards_go_on_after_another_error_on_a_damaged_database(self):
        self.ork("loop", "enqueue", "j", "1")
        damage_page(self.db())
        self.guards_go_on(ValueError("other"))

    def test_a_database_error_outside_the_guards(self):
        for once in (True, False):
            error = damaged_error()
            with self.subTest(once=once, damaged=False), self.direct(), \
                    mock.patch.object(tick_mod, "loop_tick", side_effect=error):
                with self.assertRaises(sqlite3.DatabaseError) as caught:
                    service_mod.cmd_loop_runner(args(once=once))
                self.assertIs(caught.exception, error)
        for once in (True, False):
            shutil.copyfile(self.db(), self.db() + ".healthy")

            def tick():
                damage_page(self.db())
                raise damaged_error()
            with self.subTest(once=once, damaged=True), self.direct(), \
                    mock.patch.object(tick_mod, "loop_tick", side_effect=tick):
                with self.assertRaises(core.Damaged):
                    service_mod.cmd_loop_runner(args(once=once))
            os.replace(self.db() + ".healthy", self.db())

    def test_a_running_service_stops_when_the_daily_copy_meets_damage(self):
        s = harness.unix_socket(self, socket.SOCK_DGRAM)
        self.addCleanup(s.close)
        s.bind(os.path.join(self.d, "notify.sock"))
        s.settimeout(harness.WAIT)
        self.env["NOTIFY_SOCKET"] = os.path.join(self.d, "notify.sock")
        self.ork("config-set", "loop.tick_s", "0.05")
        self.seed_check()
        offset, size = add_filler(self.db())
        p = self.spawn(sys.executable, harness.ORK, "loop", "runner")
        self.assertEqual(s.recv(256), b"READY=1")
        with open(self.db(), "r+b") as f:
            f.seek(offset)
            f.write(b"\xff" * size)
        self.advance(86400)
        p.wait(harness.WAIT)
        err = p.stderr.read()
        self.assertEqual(p.returncode, 65, err)
        self.assertIn("runner-check-failed", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='backup-failed'"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM outbox WHERE kind='notify'"), [(0,)])


def connect_first(*firsts):
    """A sqlite3.connect whose first calls give these (an error to raise or an answer line), then the real one."""
    real, left = sqlite3.connect, list(firsts)

    def connect(*a, **kw):
        if not left:
            return real(*a, **kw)
        first = left.pop(0)
        if isinstance(first, BaseException):
            raise first
        conn = mock.MagicMock()
        conn.execute.return_value.fetchall.return_value = [(first,)]
        return conn
    return mock.patch.object(integrity.sqlite3, "connect", side_effect=connect)


def undecodable():
    return UnicodeDecodeError("utf-8", b"\xd1", 0, 1, "invalid continuation byte")


def unreadable(suffix):
    def read(path):
        if path.endswith(suffix):
            raise OSError(errno.EIO, os.strerror(errno.EIO), path)
    return mock.patch.object(integrity, "read_all", side_effect=read)


def held_locks(path):
    """The POSIX locks this process holds on the file at path, from the fdinfo of its own descriptors: the list of
    all locks of the system can repeat or miss a line while other processes lock and unlock."""
    inode = str(os.stat(path).st_ino)
    held = set()
    for name in os.listdir("/proc/self/fdinfo"):
        try:
            with open(f"/proc/self/fdinfo/{name}") as f:
                lines = f.readlines()
        except FileNotFoundError:
            continue
        for words in map(str.split, lines):
            if words[0] == "lock:" and words[2] == "POSIX" and words[-3].split(":")[-1] == inode:
                held.add(tuple(words[2:]))
    return held


class Issue404ReadErrors(harness.Rounds):
    db = Issue393DamagedStops.db
    direct = Issue393DamagedStops.direct
    connection = Issue393DamagedStops.connection
    answer = Issue393DamagedStops.answer

    def once(self):
        err = io.StringIO()
        with self.direct(), contextlib.redirect_stderr(err):
            code = cli.main(["loop", "runner", "--once"])
        return code, err.getvalue()

    def run_once(self):
        p = orkfork.run(("loop", "runner", "--once"), self.env)
        self.assertNotIn("Traceback", p.stderr)
        return p.returncode, p.stderr

    def assert_no_damage(self):
        with self.direct(), self.assertRaises(core.Failed) as caught:
            integrity.refuse_damaged()
        self.assertNotIsInstance(caught.exception, core.Damaged)

    def backup_folder(self, *names):
        folder = os.path.join(self.env["ORK_STATE"], "backup")
        os.makedirs(folder, exist_ok=True)
        for name in names:
            write_bytes(os.path.join(folder, name), b"copy")
        return folder

    def empty_database(self):
        for suffix in ("-wal", "-shm"):
            if os.path.exists(self.db() + suffix):
                os.remove(self.db() + suffix)
        write_bytes(self.db(), b"")

    def test_damage_that_is_not_found_again(self):
        for first in ("failed to get page 7", sqlite3.DatabaseError("malformed")):
            with self.subTest(first=first):
                with connect_first(first):
                    code, err = self.once()
                self.assertEqual(code, 1, err)
                self.assertIn("not found again", err)
                with connect_first(first):
                    self.assert_no_damage()

    def test_a_file_that_cannot_be_read(self):
        for suffix in ("ork.db", "ork.db-wal"):
            with self.subTest(suffix=suffix), self.answer("failed to get page 7"), unreadable(suffix):
                code, err = self.once()
                self.assertEqual(code, 1, err)
                path = os.path.join(self.env["ORK_STATE"], suffix)
                self.assertTrue(err.startswith(f"runner-check-failed: {path} could not be read: "), err)
                self.assertIn(os.strerror(errno.EIO), err)
                self.assertTrue(err.endswith("; the runner does not start\n"), err)

    def test_a_missing_wal_is_not_a_read_failure(self):
        def read(path):
            if path.endswith("-wal"):
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
        with self.answer("failed to get page 7"), mock.patch.object(integrity, "read_all", side_effect=read):
            code, err = self.once()
        self.assertEqual(code, 65, err)

    def test_a_second_check_that_cannot_tell(self):
        for second in (sqlite3.OperationalError("database is locked"), READ_ERROR):
            with self.subTest(second=second), connect_first("failed to get page 7", second):
                self.assert_no_damage()

    def test_a_damaged_page_exits_65_with_the_advice(self):
        damage_page(self.db())
        code, err = self.run_once()
        self.assertEqual(code, 65, err)
        for text in ("runner-check-failed", "ork.db-wal", "ork.db-shm",
                     os.path.join(self.env["ORK_STATE"], "backup"), f"systemctl --user start {RUNNER}"):
            self.assertIn(text, err)

    def test_an_unsupported_file_format(self):
        with open(self.db(), "r+b") as f:
            f.seek(47)
            f.write(b"\x09")
        code, err = self.run_once()
        self.assertEqual(code, 65, err)
        self.assertIn("unsupported file format", err)

    def test_a_name_that_cannot_be_decoded(self):
        with connect_first(undecodable(), undecodable()):
            code, err = self.once()
        self.assertEqual(code, 65, err)
        self.assertIn("runner-check-failed", err)
        with connect_first(undecodable()):
            code, err = self.once()
        self.assertEqual(code, 1, err)

    def test_an_empty_database_with_a_daily_copy(self):
        folder = self.backup_folder("ork-2026-01-01.db")
        self.empty_database()
        code, err = self.run_once()
        self.assertEqual(code, 65, err)
        self.assertIn("runner-check-failed", err)
        self.assertIn(folder, err)
        with self.direct(), mock.patch.object(check.time, "sleep") as sleep:
            with self.assertRaises(core.Damaged):
                integrity.refuse_damaged()
        sleep.assert_called_once_with(1)

    def test_an_empty_database_without_a_daily_copy(self):
        for names in (None, (), ("pre-runner-x.db", ".ork-2026-01-01.db.tmp", "ork-2026-01-01.db.old")):
            with self.subTest(names=names):
                shutil.rmtree(os.path.join(self.env["ORK_STATE"], "backup"), ignore_errors=True)
                if names is not None:
                    self.backup_folder(*names)
                self.empty_database()
                code, err = self.run_once()
                self.assertEqual(code, 0, err)

    def test_no_database_with_a_daily_copy(self):
        self.backup_folder("ork-2026-01-01.db")
        self.empty_database()
        os.remove(self.db())
        code, err = self.run_once()
        self.assertEqual(code, 0, err)

    def test_a_database_that_is_filled_at_the_second_look(self):
        healthy = self.db() + ".healthy"
        with contextlib.closing(sqlite3.connect(self.db())) as source, \
                contextlib.closing(sqlite3.connect(healthy)) as dest:
            source.backup(dest)
        data = read_bytes(healthy)
        self.backup_folder("ork-2026-01-01.db")
        self.empty_database()
        with mock.patch.object(check.time, "sleep", side_effect=lambda _s: write_bytes(self.db(), data)):
            code, err = self.once()
        self.assertEqual(code, 0, err)

    def test_read_all_keeps_the_locks(self):
        with self.connection() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("BEGIN")
            c.execute("SELECT COUNT(*) FROM loops").fetchall()
            held = held_locks(self.db())
            self.assertTrue(held)
            self.assertIsNone(integrity.read_all(self.db()))
            self.assertEqual(held_locks(self.db()), held)
        missing = os.path.join(self.d, "missing")
        with self.assertRaises(FileNotFoundError) as caught:
            integrity.read_all(missing)
        self.assertEqual(caught.exception.filename, missing)

    def test_integrity_returns(self):
        self.assertIsNone(integrity.integrity(self.db()))
        with mock.patch.object(integrity.sqlite3, "connect", side_effect=sqlite3.OperationalError("database is locked")):
            found = integrity.integrity(self.db())
        self.assertIsInstance(found, core.Failed)
        self.assertNotIsInstance(found, core.Damaged)
        damage_page(self.db())
        self.assertIsInstance(integrity.integrity(self.db()), core.Damaged)

    def test_the_first_connection_is_closed_before_the_read(self):
        read = []
        with self.answer(OTHER_ERROR):
            conn = integrity.sqlite3.connect()

            def read_all(path):
                conn.close.assert_called()
                read.append(path)
            with mock.patch.object(integrity, "read_all", side_effect=read_all), self.assertRaises(core.Damaged):
                integrity.refuse_damaged()
        self.assertIn(self.db(), read)

    def test_a_running_runner_goes_on_when_the_file_cannot_be_read(self):
        err = io.StringIO()
        with self.answer(OTHER_ERROR), unreadable("ork.db"), contextlib.redirect_stderr(err):
            self.assertIsNone(integrity.stop_if_damaged(damaged_error()))
        self.assertIn("could not be read", err.getvalue())

    def test_damage_comes_out_of_the_guards_before_the_rollback(self):
        damage_page(self.db())
        conn = mock.MagicMock()
        conn.rollback.side_effect = sqlite3.OperationalError("cannot rollback")
        with self.direct():
            for guard in (lambda: tick_mod.loop_guard(conn, 1, raiser(damaged_error())),
                          lambda: tick_mod.post_guard(conn, raiser(damaged_error()), None),
                          lambda: tick_mod.tick_guard(conn, "x", raiser(damaged_error()))):
                with self.assertRaises(core.Damaged):
                    guard()


def rare_errors():
    return (sqlite3.DataError("string or blob too big"),
            sqlite3.OperationalError("Could not decode to UTF-8 column 'integrity_check' with text 'x'"))


def run_read_all_code(path, opener):
    with mock.patch.object(sys, "argv", ["-c", path]):
        try:
            exec(integrity.READ_ALL, {"open": opener})
        except SystemExit as e:
            return e.code
    return 0


class Issue410RareDamage(harness.Rounds):
    db = Issue393DamagedStops.db
    direct = Issue393DamagedStops.direct
    answer = Issue393DamagedStops.answer
    once = Issue404ReadErrors.once
    run_once = Issue404ReadErrors.run_once
    backup_folder = Issue404ReadErrors.backup_folder
    empty_database = Issue404ReadErrors.empty_database

    def database_of_size(self, size):
        self.empty_database()
        write_bytes(self.db(), b"S" * size)

    def test_a_rare_error_found_twice_is_damage(self):
        for error in rare_errors():
            with self.subTest(error=type(error).__name__), connect_first(error, error):
                code, err = self.once()
                self.assertEqual(code, 65, err)
                self.assertIn("runner-check-failed", err)
                self.assertIn(type(error).__name__, err)

    def test_a_rare_error_found_once_is_not_damage(self):
        for error in rare_errors():
            with self.subTest(error=type(error).__name__), connect_first(error):
                code, err = self.once()
                self.assertEqual(code, 1, err)
                self.assertIn("not found again", err)

    def test_a_locked_database_is_not_damage(self):
        error = sqlite3.OperationalError("database is locked")
        with connect_first(error, error):
            code, err = self.once()
        self.assertEqual(code, 1, err)
        with connect_first(error):
            found = integrity.integrity(self.db())
        self.assertIsInstance(found, core.Failed)
        self.assertNotIsInstance(found, core.Damaged)

    def test_a_running_runner_does_not_look_after_a_rare_error(self):
        with mock.patch.object(integrity, "refuse_damaged", side_effect=AssertionError) as looked:
            for error in rare_errors():
                self.assertIsNone(integrity.stop_if_damaged(error))
        looked.assert_not_called()

    def test_the_reading_code_reports_an_error_after_the_first_chunk(self):
        opener = mock.MagicMock()
        opener.return_value.__enter__.return_value.read.side_effect = [b"x", OSError(errno.EIO, "broken"), b""]
        self.assertEqual(run_read_all_code(self.db(), opener), errno.EIO)

    def test_the_reading_code_reads_the_whole_file(self):
        path = os.path.join(self.d, "large")
        write_bytes(path, b"x" * (3 * (1 << 20) + 5))
        counted = []

        @contextlib.contextmanager
        def opener(*a):
            with open(*a) as f:
                def read(*n):
                    data = f.read(*n)
                    counted.append(len(data))
                    return data
                yield mock.Mock(read=read)
        self.assertEqual(run_read_all_code(path, opener), 0)
        self.assertEqual(sum(counted), os.path.getsize(path))

    def test_a_database_that_is_gone_at_the_read(self):
        def read(path):
            if path == self.db():
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
        with self.answer(OTHER_ERROR), mock.patch.object(integrity, "read_all", side_effect=read):
            code, err = self.once()
        self.assertEqual(code, 1, err)
        self.assertIn("could not be read", err)

    def test_a_wal_that_is_gone_at_the_read(self):
        def read(path):
            if path == self.db() + "-wal":
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
        with connect_first("failed to get page 7", OTHER_ERROR), \
                mock.patch.object(integrity, "read_all", side_effect=read):
            code, err = self.once()
        self.assertEqual(code, 65, err)
        self.assertIn(OTHER_ERROR, err)

    def test_a_database_of_at_most_one_byte_with_a_daily_copy(self):
        self.backup_folder("ork-2026-01-01.db")
        for size in (0, 1):
            with self.subTest(size=size):
                self.database_of_size(size)
                code, err = self.run_once()
                self.assertEqual(code, 65, err)
                first = err.splitlines()[0]
                self.assertIn("runner-check-failed", first)
                self.assertIn(f"{self.db()} is empty", first)
                self.assertNotIn("has 0 bytes", first)

    def test_a_database_of_one_byte_without_a_daily_copy(self):
        self.database_of_size(1)
        code, err = self.run_once()
        self.assertEqual(code, 0, err)

    def test_a_killed_reading_process_is_named_by_its_signal(self):
        code_that_dies = "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"
        with mock.patch.object(integrity, "READ_ALL", code_that_dies):
            with self.answer(OTHER_ERROR):
                code, err = self.once()
            with self.assertRaises(OSError) as caught:
                integrity.read_all(self.db())
        self.assertEqual(code, 1, err)
        self.assertIn("the reading process was killed by signal 9", err)
        self.assertNotIn("Unknown error", err)
        self.assertEqual((caught.exception.errno, caught.exception.filename), (errno.EIO, self.db()))

    def test_a_damaged_page_gives_the_six_lines_of_advice(self):
        damage_page(self.db())
        code, err = self.run_once()
        self.assertEqual(code, 65, err)
        first, *rest = err.splitlines()
        self.assertTrue(first.startswith("runner-check-failed: "), first)
        self.assertEqual(rest, advice(self.env["ORK_STATE"]))


class Issue434OtherCommands(harness.Rounds):
    def test_every_command_names_the_damage(self):
        db = os.path.join(self.env["ORK_STATE"], "ork.db")
        c = sqlite3.connect(db)
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = c.execute("PRAGMA page_size").fetchone()[0]
        jobs = c.execute("SELECT rootpage FROM sqlite_master WHERE name='jobs'").fetchone()[0]
        c.close()
        for offset, command in (((jobs - 1) * size, ("plans",)), (0, ("loops",))):
            with open(db, "r+b") as f:
                f.seek(offset)
                f.write(b"\xff" * 100)
            with self.subTest(command=command):
                first, *rest = self.ork(*command, code=65).splitlines()
                self.assertTrue(first.startswith("runner-check-failed: "), first)
                self.assertEqual(rest, advice(self.env["ORK_STATE"]))

    def test_a_healthy_database_keeps_the_error(self):
        error = sqlite3.DatabaseError("no damage")
        with mock.patch.object(core, "STATE", self.env["ORK_STATE"]), \
                mock.patch.object(schema, "db", side_effect=error), self.assertRaises(sqlite3.DatabaseError) as caught:
            cli.main(["plans"])
        self.assertIs(caught.exception, error)


LOCKER = """import fcntl, sys
f = open(sys.argv[1], "wb")
fcntl.lockf(f, fcntl.LOCK_EX, 1, 1000)
print("ready", flush=True)
while True:
    for op in (fcntl.LOCK_EX, fcntl.LOCK_UN):
        for i in range(40):
            fcntl.lockf(f, op, 1, 2 * i)
"""


class Issue428HeldLocks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.d = folder.name

    def locked(self, name, *ranges):
        path = os.path.join(self.d, name)
        f = open(path, "wb")
        self.addCleanup(f.close)
        for start, end in ranges:
            fcntl.lockf(f, fcntl.LOCK_EX, end - start + 1, start)
        return path

    def ranges(self, path):
        held = held_locks(path)
        self.assertIsInstance(held, set)
        for lock in held:
            self.assertEqual(lock[0], "POSIX")
        return sorted((int(lock[-2]), int(lock[-1])) for lock in held)

    def test_each_locked_range_is_one_tuple(self):
        path = self.locked("mine", (10, 19), (100, 104))
        self.assertEqual(len(held_locks(path)), 2)
        self.assertEqual(self.ranges(path), [(10, 19), (100, 104)])

    def test_locking_by_other_processes_does_not_change_the_answer(self):
        path = self.locked("mine", (10, 19), (100, 104))
        for n in range(3):
            p = subprocess.Popen([sys.executable, "-I", "-c", LOCKER, os.path.join(self.d, f"other{n}")],
                                 stdout=subprocess.PIPE, text=True)
            self.addCleanup(p.communicate)
            self.addCleanup(p.kill)
            self.assertEqual(p.stdout.readline(), "ready\n")
        held = held_locks(path)
        self.assertEqual(self.ranges(path), [(10, 19), (100, 104)])
        for _ in range(3000):
            self.assertEqual(held_locks(path), held)

    def test_locks_dropped_by_another_descriptor_are_gone(self):
        path = self.locked("mine", (10, 19))
        self.assertTrue(held_locks(path))
        with open(path, "rb"):
            pass
        self.assertEqual(held_locks(path), set())

    def test_a_lock_on_another_file_is_not_in_the_answer(self):
        path = self.locked("mine", (10, 19))
        other = self.locked("other", (200, 229))
        free = self.locked("free")
        self.assertEqual(self.ranges(path), [(10, 19)])
        self.assertEqual(self.ranges(other), [(200, 229)])
        self.assertEqual(held_locks(free), set())


if __name__ == "__main__":
    unittest.main()
