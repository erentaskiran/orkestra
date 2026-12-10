#!/usr/bin/env python3
"""Tests for admission, the daily budget and provider waits in the runner tick (scripts/orkloop/runner.py):
V-Q5, V-Q5b, V-B1, V-B1b, V-B2, V-B3b, V-Q7 (d, e). Run: python3 -I tests/test_loop_admit.py -v"""
import json, os, shlex, sys, time, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_loop
from test_loop import read_file, result

GIB = 1024 ** 3
T0 = 1_000_000
CONTRACT = {"status": "done", "criteria": [], "deps": []}
DISTILL = {"status": "done", "lessons": [], "reviewer_patterns": []}
PROVIDER = {"type": "result", "is_error": True, "api_error_status": 429}


class Admit(test_loop.Rounds):
    def setUp(self):
        super().setUp()
        self.sql("DELETE FROM config WHERE key='admission.reserve_gb'")
        for n in range(2, 11):
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")

    def prof(self, **kv):
        for k, v in kv.items():
            self.sql("INSERT OR REPLACE INTO config VALUES(?,?,'test')", k.replace("_", ".", 1), str(v))

    def mem(self, gb):
        with open(os.path.join(self.d, "proc", "meminfo"), "w") as f:
            f.write(f"MemTotal:       32000000 kB\nMemFree:        16000000 kB\n"
                    f"MemAvailable:   {int(gb * 1024 * 1024)} kB\n")

    def psi(self, avg10):
        with open(os.path.join(self.d, "proc", "pressure", "memory"), "w") as f:
            f.write(f"some avg10={avg10:.2f} avg60=0.00 avg300=0.00 total=0\n"
                    "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")

    def units(self, lid=None):
        q = "SELECT loop, seq FROM loop_units WHERE loop IS NOT NULL" + (" AND loop=?" if lid else "") + " ORDER BY id"
        return self.sql(q, *([lid] if lid else []))

    def events(self, kind):
        return self.sql("SELECT ref, detail FROM events WHERE kind=? ORDER BY rowid", kind)

    def flags(self, lid):
        [x] = [x for x in json.loads(self.ork("loops", "--json"))["loops"] if x["id"] == lid]
        return x["flags"]

    def enqueue(self, n):
        return int(self.ork("loop", "enqueue", "j", str(n)).strip()[1:])

    def ts(self, t):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))

    def add_unit(self, lid, seq, kind, role, peak, started, outcome="ok"):
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome, peak_bytes)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?)", lid, seq, kind, role, role, f"ork-L{lid}-u{seq}",
                 self.udir(lid, seq), self.ts(started), outcome, peak)


class Gate(Admit):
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
        self.add_unit(1, 0, "round", "green", GIB // 2, T0 - 3600)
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
        self.add_unit(1, 1, "step", "verify", 3 * GIB, T0 - 3600)
        self.add_unit(1, 2, "step", "verify", None, T0, outcome=None)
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
        self.assertEqual(sets, [["ork.slice", f"MemoryMax={top}", f"MemoryHigh={int(top * 0.9)}"]])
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
        self.assertEqual(self.events("wait-long"), [("L1", f"admission wait since {self.ts(T0)}")])
        [(seq, payload)] = self.sql("SELECT seq, payload FROM loop_units u, outbox o WHERE u.loop IS NULL"
                                    " AND o.kind='notify'")
        self.assertEqual(json.loads(payload)["reason"], "wait-long")
        self.wait_rc(0, seq)
        self.tick()
        self.assertEqual(read_file(log).splitlines(), ["wait-long"])
        self.advance(3600)
        self.tick()
        self.assertEqual(len(self.events("wait-long")), 1)
        self.assertEqual(self.units(), [])
        self.assertEqual(self.loop_row()[1], "waiting:admission")


class Issue79AdmissionMeasureFails(Admit):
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


class Issue80ParkBeforeAdmission(Admit):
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


class Issue217ParkPrePass(Admit):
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


class Budget(Admit):
    def three_rounds(self, key, limit, out):
        """V-B1: L1 and L3 distill, L2 contract then green; three rounds at once reach the limit; L4 is enqueued
        after they started."""
        self.prof(**{key: limit})
        self.scenario("distill", [{"out": out(DISTILL)}] * 2)
        self.scenario("contract", [{"out": out(CONTRACT)}])
        self.scenario("green", [{"hang": True}])
        self.start(1, "distill")
        self.start(2, None, "--set", "loop.tdd=off")
        self.start(3, "distill")
        self.tick()
        self.assertEqual(self.units(), [(1, 1), (2, 1), (3, 1)])
        self.enqueue(4)
        for lid in (1, 2, 3):
            self.wait_rc(lid, 1)
        self.tick()
        self.assertEqual([self.loop_row(n)[:2] for n in (1, 2, 3)],
                         [("done", "done"), ("green", "running"), ("done", "done")])
        self.assertEqual(self.units(2), [(2, 1), (2, 2)])
        self.assertEqual(self.loop_row(4)[:2], ("start", "queued"))
        self.assertIn("budget-stop", self.flags(4))
        self.tick()
        self.tick()
        self.assertEqual(self.loop_row(4)[:2], ("start", "queued"))
        self.assertEqual(len(self.events("budget-stop")), 1)
        [(payload,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        self.assertEqual(json.loads(payload)["reason"], "budget-stop")
        return self.sql("SELECT usd, tokens FROM spend")

    def test_daily_usd(self):
        self.assertEqual(self.three_rounds("budget_daily_usd", "2.5", lambda s: result(s, usd=1.0)),
                         [(3.0, 3 * 120)])

    def test_daily_tokens(self):
        out = lambda s: result(s, usd=0, usage={"input_tokens": 1000})
        self.assertEqual(self.three_rounds("budget_daily_tokens", "2500", out), [(0.0, 3000)])

    def test_lost_round_is_charged_round_usd(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}, {"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        self.assertEqual(self.sh(self.bin("fake_systemctl.py"), "--user", "stop", "ork-L1-u1").returncode, 0)
        self.advance(16)
        self.tick()
        self.assertEqual(self.show()["units"][0]["outcome"], "lost")
        self.assertEqual(self.sql("SELECT usd, tokens FROM spend"), [(5.0, 0)])


class ProviderWait(Admit):
    def test_backoff_then_success(self):
        self.scenario("distill", [{"out": PROVIDER}] * 3 + [{"out": result(DISTILL)}])
        self.start(1, "distill")
        self.tick()
        self.round(1, 1)
        self.assertEqual(self.loop_row()[:2], ("distill", "waiting:provider"))
        self.enqueue(2)
        for seq, wait in ((2, 60), (3, 120), (4, 240)):
            self.advance(wait - 1)
            self.tick()
            self.assertEqual(len(self.units(1)), seq - 1, f"retry before {wait} s")
            self.assertEqual(self.loop_row(2)[:2], ("start", "queued"))
            self.advance(1)
            self.tick()
            self.assertEqual(len(self.units(1)), seq)
            self.assertEqual(self.loop_row(2)[:2], ("start", "queued"))
            self.round(1, seq)
        self.assertEqual([u["outcome"] for u in self.show()["units"]], ["provider-limit"] * 3 + ["ok"])
        self.assertEqual(self.loop_row()[:4], ("done", "done", None, 1))
        self.assertEqual(self.loop_row(2)[:2], ("start", "running"))
        self.assertEqual(self.sql("SELECT usd FROM spend"), [(0.25,)])

    def test_parked_past_provider_wait_max(self):
        self.scenario("distill", [{"out": PROVIDER}] * 4)
        self.start(1, "distill")
        self.tick()
        self.round(1, 1)
        self.advance(60)
        self.tick()
        self.round(1, 2)
        self.set_clock(T0 + 6 * 3600)
        self.tick()
        self.assertEqual(len(self.units(1)), 3)
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.round(1, 3)
        self.assertEqual(self.loop_row()[:2], ("distill", "waiting:provider"))
        self.advance(1)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("distill", "parked", "provider-wait-max"))
        self.assertEqual(len(self.units(1)), 3)


if __name__ == "__main__":
    unittest.main()
