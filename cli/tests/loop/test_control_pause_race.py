#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/tick.py and systemd.py: a pause or resume during a tick, and a stop that hangs.
Run: python3 -I cli/tests/loop/test_control_pause_race.py -v"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.step import kinds, steps


OFF = "--set", "loop.tdd=off"
BEFORE_THE_COLLECT = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import cli
from orkloop.loop import tick
real = tick.loop_guard


def loop_guard(c, lid, fn, *args):
    tick.loop_guard = real
    cli.main({command!r})
    real(c, lid, fn, *args)


tick.loop_guard = loop_guard
"""
KILL = """#!/bin/sh
case " $* " in
  *" stop "*ork-L1-*) exec sleep 600 ;;
  *" kill "*KILL*ork-L1-*|*" kill "*ork-L1-*KILL*|*" kill "*" 9 "*ork-L1-*) exec {real} stop ork-L1-u1.scope ;;
esac
exec {real} "$@"
"""


class PauseRace(harness.Land):
    landing = "local"

    def finished_round(self):
        self.start(1, None, *OFF)
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.tick(post=False)
        self.wait_rc(1, 1)

    def during_a_tick(self, *command):
        plain = self.TICK_WITHOUT_POST
        self.TICK_WITHOUT_POST = BEFORE_THE_COLLECT.format(command=["loop", *command]) + plain
        self.tick(post=False)
        self.TICK_WITHOUT_POST = plain

    def contract_rounds(self):
        return self.sql("SELECT COUNT(*) FROM loop_units WHERE role='contract'")[0][0]

    def pause_during_a_tick(self, *form):
        self.finished_round()
        self.during_a_tick("pause", *form)
        self.assertEqual(self.loop_row()[:4], ("green", "paused", None, 1))
        self.ork("loop", "resume", "--all")
        self.tick(post=False)
        self.assertEqual((self.contract_rounds(), self.sql("SELECT role FROM loop_units WHERE outcome IS NULL")),
                         (1, [("green",)]))

    def resume_during_a_tick(self, *command):
        self.finished_round()
        self.ork("loop", "pause", "--all")
        self.during_a_tick(*command)
        phase, state, _, total = self.loop_row()[:4]
        self.assertEqual((phase, total), ("green", 1))
        self.assertNotEqual(state, "paused")

    def test_a_pause_all_during_a_tick_keeps_the_result(self):
        self.pause_during_a_tick("--all")

    def test_a_pause_all_now_during_a_tick_keeps_the_result(self):
        self.pause_during_a_tick("--all", "--now")

    def test_a_resume_all_during_a_tick_is_not_undone(self):
        self.resume_during_a_tick("resume", "--all")
        self.assertIn('"paused":null', self.ork("snapshot").replace(" ", ""))

    def test_a_resume_of_one_loop_during_a_tick_is_not_undone(self):
        self.resume_during_a_tick("resume", "L1")

    def test_a_stop_that_hangs_ends_with_sigkill(self):
        self.start(1, None, *OFF)
        self.scenario("contract", [{"hang": True}] * 2)
        self.tick(post=False)
        self.active("ork-L1-u1")
        group = self.state("units.json")["ork-L1-u1"]["pgid"]
        double = os.path.join(self.d, "systemctl")
        harness.fakelib.write_text(double, KILL.format(real=self.env["ORK_SYSTEMCTL"]))
        os.chmod(double, 0o755)
        real, self.env["ORK_SYSTEMCTL"] = self.env["ORK_SYSTEMCTL"], double
        began = time.monotonic()
        line = self.ork("loop", "pause", "L1", "--now")
        self.assertLess(time.monotonic() - began, 20)
        self.env["ORK_SYSTEMCTL"] = real
        self.assertFalse(harness.fakelib.tree(group))
        self.assertIn("ended u1", line)
        self.advance(16)
        self.tick(post=False)
        self.ork("loop", "resume", "L1")
        self.tick(post=False)
        self.assertEqual((self.sql("SELECT seq FROM loop_units WHERE outcome IS NULL"), self.loop_row()[3]),
                         ([(2,)], 0))

    def test_every_step_of_a_loop_says_whether_it_may_be_cut(self):
        self.assertEqual(set(steps.STEP_CUT), set(kinds.STEP_KINDS) - {"post", "recheck"})
        self.assertEqual([steps.may_cut("step", k) for k in ("start", "setup", "commit", "sync", "land", "verify")],
                         [False, False, False, False, False, True])


if __name__ == "__main__":
    unittest.main()
