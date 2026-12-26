#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/snapshot.py: the cases of the new keys of a loop that test_snapshot_ended.py does not have.
Run: python3 -I cli/tests/loop/test_snapshot_ended_cases.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.step import failure


LOG = "test (3.14)\tUNKNOWN STEP\t2026-12-23T01:47:04.4977909Z AssertionError: red"


class Seen:
    def loop(self):
        out = json.loads(self.ork("snapshot", "--days", "3650"))
        [loop] = out["loops"] + out["recent"]
        return loop


class HiddenPlace(Seen, harness.Tdd):
    def reach_review(self, nth):
        for _ in range(80):
            units = self.sql("SELECT seq, role, outcome FROM loop_units WHERE loop=1 ORDER BY seq")
            seq, role, outcome = units[-1]
            if outcome is None and role == "review" and sum(u[1] == role for u in units) == nth:
                return
            if outcome is None:
                self.wait_rc(1, seq)
            self.advance(60)
            self.tick(post=False)
        self.fail(f"no review round {nth}: {self.loop_row()}")

    def test_a_place_that_names_a_hidden_test(self):
        self.begin()
        places = (("tests/test_k2.py", 1), (harness.I, 1), ("src/calc.py", harness.I), (["tests/test_k2.py"], 1))
        said = [dict(harness.finding(f"F{i}", path="src/calc.py", line=1, quote="def add"), file=file, line=line)
                for i, (file, line) in enumerate(places)]
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(), harness.tdd_green(harness.CALC + "\n# again\n")])
        self.scenario("review", [harness.review("block", *said, coverage=[]), {"hang": True}])
        self.reach_review(2)
        self.assertEqual(len(self.prompts("green")), 2, self.loop_row())
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind IN ('invalid-result', 'parked')"), [])
        found = self.loop()["findings"]
        self.assertEqual([(f["file"], f["line"]) for f in found], [(None, None)] * len(places))
        shown = [self.prompts("green")[1], json.dumps(found), json.dumps(self.sql("SELECT detail FROM events")),
                 json.dumps(self.sql("SELECT payload FROM outbox"))]
        self.assertEqual([self.leaks(text) for text in shown], [[]] * len(shown))


class FailedProof(Seen, harness.Proofs, harness.Flow):
    def test_the_tests_that_a_proof_names_at_the_head(self):
        self.started()
        self.sql("UPDATE tasks SET accept='true' WHERE job='j' AND n=1")
        self.sql("UPDATE jobs SET suite='true' WHERE id='j'")
        self.take_suite()
        self.scenario("green", [harness.green(1), {"hang": True}])
        names = ["tests/test_x.py::test_p[a b]", "tests/test_x.py::test_p[a c]"]
        self.cover(f"printf 'FAILED {names[0]} - boom\\nFAILED {names[1]} - boom\\n2 failed in 0.1s\\n'; exit 1")
        self.drive(7)
        loop = self.loop()
        self.assertEqual((loop["failing"], loop["failing_more"]), (names, 0), self.rounds()[-1:])

    rounds = harness.Flow.rounds


class OutputNames(unittest.TestCase):
    def test_an_id_is_whole_or_there_is_no_list(self):
        a, b, c = "tests/t.py::test_p[a b]", "tests/t.py::C::test_p[a - x::y c]", "tests/t.py::test_q"
        u = "test_a (m.C.test_a)"
        for lines, wanted in (
                ([f"FAIL: {u}", "FAILED (failures=1, expected failures=1)"], [u]),
                ([f"ERROR: {u}", "FAILED (errors=1, skipped=2, expected failures=3)"], [u]),
                ([f"FAIL: {u}", "FAILED (failures=2, expected failures=1)"], None),
                ([f"FAIL: {u}", "FAILED (failures=1, errors=1, expected failures=1)"], None),
                ([f"FAILED {a} - assert [1] == [2]", f"FAILED {b} - boom", f"ERROR {a}", f"FAILED {c}", "4 failed in 0.10s"], [a, b, c]),
                ([f"FAILED {c} - boom", "1 failed in 0.10s"] * 2, [c]),
                ([f"FAILED {c} - boom", "FAILED tests/t.yaml::two words - boom"], None),
                ([f"FAILED {c} - boom", "ERROR my tests/t.py - boom"], None),
                (["FAILED tests/t.py::test_p[a] - b] - boom", "FAILED tests/t.py::test_p[a] - c] - boom", "2 failed in 0.10s"], None)):
            with self.subTest(lines):
                self.assertEqual(failure.failing_names(1, "\n".join(lines)), wanted)


class Unchanged(Seen, harness.Land):
    rounds = harness.Flow.rounds

    def test_a_verify_that_ran_nothing_keeps_the_green_run(self):
        red = [dict(harness.RED[0], link=harness._link(77, 1)), harness.RED[1]]
        self.gh(checks=red, after_rerun=[dict(harness.RED[0], link=harness._link(77, 3)), harness.RED[1]], logs={"3": LOG})
        self.started()
        self.scenario("contract", [{"out": harness.result(dict(harness.CONTRACT, criteria=[harness.K1]))}])
        self.scenario("green", [harness.green(1), harness.green(1)])
        self.scenario("review", [harness.review("pass", coverage=[{"criterion": "K1", "manual": "m"}])] * 2)
        self.scenario("acceptance", [{"out": harness.result(harness.MET)}] * 2)
        self.run_until(lambda: "verify-unchanged" in self.verified())
        self.assert_green_run()
        self.gh(prs={k: dict(v, checks=harness.GREEN) for k, v in self.prs().items()}, checks=harness.GREEN)
        if self.loop_row()[1] == "parked":
            self.ork("loop", "resume", "L1", "--phase", "land")
        self.run_until(lambda: self.loop_row()[1] == "done")
        self.assert_green_run()

    def assert_green_run(self):
        loop = self.loop()
        self.assertEqual((loop["failing"], loop["failing_more"] or 0), ([], 0), self.rounds()[-1:])

    def prs(self):
        return json.loads(harness.read_file(self.gh_state))["prs"]

    def run_until(self, done):
        for _ in range(8):
            self.drive()
            if done():
                return
            self.advance(300)
        self.fail(f"{self.loop_row()}, {self.verified()}")

    def verified(self):
        steps = self.sql("SELECT seq FROM loop_units WHERE loop=1 AND role='verify' AND outcome='ok' ORDER BY seq")
        return [json.loads(harness.read_file(os.path.join(self.udir(1, s), "out.json")))["event"] for (s,) in steps]


if __name__ == "__main__":
    unittest.main()
