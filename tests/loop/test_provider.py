#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/provider.py.
Run: python3 -I tests/loop/test_provider.py -v"""
import calendar
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import provider


NOON = 12 * 86400 + 12 * 3600
IST = " (Europe/Istanbul)"


def utc(y, mo, d, h=0, mi=0):
    return calendar.timegm((y, mo, d, h, mi, 0))


def limit(text):
    return {"out": dict(harness.PROVIDER, terminal_reason="api_error", result=text)}


def says(when):
    return limit(f"You've hit your weekly limit · resets {when}")


class Issue246ProviderReset(harness.Admit):
    """#246: a provider limit that names its reset time holds the limited loop, and every other loop's next
    model round, until that time."""

    def test_reset_at(self):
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
                self.assertEqual(provider.reset_at("You've hit your weekly limit · resets " + text, b), want)
        for text in ("Dec 10, 3am" + IST, "Dec 30, 3am" + IST, "Feb 30, 3am" + IST, "3am (Mars/Base)",
                     "3am (../etc)", "13am (UTC)", "soon", ""):
            with self.subTest(none=text):
                got = provider.reset_at("You've hit your weekly limit · resets " + text if text else "", base)
                self.assertIsNone(got)

    def test_no_zone_is_local_time(self):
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
        self.assertEqual(provider.reset_at("You've hit your weekly limit · resets 3am", 1797206400),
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
        self.waits("3am (UTC)", {"out": harness.result(harness.DISTILL)})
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
        self.waits("Jan 17, 3am (UTC)", {"out": harness.result(harness.DISTILL)})
        self.at(84)
        self.assertEqual(self.loop_row(1)[:3], ("distill", "waiting:provider", None))
        self.assertEqual(len(self.units(1)), 1)
        self.at(87)
        self.assertEqual(len(self.units(1)), 2)

    def test_reset_passed_while_the_runner_was_down(self):
        self.waits("3am (UTC)", {"out": harness.result(harness.DISTILL)})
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
        self.waits("3am (UTC)", says("8am (UTC)"), {"out": harness.result(harness.DISTILL)})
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
        self.waits("3am (UTC)", {"out": harness.result(harness.DISTILL)})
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


class RefusedAgentToken(harness.Admit):
    REFUSED = "Failed to authenticate. API Error: 401 OAuth token has expired."

    def notified(self):
        return [json.loads(r)["text"] for (r,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]

    def test_the_loop_waits_and_goes_on_with_a_new_token(self):
        refused = {"out": dict(harness.PROVIDER, subtype="success", api_error_status=401, terminal_reason="api_error",
                               result=self.REFUSED, total_cost_usd=0)}
        self.set_clock(NOON)
        self.scenario("distill", [refused] * 4 + [{"out": harness.result(harness.DISTILL)}])
        self.start(1, "distill")
        self.tick()
        self.round(1, 1)
        self.enqueue(2)
        self.assertEqual(self.loop_row(1)[:2], ("distill", "waiting:provider"))
        self.assertEqual(self.sql("SELECT total_rounds FROM loops WHERE id=1"), [(0,)])
        self.set_clock(NOON + 3 * 3600)
        self.tick()
        self.round(1, 2)
        self.assertEqual((self.loop_row(1)[1], self.loop_row(2)[:2]), ("waiting:provider", ("start", "queued")))
        [text] = self.notified()
        self.assertIn("L1 provider wait over 2 h", text)
        self.assertTrue(text.endswith("): loop.auth_token_file needs a new token, the provider refuses this one (401): "
                                      + self.REFUSED), text)
        for seq, hours in ((3, 9), (4, 60)):
            self.set_clock(NOON + hours * 3600)
            with open(os.path.join(self.env["ORK_STATE"], "loops", "runner-tick"), "w") as f:
                f.write(str(NOON + hours * 3600 - 1))
            self.tick()
            self.assertEqual(self.loop_row(1)[1], "running")
            self.round(1, seq)
            self.assertEqual((self.loop_row(1)[1], self.loop_row(2)[1]), ("waiting:provider", "queued"))
        self.assertEqual(self.notified(), [text])
        self.assertEqual(self.sql("SELECT total_rounds FROM loops WHERE id=1"), [(0,)])
        self.set_clock(NOON + 62 * 3600)
        self.tick()
        self.round(1, 5)
        self.assertEqual(self.loop_row(1)[:2], ("done", "done"))
        self.tick()
        self.assertNotEqual(self.loop_row(2)[1], "queued")

    def test_the_notification_of_another_provider_wait_names_its_error(self):
        self.set_clock(NOON)
        self.scenario("distill", [{"out": dict(harness.PROVIDER, terminal_reason="api_error")}, {"hang": True}])
        self.start(1, "distill")
        self.tick()
        self.round(1, 1)
        self.set_clock(NOON + 3 * 3600)
        self.tick()
        [text] = self.notified()
        self.assertIn("L1 provider wait over 2 h", text)
        self.assertTrue(text.endswith("): api_error_status 429; api_error"), text)


if __name__ == "__main__":
    unittest.main()
