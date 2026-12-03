#!/usr/bin/env python3
"""Tests for scripts/orkloop/admission.py: admission (V-Q5, V-Q5b, V-B2), budget accounting
(V-B1, V-L7 c), slice limits (V-B3b). Run: python3 -I tests/test_loop_admission.py -v"""
import os, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
from orkloop import admission as ad  # noqa: E402
from test_loop import Sim  # noqa: E402

GIB = 1024 ** 3


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class ProcReaders(Sim):
    """read_meminfo/read_psi/free_disk_gb on the fake /proc tree Sim writes (ORK_PROC_ROOT)."""

    def test_meminfo_in_bytes(self):
        m = ad.read_meminfo(self.env["ORK_PROC_ROOT"])
        self.assertEqual(m["MemTotal"], 32000000 * 1024)
        self.assertEqual(m["MemAvailable"], 24000000 * 1024)

    def test_psi_some_avg10(self):
        proc = self.env["ORK_PROC_ROOT"]
        self.assertEqual(ad.read_psi(proc), 0.0)
        write(os.path.join(proc, "pressure", "memory"),
              "some avg10=25.50 avg60=1.00 avg300=0.00 total=9\n"
              "full avg10=99.00 avg60=0.00 avg300=0.00 total=0\n")
        self.assertEqual(ad.read_psi(proc), 25.5)

    def test_psi_without_some_line_raises(self):
        proc = self.env["ORK_PROC_ROOT"]
        write(os.path.join(proc, "pressure", "memory"), "full avg10=1.00\n")
        with self.assertRaises(ValueError):
            ad.read_psi(proc)

    def test_free_disk_gb_is_positive_float(self):
        self.assertGreater(ad.free_disk_gb(self.d), 0.0)

    def test_step_peak_is_max_of_own_and_command_scopes(self):
        u = os.path.join(self.d, "unit")
        write(os.path.join(u, "peak"), str(2 * 1024 * 1024))          # supervisor: 2 MB
        write(os.path.join(u, "c0", "peak"), str(1 * GIB))
        write(os.path.join(u, "c1", "peak"), str(3 * GIB))            # suite scope: 3 GB
        write(os.path.join(u, "c2", "peak"), "")                      # unreadable measurement
        write(os.path.join(u, "cache", "peak"), str(9 * GIB))         # not a c<k> dir
        self.assertEqual(ad.step_peak(u), 3 * GIB)

    def test_step_peak_without_files_is_zero(self):
        self.assertEqual(ad.step_peak(os.path.join(self.d, "none")), 0)

    def test_next_verify_reserve_is_the_scope_peak(self):
        """V-Q5b last clause: supervisor 2 MB, suite scope 3 GB -> next verify reserves 3 GB."""
        u = os.path.join(self.d, "unit")
        write(os.path.join(u, "peak"), str(2 * 1024 * 1024))
        write(os.path.join(u, "c0", "peak"), str(3 * GIB))
        history = [{"kind": "step", "role": "verify", "peak_bytes": ad.step_peak(u)}]
        self.assertEqual(ad.reserve_for("step", "verify", history, 1.5), 3.0)


class Admit(unittest.TestCase):
    OK = dict(mem_available_gb=8.0, psi=0.0, disk_gb=100.0, recent=[], cfg={}, starts_this_tick=0)

    def admit(self, **kw):
        return ad.admit(**{**self.OK, **kw})

    def test_all_clear(self):
        self.assertEqual(self.admit(), (True, "ok"))

    def test_memory_below_min_waits_then_raised_starts(self):
        ok, reason = self.admit(mem_available_gb=5.9)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("memory:"), reason)
        self.assertTrue(self.admit(mem_available_gb=6.0)[0])

    def test_psi_25_waits_and_5_proceeds(self):
        ok, reason = self.admit(psi=25.0)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("psi:"), reason)
        self.assertTrue(self.admit(psi=5.0)[0])
        self.assertTrue(self.admit(psi=10.0)[0])

    def test_disk_below_min_waits(self):
        ok, reason = self.admit(disk_gb=19.9)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("disk:"), reason)
        self.assertTrue(self.admit(disk_gb=20.0)[0])

    def test_one_start_per_tick_by_default(self):
        self.assertTrue(self.admit(starts_this_tick=0)[0])
        ok, reason = self.admit(starts_this_tick=1)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("starts:"), reason)

    def test_max_starts_per_tick_from_cfg(self):
        cfg = {"admission.max_starts_per_tick": 3}
        self.assertTrue(self.admit(cfg=cfg, starts_this_tick=2)[0])
        self.assertFalse(self.admit(cfg=cfg, starts_this_tick=3)[0])

    def test_settle_reserve_blocks_second_start_until_unit_is_old(self):
        """V-Q5b shape: settle_s=30, reserve 1.5 GB, min 6; MemAvailable 7 (8 - 1.5 = 6.5 would pass B2)."""
        young = [{"started_s_ago": 5, "reserve_gb": 1.5}]
        ok, reason = self.admit(mem_available_gb=7.0, recent=young)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("memory:"), reason)
        old = [{"started_s_ago": 30, "reserve_gb": 1.5}]
        self.assertTrue(self.admit(mem_available_gb=7.0, recent=old)[0])

    def test_lower_peak_reserve_admits_at_once(self):
        """V-Q5b: a green unit reports 0.5 GB: reserve 0.5 admits (7 - 0.5 >= 6) where the 1.5 default refuses."""
        history = [{"kind": "round", "role": "green", "peak_bytes": GIB // 2}]
        r = ad.reserve_for("round", "green", history, 1.5)
        self.assertEqual(r, 0.5)
        self.assertTrue(self.admit(mem_available_gb=7.0, recent=[{"started_s_ago": 1, "reserve_gb": r}])[0])

    def test_reserves_of_all_young_units_add_up(self):
        recent = [{"started_s_ago": 1, "reserve_gb": 1.0}, {"started_s_ago": 2, "reserve_gb": 1.0},
                  {"started_s_ago": 99, "reserve_gb": 50.0}]
        self.assertFalse(self.admit(mem_available_gb=7.5, recent=recent)[0])
        self.assertTrue(self.admit(mem_available_gb=8.0, recent=recent)[0])

    def test_cfg_overrides_and_unset_means_default(self):
        cfg = {"admission.min_mem_gb": 2, "admission.max_psi": "unset", "admission.settle_s": None}
        self.assertTrue(self.admit(mem_available_gb=2.0, psi=10.0, cfg=cfg)[0])
        self.assertFalse(self.admit(mem_available_gb=2.0, psi=10.1, cfg=cfg)[0])

    def test_post_step_bypasses_every_check(self):
        """Q5: post steps are exempt from admission and max_starts_per_tick."""
        ok, _ = self.admit(mem_available_gb=0.1, psi=99.0, disk_gb=0.0,
                           recent=[{"started_s_ago": 0, "reserve_gb": 9.0}], starts_this_tick=5,
                           post=True)
        self.assertTrue(ok)
        self.assertFalse(self.admit(mem_available_gb=0.1, psi=99.0, disk_gb=0.0)[0])


class ReserveFor(unittest.TestCase):
    def test_default_without_history(self):
        self.assertEqual(ad.reserve_for("round", "green", [], 1.5), 1.5)

    def test_last_peak_of_same_kind_and_role(self):
        h = [{"kind": "round", "role": "green", "peak_bytes": 2 * GIB},
             {"kind": "round", "role": "red", "peak_bytes": 4 * GIB},
             {"kind": "step", "role": "green", "peak_bytes": 5 * GIB},
             {"kind": "round", "role": "green", "peak_bytes": GIB // 2}]
        self.assertEqual(ad.reserve_for("round", "green", h, 1.5), 0.5)
        self.assertEqual(ad.reserve_for("round", "red", h, 1.5), 4.0)
        self.assertEqual(ad.reserve_for("round", "review", h, 1.5), 1.5)

    def test_missing_or_zero_peak_is_not_a_record(self):
        h = [{"kind": "round", "role": "green", "peak_bytes": GIB},
             {"kind": "round", "role": "green", "peak_bytes": None},
             {"kind": "round", "role": "green", "peak_bytes": 0}]
        self.assertEqual(ad.reserve_for("round", "green", h, 1.5), 1.0)


class SliceLimits(unittest.TestCase):
    TOTAL = 32000000 * 1024

    def test_default_is_60_percent_and_high_is_90_of_it(self):
        mx = int(self.TOTAL * 0.6)
        self.assertEqual(ad.slice_limits(self.TOTAL, {}),
                         ["set-property", "ork.slice", f"MemoryMax={mx}", f"MemoryHigh={int(mx * 0.9)}"])

    def test_percent_bytes_and_slice_name_from_cfg(self):
        a = ad.slice_limits(1000, {"admission.slice_max": "50%", "admission.slice": "x.slice"})
        self.assertEqual(a, ["set-property", "x.slice", "MemoryMax=500", "MemoryHigh=450"])
        b = ad.slice_limits(self.TOTAL, {"admission.slice_max": 2000})
        self.assertEqual(b[2:], ["MemoryMax=2000", "MemoryHigh=1800"])


class Budget(unittest.TestCase):
    def rows(self, *spent, day="2026-12-03"):
        return [{"day": day, "usd": u, "tokens": t} for u, t in spent]

    def test_usd_limit_hit_after_third_round(self):
        """V-B1 a: $1 per round, daily_usd=2.5."""
        cfg = {"budget.daily_usd": 2.5}
        for n, hit in ((1, False), (2, False), (3, True)):
            s = ad.budget_state(self.rows((n * 1.0, 0)), "2026-12-03", cfg)
            self.assertEqual((s["usd_hit"], s["tokens_hit"], s["hit"]), (hit, False, hit), n)

    def test_token_limit_hit_after_third_round(self):
        """V-B1 b: 1000 tokens per round, daily_tokens=2500."""
        cfg = {"budget.daily_tokens": 2500}
        for n, hit in ((1, False), (2, False), (3, True)):
            s = ad.budget_state(self.rows((0.0, n * 1000)), "2026-12-03", cfg)
            self.assertEqual((s["tokens_hit"], s["usd_hit"], s["hit"]), (hit, False, hit), n)

    def test_unset_limits_never_hit(self):
        s = ad.budget_state(self.rows((1e6, 10 ** 9)), "2026-12-03", {"budget.daily_usd": "unset"})
        self.assertFalse(s["hit"])
        self.assertEqual((s["usd"], s["tokens"]), (1e6, 10 ** 9))

    def test_other_days_do_not_count(self):
        s = ad.budget_state(self.rows((9.0, 9999), day="2026-12-02"), "2026-12-03",
                            {"budget.daily_usd": 1, "budget.daily_tokens": 1})
        self.assertEqual((s["usd"], s["tokens"], s["hit"]), (0.0, 0, False))

    def test_charge_reported_usage(self):
        self.assertEqual(ad.charge({"usd": 1.25, "tokens": 1000}, {}), (1.25, 1000))
        self.assertEqual(ad.charge({}, {}), (0.0, 0))

    def test_lost_round_is_charged_round_usd(self):
        """V-B1 c."""
        self.assertEqual(ad.charge(None, {}), (5.0, 0))
        self.assertEqual(ad.charge(None, {"budget.round_usd": 2}), (2.0, 0))

    def test_loop_budget(self):
        """V-L7 c: budget.loop_usd=2 at $1 per round -> hit after round 2; unset disables; default 20."""
        cfg = {"budget.loop_usd": 2}
        self.assertFalse(ad.loop_budget_hit(1.0, cfg))
        self.assertTrue(ad.loop_budget_hit(2.0, cfg))
        self.assertFalse(ad.loop_budget_hit(1e6, {"budget.loop_usd": "unset"}))
        self.assertFalse(ad.loop_budget_hit(19.99, {}))
        self.assertTrue(ad.loop_budget_hit(20.0, {}))



class StringConfig(unittest.TestCase):
    """ork.py's loop_config hands values over as strings."""

    def test_admit_and_loop_budget_take_strings(self):
        cfg = {"admission.max_starts_per_tick": "1", "admission.settle_s": "30", "admission.min_mem_gb": "6",
               "admission.max_psi": "10", "admission.min_disk_gb": "20"}
        self.assertTrue(ad.admit(mem_available_gb=8.0, psi=0.0, disk_gb=100.0, recent=[], cfg=cfg,
                                 starts_this_tick=0)[0])
        self.assertTrue(ad.loop_budget_hit(20.0, {"budget.loop_usd": None}))
        self.assertFalse(ad.loop_budget_hit(1.0, {"budget.loop_usd": "2.5"}))

if __name__ == "__main__":
    unittest.main()
