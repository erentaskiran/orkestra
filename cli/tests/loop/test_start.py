#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/start.py.
Run: python3 -I cli/tests/loop/test_start.py -v"""
import json
import os
import shlex
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import queue, start as start_mod
from orkloop.state import core


GIB = 1024 ** 3


class Gate(harness.Admit):
    def test_low_memory_waits_then_starts(self):
        self.mem(4)
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.start(2, "start")
        self.tick()
        self.assertEqual(self.units(), [])
        self.assertEqual(self.loop_row(1)[:2], ("contract", "waiting:admission"))
        [(ref, detail)] = self.events("admission-wait")
        self.assertEqual(ref, "L1")
        self.assertTrue(detail.startswith("memory: 4.00 GB available"), detail)
        self.assertIn("waiting:admission", self.flags(1))
        self.tick()
        self.assertEqual(self.units(), [])
        self.assertEqual(len(self.events("admission-wait")), 1)
        self.mem(24)
        self.tick()
        self.assertEqual(self.units(), [(1, 1), (2, 1)])
        self.assertEqual(self.sql("SELECT kind FROM loop_units ORDER BY id"), [("round",), ("step",)])
        self.assertEqual(self.sql("SELECT state, wait_since, wait_kind FROM loops WHERE id=1"),
                         [("running", None, None)])
        self.assertNotIn("waiting:admission", self.flags(1))

    def test_one_start_per_tick(self):
        self.prof(admission_max_starts_per_tick=1)
        self.scenario("contract", [{"hang": True}] * 10)
        for n in range(1, 11):
            self.start(n)
        for i in range(1, 11):
            self.tick()
            self.assertEqual(len(self.units()), i)
        self.assertEqual(self.units(), [(n, 1) for n in range(1, 11)])
        self.assertEqual(self.events("admission-wait"), [])

    def test_settle_reserve(self):
        self.prof(admission_max_starts_per_tick=1)
        self.mem(7)
        self.scenario("contract", [{"hang": True}] * 2)
        self.start(1)
        self.start(2)
        self.tick()
        self.assertEqual(self.units(), [(1, 1)])
        self.tick()
        self.assertEqual(self.units(), [(1, 1)])
        self.assertEqual(self.loop_row(2)[1], "waiting:admission")
        self.assertIn("1.50 GB reserved", self.events("admission-wait")[0][1])
        self.advance(29)
        self.tick()
        self.assertEqual(self.units(), [(1, 1)])
        self.advance(1)
        self.tick()
        self.assertEqual(self.units(), [(1, 1), (2, 1)])
        self.assertEqual(self.loop_row(2)[1], "running")

    def test_recorded_peak_is_the_reserve(self):
        self.prof(admission_max_starts_per_tick=1)
        self.mem(7)
        self.scenario("green", [{"hang": True}] * 2)
        self.start(1, "green", "--set", "loop.tdd=off")
        self.start(2, "green", "--set", "loop.tdd=off")
        self.add_unit(1, 0, "round", "green", GIB // 2, harness.T0 - 3600)
        self.tick()
        self.assertEqual(self.units(), [(1, 0), (1, 1)])
        self.tick()
        self.assertEqual(self.units(), [(1, 0), (1, 1), (2, 1)])
        self.assertEqual(self.events("admission-wait"), [])

    def test_verify_reserve_is_its_command_peak(self):
        self.mem(8)
        self.scenario("contract", [{"hang": True}])
        self.start(1, "verify")
        self.start(2)
        self.add_unit(1, 1, "step", "verify", 3 * GIB, harness.T0 - 3600)
        self.add_unit(1, 2, "step", "verify", None, harness.T0, outcome=None)
        self.tick()
        self.assertEqual(self.units(2), [])
        self.assertEqual(self.loop_row(2)[1], "waiting:admission")
        self.assertIn("3.00 GB reserved", self.events("admission-wait")[0][1])

    def test_low_disk_waits(self):
        self.prof(admission_min_disk_gb=20)
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.env["ORK_DISK_FREE_GB"] = "5"
        self.tick()
        self.assertEqual(self.units(), [])
        self.assertTrue(self.events("admission-wait")[0][1].startswith("disk: 5.00 GB free < min 20 GB"))
        self.env["ORK_DISK_FREE_GB"] = "50"
        self.tick()
        self.assertEqual(self.units(), [(1, 1)])

    def test_psi(self):
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.psi(25)
        self.tick()
        self.assertEqual(self.units(), [])
        self.assertTrue(self.events("admission-wait")[0][1].startswith("psi: memory some avg10 25 > max 10"))
        self.psi(5)
        self.tick()
        self.assertEqual(self.units(), [(1, 1)])

    def test_slice_limits_set_once(self):
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.tick()
        self.tick()
        sets = [c["args"] for c in self.calls("systemctl") if c["command"] == ["set-property"]]
        top = int(32000000 * 1024 * 0.6)
        self.assertEqual(sets, [["ork.slice", f"MemoryMax={top}", f"MemoryHigh={int(top * 0.9)}"],
                                ["ork.slice", "CPUWeight=20"]])
        self.assertEqual(self.state("slices.json")["ork.slice"]["MemoryMax"], str(top))

    def test_long_admission_wait_notifies_once(self):
        log = os.path.join(self.d, "notify.log")
        self.prof(notify_cmd=f"sh -c {shlex.quote('echo $ORK_NOTIFY_REASON >> ' + shlex.quote(log))}")
        self.mem(4)
        self.start(1)
        self.tick()
        self.assertEqual(self.loop_row()[1], "waiting:admission")
        self.advance(2 * 3600)
        self.tick()
        self.assertEqual(self.events("wait-long"), [])
        self.advance(1)
        self.tick()
        self.assertEqual(self.events("wait-long"), [("L1", f"admission wait since {self.ts(harness.T0)}")])
        [(seq, payload)] = self.sql("SELECT seq, payload FROM loop_units u, outbox o WHERE u.loop IS NULL"
                                    " AND o.kind='notify'")
        self.assertEqual(json.loads(payload)["reason"], "wait-long")
        self.wait_rc(0, seq)
        self.tick()
        self.assertEqual(harness.read_file(log).splitlines(), [f"L1 admission wait over 2 h (since {self.ts(harness.T0)}): "
                                                               "memory: 4.00 GB available - 0.00 GB reserved = 4.00 GB "
                                                               "< min 6 GB"])
        self.advance(3600)
        self.tick()
        self.assertEqual(len(self.events("wait-long")), 1)
        self.assertEqual(self.units(), [])
        self.assertEqual(self.loop_row()[1], "waiting:admission")


class Issue433NamedLimit(harness.Admit):
    """A full disk with only queued loops: ork loops names the limit, and the user is told once."""
    LIMIT = "disk: 5.00 GB free < min 20 GB; ork clean removes the worktrees of merged tasks"

    def told(self):
        return [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def test_a_long_refusal_of_queued_loops(self):
        self.prof(admission_min_disk_gb=20)
        self.env["ORK_DISK_FREE_GB"] = "5"
        lid = self.enqueue(2)
        for places in ("none", "1"):
            self.prof(loop_max_heavy=places)
            self.tick()
            self.assertEqual(self.flags(lid)[-2:], ["waiting:admission", f"({self.LIMIT})"], places)
        self.assertIn(self.LIMIT, self.ork("loops"))
        self.assertIn(self.LIMIT, self.ork("loop", "show", f"L{lid}"))
        self.advance(2 * 3600)
        self.tick()
        self.assertEqual(self.told(), [])
        for _ in range(2):
            self.advance(1)
            self.tick()
            self.assertEqual(self.told(), [f"loops admission wait over 2 h (since {self.ts(harness.T0)}): {self.LIMIT}"],
                             "queued loops wait for admission and nobody is told")
        self.env["ORK_DISK_FREE_GB"] = "50"
        self.tick()
        self.assertEqual(self.units(lid), [(lid, 1)])
        self.assertNotIn(self.LIMIT, self.ork("loops"))
        self.assertFalse(os.path.exists(os.path.join(self.env["ORK_STATE"], "loops", "admission-refused")))


class Issue433Refusals(harness.Admit):
    """The reason is the one of the last refused tick, the time the one of the first, and nobody is told twice."""
    LOW_MEMORY = "memory: 4.00 GB available - 0.00 GB reserved = 4.00 GB < min 6 GB"

    def mark(self):
        return os.path.join(self.env["ORK_STATE"], "loops", "admission-refused")

    def test_the_latest_cause_and_the_first_time(self):
        self.prof(admission_min_disk_gb=20)
        self.env["ORK_DISK_FREE_GB"] = "50"
        lid = self.enqueue(2)
        pressure = os.path.join(self.d, "proc", "pressure", "memory")
        for refuse, reason in (
                (lambda: self.mem(4), self.LOW_MEMORY),
                (lambda: self.mem(3), "memory: 3.00 GB available - 0.00 GB reserved = 3.00 GB < min 6 GB"),
                (lambda: (self.mem(24), self.psi(25)), "psi: memory some avg10 25 > max 10"),
                (lambda: (self.psi(0), self.env.update(ORK_DISK_FREE_GB="5")), "disk: 5.00 GB free < min 20 GB"),
                (lambda: os.remove(pressure), "measurement failed: ")):
            refuse()
            self.tick()
            flags = self.flags(lid)
            self.assertEqual(flags[-2], "waiting:admission", reason)
            self.assertTrue(flags[-1].startswith(f"({reason}"), flags[-1])
            self.assertTrue(harness.read_file(self.mark()).startswith(f"{harness.T0} {reason}"), reason)
            self.advance(60)
        with unittest.mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            since, reason = queue.refusal()
            self.assertEqual(since, harness.T0)
            self.assertIn("FileNotFoundError", reason)
            start_mod.refused_mark(None)
            self.assertIsNone(queue.refusal())
        self.assertFalse(os.path.exists(self.mark()))
        self.tick()
        self.assertTrue(harness.read_file(self.mark()).startswith(f"{harness.T0 + 300} "))

    def test_a_started_loop_tells_for_all(self):
        self.mem(4)
        self.start(1)
        self.enqueue(2)
        self.tick()
        flags = self.flags(1)
        self.assertEqual(flags[flags.index("waiting:admission") + 1], f"({self.LOW_MEMORY})")
        self.advance(2 * 3600 + 1)
        self.tick()
        self.assertEqual(self.events("wait-long"), [("L1", f"admission wait since {self.ts(harness.T0)}")])
        self.assertEqual(len(self.sql("SELECT 1 FROM outbox WHERE kind='notify'")), 1)

    def test_the_empty_file_of_an_older_ork(self):
        lid = self.enqueue(2)
        os.makedirs(os.path.dirname(self.mark()), exist_ok=True)
        open(self.mark(), "w").close()
        flags = self.flags(lid)
        self.assertIn("waiting:admission", flags)
        self.assertEqual([f for f in flags if f.startswith("(")], [])
        self.mem(4)
        self.advance(3 * 3600)
        self.tick()
        self.assertEqual(harness.read_file(self.mark()), f"{harness.T0 + 3 * 3600} {self.LOW_MEMORY}\n")
        self.assertEqual(self.events("wait-long"), [])


class Issue79AdmissionMeasureFails(harness.Admit):
    """#79: a failed measurement refuses every non-post start (Q5) instead of silently ending the tick."""
    def pressure(self):
        return os.path.join(self.d, "proc", "pressure", "memory")

    def refused(self, lid):
        return "waiting:admission" in self.flags(lid)

    def failing(self):
        self.mem(24)
        self.psi(0.0)
        os.remove(self.pressure())

    def test_running_loop_waits_then_starts(self):
        self.failing()
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        qid = self.enqueue(2)
        self.tick()
        self.assertEqual(self.units(), [])
        self.assertEqual(self.loop_row(1)[:2], ("contract", "waiting:admission"))
        self.assertEqual(self.events("loop-error"), [])
        self.assertEqual(self.sql("SELECT wait_kind FROM loops WHERE id=1"), [("admission",)])
        self.assertIsNotNone(self.sql("SELECT wait_since FROM loops WHERE id=1")[0][0])
        self.assertIn("waiting:admission", self.flags(1))
        self.assertIn("waiting:admission", self.flags(qid))
        self.tick()
        self.assertEqual(self.units(), [])
        [(ref, detail)] = [e for e in self.events("admission-wait") if e[0] == "L1"]
        self.assertTrue(detail.startswith("measurement failed: "), detail)
        self.assertIn("FileNotFoundError", detail)
        self.assertIn("pressure", detail)
        self.assertEqual(len([e for e in self.events("admission-wait") if e[0] == "loops"]), 1)
        self.assertEqual(self.sql("SELECT state FROM loops WHERE id=?", qid), [("queued",)])
        self.psi(0.0)
        self.tick()
        self.assertEqual(self.units(1), [(1, 1)])
        self.assertEqual(self.sql("SELECT state, wait_since, wait_kind FROM loops WHERE id=1"),
                         [("running", None, None)])
        self.assertNotIn("waiting:admission", self.flags(1))
        self.assertNotIn("waiting:admission", self.flags(qid))
        os.remove(self.pressure())
        self.tick()
        self.tick()
        self.assertEqual(len([e for e in self.events("admission-wait") if e[0] == "loops"]), 2)

    def test_queued_loop_stays_queued(self):
        for refuse in (lambda: os.remove(self.pressure()), lambda: self.mem(4)):
            self.mem(24)
            self.psi(0.0)
            qid = self.enqueue(len(self.sql("SELECT id FROM loops")) + len(self.sql("SELECT n FROM loop_queue")) + 1)
            refuse()
            self.tick()
            self.assertEqual(self.sql("SELECT state FROM loops WHERE id=?", qid), [("queued",)])
            self.assertEqual(len(self.sql("SELECT 1 FROM loop_queue")), 1)
            self.assertTrue(self.refused(qid))
            self.assertEqual(self.events("loop-error"), [])
            self.mem(24)
            self.psi(0.0)
            self.tick()
            self.assertFalse(self.refused(qid))
            self.ork("loop", "cancel", f"L{qid}")

    def test_memory_refusal_records_no_runner_event(self):
        self.mem(4)
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.tick()
        self.assertEqual([e[0] for e in self.events("admission-wait")], ["L1"])

    def test_post_step_still_starts(self):
        self.failing()
        self.start(1)
        self.ork("loop", "pause", "L1")
        self.sql("INSERT INTO outbox(kind, loop, payload, state, attempts, next_at, ts)"
                 " VALUES('notify', NULL, '{}', 'pending', 0, ?, '2000-01-01 00:00')", 0)
        self.tick()
        self.assertEqual(self.sql("SELECT role FROM loop_units WHERE loop IS NULL"), [("post",)])

    def test_claim_verify_waits(self):
        self.failing()
        self.ork("config-set", "loop.claim_verify.cmd", self.bin("claude"))
        self.scenario("claim-verify", [{"hang": True}])
        self.start(1)
        self.ork("loop", "pause", "L1")
        self.sql("INSERT INTO claims(id, loop, kind, target, title, body, evidence, state, ts)"
                 " VALUES(1, 1, 'issue', 'project', 't', 'b', 'e', 'verifying', '2000-01-01 00:00')")
        cdir = os.path.join(self.env["ORK_STATE"], "claims", "c1")
        os.makedirs(cdir)
        with open(os.path.join(cdir, "context.json"), "w") as f:
            json.dump({"forge": "github", "repo": "o/r", "visibility": "PRIVATE", "issues": [], "files": []}, f)
        qid = self.enqueue(2)
        self.tick()
        self.assertEqual(self.sql("SELECT 1 FROM loop_units WHERE role='claim_verify'"), [])
        self.assertEqual(self.sql("SELECT 1 FROM loop_units WHERE loop=?", qid), [])
        self.assertEqual(self.sql("SELECT state FROM loops WHERE id=?", qid), [("queued",)])
        self.psi(0.0)
        self.tick()
        self.assertEqual(len(self.sql("SELECT 1 FROM loop_units WHERE role='claim_verify'")), 1)


class Issue80ParkBeforeAdmission(harness.Admit):
    def over_rounds(self, lid):
        self.sql("UPDATE loops SET total_rounds=12 WHERE id=?", lid)

    def over_usd(self, lid):
        self.sql("UPDATE loops SET usd=20 WHERE id=?", lid)

    def test_running_round_loop_at_round_limit_parks_under_pressure(self):
        self.scenario("contract", [{"hang": True}])
        self.mem(4)
        self.start(1)
        self.over_rounds(1)
        self.tick()
        self.assertEqual(self.loop_row(1)[:3], ("contract", "parked", "max-total-rounds"))
        self.assertEqual(self.events("admission-wait"), [])
        self.assertEqual(self.units(1), [])
        self.assertEqual([r for r, _ in self.events("parked")], ["L1"])

    def test_waiting_admission_loop_at_usd_limit_parks(self):
        self.scenario("contract", [{"hang": True}])
        self.mem(4)
        self.start(1)
        self.tick()
        self.assertEqual(self.loop_row(1)[:2], ("contract", "waiting:admission"))
        self.assertEqual(len(self.events("admission-wait")), 1)
        self.over_usd(1)
        self.tick()
        self.assertEqual(self.sql("SELECT state, park_reason, wait_since, wait_kind FROM loops WHERE id=1"),
                         [("parked", "loop-usd", None, None)])
        self.assertEqual(self.units(1), [])
        self.assertEqual(len(self.events("admission-wait")), 1)

    def test_step_loop_over_limit_still_waits_for_admission(self):
        for over in (self.over_rounds, self.over_usd):
            self.sql("DELETE FROM loops")
            self.sql("DELETE FROM events")
            self.mem(4)
            self.start(1, "start")
            over(1)
            self.tick()
            self.assertEqual(self.loop_row(1)[1], "waiting:admission")
            self.assertEqual(self.sql("SELECT park_reason FROM loops WHERE id=1"), [(None,)])
            self.assertEqual(len(self.events("admission-wait")), 1)
            self.assertEqual(self.units(1), [])

    def test_park_is_not_a_start_and_next_loop_gets_its_turn(self):
        self.prof(admission_max_starts_per_tick=1)
        self.scenario("contract", [{"hang": True}] * 2)
        self.mem(24)
        self.start(1)
        self.start(2)
        self.over_rounds(1)
        self.tick()
        self.assertEqual(self.loop_row(1)[:3], ("contract", "parked", "max-total-rounds"))
        self.assertEqual(self.units(), [(2, 1)])

    def test_park_is_not_a_start_under_pressure(self):
        self.prof(admission_max_starts_per_tick=1)
        self.scenario("contract", [{"hang": True}] * 2)
        self.mem(4)
        self.start(1)
        self.start(2)
        self.over_rounds(1)
        self.tick()
        self.assertEqual(self.loop_row(1)[:3], ("contract", "parked", "max-total-rounds"))
        self.assertEqual(self.loop_row(2)[1], "waiting:admission")
        self.assertEqual(self.events("admission-wait")[0][0], "L2")
        self.assertEqual(len(self.events("admission-wait")), 1)

    def test_admitted_loop_at_limit_parks_without_unit(self):
        self.scenario("contract", [{"hang": True}])
        self.mem(24)
        self.start(1)
        self.over_rounds(1)
        self.tick()
        self.assertEqual(self.loop_row(1)[:3], ("contract", "parked", "max-total-rounds"))
        self.assertEqual(self.units(1), [])


class Issue217ParkPrePass(harness.Admit):
    def over_rounds(self, lid):
        self.sql("UPDATE loops SET total_rounds=12 WHERE id=?", lid)

    def over_usd(self, lid):
        self.sql("UPDATE loops SET usd=20 WHERE id=?", lid)

    def refused_pair(self):
        self.scenario("contract", [{"hang": True}] * 2)
        self.mem(4)
        self.start(1)
        self.start(2)
        self.over_rounds(2)
        self.tick()

    def full_trio(self):
        self.prof(admission_max_starts_per_tick=1)
        self.mem(24)
        self.scenario("contract", [{"hang": True}] * 3)
        self.start(1)
        self.start(2)
        self.start(3)
        self.over_rounds(3)
        self.tick()

    def test_refusal_parks_higher_id_loop_over_round_limit(self):
        self.refused_pair()
        self.assertEqual(self.loop_row(2)[:3], ("contract", "parked", "max-total-rounds"))
        self.assertEqual(self.loop_row(1)[1], "waiting:admission")
        self.assertEqual(self.units(), [])
        self.assertEqual([r for r, _ in self.events("parked")], ["L2"])
        self.assertEqual([r for r, _ in self.events("admission-wait")], ["L1"])

    def test_skipped_loop_parks_on_usd_limit_on_a_later_refused_tick(self):
        self.scenario("contract", [{"hang": True}] * 2)
        self.mem(4)
        self.start(1)
        self.start(2)
        self.tick()
        self.assertEqual(self.loop_row(1)[1], "waiting:admission")
        self.assertEqual(self.loop_row(2)[1], "running")
        self.over_usd(2)
        self.tick()
        self.assertEqual(self.sql("SELECT state, park_reason, wait_since, wait_kind FROM loops WHERE id=2"),
                         [("parked", "loop-usd", None, None)])
        self.assertEqual(self.units(), [])

    def test_full_tick_still_parks_later_loop(self):
        self.full_trio()
        self.assertEqual(self.units(), [(1, 1)])
        self.assertEqual(self.loop_row(3)[:3], ("contract", "parked", "max-total-rounds"))
        self.assertEqual(self.loop_row(2)[1], "running")
        self.assertEqual(self.units(2), [])

    def test_step_due_loop_is_left_alone(self):
        self.scenario("contract", [{"hang": True}])
        self.mem(4)
        self.start(1)
        self.start(2, "start")
        self.over_rounds(2)
        self.tick()
        self.assertEqual(self.sql("SELECT park_reason FROM loops WHERE id=2"), [(None,)])
        self.assertNotEqual(self.loop_row(2)[1], "parked")

    def test_no_double_park(self):
        self.refused_pair()
        self.tick()
        self.assertEqual([r for r, _ in self.events("parked")], ["L2"])
        self.sql("DELETE FROM loops")
        self.sql("DELETE FROM events")
        self.full_trio()
        self.tick()
        self.assertEqual([r for r, _ in self.events("parked")], ["L3"])

    def test_open_unit_is_left_alone(self):
        self.scenario("contract", [{"hang": True}])
        self.mem(24)
        self.start(1)
        self.tick()
        self.over_rounds(1)
        self.mem(4)
        self.tick()
        self.assertEqual(self.loop_row(1)[1], "running")
        self.assertEqual(self.sql("SELECT park_reason FROM loops WHERE id=1"), [(None,)])
        self.assertEqual(len(self.units(1)), 1)


class MergedAtItsLimit(harness.Admit):
    def test_the_loop_is_done_without_its_lessons(self):
        """A loop in distill has merged: at a limit it ends and logs why, and nothing calls for a person."""
        self.start(1)
        self.sql("UPDATE loops SET phase='distill', total_rounds=12 WHERE id=1")
        self.tick()
        self.assertEqual(self.loop_row(1)[:3], ("done", "done", None))
        self.assertEqual((self.events("parked"), self.units(1)), ([], []))
        self.assertEqual(self.events("lessons-lost"),
                         [("L1", "max-total-rounds: 12 rounds of loop.max_total_rounds 12, $0.00 of budget.loop_usd 20")])
        self.assertEqual(self.sql("SELECT kind FROM outbox WHERE kind='notify'"), [])
        self.assertIn("\n  merged, but its lessons are lost: max-total-rounds: 12 rounds of ", self.ork("loop", "show", "L1"))

    def test_lessons_that_a_round_brought_are_not_called_lost(self):
        self.start(1)
        self.add_unit(1, 1, "round", "distill", 0, harness.T0 - 3600)
        self.sql("UPDATE loops SET phase='distill', total_rounds=12, seq=1 WHERE id=1")
        self.tick()
        self.assertEqual((self.loop_row(1)[:2], self.events("lessons-lost")), (("done", "done"), []))
        self.assertNotIn("lessons", self.ork("loop", "show", "L1"))


if __name__ == "__main__":
    unittest.main()
