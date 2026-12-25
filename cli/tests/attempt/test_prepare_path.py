#!/usr/bin/env python3
"""Tests for scripts/orkloop/attempt/prepare.py: programs that a loop does not find on its PATH.
Run: python3 -I tests/attempt/test_prepare_path.py -v"""
import contextlib
import itertools
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import prepare
from orkloop.loop import queue
from orkloop.state import config


def program(folder, name):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    with open(path, "w") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)


class NotOnPath(unittest.TestCase):
    def test_which_commands_are_judged(self):
        with tempfile.TemporaryDirectory() as d:
            program(d, "here")
            for cmd in ("gone -q", "A=1 B='x y' gone", "cd app && gone", "test -d a && A=1 gone && here", "gone -k 'a or b'", "'gone' x"):
                with self.subTest(cmd=cmd):
                    self.assertEqual(prepare.not_on_path(cmd, f"/nowhere:{d}"), "gone")
            for cmd in ("here -q", "here && gone", "gone -k 'a && b'", ".venv/bin/gone -q", "./gone",
                        "tools/make && gone", ". .venv/bin/activate && gone", "PATH=x:y gone", "A=1 PATH=x gone", "export PATH=x && gone",
                        "unset PATH && gone", "gone || here", "gone; here", "gone | here", "if gone", "! gone", "$X gone", "gone & here",
                        "gone 'x", "(gone)", "here -m gone", "cd app", "", None):
                with self.subTest(cmd=cmd):
                    self.assertIsNone(prepare.not_on_path(cmd, f"/nowhere:{d}"))
            for folders in (f".venv/bin:{d}", f"{d}:", ""):
                with self.subTest(folders=folders):
                    self.assertIsNone(prepare.not_on_path("gone -q", folders))

    def test_no_word_of_the_shell_counts_as_a_program(self):
        words = subprocess.run(["bash", "-c", "compgen -bk"], capture_output=True, text=True, check=True).stdout.split()
        self.assertIn("pushd", words)
        self.assertEqual([w for w in words if prepare.not_on_path(f"{w} x", "/nowhere")], [], "put these into SHELL_WORDS of prepare.py")


class ShellPath(harness.Queue):
    """A test program that only the shell of the user finds, as pytest in a virtual environment that is active."""

    def test_the_user_hears_of_it_before_a_round_is_paid(self):
        folder = os.path.join(self.d, "venv", "bin")
        program(folder, "runtests")
        self.env["PATH"] += os.pathsep + folder
        self.ork("plan-set", "j", "--suite", "runtests", "--done-cond", "done", "--landing", "local")
        self.ork("plan-move", "j", "next")
        why = f"a loop does not find runtests, a program of SUITE: its PATH is loop.step_path, {config.LOOP_KEYS['loop.step_path'][0]}"
        out = self.ork("preflight", "j")
        self.assertIn(f"warning: {why}, and not that of your shell, which has {folder}/runtests. Let ", out)
        self.assertIn("PREFLIGHT OK j", out)
        brief = os.path.join(self.d, "b.md")
        with open(brief, "w") as f:
            f.write("ROLE: implement\nTASK: t\nEDIT: a.txt\nCREATE: none\nACCEPT: runtests gone\n")
        self.ork("task-add", "j", "5", "--title", "t", "--accept", "runtests && test -f gone", "--brief", brief)
        out = self.ork("brief-check", "j", "5")
        for name in ("SUITE", "ACCEPT"):
            self.assertIn(f"warning: a loop does not find runtests, a program of {name}", out)
        for how in ("start", "enqueue"):
            self.assertIn(f"- {why}", self.ork("loop", how, "j", "2", code=3))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loops"), [(0,)])
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            for given, named in (({}, ["ACCEPT", "SUITE"]), ({"loop.trial_suite": "moved"}, ["ACCEPT", "SUITE"]), ({"loop.trial_suite": "ci"}, ["ACCEPT", "SUITE"]),
                                 ({"loop.suite_junit_cmd": "x {junit}"}, [])):
                with self.subTest(given=given):
                    found = [p.split(":")[0] for p in queue.entry_problems(c, "j", 5, given)]
                    self.assertEqual([p for p in found if "does not find" in p], [f"a loop does not find runtests, a program of {n}" for n in named])
            c.execute("UPDATE jobs SET landing='pr'")
            found = queue.entry_problems(c, "j", 5, {"loop.trial_suite": "ci", "loop.ci.expect": "tests"})
            self.assertEqual([p.split(":")[0] for p in found if "does not find" in p], ["a loop does not find runtests, a program of ACCEPT"])
            c.rollback()
        self.ork("config-set", "loop.step_path", f"{folder}:/usr/bin:/bin")
        self.assertEqual(self.ork("loop", "start", "j", "2").strip(), "L1")


class Issue615SuiteHere(harness.Queue):
    """#615: a loop whose SUITE runs here does not start, or take a SUITE, without the SUITE's program."""

    WHY = "a loop does not find nosuchrun, a program of SUITE: its PATH is loop.step_path, "

    def setUp(self):
        super().setUp()
        self.ork("plan-set", "j", "--suite", "true", "--done-cond", "done", "--landing", "local")
        self.ork("plan-move", "j", "next")
        self.ork("task-add", "j", "1", "--title", "t", "--accept", "true")

    @contextlib.contextmanager
    def db(self):
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            yield c

    def test_which_entries_look_for_the_suite(self):
        with self.db() as c:
            c.execute("UPDATE jobs SET suite='nosuchrun'")
            for landing, expect, accept in itertools.product(("local", "gitea", "pr"), ("unset", "tests"), ("true", "")):
                with self.subTest(landing=landing, expect=expect, accept=accept):
                    c.execute("UPDATE jobs SET landing=?", (landing,))
                    c.execute("UPDATE tasks SET accept=?", (accept,))
                    found = queue.entry_problems(c, "j", 1, {"loop.trial_suite": "ci", "loop.ci.expect": expect})
                    self.assertEqual(any(p.startswith(self.WHY) for p in found),
                                     (landing, expect, accept) != ("pr", "tests", "true"))

    def test_take_job_suite(self):
        self.ork("plan-set", "j", "--landing", "pr")
        for kv in ("loop.trial_suite=ci", "loop.ci.expect=tests"):
            self.ork("plan-set", "j", "--loop", kv)
        self.ork("loop", "enqueue", "j", "1")
        self.ork("plan-set", "j", "--suite", "nosuchrun")
        take = ("loop", "resume", "L1", "--take-job-suite")
        row = "SELECT phase, state, config, merge_probe FROM loops"
        self.sql("UPDATE loops SET merge_probe='p'")
        self.assertIn("L1 has the job's SUITE and SETUP", self.ork(*take))
        self.ork("plan-set", "j", "--suite", "true")
        self.ork(*take)
        self.ork("plan-set", "j", "--suite", "nosuchrun")
        self.sql("UPDATE loops SET merge_probe='p'")
        for state in ("running", "waiting:merge", "paused", "parked"):
            with self.subTest(state):
                self.sql("UPDATE loops SET state=?", state)
                before = self.sql(row)
                self.assertIn(self.WHY, self.ork(*take, "--set", "loop.ci.expect=unset", code=3))
                self.assertEqual(self.sql(row), before)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role) VALUES(1, 9, 'step', 'sync')")
        for state in ("queued", "parked"):
            with self.subTest("synced", state=state):
                self.sql("UPDATE loops SET state=?", state)
                before = self.sql(row)
                self.assertIn(self.WHY, self.ork(*take, code=3))
                self.assertEqual(self.sql(row), before)


if __name__ == "__main__":
    unittest.main()
