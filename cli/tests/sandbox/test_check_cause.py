#!/usr/bin/env python3
"""Tests for cli/orkloop/sandbox/check.py: a check that the provider stopped says why, and what the user can do (#730).
Run: python3 -I cli/tests/sandbox/test_check_cause.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.state import config


TOKEN = {"api_error_status": 401, "result": "Invalid bearer token"}
REVOKED = {"api_error_status": 403, "api_error": "token_revoked", "result": "OAuth token revoked"}
LIMIT = {"api_error_status": 429, "result": "You have hit your session limit"}
RATE = {"terminal_reason": "usage_limit", "result": "Try again later"}
OUTAGE = {"api_error_status": 529, "result": "Overloaded"}
UNREACHED = {"api_error": "connection_failed", "result": "Connection error."}
CHANGE = r"CLI.{0,20}\bchange|\bchange.{0,20}\bCLI"
SAYS = {"token": (r"(?i)(?=.*token)(?=.*refuse)(?=.*`ork token`)", CHANGE),
        "limit": (r"(?i)(?=.*did not finish)(?=.*\blimit)", rf"(?i)\boutage|`ork token`|{CHANGE}"),
        "outage": (r"(?i)(?=.*did not finish)(?=.*\boutage)", rf"(?i)\blimit|`ork token`|{CHANGE}")}


class StoppedByTheProvider(harness.CheckRounds):
    def setUp(self):
        super().setUp()
        self.env.update(ORK_GH="/bin/false", ORK_SYSTEMD_RUN="true")
        self.sealed()
        self.path = os.path.join(self.env["ORK_STATE"], "runner-check.json")

    def answers(self, *ends, **green):
        """Every round of the next check ends with an error of the provider: the first ones with ends, the others with the
        last. green is what the green round does besides."""
        for i, role in enumerate(config.LOOP_ROLES):
            out = {"type": "result", "subtype": "error_during_execution", "is_error": True, "total_cost_usd": 0.0, "usage": {}}
            self.scenario(f"probe-{role}", [{"out": {**out, **ends[min(i, len(ends) - 1)]}, **(green if role == "green" else {})}] * 9)

    def recorded(self):
        return json.loads(harness.read_file(self.path))

    def says(self, cause, text):
        must, never = SAYS[cause]
        self.assertRegex(text, must)
        self.assertNotRegex(text, never)

    def service_on(self):
        out = self.ork("service", "on", code=1)
        return next(line for line in out.splitlines() if "the sandbox check failed" in line)

    def setup_failed(self):
        return ", ".join(json.loads(self.ork("setup"))["runner"]["failed"])

    def notices(self, now):
        """The gate notifications after a tick of the runner at now."""
        self.env["ORK_NOW"] = now
        self.tick(post=False)
        return [json.loads(p)["reason"] for p, in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def test_service_on_and_setup_name_the_cause_of_the_newest_check(self):
        for cause, *ends in (("limit", RATE), ("token", LIMIT, REVOKED, OUTAGE), ("outage", OUTAGE), ("limit", LIMIT),
                             ("outage", UNREACHED)):
            with self.subTest(cause=cause, ends=ends):
                self.answers(*ends)
                self.says(cause, self.service_on())
                self.says(cause, self.setup_failed())
        self.answers(TOKEN, write={"CLAUDE.local.md": "x"})
        for text in (self.service_on(), self.setup_failed()):
            self.assertIn("round green", text)
            self.assertNotIn("`ork token`", text)

    def test_a_refused_token_is_told_once_and_leaves_the_last_verdict(self):
        for day, ends in (("2026-01-01", (TOKEN,)), ("2026-01-02", (LIMIT, TOKEN))):
            with self.subTest(ends=ends):
                fakelib.write_text(self.path, json.dumps({"ok": True, "failed": [], "ts": "x", "cli": {"claude": "old"}}))
                for hour, end in enumerate(ends):
                    before = self.notices(f"{day} 0{hour}:00")
                    self.answers(end)
                    self.check(1)
                told = self.notices(f"{day} 0{hour}:00")
                self.assertEqual(len(told), len(before) + 1, told)
                self.says("token", told[-1])
        os.utime(self.path, (0, 0))
        self.notices("2026-01-03 00:00")
        self.says("token", self.setup_failed())
        self.check(1)
        self.assertEqual(self.notices("2026-01-03 00:00"), told)
        self.env.update(ORK_NOW="2026-01-03 01:00", ORK_SOCAT="ork-test-no-such-socat")
        self.check(1)
        del self.env["ORK_SOCAT"]
        told, verdict = self.notices("2026-01-03 01:00"), self.recorded()
        self.assertIn("socat", told[-1])
        self.env["ORK_NOW"] = "2026-01-03 02:00"
        self.says("token", self.service_on())
        self.assertEqual(self.recorded(), verdict)
        self.assertEqual(self.notices("2026-01-03 02:00"), told)


if __name__ == "__main__":
    unittest.main()
