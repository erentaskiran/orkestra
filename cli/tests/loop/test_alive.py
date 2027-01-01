#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/alive.py.
Run: python3 -I cli/tests/loop/test_alive.py -v"""
import json
import os
import subprocess
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import alive
from orkloop.state import core


class Issue244ProviderAlive(harness.Admit):
    """#244: time without a runner tick does not count toward loop.provider_wait_max_h."""

    def limited(self):
        self.scenario("distill", [{"out": harness.PROVIDER}] * 10)
        self.start(1, "distill")
        self.tick()
        self.round(1, 1)
        self.assertEqual(self.loop_row()[:2], ("distill", "waiting:provider"))

    def hourly_retries(self, *seqs):
        self.prof(loop_tick_s=3600)
        for seq in seqs:
            self.advance(3600)
            self.tick()
            self.assertEqual(len(self.units(1)), seq)
            self.round(1, seq)
            self.assertEqual(self.loop_row()[:2], ("distill", "waiting:provider"))

    def parks_one_second_later(self, units):
        self.advance(1)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("distill", "parked", "provider-wait-max"))
        self.assertEqual(len(self.units(1)), units)

    def test_a_pause_does_not_count(self):
        self.limited()
        self.hourly_retries(2, 3, 4)
        self.sql("DELETE FROM config WHERE key='loop.tick_s'")
        self.advance(10 * 3600)
        self.tick()
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(len(self.units(1)), 5)
        self.assertEqual(len(self.events("host-gap")), 1)
        self.round(1, 5)
        self.hourly_retries(6, 7, 8)
        self.parks_one_second_later(8)

    def test_steady_ticks_keep_the_limit(self):
        self.limited()
        self.hourly_retries(*range(2, 8))
        self.parks_one_second_later(7)
        self.assertEqual(self.events("host-gap"), [])


JUMP = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import backup, tick
def jump(c):
    with open(sys.argv[2], "w") as f:
        f.write(sys.argv[3])
backup.daily_copy = jump
tick.loop_tick()
"""
WAITED = """import json, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import alive
from orkloop.state import core, schema
c = schema.db()
for gap in json.loads(sys.argv[2]):
    core.event(c, None, "runner", "host-gap", gap)
print(json.dumps([alive.waited(c, since) for since in json.loads(sys.argv[3])]))
c.rollback()
"""
DAMAGED = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import alive, store
from orkloop.state import core, integrity, schema
def damaged(e):
    raise core.Damaged("damaged")
integrity.stop_if_damaged = damaged
c = schema.db()
try:
    alive.tick(c, store.loop_profile(c))
except core.Damaged:
    print("Damaged")
"""
UNSTORED = """import os, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import alive, store
from orkloop.state import schema
replace = os.replace
def failing(src, dst):
    if str(dst).endswith("runner-tick"):
        raise OSError("no mark")
    replace(src, dst)
os.replace = failing
for _ in range(2):
    c = schema.db()
    alive.tick(c, store.loop_profile(c))
    c.close()
    c = schema.db()
    print(c.execute("SELECT COUNT(*) FROM events WHERE kind='host-gap'").fetchone()[0])
    c.close()
"""
ONE_RUNNER = """import json, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import alive, store
from orkloop.state import schema
known = []
for at in json.loads(sys.argv[3]):
    with open(sys.argv[2], "w") as f:
        f.write(str(at))
    c = schema.db()
    alive.tick(c, store.loop_profile(c))
    c.close()
    known.append([alive.marked(), alive.last_tick()])
print(json.dumps(known))
"""
NO_GAP = ("CREATE TRIGGER nogap BEFORE INSERT ON events WHEN NEW.kind='host-gap'"
          " BEGIN SELECT RAISE(ABORT, 'no gap'); END")


class Issue244MergeAlive(harness.SyncBase):
    """#244: time without a runner tick does not count toward loop.merge_wait_max_h."""
    set_mem = harness.MergeClock.set_mem
    pending = harness.MergeClock.pending
    refuse = harness.MergeClock.refuse
    held_trial = harness.TrialSteps.held_trial
    PARKED = ("land", "parked", "merge-wait-max")

    def limit_5h(self):
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.merge_wait_max_h','5','test')")

    def slow_ticks(self, on=True):
        if on:
            self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','3600','test')")
        else:
            self.sql("DELETE FROM config WHERE key='loop.tick_s'")

    def later(self, s):
        self.advance(s)
        self.drive()

    def mark(self):
        return os.path.join(self.env["ORK_STATE"], "loops", "runner-tick")

    def stored(self):
        return harness.read_file(self.mark()).strip()

    def gaps(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='host-gap' ORDER BY rowid")

    def gap(self, start, end):
        return f"{harness.iso(start)} {harness.iso(end)}"

    def child(self, code, *args):
        p = subprocess.run([sys.executable, "-I", "-c", code, harness.CLI, *args], env=self.env, cwd=self.d,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def waited(self, gaps, *since):
        return json.loads(self.child(WAITED, json.dumps(gaps), json.dumps(since)))

    def parks_one_second_later(self):
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.later(1)
        self.assertEqual(self.loop_row()[:3], self.PARKED)

    def test_pauses_do_not_count_in_waiting_merge(self):
        self.limit_5h()
        since = self.pending()
        self.slow_ticks()
        for _ in range(3):
            self.later(3600)
        self.slow_ticks(False)
        for _ in range(2):
            self.later(10 * 3600)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting()[0], since)
        self.assertEqual(len(self.gaps()), 2)
        self.slow_ticks()
        for _ in range(2):
            self.later(3600)
        self.parks_one_second_later()

    def test_steady_ticks_keep_the_limit(self):
        self.limit_5h()
        self.pending()
        self.slow_ticks()
        for _ in range(5):
            self.later(3600)
        self.parks_one_second_later()
        self.assertEqual(self.gaps(), [])

    def test_a_pause_does_not_park_a_refused_merge_wait(self):
        self.limit_5h()
        since = self.pending()
        self.refuse(since, alive.MARK_EVERY_S)
        self.later(10 * 3600)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.slow_ticks()
        for _ in range(4):
            self.later(3600)
        self.later(3600 - alive.MARK_EVERY_S)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.later(1)
        self.assertEqual(self.loop_row()[:3], self.PARKED)

    def test_a_pause_does_not_park_a_running_loop_behind_a_closed_gate(self):
        self.limit_5h()
        go = self.held_trial()
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json"), "w") as f:
            json.dump({"ok": False, "failed": ["x"], "ts": "t"}, f)
        open(go, "w").close()
        self.wait_rc(1, 3)
        self.tick()
        self.assertEqual((self.loop_row()[:2], self.roles()[-1]), (("land", "running"), ("trial", "ok")))
        self.later(10 * 3600)
        self.assertEqual(self.loop_row()[:2], ("land", "running"))
        self.slow_ticks()
        for _ in range(5):
            self.later(3600)
        self.assertEqual(self.loop_row()[:2], ("land", "running"))
        self.later(1)
        self.assertEqual(self.loop_row()[:3], self.PARKED)

    def test_a_sleep_inside_a_tick_does_not_park(self):
        self.limit_5h()
        since = self.pending()
        self.set_clock(since + 60)
        self.seed_check()
        self.child(JUMP, os.path.join(self.fake, "clock"), str(since + 60 + 10 * 3600))
        self.assertNotEqual(self.loop_row()[1], "parked")
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(len(self.gaps()), 1)

    def test_a_clock_set_back_does_not_stop_the_count(self):
        self.limit_5h()
        since = self.pending()
        self.set_clock(since + 365 * 86400)
        self.drive()
        self.assertEqual(len(self.gaps()), 1)
        self.set_clock(since + 3600)
        self.drive()
        self.assertEqual((len(self.gaps()), self.stored()), (1, str(since + 3600)))
        self.slow_ticks()
        for _ in range(4):
            self.later(3600)
        self.parks_one_second_later()

    def test_waited_subtracts_the_union_of_the_pauses(self):
        base = 1_000_000
        self.set_clock(base + 1000)
        self.tick()

        def gap(a, b):
            return self.gap(base + a, base + b)
        self.assertEqual(self.waited([gap(100, 300), gap(200, 400)], base), [700])
        self.assertEqual(self.waited([gap(100, 300)], base + 200), [700])
        self.assertEqual(self.waited([gap(100, 200)], base + 200), [800])
        self.assertEqual(self.waited([gap(600, 700), gap(100, 200)], base), [800])
        self.assertEqual(self.waited([gap(100, 200)], base + 2000, base + 1000), [0, 0])
        self.assertEqual(self.waited([gap(900, 1100)], base), [1000])

    def test_a_pause_is_longer_than_the_threshold(self):
        base = 1_000_000
        total = 0
        for tick_s, limit in ((None, 300), (3600, 7200)):
            if tick_s:
                self.slow_ticks()
            self.tick()
            for step, counts in ((limit, limit), (limit + 1, 0)):
                before, n = self.waited([], base)[0], len(self.gaps())
                self.advance(step)
                self.tick()
                total += step
                self.assertEqual(self.waited([], base), [before + counts], step)
                self.assertEqual(len(self.gaps()) - n, 0 if counts else 1, step)
        self.assertEqual(self.stored(), str(base + total))

    def test_a_pause_is_one_event(self):
        base = 1_000_000
        self.tick()
        self.advance(10 * 3600)
        self.tick()
        rows = [("runner", self.gap(base, base + 10 * 3600))]
        self.assertEqual(self.gaps(), rows)
        self.advance(10)
        self.tick()
        self.assertEqual(self.gaps(), rows)

    def ticks_in_one_runner(self, *at):
        """Tick at each of the times in one process. For each the time in the file and the newest tick it knows."""
        return json.loads(self.child(ONE_RUNNER, os.path.join(self.fake, "clock"), json.dumps(at)))

    def test_the_file_is_written_once_a_minute_and_the_runner_knows_each_tick(self):
        base = 1_000_000
        self.assertEqual(self.ticks_in_one_runner(base, base + 10, base + 59, base + 60, base + 70, base + 130),
                         [[base, base], [base, base + 10], [base, base + 59], [base + 60, base + 60],
                          [base + 60, base + 70], [base + 130, base + 130]])
        self.assertEqual(self.gaps(), [])

    def test_a_sleep_begins_at_the_last_tick_and_an_off_time_at_the_time_in_the_file(self):
        base = 1_000_000
        self.ticks_in_one_runner(base, base + 50, base + 4000, base + 4050)
        self.assertEqual(self.gaps(), [("runner", self.gap(base + 50, base + 4000))])
        self.ticks_in_one_runner(base + 9000)
        self.assertEqual(self.gaps()[1:], [("runner", self.gap(base + 4000, base + 9000))])

    def test_another_process_counts_up_to_now_while_the_file_is_fresh(self):
        base = 1_000_000
        self.ticks_in_one_runner(base)
        fresh = 2 * alive.MARK_EVERY_S
        for later, counts in ((fresh - 1, fresh - 1), (fresh, 0)):
            self.set_clock(base + later)
            self.assertEqual(self.waited([], base - 100), [100 + counts], later)

    def test_the_stored_tick(self):
        self.tick()
        with unittest.mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            self.assertEqual((self.stored(), alive.last_tick()), ("1000000", 1_000_000))
            for text in ("", "soon", "1.5"):
                with open(self.mark(), "w") as f:
                    f.write(text)
                self.assertIsNone(alive.last_tick(), text)
            os.remove(self.mark())
            self.assertIsNone(alive.last_tick())

    def test_without_a_stored_tick_the_wall_clock_counts(self):
        self.limit_5h()
        since = self.pending()
        self.later(300)
        self.assertEqual(self.gaps(), [])
        os.remove(self.mark())
        self.set_clock(since + 2 * 3600)
        self.drive()
        self.assertEqual(self.gaps(), [])
        with open(self.mark(), "w"):
            pass
        self.set_clock(since + 5 * 3600)
        self.drive()
        self.assertEqual(self.gaps(), [])
        self.parks_one_second_later()

    def test_an_unrecorded_pause_does_not_stop_the_tick(self):
        self.limit_5h()
        since = self.pending()
        self.sql(NO_GAP)
        self.advance(10 * 3600)
        self.assertEqual(self.child(DAMAGED), "Damaged\n")
        n = len(self.units())
        out = self.tick()
        self.assertEqual(len([line for line in out.splitlines() if "no gap" in line]), 1, out)
        self.assertEqual((self.gaps(), self.stored()), ([], str(since)))
        self.assertGreater(len(self.units()), n)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.sql("DROP TRIGGER nogap")
        self.tick()
        self.assertEqual(self.gaps(), [("runner", self.gap(since, since + 10 * 3600))])

    def test_an_unstored_tick_adds_no_second_event(self):
        self.tick()
        self.advance(10 * 3600)
        self.assertEqual(self.child(UNSTORED), "1\n1\n")
        self.assertEqual(self.stored(), "1000000")


if __name__ == "__main__":
    unittest.main()
