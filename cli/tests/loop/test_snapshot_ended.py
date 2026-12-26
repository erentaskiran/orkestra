#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/snapshot.py: which tests fail, why a loop ended and where the findings of its reviews stand.
Run: python3 -I cli/tests/loop/test_snapshot_ended.py -v"""
import glob
import json
import os
import re
import shlex
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.loop import timeline
from orkloop.loop.store import epoch

KEYS = ("failing", "failing_more", "ended_why", "findings")
ROW = {"round", "at", "text", "file", "line", "repaired"}
NAMES = [f"tests/test_long_name_of_a_module.py::test_{'some_case_' * 5}{i:02}" for i in range(53)]
HEX = "0123456789abcdef" * 2
MARKED = "<<<<<<< a\nx = 3\n=======\nx = 4\n>>>>>>> b\n"
SAID = "zebra words of an agent"
UNIT = "INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, ended, outcome) VALUES(?,?,?,?,?,?,?,?,'ok')"
AT = ("2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z")


class Course:
    """What the test classes share: a course that stops at a round, and the new keys of its loop."""

    def reach(self, role=None, nth=1):
        """Tick, a minute each, until the round number nth of role is open, or without role until no unit is."""
        for _ in range(80):
            units = self.sql("SELECT seq, role, outcome FROM loop_units WHERE loop=1 ORDER BY seq")
            seq, last, outcome = units[-1]
            if role and outcome is None and last == role and sum(u[1] == role for u in units) == nth:
                return
            if outcome is None:
                self.wait_rc(1, seq)
            self.advance(60)
            self.tick(post=False)
            if not self.sql("SELECT 1 FROM loop_units WHERE loop=1 AND outcome IS NULL"):
                errors = self.sql("SELECT kind, detail FROM events WHERE kind IN ('parked', 'invalid-result')")
                self.assertIsNone(role, f"no {role} round {nth}: {self.loop_row()}, {errors}")
                return
        self.fail(f"no {role} round {nth}")

    def loop(self, lid=1):
        out = json.loads(self.ork("snapshot", "--days", "3650"))
        [loop] = [x for x in out["loops"] + out["recent"] if x["id"] == lid]
        one = json.loads(self.ork("snapshot", f"L{lid}"))
        self.assertEqual({k: loop.get(k, "missing") for k in KEYS}, {k: one.get(k, "missing") for k in KEYS})
        self.assertLessEqual(set(KEYS), set(loop), "keys of a loop")
        self.ends = {u["seq"]: u["ended"] for u in one["units"]}
        return loop

    def failing(self, want, more=0):
        loop = self.loop()
        self.assertEqual((loop["failing"], loop["failing_more"] or 0), (want, more), self.rounds()[-1:])


class SnapshotEnded(Course, harness.Flow):
    def printed(self, text, code=1):
        return dict(harness.green(1), write={"src/out": text, "src/code": f"{code}\n"})

    def why(self, *numbers, lid=1):
        why = self.loop(lid)["ended_why"]
        self.assertIsInstance(why, str)
        self.assertRegex(why, r"\A[^\n]{1,199}\.\Z")
        self.assertEqual({str(n) for n in numbers} - set(re.findall(r"\d+", why)), set(), f"numbers that are not in {why!r}")
        return why

    def park(self, reason, usd=1.0, total=5):
        self.sql("UPDATE loops SET state='parked', park_reason=?, usd=?, total_rounds=? WHERE id=1", reason, usd, total)
        self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('2026-01-01 00:00', 'j', 'L1', 'parked', ?)", f"{reason}: {SAID}")

    def test_failing_tests_and_why_a_loop_ended(self):
        self.sql("UPDATE tasks SET accept='cat src/out; exit $(cat src/code)'")
        self.ork("plan-set", "j", "--suite", "test ! -e src/more")
        self.started("loop.max_rounds=4", "loop.max_total_rounds=13", "budget.loop_usd=28")
        seven = "".join(f"FAILED {name} - boom\n" for name in NAMES[:7])
        self.scenario("green", [self.printed("".join(f"FAILED {name} - boom\n" for name in [*NAMES, NAMES[0]])),
                                dict(harness.green(2), write={"src/x.py": MARKED}),
                                dict(self.printed(seven), sh="rm src/x.py; touch src/more"), dict(self.printed(seven), sh="rm src/more")])
        self.reach("green", 2)
        for path in glob.glob(os.path.join(self.state_dir, "loops", "L1", "u*", "c[0-9]*")):
            shutil.rmtree(path)
        loop = self.loop()
        self.assertEqual((len(set(loop["failing"] or ())), loop["failing_more"]), (50, 3), "53 tests failed")
        self.assertEqual(set(loop["failing"]) - set(NAMES), set())
        self.assertIsNone(loop["ended_why"], "a loop that runs")
        self.reach("green", 3)
        self.failing(None)
        self.reach("green", 4)
        self.assertIsNone(self.loop()["failing"], "ACCEPT names its failing tests, but the SUITE fails too and names none")
        self.reach()
        self.assertEqual(self.loop_row()[1:3], ("parked", "max-rounds"))
        self.assertEqual(sorted(self.loop()["failing"] or ()), NAMES[:7])
        self.why(4, 7)

        seen = {}
        for reason in (*timeline.RED_PARKS, *timeline.OTHER_PARKS, "loop-error"):
            with self.subTest(reason):
                self.park(reason)
                why = self.why()
                self.assertNotIn(SAID, why)
                self.assertNotRegex(why, rf"\b(loop|budget)\.\w|{reason if '-' in reason else 'park_reason'}")
                self.assertNotIn(why, seen, f"{reason} has the sentence of {seen.get(why)}")
                seen[why] = reason
        self.park("max-total-rounds", total=13)
        self.why(13, 7)
        self.park("loop-usd", usd=28)
        self.why(28, 7)

        seq = self.sql("SELECT MAX(seq) FROM loop_units")[0][0]
        for n, kind, role in ((1, "round", "green"), (2, "step", "commit")):
            self.sql(UNIT, 1, seq + n, kind, role, "green", self.udir(1, seq + n), *AT)
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) SELECT 1, id, ?, 'green' FROM loop_units WHERE seq=?", "c" * 40, seq + 1)
        self.failing(None)
        self.assertNotRegex(self.why(28), r"\btests?\b.*\bfail", "nobody has tested this commit")
        self.ork("loop", "cancel", "L1")
        self.assertRegex(self.why(), "(?i)cancel")

    def test_a_loop_of_an_older_ork(self):
        for lid, state in ((1, "cancelled"), (2, "running")):
            self.sql("INSERT INTO loops(id, job, n, phase, state, config, created, updated) VALUES(?,'j',1,'green',?,'{',?,?)", lid, state,
                     "2026-01-01 00:00", "2026-01-01 00:01")
        self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('2026-01-01 00:01', 'j', 'L1', 'cancelled', 'was green/running')")
        for seq, kind, role in ((1, "step", "verify"), (2, "round", "review")):
            self.sql(UNIT, 1, seq, kind, role, role, self.udir(1, seq), *AT)
        why = self.why()
        self.assertRegex(why, "(?i)cancel")
        self.assertNotIn(" by ", why, "nobody has recorded who cancelled it")
        old, new = self.loop(1), self.loop(2)
        self.assertEqual((old["failing"], old["findings"]), (None, None), "what its verify and its review said is gone")
        self.assertEqual((new["failing"], new["findings"], new["ended_why"]), (None, [], None), "nothing has run")

    def rows(self, review):
        """The findings of the loop, newest first, and those of the review round number review."""
        found = self.loop()["findings"]
        for row in found:
            self.assertEqual(set(row), ROW, row)
            self.assertEqual(row["at"], self.ends.get(row["round"]), f"at is the end of round {row['round']}")
        self.assertEqual([r["round"] for r in found], sorted((r["round"] for r in found), reverse=True), "newest first")
        seq = self.ended("review")[review - 1][0]
        return found, [r for r in found if r["round"] == seq]

    def ended(self, role):
        return [(seq, epoch(end)) for seq, end in self.sql("SELECT seq, ended FROM loop_units WHERE loop=1 AND role=? AND outcome='ok'"
                                                           " ORDER BY seq", role)]

    def test_findings(self):
        self.sql(UNIT, 99, 1, "round", "green", "green", "other", *AT)
        self.sql("UPDATE tasks SET accept='test -f src/x.py'")
        self.started("loop.max_rounds=9", "loop.max_total_rounds=10")
        outside, hexed = os.path.join(self.d, "outside"), f"src/{HEX}.py"
        fakelib.write_text(outside, "1\n2\n3\n4\n5\n")
        places = {"in the change": ("src/x.py", 3), "behind the end": ("src/x.py", 4), "line zero": ("src/x.py", 0),
                  "not in the change": ("src/m.txt", 1), "deleted": ("a.txt", 1), "a link": ("src/link.py", 3),
                  "line null": ("src/x.py", None), "line as text": ("src/x.py", "3"), "file null": (None, 1),
                  "two files": (["src/x.py", "src/m.txt"], 1), f"secret {HEX}": (hexed, 1)}
        said = [dict(harness.finding(f"F{i}"), text=text, file=file, line=line) for i, (text, (file, line)) in enumerate(places.items())]
        said += [dict(harness.finding("F20"), text="file alone", file="src/x.py"),
                 dict(harness.finding("F22", path="src/x.py", line=1, quote="not there"), text="dismissed", file="src/x.py", line=1),
                 dict(harness.finding("F23", blocks=False), text="follow-up", file="src/x.py", line=1)]
        self.scenario("green", [
            dict(harness.green(1), write={"src/x.py": "x = 1\ny = 2\nz = 3\n", hexed: "h = 1\n"},
                 sh=f"rm a.txt; ln -s {shlex.quote(outside)} src/link.py"), *map(harness.green, (2, 3, 4))])
        self.scenario("review", [
            harness.review("block", *said), harness.review("block", dict(said[0], line=1)),
            harness.review("block", harness.finding("G1", cmd="cat src/x.py", expect="not there")),
            harness.review("block", *(harness.finding(f"H{i}") for i in range(22))), harness.review("pass")])
        unmet = dict(harness.FLOW_MET, request_met="not met", per_criterion=[
            {"id": k, "result": "not met", "evidence": "e"} for k in ("K1", "K2")])
        self.scenario("acceptance", [{"out": harness.result(x)} for x in (unmet, harness.FLOW_MET)])
        self.scenario("distill", [{"out": harness.result(harness.DISTILL)}])

        self.reach("green", 2)
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='invalid-result'"), [], "a place never makes a result invalid")
        found, first = self.rows(1)
        nowhere = {text: (None, None) for text in (*places, "file alone")}
        del nowhere[f"secret {HEX}"]
        self.assertEqual({r["text"]: (r["file"], r["line"]) for r in first},
                         {**nowhere, "in the change": ("src/x.py", 3), "secret [redacted]": ("src/[redacted].py", 1)})
        self.assertEqual({r["repaired"] for r in found}, {None}, "no later review")

        self.reach("green", 3)
        found, second = self.rows(2)
        self.assertEqual([(r["text"], r["file"], r["line"], r["repaired"]) for r in second], [("in the change", "src/x.py", 1, None)])
        self.assertEqual([(r["file"], r["line"], r["repaired"]) for r in found[1:] if r["text"] == "in the change"],
                         [("src/x.py", 3, None)], "the review before: its line is that of its commit, and the finding still stands")

        self.reach("green", 4)
        found, third = self.rows(3)
        self.assertEqual((len(found), third), (len(first) + 1, []), "the output of the only command proof refutes the third review")
        for kept, nth in ((False, 1), (True, 2)):
            self.assertLessEqual({r["repaired"] for r in found if (r["text"] == "in the change") == kept},
                                 {self.ended("green")[nth][1], self.ended("review")[nth][1]},
                                 f"review {nth + 1} is the first that no longer holds them: the end of its work round, or its own")

        self.reach()
        self.assertEqual(self.loop_row()[1:3], ("parked", "max-total-rounds"))
        found, fourth = self.rows(4)
        self.assertEqual((len(found), len(fourth), {r["repaired"] for r in found}), (20, 20, {None}), "the newest 20 of 35")
        self.ork("loop", "resume", "L1", "--phase", "review", "--add-rounds", "9")
        self.reach()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.failing([])
        self.assertIsNone(self.loop()["ended_why"], "a loop that has merged")
        found, fourth = self.rows(4)
        self.assertEqual(len(fourth), 20, found)
        self.assertEqual({r["repaired"] for r in found}, {self.ended("review")[4][1]},
                         "no round has worked between the two reviews, so only the later one can end the findings of the older")

    def test_the_rules_and_the_docs_name_the_keys(self):
        roles = harness.read_file(os.path.join(harness.ROOT, "cli", "references", "loop-roles.md"))
        docs = harness.read_file(os.path.join(harness.ROOT, "docs", "cli.md"))
        for text, head, keys, old in ((roles, "review", {"file", "line"}, ("file scope", "path, line, quote")),
                                      (docs, "For programs", {*KEYS, *ROW}, ())):
            with self.subTest(head):
                part = ("\n" + text).partition(f"\n## {head}\n")[2].partition("\n## ")[0]
                spans = [span for span in re.findall(r"`([^`\n]+)`", part) if not any(x in span for x in old)]
                named = {word for span in spans for word in re.findall(r"\w+", span)}
                self.assertEqual(keys - named, set(), f"{head} does not name these keys, beside {old}")


class SnapshotJunit(Course, harness.Tdd):
    def test_the_base_and_the_hidden_tests(self):
        fakelib.write_text(os.path.join(self.repo, "tests", "test_old.py"), "def test_old():\n    assert False\n")
        for args in (("add", "-A"), ("commit", "-qm", "old"), ("push", "-q", "origin", "main")):
            harness.run("git", "-C", self.repo, *args)
        self.begin()
        self.scenario("red", [self.red()])
        self.scenario("green", [harness.tdd_green(harness.CALC.replace("+", "-")), harness.tdd_green(harness.CALC.replace("*", "-")),
                                harness.tdd_green()])
        self.scenario("review", [{"hang": True}])
        self.reach("green", 2)
        self.failing(["tests.test_k1.test_add"])
        self.reach("green", 3)
        self.assertIn(self.loop()["failing"], (None, [harness.I]), "a hidden test fails")
        self.reach("review")
        self.failing([])


class SnapshotTrial(Course, harness.SyncBase):
    rounds = harness.Flow.rounds

    def test_a_suite_that_fails_on_the_newest_base(self):
        said = os.path.join(self.d, "said")
        self.ork("plan-set", "j", "--suite", f"test ! -f src/land.txt || {{ cat {shlex.quote(said)}; exit 1; }}")
        self.record(self.approved("src/land.txt", "l\n", "loop.max_syncs=0")[2])
        a, b = "test_a (m.C.test_a)", "test_b (m.C.test_b)"
        x, y = "tests/test_x.py::test_x", "tests/test_x.py::test_y"
        for what, old, text, *wanted in (
                ("names all", [], f"FAILED {NAMES[0]} - boom\n", [NAMES[0]]),
                ("parts of a test", [], f"FAIL: {a} (i=1)\nFAIL: {a} (i=2)\nFAIL: {b} [two words]\nFAILED (failures=3)\n", None, [a, b]),
                ("errors", [], f"FAILED {x} - boom\nERROR {y} - boom\nERROR tests/test_z.py - boom\n", None, [x, y, "tests/test_z.py"]),
                ("red on the base", ["tests.test_x.test_x"], f"FAILED {x} - boom\n", None)):
            with self.subTest(what):
                fakelib.write_text(said, text)
                self.sql("INSERT OR REPLACE INTO baseline VALUES(1, ?, ?, ?, ?)", "0" * 40, json.dumps(old), json.dumps(old), len(old))
                if what != "names all":
                    self.ork("loop", "resume", "L1", "--phase", "land")
                self.reach()
                self.assertEqual(self.loop_row()[:3], ("land", "parked", "red-suite"))
                self.assertIn(self.loop()["failing"], wanted, text)


if __name__ == "__main__":
    unittest.main()
