#!/usr/bin/env python3
"""Tests for the integrity check of ork.db at the runner's start (#390): the service and --once refuse to start on a
damaged database and write nothing to it. And for the runner that stops for good on a damaged database (#393).
Run: python3 -I tests/test_loop_integrity.py -v"""
import argparse, contextlib, io, os, re, shlex, shutil, socket, sqlite3, subprocess, sys, unittest
from unittest import mock
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import ork
import test_loop
from orkloop import check, core, runner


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


class Issue390RefuseDamaged(test_loop.Rounds):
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
                mock.patch.object(core, "db", side_effect=AssertionError) as db, \
                mock.patch.object(core, "locked", side_effect=AssertionError) as locked, \
                mock.patch.object(runner, "loop_tick", side_effect=AssertionError) as tick:
            with self.assertRaises(core.Failed) as caught:
                runner.cmd_loop_runner(args())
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
            self.assertIsNone(check.refuse_damaged())
            c = sqlite3.connect(self.db())
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', NULL, 'r', 'k', 'd')")
                self.assertIsNone(check.refuse_damaged())
            finally:
                c.close()

    def test_no_database_file(self):
        empty = os.path.join(self.d, "empty")
        os.makedirs(empty)
        with self.patched_state(empty):
            self.assertIsNone(check.refuse_damaged())
        self.assertEqual(os.listdir(empty), [])

    def test_state_path_with_uri_characters(self):
        parent = os.path.join(self.d, "parent")
        state = os.path.join(parent, "a 100% sure?")
        os.makedirs(state)
        db = os.path.join(state, "ork.db")
        add_filler(self.db())
        shutil.copyfile(self.db(), db)
        with self.patched_state(state):
            self.assertIsNone(check.refuse_damaged())
            offset, size = self.filler_page(db)
            with open(db, "r+b") as f:
                f.seek(offset)
                f.write(b"\xff" * size)
            with self.assertRaises(core.Failed):
                check.refuse_damaged()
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
            check.refuse_damaged()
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
        self.assertEqual(len(self.failure_text()), check.ERR_TAIL_CHARS)

    def test_index_that_does_not_match_its_table(self):
        mismatch_index(self.db(), "fi")
        self.refused("missing from index fi")

    def test_healthy_database_starts_the_queued_loop(self):
        self.scenario("contract", [{"hang": True}])
        self.enqueue()
        self.tick()
        self.assertEqual(self.sql("SELECT loop, seq FROM loop_units"), [(1, 1)])

    def test_units_and_check_do_not_look(self):
        with mock.patch.object(check, "refuse_damaged", side_effect=AssertionError) as looked, \
                mock.patch.object(runner, "runner_units") as units, \
                mock.patch.object(check, "cmd_runner_check") as probes:
            runner.cmd_loop_runner(args(units=True))
            runner.cmd_loop_runner(args(check=True))
        units.assert_called_once_with()
        probes.assert_called_once()
        looked.assert_not_called()


RUNNER = "ork-loop-runner.service"
READ_ERROR = "Tree 2 page 21: unable to get the page. error code=8458"
OTHER_ERROR = "row 1 missing from index fi"


def damaged_error():
    return sqlite3.DatabaseError("database disk image is malformed")


def raiser(error):
    def run(*_args):
        raise error
    return run


def unquoted(value):
    return shlex.split(re.sub(r"%%|%i|\$\$", lambda m: {"%%": "%", "%i": RUNNER, "$$": "$"}[m.group()], value))


class Issue393DamagedStops(test_loop.Rounds):
    def db(self):
        return os.path.join(self.env["ORK_STATE"], "ork.db")

    def overwrite_header(self):
        with open(self.db(), "r+b") as f:
            f.write(b"\xff" * 100)

    @contextlib.contextmanager
    def direct(self):
        state = self.env["ORK_STATE"]
        with mock.patch.object(core, "STATE", state), mock.patch.object(ork, "STATE", state):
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
        with self.direct(), mock.patch.object(check.sqlite3, "connect", return_value=conn):
            yield

    def units(self):
        out = self.ork("loop", "runner", "--units")
        service, notify = out.split("# ~/.config/systemd/user/ork-notify@.service\n")
        return service.splitlines(), notify.splitlines()

    def test_a_damaged_database_exits_65_and_says_how_to_restore(self):
        for damage in (lambda: damage_page(self.db()), self.overwrite_header):
            damage()
            p = test_loop.orkfork.run(("loop", "runner", "--once"), self.env)
            self.assertEqual(p.returncode, 65, p.stdout + p.stderr)
            self.assertNotIn("Traceback", p.stderr)
            first, second = p.stderr.splitlines()
            self.assertTrue(first.startswith("runner-check-failed: "), first)
            self.assertIn(self.db(), first)
            self.assertEqual(second, f"restore ork.db from {self.env['ORK_STATE']}/backup, then start the runner "
                                     f"again: systemctl --user start {RUNNER}")

    def test_code_and_class(self):
        self.assertEqual(core.DAMAGED_EXIT, 65)
        self.assertTrue(issubclass(core.Damaged, core.Failed))
        self.assertIn("65", ork.__doc__.split("Exit codes")[1])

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
                           timeout=test_loop.WAIT)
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
                    mock.patch.object(check.sqlite3, "connect", side_effect=error):
                with self.assertRaises(core.Failed) as caught:
                    check.refuse_damaged()
                self.assertEqual(isinstance(caught.exception, core.Damaged), damaged)

    def test_pages_that_could_not_be_read_are_not_damage(self):
        header = "*** in database main ***"
        for lines, damaged in (((READ_ERROR,), False), ((header, READ_ERROR), False),
                               ((header, READ_ERROR, OTHER_ERROR), True), ((OTHER_ERROR,), True),
                               ((header, "Tree 2 page 21: unable to get the page. error code=11"), True)):
            with self.subTest(lines=lines), self.answer(*lines):
                with self.assertRaises(core.Failed) as caught:
                    check.refuse_damaged()
                self.assertEqual(isinstance(caught.exception, core.Damaged), damaged)

    def test_stop_if_damaged_looks_only_at_the_exact_database_error(self):
        with self.direct():
            self.assertIsNone(check.stop_if_damaged(damaged_error()))
            with mock.patch.object(check, "refuse_damaged", side_effect=AssertionError) as looked:
                for error in (ValueError(), sqlite3.OperationalError(), sqlite3.IntegrityError(),
                              sqlite3.ProgrammingError()):
                    self.assertIsNone(check.stop_if_damaged(error))
            looked.assert_not_called()
            err = io.StringIO()
            with mock.patch.object(check, "refuse_damaged", side_effect=core.Failed("cannot tell")), \
                    contextlib.redirect_stderr(err):
                self.assertIsNone(check.stop_if_damaged(damaged_error()))
            self.assertEqual(err.getvalue(), "cannot tell\n")
            damage_page(self.db())
            with self.assertRaises(core.Damaged):
                check.stop_if_damaged(damaged_error())

    def test_the_guards_stop_on_damage_and_park_nothing(self):
        self.ork("loop", "enqueue", "j", "1")
        damage_page(self.db())
        state = self.sql("SELECT state, park_reason FROM loops")
        with self.direct(), self.connection() as c:
            with self.assertRaises(core.Damaged):
                runner.tick_guard(c, "x", raiser(damaged_error()))
            with self.assertRaises(core.Damaged):
                runner.tick_guard(c, "x", raiser(core.Damaged("damaged")))
            with self.assertRaises(core.Damaged):
                runner.post_guard(c, raiser(damaged_error()), None)
            with self.assertRaises(core.Damaged):
                runner.loop_guard(c, 1, raiser(damaged_error()))
            with mock.patch.object(runner, "loop_park", side_effect=damaged_error()) as park, \
                    self.assertRaises(core.Damaged):
                runner.loop_guard(c, 1, raiser(ValueError("other")))
            park.assert_called_once()
        self.assertEqual(self.sql("SELECT state, park_reason FROM loops"), state)

    def guards_go_on(self, error):
        err = io.StringIO()
        with self.direct(), self.connection() as c, contextlib.redirect_stderr(err):
            self.assertEqual(runner.tick_guard(c, "x", raiser(error), default="default"), "default")
            self.assertIsNone(runner.post_guard(c, raiser(error), None))
            runner.loop_guard(c, 1, raiser(error))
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
                    mock.patch.object(runner, "loop_tick", side_effect=error):
                with self.assertRaises(sqlite3.DatabaseError) as caught:
                    runner.cmd_loop_runner(args(once=once))
                self.assertIs(caught.exception, error)
        for once in (True, False):
            shutil.copyfile(self.db(), self.db() + ".healthy")

            def tick():
                damage_page(self.db())
                raise damaged_error()
            with self.subTest(once=once, damaged=True), self.direct(), \
                    mock.patch.object(runner, "loop_tick", side_effect=tick):
                with self.assertRaises(core.Damaged):
                    runner.cmd_loop_runner(args(once=once))
            os.replace(self.db() + ".healthy", self.db())

    def test_a_running_service_stops_when_the_daily_copy_meets_damage(self):
        s = test_loop.unix_socket(self, socket.SOCK_DGRAM)
        self.addCleanup(s.close)
        s.bind(os.path.join(self.d, "notify.sock"))
        s.settimeout(test_loop.WAIT)
        self.env["NOTIFY_SOCKET"] = os.path.join(self.d, "notify.sock")
        self.ork("config-set", "loop.tick_s", "0.05")
        self.seed_check()
        offset, size = add_filler(self.db())
        p = self.spawn(sys.executable, test_loop.ORK, "loop", "runner")
        self.assertEqual(s.recv(256), b"READY=1")
        with open(self.db(), "r+b") as f:
            f.seek(offset)
            f.write(b"\xff" * size)
        self.advance(86400)
        p.wait(test_loop.WAIT)
        err = p.stderr.read()
        self.assertEqual(p.returncode, 65, err)
        self.assertIn("runner-check-failed", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='backup-failed'"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM outbox WHERE kind='notify'"), [(0,)])


if __name__ == "__main__":
    unittest.main()
