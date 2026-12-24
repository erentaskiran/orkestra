#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/places.py.
Run: python3 -I tests/loop/test_places.py -v"""
import glob
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
import orkfork
from orkloop.loop import heavy, places


SCRIPTS = os.path.join(os.path.dirname(harness.HERE), "scripts")
HEAVY = ("trial", "verify", "redcheck", "setup", "start")
TIMEOUT = """#!/usr/bin/env python3
import os, sys, time
fake, argv = os.path.join(os.environ["HOME"], ".fake"), sys.argv[1:]
if "step" not in argv or "L0" in argv:
    os.execv(sys.executable, [sys.executable, {real!r}, *argv])
go = os.path.join(fake, "go-" + argv[argv.index("step") + 1])
while not os.path.exists(go):
    time.sleep(0.02)
with open(go) as f:
    print(f.read())
os.remove(go)
"""
SYSTEMCTL = """#!/bin/sh
for a in "$@"; do
  [ "$a" = show ] && [ -e "$HOME/.fake/show-fails" ] && exit 1
done
exec {python} {real} "$@"
"""
ASK = """import json, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import places, store
from orkloop.state import core, schema
c = schema.db()
with core.locked():
    prof = store.loop_profile(c)
    places.prune(c, prof)
    print(json.dumps([places.taken(c, prof), places.holder(c, prof)]))
    c.commit()
"""
MEANWHILE = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import tick
from orkloop.state import core, schema
take, n, before = core.locked, 0, -1
def locked(key="state"):
    global n, before
    n += key == "state"
    if key == "state" and n == int(sys.argv[2]):
        c = schema.db()
        before = c.execute("SELECT COUNT(*) FROM loop_units WHERE outcome IS NULL").fetchone()[0]
        exec(sys.argv[3])
        c.commit()
        c.close()
    return take(key)
core.locked = locked
tick.loop_tick()
print(before)
"""
MISSED = """import sqlite3, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import tick
exec(sys.argv[2])
tick.loop_tick()
"""
A_LOCKED_READ = """
import orkloop.loop.start as start
real, left = start.unit_due, [1]
def unit_due(c, loop):
    if loop["id"] == 2 and left:
        left.pop()
        raise sqlite3.OperationalError("database is locked")
    return real(c, loop)
start.unit_due = unit_due
"""
A_FAILED_PASS = """
import orkloop.loop.heavy as heavy
def heavy_due(*args):
    raise RuntimeError("x")
heavy.heavy_due = heavy_due
"""
DRAIN_ENDS = """
answers = [True, False]
import orkloop.loop.queue as queue
queue.draining = lambda: answers.pop(0)
"""


class Places(harness.Admit):
    """Several loops with heavy steps. A step here runs until finish() ends it."""

    def setUp(self):
        super().setUp()
        self.sql("DELETE FROM config WHERE key='loop.max_heavy'")
        for name, text in (("timeout", TIMEOUT.format(real=self.bin("fake_timeout.py"))),
                           ("systemctl", SYSTEMCTL.format(python=sys.executable, real=self.bin("fake_systemctl.py")))):
            path = os.path.join(self.d, name)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        self.ork("config-set", "loop.timeout_bin", os.path.join(self.d, "timeout"))
        self.ork("config-set", "loop.step_timeout_min", "6000")
        self.env["ORK_SYSTEMCTL"] = os.path.join(self.d, "systemctl")
        self.heavy_dir = os.path.join(self.env["ORK_STATE"], "heavy")

    def junit(self):
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=x {junit}")

    def due(self, n, kind):
        """A started loop for task n whose due step is kind: a lost step of that kind is retried."""
        lid = self.start(n, "start" if kind == "start" else "land" if kind == "trial" else "green")
        if kind == "trial":
            self.sql("UPDATE loops SET attempt='x', wait_kind='merge', wait_since=?, backoff_s=10 WHERE id=?",
                     self.ts(harness.T0), lid)
        if kind != "start":
            self.add_unit(lid, 1, "step", kind, None, harness.T0 - 100, outcome="lost")
            self.sql("UPDATE loop_units SET phase=(SELECT phase FROM loops WHERE id=?) WHERE loop=?", lid, lid)
            self.sql("UPDATE loops SET seq=1 WHERE id=?", lid)
        return lid

    def open(self, *roles):
        """(loop, role) of the open units, only those of the roles when given."""
        return [r for r in self.sql("SELECT loop, role FROM loop_units WHERE loop IS NOT NULL AND outcome IS NULL"
                                    " ORDER BY id") if not roles or r[1] in roles]

    def tick(self):
        """A tick, then wait until the scope of every open step is there: a later clock must not find it missing."""
        out = super().tick()
        for unit, d in self.sql("SELECT unit, dir FROM loop_units WHERE kind='step' AND loop IS NOT NULL"
                                " AND outcome IS NULL"):
            self.until(lambda: self._registered(unit, d), f"{unit} registered")
        return out

    def finish(self, lid, event="git-tamper"):
        """End the loop's open step with a verdict (the default parks the loop); the next tick collects it."""
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE loop=? AND outcome IS NULL", lid)
        self.put(f"go-L{lid}", json.dumps({"event": event}))
        self.wait_rc(lid, seq)

    def release(self):
        for lid, _ in self.open(*HEAVY):
            self.finish(lid)

    def tearDown(self):
        for lid, _ in self.open(*HEAVY):
            self.put(f"go-L{lid}", "{}")
        super().tearDown()

    def since(self, lid):
        return self.sql("SELECT heavy_since FROM loops WHERE id=?", lid)[0][0]

    def state_of(self, lid):
        return self.loop_row(lid)[1]

    def show_fails(self, on):
        path = os.path.join(self.fake, "show-fails")
        open(path, "w").close() if on else os.remove(path)

    def ask(self):
        """(holders of a place, what keeps a loop waiting), after places.prune."""
        p = orkfork.run([SCRIPTS], self.env, code=ASK)
        return json.loads(p.stdout) if p.returncode == 0 else p.stderr.strip().splitlines()[-1]

    def entry(self, name="pytest", state="running", pid=None, t=harness.T0, order=1, **over):
        """A STATE/heavy entry of process pid (default: this one)."""
        pid = pid or os.getpid()
        e = dict({"boot": places.boot(), "pid": pid, "pid_start": places.pid_start(pid), "name": name,
                  "unit": f"ork-heavy-{pid}-{order}", "state": state, "asked": t, "order": order, "until": t + 3600,
                  "started": t if state == "running" else None}, **over)
        os.makedirs(self.heavy_dir, exist_ok=True)
        path = os.path.join(self.heavy_dir, f"{pid}-{order}.json")
        with open(path, "w") as f:
            json.dump(e, f)
        return path

    def dead_pid(self):
        p = subprocess.Popen(["true"])
        p.wait()
        return p.pid

    def waits(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='heavy-wait' ORDER BY rowid")

    def started_events(self, lid):
        return [d for (d,) in self.sql("SELECT detail FROM events WHERE kind='unit-start' AND ref=? ORDER BY rowid",
                                       f"L{lid}")]

    def notices(self, lid):
        return [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' AND loop=?", lid)
                if json.loads(p)["reason"] == "wait-long"]


class Issue341Places(Places):
    """#341: loop.max_heavy steps run a suite at once over all loops."""

    def test_one_place_for_every_heavy_kind(self):
        light = self.start(7, "start")
        self.junit()
        loops = [self.due(n, kind) for n, kind in enumerate(HEAVY, 1)]
        for _ in range(3):
            self.tick()
            self.assertEqual(self.open(), [(loops[0], "trial"), (light, "start")])
        self.ork("config-set", "loop.max_heavy", "2")
        for _ in range(2):
            self.tick()
            self.assertEqual(self.open(*HEAVY[:4]), [(loops[0], "trial"), (loops[1], "verify")])
        for bad in ("0", "x", "-1", "1.5", ""):
            self.ork("config-set", "loop.max_heavy", bad, code=2)
        self.ork("config-set", "loop.max_heavy", "none")
        self.tick()
        self.assertEqual(sorted(self.open()), sorted([*zip(loops, HEAVY), (light, "start")]))
        self.assertEqual([self.since(x) for x in loops], [None] * 5)

    def test_light_work_goes_on_while_a_heavy_step_waits(self):
        self.ork("config-set", "loop.parallel", "1")
        first, waiting = self.due(1, "verify"), self.due(2, "verify")
        self.tick()
        self.scenario("contract", [{"hang": True}])
        rnd = self.start(3)
        queued = self.enqueue(4)
        self.tick()
        self.assertEqual(self.open(), [(first, "verify"), (rnd, "contract")])
        self.assertEqual((self.state_of(waiting), self.state_of(queued)), ("running", "queued"))
        self.assertEqual(self.events("admission-wait"), [])
        self.assertNotIn("waiting:admission", self.flags(queued))
        self.ork("loop", "cancel", f"L{rnd}")
        self.advance(20)
        self.tick()
        self.assertIn((queued, "start"), self.open())

    def test_a_queued_heavy_start_needs_a_slot(self):
        self.junit()
        self.ork("config-set", "loop.parallel", "1")
        self.scenario("contract", [{"hang": True}])
        rnd, queued = self.start(1), self.enqueue(2)
        self.tick()
        self.assertEqual(self.open(), [(queued, "start"), (rnd, "contract")])
        third = self.enqueue(3)
        self.finish(queued)
        self.tick()
        self.assertEqual((self.open(), self.state_of(third)), ([(rnd, "contract")], "queued"))
        self.assertEqual((self.since(third), self.waits()), (None, []))
        self.ork("loop", "cancel", f"L{rnd}")
        self.advance(20)
        self.tick()
        self.assertEqual((self.open(), self.state_of(third)), ([(third, "start")], "running"))

    def test_a_queued_heavy_start_needs_admission_and_its_dependencies(self):
        self.junit()
        self.sql("UPDATE tasks SET after='9' WHERE n=2")
        queued, blocked = self.enqueue(1), self.enqueue(2)
        self.mem(1)
        self.tick()
        self.assertEqual((self.open(), self.state_of(queued)), ([], "queued"))
        self.assertIn("waiting:admission", self.flags(queued))
        self.mem(24)
        self.tick()
        self.assertEqual(self.open(), [(queued, "start")])
        self.release()
        self.tick()
        self.assertEqual((self.open(), self.state_of(blocked), self.since(blocked)), ([], "queued", None))

    def test_order_nearest_to_the_merge_first(self):
        self.junit()
        self.prof(admission_max_starts_per_tick=1)
        kinds = {4: "start", 5: "setup", 6: "verify", 7: "redcheck", 9: "trial"}
        queued = {n: self.enqueue(n) for n in (1, 2, 3)}
        self.sql("UPDATE loop_queue SET prio=5 WHERE n IN (2, 3)")
        loops = {n: self.due(n, kind) for n, kind in kinds.items()}
        loops.update(queued)
        self.entry()
        self.tick()
        self.assertEqual(self.open(), [])
        self.scenario("contract", [{"hang": True}])
        rnd = self.start(10)
        for path in glob.glob(os.path.join(self.heavy_dir, "*.json")):
            os.remove(path)
        order = []
        for i in range(8):
            self.tick()
            [(lid, _)] = self.open(*HEAVY)
            order.append(lid)
            self.assertEqual((rnd, "contract") in self.open(), i > 0)
            if i == 0:
                self.tick()
            self.release()
        self.assertEqual(order, [loops[n] for n in (9, 6, 7, 5, 4, 2, 3, 1)])

    def test_a_queued_loop_stays_queued(self):
        self.junit()
        holder, waiting, queued = self.due(1, "verify"), self.due(2, "verify"), self.enqueue(3)
        self.tick()
        self.assertEqual(self.open(), [(holder, "verify")])
        self.assertEqual((self.state_of(queued), self.state_of(waiting)), ("queued", "running"))
        self.assertIsNotNone(self.since(queued))
        self.ork("loop", "pause", f"L{waiting}")
        self.assertIsNone(self.since(waiting))
        self.ork("loop", "resume", f"L{waiting}")
        self.tick()
        self.assertIsNotNone(self.since(waiting))
        self.ork("loop", "cancel", f"L{waiting}")
        self.assertIsNone(self.since(waiting))
        self.ork("loop", "drain")
        for _ in range(2):
            self.tick()
            self.assertEqual((self.state_of(queued), self.since(queued)), ("queued", None))
            if self.open():
                self.release()
        self.ork("loop", "drain", "--off")
        self.prof(budget_daily_usd=1)
        self.sql("INSERT INTO spend(day, usd, tokens) VALUES('1970-01-12', 5, 0)")
        self.tick()
        self.assertEqual((self.open(), self.state_of(queued)), ([], "queued"))
        self.sql("DELETE FROM spend")
        self.tick()
        self.assertEqual(self.open(), [(queued, "start")])

    def meanwhile(self, code):
        """(open units before, after) of a tick for each k: code runs right before the tick takes the state lock for
        the k-th time. Every tick starts from a copy of the state folder as it is now."""
        self.seed_check()
        state, saved = self.env["ORK_STATE"], os.path.join(self.d, "state-before")
        shutil.copytree(state, saved, symlinks=True)
        ran = []
        for k in range(1, 60):
            p = orkfork.run([SCRIPTS, str(k), code], self.env, code=MEANWHILE)
            self.assertEqual(p.returncode, 0, p.stderr)
            before = int(p.stdout.splitlines()[-1])
            if before < 0:
                return ran
            ran.append((before, len(self.open())))
            units = [u for (u,) in self.sql("SELECT unit FROM loop_units WHERE loop IS NOT NULL AND outcome IS NULL")]
            for unit in units:
                self.active(unit)
            self.release()
            for unit in units:
                self.until(lambda: self.state("units.json").get(unit, {}).get("ActiveState") != "active", f"{unit} ended")
            shutil.rmtree(state)
            shutil.copytree(saved, state, symlinks=True)
        self.fail("the tick never ended")

    def test_a_place_taken_while_the_tick_runs_is_seen(self):
        self.due(1, "verify")
        path = self.entry()
        os.rename(path, path + ".off")
        ran = self.meanwhile(f"import os; os.rename({path + '.off'!r}, {path!r})")
        self.assertEqual(set(ran), {(0, 0), (1, 1)})

    def test_a_place_taken_between_two_starts_of_a_tick_is_seen(self):
        self.ork("config-set", "loop.max_heavy", "2")
        self.due(1, "verify")
        self.due(2, "verify")
        path = self.entry()
        os.rename(path, path + ".off")
        ran = self.meanwhile(f"import os; os.rename({path + '.off'!r}, {path!r})")
        self.assertEqual(set(ran), {(0, 1), (1, 1), (2, 2)})

    def test_a_loop_that_becomes_due_while_the_tick_runs_needs_a_place(self):
        self.due(1, "verify")
        late = self.due(2, "verify")

        self.sql("UPDATE loops SET state='paused' WHERE id=?", late)
        ran = self.meanwhile(f"c.execute(\"UPDATE loops SET state='running' WHERE id={late}\")")
        self.assertEqual({after for _, after in ran}, {1})

    def test_a_heavy_step_the_heavy_pass_missed_is_not_started_by_the_light_pass(self):
        self.junit()
        self.due(1, "verify")
        self.tick()
        started, queued = self.due(2, "verify"), self.enqueue(3)
        for code in (A_LOCKED_READ, A_FAILED_PASS, DRAIN_ENDS):
            with self.subTest(code=code):
                p = orkfork.run([SCRIPTS, code], self.env, code=MISSED)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.open(), [(1, "verify")])
                self.assertEqual((self.state_of(started), self.state_of(queued)), ("running", "queued"))

    def test_a_killed_step_holds_its_place_for_the_grace_time_only(self):
        self.due(1, "verify")
        self.tick()
        self.active("ork-L1-u2")
        self.assertEqual(self.ask()[0], ["L1 u2 verify"])
        fakelib.kill_tree(self.state("units.json")["ork-L1-u2"]["pgid"])
        self.until(lambda: self.state("units.json")["ork-L1-u2"]["ActiveState"] != "active", "the scope ended")
        self.assertEqual(self.ask()[0], ["L1 u2 verify"])
        self.advance(15)
        self.assertEqual(self.ask(), [[], None])
        os.makedirs(os.path.join(self.udir(1, 2), "c1"))
        self.edit_units(lambda u: u.update({"ork-L1-u2-c1": {"ActiveState": "active", "Result": "success", "pgid": 0}}))
        self.assertEqual(self.ask()[0], ["L1 u2 verify"])
        self.edit_units(lambda u: u.pop("ork-L1-u2-c1"))

    def test_a_finished_step_that_nobody_collected_holds_no_place(self):
        self.due(1, "verify")
        self.tick()
        self.finish(1)
        self.assertEqual(len(self.open()), 1)
        self.assertEqual(self.ask(), [[], None])

    def test_no_answer_from_systemctl_gives_no_place(self):
        self.due(1, "verify")
        self.tick()
        self.active("ork-L1-u2")
        other = self.due(2, "verify")
        self.tick()
        since = self.since(other)
        self.assertIsNotNone(since)
        self.advance(60)
        self.scenario("contract", [{"hang": True}])
        self.start(3)
        self.show_fails(True)
        self.tick()
        self.assertEqual(self.open(), [(1, "verify"), (3, "contract")])
        self.assertEqual((self.state_of(other), self.since(other)), ("running", since))
        self.assertIn("Unknown", self.ask())
        late = self.due(4, "setup")
        self.tick()
        self.assertEqual(self.waits()[1:], [(f"L{late}", "setup: waits for systemctl, which gives no answer")])
        self.advance(7201)
        self.tick()
        self.assertEqual((len(self.notices(late)), len(self.waits())), (1, 2))
        self.show_fails(False)
        self.tick()
        self.assertEqual(self.open("verify"), [(1, "verify")])
        self.assertEqual(self.since(other), since)

    def test_entries_follow_their_process_and_scope(self):
        dead = self.dead_pid()
        me = places.pid_start(os.getpid())
        cases = (("a live process", {}, True), ("another start time", {"pid_start": me - 1, "started": harness.T0 - 60}, False),
                 ("another boot", {"boot": "x"}, False),
                 ("a dead process, scope not there yet", {"pid": dead, "pid_start": 1}, True),
                 ("a dead process after the grace time", {"pid": dead, "pid_start": 1, "started": harness.T0 - 15}, False),
                 ("a start in the future", {"pid": dead, "pid_start": 1, "started": harness.T0 + 5}, False))
        for name, over, lives in cases:
            with self.subTest(case=name):
                path = self.entry(**over)
                self.assertEqual(bool(self.ask()[0]), lives)
                self.assertEqual(os.path.exists(path), lives)
                if lives:
                    os.remove(path)
        path = self.entry(pid=dead, pid_start=1, started=harness.T0 - 60, unit="ork-heavy-x")
        self.edit_units(lambda u: u.update({"ork-heavy-x": {"ActiveState": "active", "Result": "success", "pgid": 0}}))
        self.assertEqual(self.ask()[0], ["ork heavy pytest (ork-heavy-x)"])
        self.show_fails(True)
        self.assertIn("Unknown", self.ask())
        self.assertTrue(os.path.exists(path))
        self.show_fails(False)
        self.edit_units(lambda u: u.pop("ork-heavy-x"))
        self.assertEqual(self.ask(), [[], None])
        with open(os.path.join(self.heavy_dir, "1-1.json"), "w") as f:
            f.write("{")
        self.assertEqual(self.ask(), [[], None])
        self.assertEqual(os.listdir(self.heavy_dir), [])

    def test_waiting_entries_go_first_and_then_a_loop_has_its_turn(self):
        running = self.entry(name="make", order=1)
        waiting = self.entry(name="pytest", state="waiting", order=2)
        self.entry(name="later", state="waiting", order=3)
        lid = self.due(1, "verify")
        self.tick()
        self.assertEqual(self.waits(), [("L1", f"verify: waits for ork heavy make (ork-heavy-{os.getpid()}-1)")])
        os.remove(running)
        self.tick()
        self.assertEqual((self.open(), self.ask()[1]), ([], "ork heavy pytest waiting"))
        self.entry(name="make", order=1, pid=self.dead_pid(), pid_start=1, started=harness.T0 - 60)
        self.tick()
        self.assertEqual(self.open(), [(lid, "verify")])
        self.assertTrue(os.path.exists(waiting))
        self.assertFalse(os.path.exists(os.path.join(self.heavy_dir, "turn")))

    def test_a_turn_lapses(self):
        self.entry(state="waiting")
        lid = self.due(1, "verify")
        self.tick()
        self.sql("UPDATE loops SET state='paused' WHERE id=?", lid)
        with open(os.path.join(self.heavy_dir, "turn"), "w") as f:
            json.dump({"boot": places.boot(), "time": harness.T0}, f)
        self.assertEqual(self.ask(), [[], None])
        self.advance(29)
        self.assertEqual(self.ask(), [[], None])
        self.advance(1)
        self.assertEqual(self.ask(), [[], "ork heavy pytest waiting"])
        with open(os.path.join(self.heavy_dir, "turn"), "w") as f:
            json.dump({"boot": "x", "time": harness.T0 + 30}, f)
        self.assertEqual(self.ask(), [[], "ork heavy pytest waiting"])

    def test_waiting_entries_end_with_their_time_or_process(self):
        for over in ({"until": harness.T0 - 1}, {"pid": self.dead_pid(), "pid_start": 1}):
            with self.subTest(**over):
                path = self.entry(state="waiting", **over)
                self.assertEqual(self.ask(), [[], None])
                self.assertFalse(os.path.exists(path))

    def test_a_wait_shows_once(self):
        self.due(1, "verify")
        self.tick()
        lid = self.due(2, "redcheck")
        for t in (0, 60, 3600, 7200):
            self.set_clock(harness.T0 + t)
            self.tick()
        self.assertEqual(self.waits(), [("L2", "redcheck: waits for L1 u2 verify")])
        self.assertEqual(self.since(lid), self.ts(harness.T0))
        self.assertEqual(self.notices(lid), [])
        self.assertIn("heavy-wait 120 min", self.flags(lid))
        self.assertIn("heavy-wait 120 min", self.ork("loops"))
        self.assertIn("waits for a place since", self.ork("loop", "show", "L2"))
        for t in (7201, 10800):
            self.set_clock(harness.T0 + t)
            self.tick()
        self.assertEqual(len(self.notices(lid)), 1)
        self.finish(1)
        self.tick()
        self.assertEqual(self.open(), [(lid, "redcheck")])
        self.assertEqual(self.started_events(lid), ["u2 step redcheck, waited 10800 s"])
        self.assertEqual(self.started_events(1), ["u2 step verify"])
        self.assertIsNone(self.since(lid))

    def test_five_loops_keep_their_waits_while_others_start(self):
        self.prof(admission_max_starts_per_tick=1)
        loops = [self.due(n, "verify") for n in range(1, 6)]
        self.tick()
        self.assertEqual([r for r, _ in self.waits()], ["L2", "L3", "L4", "L5"])
        for i in range(1, 5):
            self.set_clock(harness.T0 + i * 3000 - 60)
            self.tick()
            if i == 2:
                self.show_fails(True)
                self.tick()
                self.show_fails(False)
            self.finish(loops[i - 1])
            if i == 3:
                self.mem(1)
                self.tick()
                self.assertEqual(self.open(), [])
                self.mem(24)
            self.set_clock(harness.T0 + i * 3000)
            self.tick()
            self.assertEqual(self.open(), [(loops[i], "verify")])
            self.assertEqual(self.started_events(loops[i]), [f"u2 step verify, waited {i * 3000} s"])
        self.assertEqual(len(self.waits()), 4)
        self.assertEqual([len(self.notices(x)) for x in loops], [0, 0, 0, 1, 1])

    def test_queued_loops_keep_their_wait_while_the_slots_are_full(self):
        self.junit()
        self.ork("config-set", "loop.parallel", "1")
        holder = self.due(9, "verify")
        self.tick()
        queued = [self.enqueue(n) for n in (1, 2, 3)]
        self.tick()
        self.scenario("contract", [{"hang": True}])
        rnd = self.start(8)
        for t in (60, 120, 3600):
            self.set_clock(harness.T0 + t)
            self.tick()
            self.assertEqual(self.open("contract"), [(rnd, "contract")])
            self.assertEqual([self.since(x) for x in queued], [self.ts(harness.T0)] * 3)
        self.ork("loop", "cancel", f"L{rnd}")
        self.set_clock(harness.T0 + 7300)
        self.tick()
        self.assertEqual([len(self.notices(x)) for x in queued], [1, 1, 1])
        self.assertEqual(len(self.waits()), 3)
        self.finish(holder)
        self.tick()
        self.assertEqual(self.open(), [(queued[0], "start")])

    def test_a_provider_wait_keeps_queued_loops_back(self):
        self.junit()
        self.scenario("contract", [{"out": harness.PROVIDER}])
        limited = self.start(1)
        self.tick()
        self.wait_rc(limited, 1)
        queued = self.enqueue(2)
        self.tick()
        self.assertEqual(self.state_of(limited), "waiting:provider")
        self.assertEqual((self.open(), self.state_of(queued), self.since(queued)), ([], "queued", None))

    def test_a_trial_without_a_place_still_has_the_merge_limit(self):
        self.due(1, "verify")
        self.tick()
        lid = self.due(2, "trial")
        self.sql("UPDATE loops SET state='waiting:admission' WHERE id=?", lid)
        self.tick()
        self.assertEqual(self.sql("SELECT state, wait_since, wait_kind FROM loops WHERE id=?", lid),
                         [("running", self.ts(harness.T0), "merge")])
        self.assertIsNotNone(self.since(lid))
        self.prof(loop_tick_s=86400)
        self.set_clock(harness.T0 + 24 * 3600 + 1)
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json"), "w") as f:
            json.dump({"ok": False, "failed": ["x"], "ts": "t"}, f)
        self.tick()
        self.assertEqual(self.loop_row(lid)[1:3], ("parked", "merge-wait-max"))
        self.assertEqual(self.sql("SELECT wait_since, heavy_since FROM loops WHERE id=?", lid), [(None, None)])

    def test_a_loop_with_a_broken_config_parks_alone(self):
        bad, good = self.due(1, "verify"), self.due(2, "verify")
        self.sql("UPDATE loops SET config='{', heavy_since='2026-01-01T00:00:00Z' WHERE id=?", bad)
        self.tick()
        self.assertEqual(self.loop_row(bad)[1:3], ("parked", "loop-error"))
        self.assertEqual(self.open(), [(good, "verify")])
        self.junit()
        queued = self.enqueue(3)
        self.sql("UPDATE loops SET config='{' WHERE id=?", queued)
        self.tick()
        self.assertEqual(self.loop_row(queued)[1:3], ("parked", "loop-error"))
        self.assertEqual(self.sql("SELECT * FROM loop_queue"), [])


class Issue344LightProofs(Places):
    """#344: a proofs step takes no place of loop.max_heavy and waits for none."""

    def tearDown(self):
        for lid, _ in self.open("proofs"):
            self.put(f"go-L{lid}", "{}")
        super().tearDown()

    def test_proofs_starts_beside_the_verify_that_holds_the_place(self):
        first, second, proofs = self.due(1, "verify"), self.due(2, "verify"), self.due(3, "proofs")
        self.tick()
        self.assertEqual(sorted(self.open()), [(first, "verify"), (proofs, "proofs")])
        self.assertIsNotNone(self.since(second))
        self.assertEqual((self.since(first), self.since(proofs)), (None, None))

    def test_an_open_proofs_step_holds_no_place(self):
        proofs = self.due(1, "proofs")
        self.tick()
        self.assertEqual(self.open(), [(proofs, "proofs")])
        first, second = self.due(2, "verify"), self.due(3, "verify")
        self.tick()
        self.assertEqual(sorted(self.open()), [(proofs, "proofs"), (first, "verify")])
        self.assertIsNone(self.since(first))
        self.assertIsNotNone(self.since(second))


class Issue344OneTrial(Places):
    """#344: of the loops with an open PR on one base only the next to merge runs its trial; a merge makes the trials of
    the others useless."""

    def setUp(self):
        super().setUp()
        self.prof(loop_max_heavy=2)

    def tearDown(self):
        for lid, _ in self.open("land"):
            self.put(f"go-L{lid}", "{}")
        super().tearDown()

    def ready(self, n, state="pr_open"):
        """A started loop for task n whose trial is due, its attempt in state."""
        lid = self.due(n, "trial")
        self.sql("INSERT INTO attempts(id, job, n, a, state) VALUES(?, 'j', ?, 1, ?)", f"j/T{n}.1", n, state)
        self.sql("UPDATE loops SET attempt=? WHERE id=?", f"j/T{n}.1", lid)
        return lid

    def test_the_others_wait_until_the_first_has_merged(self):
        first, second = self.ready(1), self.ready(2)
        new, verify = self.ready(3, "approved"), self.due(4, "verify")
        self.tick()
        self.assertEqual(self.open(), [(first, "trial"), (new, "trial")])
        self.assertEqual(self.waits()[0], (f"L{second}", f"trial: waits for the merge of L{first}"))
        self.finish(new)
        self.tick()
        self.assertEqual(self.open(), [(first, "trial"), (verify, "verify")])
        self.finish(first, "trial-pass")
        self.tick()
        self.assertEqual(self.open(), [(verify, "verify"), (first, "land")])
        self.tick()
        self.assertEqual(self.open("trial"), [])
        self.assertIsNotNone(self.since(second))
        self.finish(first, "merged")
        self.tick()
        self.assertEqual(self.open("trial"), [(second, "trial")])
        self.assertIsNone(self.since(second))
        self.assertEqual([w for w in self.waits() if w[0] == f"L{second}"], self.waits()[:1])

    def test_who_is_next_to_merge(self):
        first, second = self.ready(1), self.ready(2)
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        job = dict(c.execute("SELECT * FROM jobs WHERE id='j'").fetchone())
        for change in ({"id": "same"}, {"id": "base", "base": "other"}, {"id": "repo", "repo": "/other"}):
            c.execute(f"INSERT INTO jobs({', '.join(job)}) VALUES({', '.join('?' * len(job))})", [*{**job, **change}.values()])
        c.commit()

        def ahead(units, loop="state='running'", attempt="state='pr_open'"):
            c.execute("DELETE FROM loop_units WHERE loop=?", (first,))
            for seq, (role, outcome) in enumerate(units, 1):
                c.execute("INSERT INTO loop_units(loop, seq, kind, role, outcome) VALUES(?, ?, 'step', ?, ?)",
                          (first, seq, role, outcome))
            c.execute(f"UPDATE loops SET {loop} WHERE id=?", (first,))
            c.execute(f"UPDATE attempts SET {attempt} WHERE id='j/T1.1'")
            found = heavy.next_to_merge(c, c.execute("SELECT * FROM loops WHERE id=?", (second,)).fetchone())
            c.rollback()
            return found

        trial, passed = [("trial", None)], [("trial", "ok")]
        for units in (trial, passed, passed + [("land", None)]):
            self.assertEqual(ahead(units), first, units)
        for units in ([], [("trial", "lost")], [("trial", "failed")], passed + [("land", "ok")],
                      [("trial", "lost"), ("land", None)], [("land", "ok"), ("land", None)]):
            self.assertIsNone(ahead(units), units)
        for state in ("paused", "parked", "cancelled", "done", "waiting:merge"):
            self.assertIsNone(ahead(trial, loop=f"state='{state}'"), state)
        self.assertIsNone(ahead(passed, loop="phase='sync'"))
        self.assertIsNone(ahead(trial, attempt="state='approved'"))
        self.assertEqual([ahead(trial, loop=f"job='{j}'") for j in ("same", "base", "repo")], [first, None, None])


if __name__ == "__main__":
    unittest.main()
