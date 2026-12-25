#!/usr/bin/env python3
"""Tests for the short title of a loop: which round gives it, what is not taken, and where ork snapshot shows it.
Run: python3 -I cli/tests/loop/test_snapshot_short.py -v"""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues
from orkloop.round import prompt

TITLE, BODY = "Loops have no short title, so lists cut them where they differ", "Set x."
GOOD = "Lists show ş, ğ and 語 of each loop, not only how it starts.".ljust(60, "!")
SECRET = "0123456789abcdef" * 2
BAD = {"empty": "", "only spaces": "   ", "61 letters": GOOD + "!", "a line break at its end": "Lists show x\n",
       "a line separator": "Lists\u2028show x", "a control letter": "Lists \x9bshow x"}


class ShortTitle(harness.Land):
    def shown(self):
        """(short, title) of L1, the same in both answers of ork snapshot."""
        out = json.loads(self.ork("snapshot"))
        [loop] = out["loops"] + out["recent"]
        one = json.loads(self.ork("snapshot", "L1"))
        both = [(x.get("short", "no such key"), x["title"]) for x in (loop, one)]
        self.assertEqual(both[0], both[1], "all loops and one loop differ")
        return both[0]

    def assert_no_round_failed(self):
        self.assertEqual(self.sql("SELECT role, outcome, error FROM loop_units WHERE outcome<>'ok'"), [])
        self.assertEqual(self.loop_row()[1:3], ("running", None))

    def contract_round(self):
        self.sql("UPDATE loops SET phase='contract'")
        for _ in ("the round", "its collect step"):
            self.tick(post=False)
            [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE outcome IS NULL")
            self.wait_rc(1, seq)
            self.collect()
        self.assert_no_round_failed()
        self.assertNotEqual(self.loop_row()[0], "contract")

    def test_the_contract_gives_it_to_a_loop_that_has_a_brief(self):
        rows = [(name, {"short": text}, None) for name, text in BAD.items()]
        rows += [("60 letters", {"short": GOOD}, GOOD), ("a bad one after a good one", {"short": GOOD + "!"}, GOOD), ("none", {}, GOOD)]
        self.scenario("contract", [{"out": harness.result({**harness.FLOW_CONTRACT, **more})} for _, more, _ in rows])
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.sql("UPDATE tasks SET title=?", TITLE)
        self.approved()
        self.assertEqual(self.shown(), (None, TITLE), "before the first round")
        for name, _, want in rows:
            with self.subTest(name):
                self.contract_round()
                self.assertEqual(self.shown(), (want, TITLE))
        self.sql("UPDATE loops SET phase='land'")
        self.drive()
        self.assertEqual([pr["title"] for pr in self.prs().values()], [f"j: T1 {TITLE}"])
        self.assertEqual((self.loop_row()[1], self.shown()), ("done", (GOOD, TITLE)))

    def test_the_brief_round_gives_it_and_a_secret_in_it_is_hidden(self):
        given = ("", "Lists show x\n" + "x" * 700, f"Lists hide {SECRET}")
        self.scenario("brief", [harness.brief_round({"short": text, "limits": [f"limit {n}"]}) for n, text in enumerate(given)])
        doubt = {"id": "F1", "blocks": True, "text": "a guess", "if_ignored": "x is wrong", "evidence": "a.txt:1"}
        self.scenario("challenge", [harness.challenge(doubt), harness.challenge(doubt), harness.challenge()])
        self.scenario("contract", [{"hang": True}])
        self.preflight()
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN"}})
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, '2026-01-01 10:00')", BODY, issues.digest(TITLE, BODY))
        self.sql("UPDATE tasks SET title=?", f"{TITLE} {SECRET}")
        self.start(1, "start")
        for stop, role, want in ((8, "brief", None), (14, "brief", None), (20, "contract", "Lists hide [redacted]")):
            self.drive(stop_at=stop)
            self.assert_no_round_failed()
            self.assertEqual((self.loop_row()[0], self.shown()), (role, (want, f"{TITLE} [redacted]")), f"at u{stop}")

    def test_the_rounds_and_the_reference_know_it(self):
        for role in ("brief", "contract"):
            self.assertIn("short", prompt.load_schema(role)["properties"], f"the result of {role}")
            self.assertRegex(prompt.role_text(role), r"`short`(?s:.*)\b60\b|\b60\b(?s:.*)`short`", f"the rules of {role}")
        docs = harness.read_file(os.path.join(harness.ROOT, "docs", "cli.md")).partition("\n## For programs\n")[2].partition("\n## ")[0]
        self.assertTrue(re.search(r"`short`", docs), "docs/cli.md, For programs, does not name `short`")


if __name__ == "__main__":
    unittest.main()
