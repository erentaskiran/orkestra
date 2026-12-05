#!/usr/bin/env python3
"""Tests for admission, the daily budget and provider waits in the runner tick (scripts/orkloop/runner.py):
V-Q5, V-Q5b, V-B1, V-B1b, V-B2, V-B3b, V-Q7 (d, e). Run: python3 -I tests/test_loop_admit.py -v"""
import json, os, shlex, sys, time, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_loop  # noqa: E402
from test_loop import read_file, result  # noqa: E402

GIB = 1024 ** 3
T0 = 1_000_000  # Rounds.setUp's fake clock
CONTRACT = {"status": "done", "criteria": [], "deps": []}
DISTILL = {"status": "done", "lessons": [], "reviewer_patterns": []}
PROVIDER = {"type": "result", "is_error": True, "api_error_status": 429}


class Admit(test_loop.Rounds):
    def setUp(self):
        super().setUp()
        self.sql("DELETE FROM config WHERE key='admission.reserve_gb'")  # admission tests use the real default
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
    def test_low_memory_waits_then_starts(self):  # V-Q5
        self.mem(4)
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.start(2, "start")  # its unit would be the start step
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

    def test_one_start_per_tick(self):  # V-Q5b: parallel=none, 10 runnable loops, /proc unchanged
        self.prof(admission_max_starts_per_tick=1)
        self.scenario("contract", [{"hang": True}] * 10)
        for n in range(1, 11):
            self.start(n)
        for i in range(1, 11):
            self.tick()
            self.assertEqual(len(self.units()), i)
        self.assertEqual(self.units(), [(n, 1) for n in range(1, 11)])
        self.assertEqual(self.events("admission-wait"), [])

    def test_settle_reserve(self):  # V-Q5b: MemAvailable 7 GB (N202), min 6, reserve 1.5, settle 30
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

    def test_recorded_peak_is_the_reserve(self):  # V-Q5b: a green peak of 0.5 GB reserves 0.5 GB
        self.prof(admission_max_starts_per_tick=1)
        self.mem(7)
        self.scenario("green", [{"hang": True}] * 2)
        self.start(1, "green", "--set", "loop.tdd=off")
        self.start(2, "green", "--set", "loop.tdd=off")
        self.add_unit(1, 0, "round", "green", GIB // 2, T0 - 3600)
        self.tick()
        self.assertEqual(self.units(), [(1, 0), (1, 1)])
        self.tick()  # 7 - 0.5 >= 6: admitted at once
        self.assertEqual(self.units(), [(1, 0), (1, 1), (2, 1)])
        self.assertEqual(self.events("admission-wait"), [])

    def test_verify_reserve_is_its_command_peak(self):  # V-Q5b: the verify peak recorded is the suite's 3 GB
        self.mem(8)
        self.scenario("contract", [{"hang": True}])
        self.start(1, "verify")
        self.start(2)
        self.add_unit(1, 1, "step", "verify", 3 * GIB, T0 - 3600)
        self.add_unit(1, 2, "step", "verify", None, T0, outcome=None)  # running, started now
        self.tick()  # 8 - 3 < 6 (the default 1.5 would admit it)
        self.assertEqual(self.units(2), [])
        self.assertEqual(self.loop_row(2)[1], "waiting:admission")
        self.assertIn("3.00 GB reserved", self.events("admission-wait")[0][1])

    def test_low_disk_waits(self):  # V-Q5b disk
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

    def test_psi(self):  # V-B2
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.psi(25)
        self.tick()
        self.assertEqual(self.units(), [])
        self.assertTrue(self.events("admission-wait")[0][1].startswith("psi: memory some avg10 25 > max 10"))
        self.psi(5)
        self.tick()
        self.assertEqual(self.units(), [(1, 1)])

    def test_slice_limits_set_once(self):  # V-B3b
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.tick()
        self.tick()
        sets = [c["args"] for c in self.calls("systemctl") if c["command"] == ["set-property"]]
        top = int(32000000 * 1024 * 0.6)
        self.assertEqual(sets, [["ork.slice", f"MemoryMax={top}", f"MemoryHigh={int(top * 0.9)}"]])
        self.assertEqual(self.state("slices.json")["ork.slice"]["MemoryMax"], str(top))

    def test_long_admission_wait_notifies_once(self):  # V-Q7 (d)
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
        self.tick()  # memory still low: the notify goes out through a post step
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
        self.assertEqual(self.units(2), [(2, 1), (2, 2)])  # the started loop goes on
        self.assertEqual(self.loop_row(4)[:2], ("start", "queued"))
        self.assertIn("budget-stop", self.flags(4))
        self.tick()
        self.tick()
        self.assertEqual(self.loop_row(4)[:2], ("start", "queued"))
        self.assertEqual(len(self.events("budget-stop")), 1)
        [(payload,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        self.assertEqual(json.loads(payload)["reason"], "budget-stop")
        return self.sql("SELECT usd, tokens FROM spend")

    def test_daily_usd(self):  # V-B1 (a)
        self.assertEqual(self.three_rounds("budget_daily_usd", "2.5", lambda s: result(s, usd=1.0)),
                         [(3.0, 3 * 120)])

    def test_daily_tokens(self):  # V-B1 (b)
        out = lambda s: result(s, usd=0, usage={"input_tokens": 1000})  # noqa: E731
        self.assertEqual(self.three_rounds("budget_daily_tokens", "2500", out), [(0.0, 3000)])

    def test_lost_round_is_charged_round_usd(self):  # V-B1 (c)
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
    def test_backoff_then_success(self):  # V-B1b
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
            self.assertEqual(self.loop_row(2)[:2], ("start", "queued"))  # no new loop meanwhile
            self.round(1, seq)
        self.assertEqual([u["outcome"] for u in self.show()["units"]], ["provider-limit"] * 3 + ["ok"])
        self.assertEqual(self.loop_row()[:4], ("done", "done", None, 1))  # total_rounds: only the success
        self.assertEqual(self.loop_row(2)[:2], ("start", "running"))
        self.assertEqual(self.sql("SELECT usd FROM spend"), [(0.25,)])  # a limited round is not charged

    def test_parked_past_provider_wait_max(self):  # V-Q7 (e): limits for 7 h, parked at 6 h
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
