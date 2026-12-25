#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/waits.py.
Run: python3 -I tests/loop/test_waits.py -v"""
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


CONTRACT = {"status": "done", "criteria": [], "deps": []}


class Budget(harness.Admit):
    def three_rounds(self, key, limit, out):
        """V-B1: L1 and L3 distill, L2 contract then green; three rounds at once reach the limit; L4 is enqueued
        after they started."""
        self.prof(**{key: limit})
        self.scenario("distill", [{"out": out(harness.DISTILL)}] * 2)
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
        self.assertEqual(self.three_rounds("budget_daily_usd", "2.5", lambda s: harness.result(s, usd=1.0)),
                         [(3.0, 3 * 120)])

    def test_daily_tokens(self):
        out = lambda s: harness.result(s, usd=0, usage={"input_tokens": 1000})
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


class ProviderWait(harness.Admit):
    def test_backoff_then_success(self):
        self.scenario("distill", [{"out": harness.PROVIDER}] * 3 + [{"out": harness.result(harness.DISTILL)}])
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
        self.scenario("distill", [{"out": harness.PROVIDER}] * 4)
        self.start(1, "distill")
        self.tick()
        self.round(1, 1)
        self.advance(60)
        self.tick()
        self.round(1, 2)
        self.prof(loop_tick_s=86400)
        self.set_clock(harness.T0 + 6 * 3600)
        self.tick()
        self.assertEqual(len(self.units(1)), 3)
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.round(1, 3)
        self.assertEqual(self.loop_row()[:2], ("distill", "waiting:provider"))
        self.advance(1)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("distill", "parked", "provider-wait-max"))
        self.assertEqual(len(self.units(1)), 3)


class Issue338SliceCpu(harness.Admit):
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


class Issue83MergeClock(harness.MergeClock):
    def test_clock_survives_admission_refusal_and_admitted_rerun(self):
        since = self.pending()
        self.refuse(since)
        self.assertEqual(self.waiting()[:2], (since, "merge"))
        self.set_mem(24)
        self.set_clock(since + 60)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting()[:2], (since, "merge"))

    def test_refusal_keeps_wait_fields_and_writes_one_event(self):
        since = self.pending()
        self.refuse(since)
        held = self.waiting()
        self.assertEqual(held[:2], (since, "merge"))
        self.assertEqual(self.admission_waits(), [("L1",)])
        for n in range(3):
            self.set_clock(since + 40 + n * 10)
            self.drive()
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
            self.assertEqual(self.waiting(), held)
        self.assertEqual(self.admission_waits(), [("L1",)])

    def test_merge_wait_max_parks_while_admission_refuses(self):
        since = self.pending()
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','86400','test')")
        self.set_mem(4)
        self.set_clock(since + 24 * 3600)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.set_clock(since + 24 * 3600 + 1)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertIn("merge-wait-max", self.notifies())

    def test_merge_wait_max_honours_configured_hours(self):
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.merge_wait_max_h','5','test')")
        since = self.pending()
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','86400','test')")
        self.set_mem(4)
        self.set_clock(since + 5 * 3600)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.set_clock(since + 5 * 3600 + 1)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))

    def test_wait_long_is_one_merge_notice_across_admission_bounces(self):
        since = self.pending()
        self.refuse(since)
        self.set_clock(since + 3 * 3600)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.assertEqual(self.notifies().count("wait-long"), 1)
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='wait-long'"),
                         [(f"merge wait since {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(since))}",)])
        self.set_mem(24)
        self.set_clock(since + 3 * 3600 + 60)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.set_clock(since + 4 * 3600)
        self.drive()
        self.assertEqual(self.notifies().count("wait-long"), 1)


if __name__ == "__main__":
    unittest.main()
