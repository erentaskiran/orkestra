#!/usr/bin/env python3
"""More cases of `ork loop resume --allow-change` (cli/orkloop/loop/allow.py, control.py, stops.py).
Run: python3 -I cli/tests/loop/test_control_allowchange_cases.py -v"""
import json
import os
import shlex
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import harness
import fakelib
import orkfork
from orkloop.loop import allow, store
from orkloop.round import inputs, launch
from orkloop.state import core, schema

NAMES, LISTED, TOLD = "tests/test_names.py", "src/x.py", "rest of the file"
BRIEF = f"ROLE: implement\nTASK: set x\nEDIT: none\nCREATE: {LISTED}\nACCEPT: test -f {LISTED}"
BASE = ["one", "two", "three", "four", "five"]
TOKEN = "MARK-gitea-token-value"
NOTIFY = "notify-send MARK-owner"


def text(lines):
    return "".join(f"{line}\n" for line in lines)


def change(line, before, after):
    return {"line": line, "before": before, "after": after}


def asked(path, wanted):
    changes = {} if wanted is None else {"needs_changes": [{"path": path, **wanted}]}
    return {"status": "question", "summary": "s", "disputes": [], "questions": ["may I?"], "needs_files": [path], **changes}


class AllowChangeCases(harness.Flow):
    def setUp(self):
        super().setUp()
        fakelib.write_text(os.path.join(self.repo, NAMES), text(BASE))
        self.commit(self.repo)
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")
        self.sql("UPDATE tasks SET brief_text=?, accept=?", BRIEF, f"test -f {LISTED}")
        self.aid, self.wt = self.started()[:2]

    def start(self, *args):
        self.ork("brief-check", "j", "1")
        return super().start(*args)

    def commit(self, folder):
        for args in (("add", "-A"), ("commit", "-qm", "work", "--allow-empty")):
            harness.run("git", "-C", folder, *args)
        return harness.run("git", "-C", folder, "rev-parse", "HEAD")

    def unit(self, role, said):
        [(seq,)] = self.sql("SELECT MAX(seq) + 1 FROM loop_units")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, ended, outcome) VALUES(1,?,'round',?,?,?,?,?,'ok')",
                 seq, role, role, self.udir(1, seq), "2100-01-01T00:00:00Z", f"2100-01-01T{seq // 60:02}:{seq % 60:02}:00Z")
        fakelib.write_text(os.path.join(self.udir(1, seq), "out.json"), json.dumps(harness.result(said)))

    def ask(self, wanted, path=NAMES):
        self.park(asked(path, wanted))
        [row] = self.rows()
        return row

    def allow(self, wanted):
        row = self.ask(wanted)
        self.assertEqual(row["change"], wanted)
        self.resume(row["change_command"])

    def kept(self):
        tables = self.sql("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        return {name: rows for (name,) in tables if (rows := self.sql(f'SELECT * FROM "{name}"'))}

    def refused(self, *args):
        before = self.kept()
        got = orkfork.run(["loop", "resume", "L1", *args], self.env)
        self.assertEqual((got.returncode, self.kept() == before), (3, True), got.stdout + got.stderr)
        return got.stdout + got.stderr

    def write(self, path, data):
        full = os.path.join(self.wt, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())

    def verify(self, code=0):
        self.commit(self.wt)
        return self.ork("verify", self.aid, code=code)

    def resume(self, command, *more):
        self.ork(*shlex.split(command)[1:], *more)

    def park(self, said):
        self.unit("green", said)
        self.sql("UPDATE loops SET state='parked', phase='green', park_reason='question', seq=(SELECT MAX(seq) FROM loop_units)")

    def rows(self):
        return [row for row in json.loads(self.ork("snapshot", "L1"))["stop"]["wants"] if row["limit"] == "files"]

    def test_the_secrets_of_the_installation_hide_a_change(self):
        self.env["ORK_GITEA_ENV"] = os.path.join(self.d, "gitea.env")
        fakelib.write_text(self.env["ORK_GITEA_ENV"], f"GITEA_URL=https://git.example.org\nGITEA_TOKEN={TOKEN}\n")
        os.chmod(self.env["ORK_GITEA_ENV"], 0o600)
        self.ork("config-set", "notify.cmd", NOTIFY)
        self.write(NAMES, text([TOKEN, NOTIFY, *BASE]))
        for wanted in (change(1, [], [TOKEN]), change(1, [TOKEN], []), change(2, [NOTIFY], ["new"]),
                       change(3, [], [self.env["ORK_GITEA_ENV"]]), change(3, [], [self.token])):
            with self.subTest(wanted=wanted):
                row = self.ask(wanted)
                self.assertEqual((row["change"], row["change_command"]), (None, None))
                said = self.refused("--allow-change", NAMES) + self.ork("snapshot", "L1")
                self.assertNotIn(TOKEN, said)
                self.assertNotIn(NOTIFY, said)

    def test_a_file_that_cannot_be_read_has_no_change(self):
        self.write("tests/test_bytes.py", b"\xff\xfe\n")
        for path in ("tests/test_new.py", "tests/test_bytes.py"):
            with self.subTest(path):
                row = self.ask(change(1, [], ["new"]), path)
                self.assertEqual((row["change"], row["change_command"]), (None, None))
                self.ork("snapshot")
                self.refused("--allow-change", path)
        self.ask(change(1, [], ["new"]))
        os.rename(self.wt, self.wt + ".away")
        self.ork("snapshot")
        [row] = self.rows()
        self.assertEqual((row["change"], row["change_command"]), (None, None))

    def test_an_allowed_change_narrows_nothing(self):
        self.write(LISTED, "a\nb\n")
        self.commit(self.wt)
        row = self.ask(change(1, ["a"], ["A"]), LISTED)
        self.assertEqual(row["answer"], "already")
        self.resume(row["change_command"])
        self.write(LISTED, "A\nb\nanother\n")
        self.verify()
        self.resume(self.ask(change(2, [], ["new"]))["change_command"], "--allow-file", NAMES)
        self.write(NAMES, "anything\n")
        self.verify()

    def test_a_round_names_the_change_of_a_file_that_verify_refused(self):
        self.unit("green", {})
        [(seq,)] = self.sql("SELECT MAX(seq) FROM loop_units")
        self.sql("UPDATE loop_units SET kind='step', role='verify' WHERE seq=?", seq)
        fakelib.write_text(os.path.join(self.udir(1, seq), inputs.VERIFY_FILE), json.dumps({"refused": [NAMES]}))
        row = self.ask(change(2, [], ["new"]))
        self.assertEqual((row["claimed"], row["change"]), (False, change(2, [], ["new"])))
        self.resume(row["change_command"])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_two_files_in_one_call(self):
        said = asked(NAMES, change(2, [], ["new"]))
        said["needs_files"].append("a.txt")
        said["needs_changes"].append({"path": "a.txt", **change(1, [], ["more"])})
        self.write("a.txt", "a\n")
        self.commit(self.wt)
        self.sql("UPDATE attempts SET base_sha=?", harness.run("git", "-C", self.wt, "rev-parse", "HEAD"))
        self.write(LISTED, "x\n")
        self.commit(self.wt)
        self.park(said)
        self.ork("loop", "resume", "L1", "--allow-change", NAMES, "--allow-change", "a.txt")
        logged = "\n".join(line for line in self.ork("log", "-n", "999").splitlines() if "change-allowed" in line)
        self.assertIn(NAMES, logged)
        self.assertIn("a.txt", logged)
        self.write(NAMES, text([BASE[0], "new", *BASE[1:]]))
        self.write("a.txt", "more\na\n")
        self.verify()

    def test_the_same_change_allowed_again_before_it_is_made_counts_once(self):
        self.write(LISTED, "x\n")
        self.commit(self.wt)
        self.allow(change(2, [], ["new"]))
        self.write(NAMES, text([*BASE, "kept out"]))
        self.allow(change(2, [], ["new"]))
        self.write(NAMES, text([BASE[0], "new", "new", *BASE[1:]]))
        self.assertIn(NAMES, self.verify(code=1))

    def test_every_told_round_is_told_about_the_change(self):
        def told():
            with mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
                c = schema.db()
            self.addCleanup(c.close)
            loop = c.execute("SELECT * FROM loops WHERE id=1").fetchone()
            cfg = store.loop_cfg(c, loop)
            with mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
                prompts = {role: launch.loop_prompt(c, store.loop_state(c, loop, cfg), cfg, role, 99, None)
                           for role in sorted(allow.TOLD)}
            return {role: [word in said for word in (NAMES, "zebra", TOLD)] for role, said in prompts.items()}

        row = self.ask(change(2, [], ["zebra"]))
        self.sql("DELETE FROM loop_units WHERE seq>1")
        self.assertEqual(told(), dict.fromkeys(allow.TOLD, [False] * 3))
        self.ask(change(2, [], ["zebra"]))
        row = self.rows()[0]
        self.resume(row["change_command"])
        self.sql("DELETE FROM loop_units WHERE seq>1")
        self.assertEqual(told(), dict.fromkeys(allow.TOLD, [True] * 3))

    def test_a_loop_and_a_database_from_before(self):
        self.park(asked(NAMES, None))
        self.sql("DROP TABLE IF EXISTS loop_changes")
        [row] = self.rows()
        self.assertEqual((row["change"], row["change_command"]), (None, None))
        self.ork("config-set", "notify.cmd", "unset")
        self.allow(change(2, [], ["new"]))

    def test_both_or_nothing_and_only_once(self):
        command = self.ask(change(2, [], ["new"]))["change_command"]
        self.sql("CREATE TRIGGER fail BEFORE INSERT ON events WHEN NEW.kind='resumed' BEGIN SELECT RAISE(ABORT, 'no'); END")
        before = self.kept()
        self.assertNotEqual(orkfork.run(shlex.split(command)[1:], self.env).returncode, 0)
        self.assertEqual(self.kept(), before)
        self.sql("DROP TRIGGER fail")
        self.resume(command)
        self.refused(*shlex.split(command)[4:])


if __name__ == "__main__":
    unittest.main()
