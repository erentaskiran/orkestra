#!/usr/bin/env python3
"""Tests for cli/orkloop/sandbox/check.py: a check that a limit or an outage stopped, beside a real verdict (#730).
Run: python3 -I cli/tests/sandbox/test_check_stopped.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.state import config


CAUSES = (("limit", "outage", 429), ("outage", "limit", 529))


class StoppedBesideAVerdict(harness.CheckRounds):
    def setUp(self):
        super().setUp()
        self.env.update(ORK_GH="/bin/false", ORK_SYSTEMD_RUN="true")
        self.sealed()
        self.path = os.path.join(self.env["ORK_STATE"], "runner-check.json")

    def stop_rounds(self, status):
        out = {"type": "result", "subtype": "error_during_execution", "is_error": True, "total_cost_usd": 0.0,
               "usage": {}, "api_error_status": status}
        for role in config.LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"out": out}] * 9)

    def forget(self):
        fakelib.write_text(self.path, json.dumps({"ok": True, "failed": [], "ts": "x", "cli": {"claude": "old"}}))

    def recorded(self):
        return json.loads(harness.read_file(self.path))

    def setup_failed(self):
        return ", ".join(json.loads(self.ork("setup"))["runner"]["failed"])

    def names(self, cause, other, text):
        self.assertIn("did not finish", text)
        self.assertRegex(text, rf"\b{cause}")
        self.assertNotRegex(text, rf"\b{other}|`ork token`")

    def notices(self, now):
        self.env["ORK_NOW"] = now
        self.tick(post=False)
        return [json.loads(p)["reason"] for p, in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def test_a_stopped_check_leaves_a_real_verdict(self):
        for hour, (cause, other, status) in enumerate(CAUSES):
            with self.subTest(cause=cause):
                now = f"2026-01-01 0{2 * hour}:00"
                self.env.update(ORK_NOW=now, ORK_SOCAT="ork-test-no-such-socat")
                self.check(1)
                del self.env["ORK_SOCAT"]
                told, verdict = self.notices(now), self.recorded()
                self.stop_rounds(status)
                self.env["ORK_NOW"] = later = f"2026-01-01 0{2 * hour + 1}:00"
                out = self.ork("service", "on", code=1)
                self.names(cause, other, next(x for x in out.splitlines() if "the sandbox check failed" in x))
                self.assertEqual(self.recorded(), verdict)
                self.assertIn("socat", self.setup_failed())
                self.assertEqual(self.notices(later), told)

    def test_the_first_real_failure_after_a_stopped_check_is_told_once(self):
        empty = os.path.join(self.d, "empty-token")
        fakelib.write_text(empty, "")
        broken = (("socat", lambda: self.env.update(ORK_SOCAT="ork-test-no-such-socat"),
                   lambda: self.env.pop("ORK_SOCAT")),
                  ("auth-token", lambda: self.ork("config-set", "loop.auth_token_file", empty),
                   lambda: self.ork("config-set", "loop.auth_token_file", self.token)))
        day = 0
        for cause, _, status in CAUSES:
            for probe, spoil, mend in broken:
                with self.subTest(cause=cause, probe=probe):
                    day += 1
                    now = f"2026-02-0{day} 00:00"
                    self.forget()
                    self.notices(now)
                    self.stop_rounds(status)
                    self.check(1)
                    before = self.notices(now)
                    spoil()
                    self.check(1)
                    told = self.notices(now)
                    self.assertEqual(len(told), len(before) + 1, told)
                    self.assertIn(probe, told[-1])
                    self.check(1)
                    self.assertEqual(self.notices(f"2026-02-0{day} 01:00"), told)
                    mend()

    def test_setup_names_the_cause_after_a_change_of_the_cli(self):
        for cause, other, status in CAUSES:
            with self.subTest(cause=cause):
                self.forget()
                self.notices("2026-03-01 00:00")
                self.assertIn("agent CLI change", self.setup_failed())
                self.stop_rounds(status)
                self.check(1)
                self.names(cause, other, self.setup_failed())


if __name__ == "__main__":
    unittest.main()
