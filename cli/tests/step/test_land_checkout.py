#!/usr/bin/env python3
"""Tests for cli/orkloop/step/land.py: a local merge and the checkout of the user.
Run: python3 -I cli/tests/step/test_land_checkout.py -v"""
import contextlib
import io
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import tick


class BusyCheckout(harness.Land):
    landing = "local"

    def git(self, *args):
        return harness.run("git", "-C", self.repo, *args)

    def waits(self, why, told=1):
        """The loop waits with its merge because of why, after one trial, and has told so told times."""
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        [last] = self.sql("SELECT detail FROM events WHERE kind='unit-end' ORDER BY rowid DESC LIMIT 1")
        self.assertIn(f"land ok merge-pending: the checkout {self.repo} {why}", last[0])
        self.assertEqual(self.notifies(), ["checkout-busy"] * told)
        self.assertEqual(len(self.trials()), 1)

    def test_the_merge_waits_until_the_checkout_is_ready(self):
        aid = self.approved()[0]
        with open(os.path.join(self.repo, "notes.md"), "w") as f:
            f.write("mine\n")
        self.drive()
        self.waits("has changes that are not committed (notes.md): commit them or take them out of it")
        self.assertIn("has changes that are not committed (notes.md)", self.ork("land", aid, code=3))
        self.git("checkout", "-q", "-b", "mine")
        self.git("add", "notes.md")
        self.git("commit", "-qm", "mine")
        self.advance(70)
        self.drive()
        self.waits("is not on main but on mine: check out main there")
        self.git("checkout", "-q", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "the base moves while the loop waits")
        for text in ("staged\n", harness.read_file(os.path.join(self.repo, "a.txt"))):
            with open(os.path.join(self.repo, "a.txt"), "w") as f:
                f.write(text)
            if text == "staged\n":
                self.git("add", "a.txt")
        self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('x', 'j', 'L1', 'parked', 'merge-wait-max')")
        self.advance(70)
        self.drive()
        self.waits("has changes that are not committed (a.txt)", told=2)
        self.git("reset", "-q")
        self.advance(70)
        self.scenario("distill", [{"hang": True}])
        self.drive(10)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertIn("src/land.txt", self.git("ls-files"))
        self.assertEqual(len(self.trials()), 2)
        self.assertEqual(self.notifies(), ["checkout-busy", "checkout-busy", "landed"])

    def test_a_file_that_the_merge_would_overwrite(self):
        """#584: git merge overwrites an ignored file of the user without a word."""
        aid, path = self.approved()[0], os.path.join(self.repo, "src", "land.txt")
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as f:
            f.write("land.txt\n")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("mine\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        why = "has ignored files that the merge would overwrite (src/land.txt): take them out of it"
        self.assertIn(why, self.ork("land", aid, code=3))
        self.drive()
        self.waits(why)
        self.assertEqual(harness.read_file(path), "mine\n")
        os.remove(path)
        self.advance(70)
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])

    def test_a_runner_that_stays_says_it_at_its_next_tick(self):
        self.approved()

        def db():
            c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
            self.addCleanup(c.close)
            c.row_factory = sqlite3.Row
            return c

        def ticks():
            with self.assertRaises(KeyboardInterrupt):
                tick.loop_tick()
        said = io.StringIO()
        with (mock.patch.dict(tick.TOLD, clear=True), mock.patch.object(tick.schema, "db", db),
              mock.patch.object(tick, "loop_profile", side_effect=KeyboardInterrupt), contextlib.redirect_stderr(said)):
            ticks()
            for kind, detail in (("checkout-busy", "the checkout is busy"), ("parked", "loop-error: said before")):
                self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('x', 'j', 'L1', ?, ?)", kind, detail)
            ticks()
            ticks()
        self.assertEqual(said.getvalue(), "L1 checkout-busy: the checkout is busy; ork loop show L1 says more\n")

    def test_the_start_of_a_loop_says_it_and_goes_on(self):
        self.preflight()
        for n in ("2", "3"):
            self.ork("task-add", "j", n, "--title", "t", "--accept", "true")
        self.assertEqual(self.ork("loop", "start", "j", "1"), "L1\n")
        for name in "abcde":
            with open(os.path.join(self.repo, name), "w"):
                pass
        self.git("init", "-q", "nested")
        note = f"note: ork merges into this checkout at the end, and waits while the checkout {self.repo} "
        self.assertIn(f"L2\n{note}has changes that are not committed (a, b, c and 3 more): ", self.ork("loop", "start", "j", "2"))
        self.git("checkout", "-q", "--detach")
        self.assertIn(f"L3\n{note}is not on main but on no branch: ", self.ork("loop", "enqueue", "j", "3"))


if __name__ == "__main__":
    unittest.main()
