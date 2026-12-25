#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/stops.py: a loop of an older ork, a stop after a judge and a stop after a memory kill.
Run: python3 -I cli/tests/loop/test_snapshot_limits_cases.py -v"""
import json
import os
import shlex
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib

LISTED, OUT, PROTECTED = "src/x.py", "more/a.txt", "ci/x.yml"
BRIEF = f"ROLE: implement\nTASK: set x\nEDIT: none\nCREATE: {LISTED}\nACCEPT: test -f {LISTED}"
BLOCKED = "loop.max_rounds"


def files(*rows):
    made = ({"limit": "files", "unit": "file", "wants": p, "claimed": claimed, "answer": answer, "change": None, "change_command": None} for p, claimed, answer in rows)
    return sorted(made, key=lambda row: row["wants"])


class SnapshotLimitCases(harness.Flow):
    def begin(self, *settings):
        fakelib.write_text(os.path.join(self.repo, PROTECTED), "old\n")
        for args in (("add", "-A"), ("commit", "-qm", "more files"), ("push", "-q", "origin", "main")):
            harness.run("git", "-C", self.repo, *args)
        self.sql("UPDATE tasks SET brief_text=?, accept=?", BRIEF, f"test -f {LISTED}")
        self.started("loop.protected_globs=ci/**", *settings)

    def start(self, *args):
        self.ork("brief-check", "j", "1")
        return super().start(*args)

    def config(self):
        return {key: row["value"] for key, row in json.loads(self.sql("SELECT config FROM loops")[0][0]).items()}

    def loop(self):
        return json.loads(self.ork("snapshot", "L1"))

    def unit(self, kind, role, said=None, outcome="ok"):
        seq = self.sql("SELECT MAX(seq) FROM loop_units")[0][0] + 1
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, ended, outcome) VALUES(1,?,?,?,?,?,?,?,?)", seq, kind,
                 role, role, self.udir(1, seq), "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z", outcome)
        os.makedirs(self.udir(1, seq), exist_ok=True)
        if said is not None:
            fakelib.write_text(os.path.join(self.udir(1, seq), "out.json"), json.dumps(harness.result(said)))
        return self.udir(1, seq)

    def park(self, reason, phase):
        self.sql("UPDATE loops SET state='parked', park_reason=?, phase=?, seq=(SELECT MAX(seq) FROM loop_units), open_blockers=?",
                 reason, phase, json.dumps([{"id": "F1"}] if phase == "judge" else []))

    def judged(self):
        self.unit("round", "judge", {})
        self.unit("step", "collect")
        self.park("max-rounds", "judge")

    def test_an_older_loop_has_the_defaults_as_limits(self):
        self.begin()
        config = json.loads(self.sql("SELECT config FROM loops")[0][0])
        for key in ("loop.max_syncs", BLOCKED, "loop.max_total_rounds", "budget.loop_usd"):
            config.pop(key, None)
        self.sql("UPDATE loops SET config=?", json.dumps(config))
        self.assertEqual({row["limit"]: row["allowed"] for row in self.loop()["limits"]},
                         {"loop.max_syncs": 2, BLOCKED: 3, "loop.max_total_rounds": 12, "budget.loop_usd": 20})

    def follow(self, rows):
        """The stop of L1 has the file rows and the row of the blocked rounds, and its command does exactly that."""
        stop = self.loop()["stop"]
        rounds = [row for row in stop["wants"] if row["limit"] != "files"]
        self.assertEqual((stop["about"], [row["limit"] for row in rounds]), ("limit", [BLOCKED]), stop)
        self.assertEqual(sorted((row for row in stop["wants"] if row["limit"] == "files"), key=lambda row: row["wants"]), rows)
        if any(row["answer"] == "never" for row in rows):
            self.assertIsNone(stop["command"])
            return
        before = self.config()
        self.ork(*shlex.split(stop["command"])[1:])
        self.assertEqual({key: value for key, value in self.config().items() if before[key] != value},
                         {BLOCKED: str(rounds[0]["wants"])}, stop["command"])
        self.assertEqual(sorted(p for (p,) in self.sql("SELECT path FROM loop_allowed")), [row["wants"] for row in rows])
        self.tick(post=False)
        self.assertEqual(self.sql("SELECT role FROM loop_units WHERE outcome IS NULL"), [("green",)], self.loop_row())

    def blocked_green(self, *paths):
        self.begin()
        self.scenario("green", [{"hang": True}])
        self.unit("round", "green", {"status": "blocked", "summary": "s", "disputes": [], "needs_files": list(paths)})
        self.unit("step", "commit")
        self.sql("UPDATE loops SET blocked_rounds=3, total_rounds=4")
        self.judged()

    def refused(self, *paths):
        self.begin("loop.max_rounds=1")
        writes = "; ".join(f"mkdir -p $(dirname {p}); echo 1 > {p}" for p in paths)
        self.scenario("green", [dict(harness.green(1), sh=writes), {"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[1:3], ("parked", "max-rounds"), self.rounds())
        self.judged()

    def test_a_judge_after_a_blocked_green(self):
        self.blocked_green(OUT)
        self.follow(files((OUT, True, "allow")))

    def test_a_judge_after_a_blocked_green_that_names_a_protected_file(self):
        self.blocked_green(OUT, PROTECTED)
        self.follow(files((OUT, True, "allow"), (PROTECTED, True, "never")))

    def test_a_judge_after_a_verify_that_refused(self):
        self.refused(OUT)
        self.follow(files((OUT, False, "allow")))

    def test_a_judge_after_a_verify_that_refused_a_protected_file(self):
        self.refused(OUT, PROTECTED)
        self.follow(files((OUT, False, "allow"), (PROTECTED, False, "never")))

    def test_a_judge_after_a_review_names_no_file(self):
        self.blocked_green(OUT)
        self.unit("round", "review", {})
        self.unit("step", "collect")
        self.judged()
        self.assertEqual([row["limit"] for row in self.loop()["stop"]["wants"]], [BLOCKED])

    def test_a_memory_kill(self):
        self.begin()
        own, other = "1024\noom 1\noom_kill 1\n", "1024\noom 0\noom_kill 1\n"
        none = "1024\noom 0\noom_kill 0\n"
        row = [{"limit": "loop.unit_memory_max", "unit": "bytes", "wants": None, "claimed": False, "answer": "unknown"}]
        for name, kind, records, about, wants in (
                ("own limit of a round", "round", {"memory": own}, "limit", row),
                ("own limit of a step", "step", {"memory": own}, "limit", row),
                ("own limit of a command", "step", {"memory": none, "c2/memory": own, "c2/rc": "137\n"}, "limit", row),
                ("not at its own limit", "round", {"memory": other}, "unknown", []),
                ("whole unit ended", "round", {"memory": "oom-kill\n"}, "unknown", []),
                ("no kill", "round", {"memory": none}, "other", [])):
            with self.subTest(name):
                self.sql("DELETE FROM loop_units WHERE seq>1")
                shutil.rmtree(self.udir(1, 2), ignore_errors=True)
                d = self.unit(kind, "green" if kind == "round" else "verify", outcome="failed")
                for path, text in records.items():
                    fakelib.write_text(os.path.join(d, path), text)
                self.park("failed-twice", "green" if kind == "round" else "verify")
                loop = self.loop()
                stop = loop["stop"]
                self.assertEqual((stop["about"], stop["wants"], stop["command"], stop["detail"]), (about, wants, None, ""))
                self.assertNotIn("loop.unit_memory_max", [r["limit"] for r in loop["limits"]])


if __name__ == "__main__":
    unittest.main()
