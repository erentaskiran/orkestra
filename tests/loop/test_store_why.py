#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/store.py: the notification of a park says why.
Run: python3 -I tests/loop/test_store_why.py -v"""
import ast
import glob
import json
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import store, waits
from orkloop.round import collect
from orkloop.state import core
from orkloop.step import after


UNPARK = {"answer.py", "control.py", "resume.py"}
T = 1_000_000


class ParkSaysWhy(harness.Land):
    def said(self):
        return [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def in_process(self):
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        return c, lambda: c.execute("SELECT * FROM loops").fetchone()

    def test_every_call_that_can_park_gives_the_reason(self):
        for path in glob.glob(os.path.join(core.SKILL_DIR, "scripts", "orkloop", "**", "*.py"), recursive=True):
            for call in ast.walk(ast.parse(harness.read_file(path))):
                name = isinstance(call, ast.Call) and getattr(call.func, "attr", getattr(call.func, "id", ""))
                if name == "loop_apply" and os.path.basename(path) not in UNPARK:
                    self.assertTrue(len(call.args) == 4 and not isinstance(call.args[3], ast.Constant), f"{path}:{call.lineno}: loop_apply without detail: a loop that parks "
                                                        "here sends a notification that does not say why")

    def test_a_question_and_a_closed_pull_request(self):
        self.started()
        asks = {"status": "question", "criteria": [], "deps": [], "questions": ["Which port?", "And why?"]}
        self.scenario("contract", [{"out": harness.result(asks)}])
        self.drive()
        self.assertEqual(self.said(), ["L1 j T1 parked in contract: question: Which port? And why?"])
        aid = self.sql("SELECT id FROM attempts")[0][0]
        self.sql("UPDATE loops SET phase='land', state='running', park_reason=NULL")
        self.sql("UPDATE attempts SET state='kept'")
        self.drive()
        self.assertRegex(self.said()[-1], r"^L1 j T1 parked in land: failed-twice: u\d+ land: exit 3; REFUSED: "
                                          rf"{aid} is kept; the land step lands an approved attempt$")

    def test_what_a_round_says(self):
        met = {"id": "K1", "result": "met", "evidence": "e"}
        for role, result, want in (
                ("green", {"status": "blocked", "summary": "no compiler"}, "no compiler"),
                ("review", {"status": "done", "findings": [{"id": "F1", "blocks": True, "text": "loses data"},
                                                            {"id": "F2", "blocks": False, "text": "a nit"}]}, "F1: loses data"),
                ("acceptance", {"status": "done", "evidence": "one is open", "per_criterion": [
                    met, {"id": "K2", "result": "cannot tell", "evidence": "no log"}]}, "one is open K2 cannot tell: no log"),
                ("judge", {"status": "done", "rulings": [{"finding_id": "F1", "ruling": "upheld", "reason": "it does"}]},
                 "F1 upheld: it does")):
            with self.subTest(role=role):
                self.assertEqual(collect.round_why(role, result), want)

    def test_the_limits_and_the_waits(self):
        self.started()
        c, loop = self.in_process()
        cfg = {"loop.max_total_rounds": "3", "budget.loop_usd": "5"}
        self.assertEqual(collect.loop_spent({"total_rounds": 3, "usd": 1.234}, cfg),
                         "3 rounds of loop.max_total_rounds 3, $1.23 of budget.loop_usd 5")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome, error)"
                 " VALUES(1, 9, 'step', 'land', 'land', 'u', ?, ?, ?, 'ok', 'x')", self.udir(1, 9), *[store.loop_ts(T)] * 2)
        os.makedirs(self.udir(1, 9))
        with open(os.path.join(self.udir(1, 9), "out.json"), "w") as f:
            json.dump({"event": "merge-pending", "detail": "network: HTTP 500"}, f)
        self.sql("UPDATE loops SET phase='land', state='waiting:merge', wait_kind='merge', wait_since=?", store.loop_ts(T))
        self.set_clock(T + 90 * 86400)
        with mock.patch.object(waits.alive, "waited", return_value=90 * 86400):
            self.assertTrue(waits.merge_expired(c, loop()))
            c.commit()
            self.sql("UPDATE loop_units SET kind='round', role='green', outcome='provider-limit', error='api_error_status 529'"
                     " WHERE seq=9")
            self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome, error)"
                     " VALUES(1, 8, 'round', 'green', 'green', 'u', ?, ?, ?, 'provider-limit', ?)", self.udir(1, 8),
                     *[store.loop_ts(T - 60)] * 2, collect.TOKEN_REFUSED + " (401): expired")
            self.sql("UPDATE loops SET phase='green', state='waiting:provider'")
            waits.provider_wait(c, loop(), store.loop_profile(c))
            c.commit()
        self.sql("UPDATE loops SET phase='land', state='running'")
        self.sql("UPDATE loop_units SET kind='step', role='land', outcome='ok' WHERE seq=9")
        after.step_after(c, 1, c.execute("SELECT * FROM loop_units WHERE seq=9").fetchone(), "ok",
                         {"event": "land-refused", "detail": "5 identical merge refusals: no"})
        c.commit()
        self.assertEqual(self.said(), ["L1 j T1 parked in land: merge-wait-max: network: HTTP 500",
                                       "L1 j T1 parked in green: provider-wait-max: api_error_status 529",
                                       "L1 j T1 parked in land: refused-5-times: 5 identical merge refusals: no"])

    def test_one_line_of_limited_length_without_a_secret(self):
        self.started()
        c, loop = self.in_process()
        new = dict(loop(), state="parked", park_reason="failed-twice", open_blockers=[{"id": "F1\0\n" + "y" * 900}])
        store.loop_apply(c, loop(), new, "can\0not read\n 'https://ork:hunt@e'r22@h.test/r.git' \x1b[31mghp_a\0\N{ZERO WIDTH SPACE}" + "a" * 30 + "\n" + "z" * 900)
        c.commit()
        [text] = self.said()
        self.assertTrue(text.startswith("L1 j T1 parked in contract: failed-twice: cannot read "
                                        "'https://[redacted]@h.test/r.git' [redacted] zzz"), text)
        self.assertRegex(text, r"z \.\.\.; open blockers: F1 y+ \.\.\.$")
        self.assertLess(len(text), 1300)
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='parked'"), [(text.partition("contract: ")[2].partition("; open")[0],)])
        store.loop_park(c, loop()["id"], "loop-error", "Failed: git\nfatal: 'https://ork:hunter22@h.test/r.git'\0\x1b[31m")
        c.commit()
        self.assertEqual(self.said()[-1], "L1 j T1 parked: loop-error: fatal: 'https://[redacted]@h.test/r.git'")
        self.assertEqual(store.why_line("no: MIIabc12\nMIIdef34==\n-----END RSA PRIVATE KEY-----\nend"), "no: [redacted] end")


class FixedTestWay(harness.Land):
    said, in_process = ParkSaysWhy.said, ParkSaysWhy.in_process
    WAY = ("If the question is about the fixed test, that test cannot change in this loop; run `ork loop cancel L1`, "
           "write what was learned as a comment on issue #77, and run `ork issue 77 --job j` again.")

    def park(self, c, loop, phase, reason, detail):
        self.sql("UPDATE loops SET state='running', park_reason=NULL")
        store.loop_apply(c, loop(), dict(loop(), phase=phase, state="parked", park_reason=reason, open_blockers=[]),
                         detail)
        c.commit()
        return self.said()[-1]

    def shown(self):
        return self.ork("loop", "show", "L1").splitlines()

    def assert_no_way(self, text):
        self.assertNotIn("fixed test", text)
        self.assertNotIn("fixed test", "\n".join(self.shown()))

    def test_only_a_question_after_a_committed_brief_names_the_way_out(self):
        self.started()
        self.sql("INSERT INTO issue_runs(job, n, repo, number, text, hash) VALUES('j', 1, 'o/r', 77, 't', 'h')")
        c, loop = self.in_process()
        question = "q" * 600
        with self.subTest("no brief commit"):
            self.assert_no_way(self.park(c, loop, "contract", "question", question))
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 'u', 'abc', 'brief')")
        for phase in ("contract", "green"):
            with self.subTest(phase=phase):
                text = self.park(c, loop, phase, "question", question + " and more")
                why = f"question: {question} ..."
                self.assertEqual(text, f"L1 j T1 parked in {phase}: {why} {self.WAY}")
                lines = self.shown()
                self.assertIn(f"  parked: {why}", lines)
                self.assertEqual(lines[lines.index(f"  parked: {why}") + 1], f"  {self.WAY}")
                self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='parked' ORDER BY rowid DESC LIMIT 1"),
                                 [(why,)])
        for state in ("running", "cancelled"):
            with self.subTest(state=state):
                self.sql("UPDATE loops SET state=?", state)
                self.assertNotIn("fixed test", "\n".join(self.shown()))
        for phase, reason in (("brief", "question"), ("contract", "failed-twice")):
            with self.subTest(phase=phase, reason=reason):
                self.assert_no_way(self.park(c, loop, phase, reason, "why"))


if __name__ == "__main__":
    unittest.main()
