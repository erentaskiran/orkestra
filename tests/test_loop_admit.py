#!/usr/bin/env python3
"""Tests for admission, the daily budget and provider waits in the runner tick (scripts/orkloop/runner.py):
V-Q5, V-Q5b, V-B1, V-B1b, V-B2, V-B3b, V-Q7 (d, e). Run: python3 -I tests/test_loop_admit.py -v"""
import calendar, json, os, shlex, sys, time, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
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
        self.assertEqual(self.events("wait-long"), [("L1", f"admission wait since {self.ts(T0)}")])
        [(seq, payload)] = self.sql("SELECT seq, payload FROM loop_units u, outbox o WHERE u.loop IS NULL"
                                    " AND o.kind='notify'")
        self.assertEqual(json.loads(payload)["reason"], "wait-long")
        self.wait_rc(0, seq)
        self.tick()
        self.assertEqual(read_file(log).splitlines(), [f"L1 admission wait over 2 h (since {self.ts(T0)})"])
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
        self.prof(loop_tick_s=86400)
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


class Issue244ProviderAlive(Admit):
    """#244: time without a runner tick does not count toward loop.provider_wait_max_h."""

    def limited(self):
        self.scenario("distill", [{"out": PROVIDER}] * 10)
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


NOON = 12 * 86400 + 12 * 3600
IST = " (Europe/Istanbul)"


def utc(y, mo, d, h=0, mi=0):
    return calendar.timegm((y, mo, d, h, mi, 0))


def limit(text):
    return {"out": dict(PROVIDER, terminal_reason="api_error", result=text)}


def says(when):
    return limit(f"You've hit your weekly limit · resets {when}")


class Issue246ProviderReset(Admit):
    """#246: a provider limit that names its reset time holds the limited loop, and every other loop's next
    model round, until that time."""

    def test_reset_at(self):
        from orkloop import runner
        base = utc(2026, 12, 14, 6, 37)
        cases = [
            ("3am" + IST, base, utc(2026, 12, 15)),
            ("3am" + IST, utc(2026, 12, 14, 22, 3), utc(2026, 12, 15)),
            ("3am" + IST, utc(2026, 12, 15), utc(2026, 12, 15)),
            ("3am" + IST, utc(2026, 12, 15, 0, 59), utc(2026, 12, 15)),
            ("3am" + IST, utc(2026, 12, 15, 1, 1), utc(2026, 12, 16)),
            ("11:50pm" + IST, utc(2026, 12, 14, 18), utc(2026, 12, 14, 20, 50)),
            ("11:50pm" + IST, utc(2026, 12, 14, 21, 10), utc(2026, 12, 14, 20, 50)),
            ("Dec 18, 3am" + IST, base, utc(2026, 12, 18)),
            ("Dec 18 at 3:30am" + IST, base, utc(2026, 12, 18, 0, 30)),
            ("Jan 2, 3am" + IST, utc(2026, 12, 30, 6, 37), utc(2027, 1, 2)),
            ("Jan 2, 2027, 3am" + IST, utc(2026, 12, 30, 6, 37), utc(2027, 1, 2)),
            ("12am (UTC)", utc(2026, 12, 14, 18), utc(2026, 12, 15)),
            ("12pm (UTC)", utc(2026, 12, 14, 6), utc(2026, 12, 14, 12)),
            ("3am (America/New_York)", utc(2026, 10, 31, 20), utc(2026, 11, 1, 8)),
            ("2026-12-15T00:00:00Z", base, utc(2026, 12, 15)),
            ("at 2026-12-15T03:00:00.000+03:00", base, utc(2026, 12, 15)),
        ]
        for text, b, want in cases:
            with self.subTest(text=text, base=b):
                self.assertEqual(runner.provider.reset_at("You've hit your weekly limit · resets " + text, b), want)
        for text in ("Dec 10, 3am" + IST, "Dec 30, 3am" + IST, "Feb 30, 3am" + IST, "3am (Mars/Base)",
                     "3am (../etc)", "13am (UTC)", "soon", ""):
            with self.subTest(none=text):
                got = runner.provider.reset_at("You've hit your weekly limit · resets " + text if text else "", base)
                self.assertIsNone(got)

    def test_no_zone_is_local_time(self):
        from orkloop import runner
        old = os.environ.get("TZ")

        def restore():
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.addCleanup(restore)
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        self.assertEqual(runner.provider.reset_at("You've hit your weekly limit · resets 3am", 1797206400),
                         1797271200)

    def waits(self, first, *more, role="distill", n=1):
        self.set_clock(NOON)
        self.scenario(role, [says(first), *more])
        self.start(n, role)
        self.tick()
        self.round(n, 1)
        self.assertEqual(self.loop_row(n)[:2], (role, "waiting:provider"))
        self.assertEqual(len(self.units(n)), 1)

    def at(self, h):
        self.set_clock(NOON + round(h * 3600))
        self.tick()

    def holds(self, lid):
        return [d for r, d in self.events("provider-hold") if r == f"L{lid}"]

    def test_every_loop_holds_until_the_reset_then_runs(self):
        self.waits("3am (UTC)", {"out": result(DISTILL)})
        self.scenario("contract", [{"hang": True}])
        self.start(2)
        self.enqueue(3)
        for h in (0.02, 1, 5, 7, 14.99):
            self.at(h)
            self.assertEqual(len(self.units(1)), 1, h)
            self.assertEqual(self.loop_row(1)[1], "waiting:provider", h)
            self.assertEqual(self.units(2), [], h)
            self.assertEqual(self.loop_row(2)[1], "running", h)
            self.assertEqual(self.units(3), [], h)
        until = f"until {self.ts(NOON + 15 * 3600)}"
        self.assertEqual(self.holds(1), [until])
        self.assertEqual(self.holds(2), [until])
        self.at(15)
        self.assertEqual(len(self.units(1)), 2)
        self.assertEqual(len(self.units(2)), 1)
        self.round(1, 2)
        self.assertEqual(self.loop_row(1)[:2], ("done", "done"))

    def test_reset_days_away(self):
        self.waits("Jan 17, 3am (UTC)", {"out": result(DISTILL)})
        self.at(84)
        self.assertEqual(self.loop_row(1)[:3], ("distill", "waiting:provider", None))
        self.assertEqual(len(self.units(1)), 1)
        self.at(87)
        self.assertEqual(len(self.units(1)), 2)

    def test_reset_passed_while_the_runner_was_down(self):
        self.waits("3am (UTC)", {"out": result(DISTILL)})
        self.at(23)
        self.assertEqual(len(self.units(1)), 2)
        self.assertNotEqual(self.loop_row(1)[1], "parked")

    def test_cap_and_backoff_count_from_the_first_limit_after_the_reset(self):
        self.waits("3am (UTC)", says("3am (UTC)"), says("3am (UTC)"))
        self.prof(loop_tick_s=86400)
        self.at(15)
        self.assertEqual(len(self.units(1)), 2)
        self.round(1, 2)
        self.set_clock(NOON + 15 * 3600 + 59)
        self.tick()
        self.assertEqual(len(self.units(1)), 2)
        self.set_clock(NOON + 15 * 3600 + 60)
        self.tick()
        self.assertEqual(len(self.units(1)), 3)
        self.round(1, 3)
        self.assertEqual(self.loop_row(1)[1], "waiting:provider")
        self.set_clock(NOON + 21 * 3600 + 1)
        self.tick()
        self.assertEqual(self.loop_row(1)[:3], ("distill", "parked", "provider-wait-max"))
        self.assertEqual(len(self.units(1)), 3)

    def test_a_new_reset_time_holds_again(self):
        self.waits("3am (UTC)", says("8am (UTC)"), {"out": result(DISTILL)})
        self.at(15)
        self.assertEqual(len(self.units(1)), 2)
        self.round(1, 2)
        self.at(19.9)
        self.assertEqual(len(self.units(1)), 2)
        self.assertEqual(self.loop_row(1)[1], "waiting:provider")
        self.at(20)
        self.assertEqual(len(self.units(1)), 3)

    def test_a_late_collect_reads_the_time_from_the_start(self):
        self.set_clock(NOON)
        self.scenario("distill", [says("3am (UTC)"), {"hang": True}])
        self.start(1, "distill")
        self.tick()
        self.wait_rc(1, 1)
        self.at(17)
        self.set_clock(NOON + 17 * 3600 + 5)
        self.tick()
        self.assertEqual(len(self.units(1)), 2)
        self.assertEqual(self.loop_row(1)[1], "running")

    def test_the_latest_reset_holds_the_others(self):
        self.set_clock(NOON)
        self.scenario("distill", [says("3am (UTC)"), {"hang": True}])
        self.scenario("acceptance", [says("8am (UTC)"), {"hang": True}])
        self.scenario("contract", [{"hang": True}])
        self.start(1, "distill")
        self.start(2, "acceptance")
        self.tick()
        self.round(1, 1)
        self.round(2, 1)
        self.assertEqual(self.loop_row(1)[1], "waiting:provider")
        self.assertEqual(self.loop_row(2)[1], "waiting:provider")
        self.start(3)
        self.at(1)
        self.assertEqual(self.holds(3), [f"until {self.ts(NOON + 20 * 3600)}"])
        self.at(15)
        self.assertEqual([len(self.units(n)) for n in (1, 2, 3)], [2, 1, 0])
        self.at(20)
        self.assertEqual(len(self.units(2)), 2)
        self.assertEqual(len(self.units(3)), 1)

    def test_steps_and_a_resumed_loop_are_not_held(self):
        self.waits("3am (UTC)", {"out": result(DISTILL)})
        self.start(2, "start")
        self.at(1)
        self.assertEqual(self.units(2), [(2, 1)])
        self.assertEqual(self.sql("SELECT kind FROM loop_units WHERE loop=2"), [("step",)])
        self.assertEqual(len(self.units(1)), 1)
        self.ork("loop", "pause", "L1")
        self.ork("loop", "resume", "L1")
        self.tick()
        self.tick()
        self.assertEqual(len(self.units(1)), 2)


class Issue338SliceCpu(Admit):
    """#338: the runner keeps the slice's CPU weight and optional cap at admission.cpu_weight and admission.cpus."""

    def sets(self):
        return [c["args"][1:] for c in self.calls("systemctl") if c["command"] == ["set-property"]]

    def new_sets(self, **shown):
        """What one tick sets on a slice that shows these properties (and has its memory limit)."""
        if shown:
            self.put("slices.json", {"ork.slice": dict({"MemoryMax": "1000", "CPUWeight": "20"}, **shown)})
        before = len(self.sets())
        self.tick()
        return self.sets()[before:]

    def test_weight_is_set_only_when_it_differs(self):
        for shown, want in (("[not set]", [["CPUWeight=20"]]), ("50", [["CPUWeight=20"]]), ("20", [])):
            with self.subTest(shown=shown):
                self.assertEqual(self.new_sets(CPUWeight=shown), want)
                self.assertEqual(self.new_sets(), [])
        self.ork("config-set", "admission.cpu_weight", "30")
        self.assertEqual(self.new_sets(), [["CPUWeight=30"]])
        self.assertEqual(self.state("slices.json")["ork.slice"]["CPUWeight"], "30")

    def test_cap_is_set_only_when_it_differs(self):
        for cpus, shown, want in (
                ("unset", "16s", []), ("unset", "infinity", []), ("16", "16s", []), ("12", "16s", [["CPUQuota=1200%"]]),
                ("2.5", "2.500000s", []), ("2.5", "infinity", [["CPUQuota=250%"]]), ("64", "1min 4s", []),
                ("0.5", "500ms", []), ("120", "2min", []), ("3600", "1h", []), ("none", "infinity", []), ("none", "16s", [["CPUQuota="]])):
            with self.subTest(cpus=cpus, shown=shown):
                self.ork("config-set", "admission.cpus", cpus)
                self.assertEqual(self.new_sets(CPUQuotaPerSecUSec=shown), want)
                self.assertEqual(self.new_sets(), [])

    def test_memory_weight_and_cap_together(self):
        self.ork("config-set", "admission.cpus", "12")
        self.assertEqual([s[0].split("=")[0] for s in self.new_sets()], ["MemoryMax", "CPUWeight"])
        self.assertEqual(self.sets()[1], ["CPUWeight=20", "CPUQuota=1200%"])
        self.assertEqual(self.new_sets(), [])

    def test_failed_calls_are_tried_again(self):
        fake, wrapper = self.bin("fake_systemctl.py"), os.path.join(self.d, "fails")
        self.env["ORK_SYSTEMCTL"] = wrapper
        for command in ("set-property", "show"):
            with self.subTest(command=command):
                self.put("slices.json", {"ork.slice": {"MemoryMax": "1000"}})
                with open(wrapper, "w") as f:
                    f.write(f"#!/bin/sh\ncase \" $* \" in *\" {command} \"*ork.slice*) exit 1;; esac\nexec {fake} \"$@\"\n")
                os.chmod(wrapper, 0o755)
                self.assertIn("slice: RuntimeError", self.tick())
                self.assertEqual(self.state("slices.json")["ork.slice"], {"MemoryMax": "1000"})
                with open(wrapper, "w") as f:
                    f.write(f"#!/bin/sh\nexec {fake} \"$@\"\n")
                self.assertEqual(self.new_sets(), [["CPUWeight=20"]])

    def test_failed_memory_call_does_not_hold_back_the_weight(self):
        fake, wrapper = self.bin("fake_systemctl.py"), os.path.join(self.d, "fails")
        with open(wrapper, "w") as f:
            f.write(f"#!/bin/sh\ncase \" $* \" in *\" MemoryMax=\"*) exit 1;; esac\nexec {fake} \"$@\"\n")
        os.chmod(wrapper, 0o755)
        self.env["ORK_SYSTEMCTL"] = wrapper
        self.assertIn("slice: RuntimeError", self.tick())
        self.assertEqual(self.state("slices.json")["ork.slice"], {"CPUWeight": "20"})
        self.env["ORK_SYSTEMCTL"] = fake
        self.assertEqual([s[0].split("=")[0] for s in self.new_sets()], ["MemoryMax"])

    def test_the_configured_slice_is_used(self):
        self.ork("config-set", "admission.slice", "x.slice")
        self.tick()
        self.assertEqual({c["args"][0] for c in self.calls("systemctl") if c["command"] == ["set-property"]},
                         {"x.slice"})
        self.assertEqual(self.state("slices.json")["x.slice"]["CPUWeight"], "20")

    def test_bad_values_are_refused(self):
        for key, values in (("admission.cpu_weight", ("0", "10001", "-1", "2.5", "unset", "x", "")),
                            ("admission.cpus", ("0", "0.0", "-1", "1.333", "10000", "x", "inf", "nan", ""))):
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertIn(f"{key} must be", self.ork("config-set", key, "--", value, code=2))
        self.assertEqual(self.sql("SELECT key FROM config WHERE key LIKE 'admission.cpu%'"), [])


if __name__ == "__main__":
    unittest.main()
