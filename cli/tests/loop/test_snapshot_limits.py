#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/snapshot.py: the limits of a loop, and what a stop at a limit wants, as data.
Run: python3 -I cli/tests/loop/test_snapshot_limits.py -v"""
import json
import os
import re
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.round import prompt

LISTED, OUT, MORE, OLD = "src/x.py", "more/it's a.txt", "more/b.txt", "tests/test_old.py"
FIXED, PROTECTED = "tests/test_fixed.py", "ci/x.yml"
ACCEPT = f"test -f {LISTED}"
BRIEF = f"ROLE: implement\nTASK: set x\nEDIT: none\nCREATE: {LISTED}\nACCEPT: {ACCEPT}"
TOTAL, BLOCKED, USD = "loop.max_total_rounds", "loop.max_rounds", "budget.loop_usd"
WANT_KEYS = {"limit", "unit", "wants", "claimed", "answer"}


def want(limit, unit, wants, claimed=False, answer="allow"):
    none = {"change": None, "change_command": None} if limit == "files" else {}
    return {"limit": limit, "unit": unit, "wants": wants, "claimed": claimed, "answer": answer, **none}


def claimed(path, answer):
    return want("files", "file", path, True, answer)


def asked(*paths, status="question"):
    return {"status": status, "summary": "s", "disputes": [], "questions": ["which way?"], "needs_files": list(paths)}


class SnapshotLimits(harness.Flow):
    def begin(self, *settings):
        for path in (OLD, PROTECTED):
            fakelib.write_text(os.path.join(self.repo, path), "old\n")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-qm", "more files")
        self.git(self.repo, "push", "-q", "origin", "main")
        self.sql("UPDATE tasks SET brief_text=?, accept=?", BRIEF, ACCEPT)
        self.wt = self.started("loop.protected_globs=ci/**", *settings)[1]
        self.frozen, self.seq = self.config(), 0

    def start(self, *args):
        self.ork("brief-check", "j", "1")
        return super().start(*args)

    def git(self, folder, *args):
        return harness.run("git", "-C", folder, *args)

    def config(self):
        return {key: row["value"] for key, row in json.loads(self.sql("SELECT config FROM loops")[0][0]).items()}

    def loop(self):
        [loop] = json.loads(self.ork("snapshot"))["loops"]
        one = json.loads(self.ork("snapshot", "L1"))
        for key in ("limits", "stop"):
            self.assertEqual(loop.get(key, "missing"), one.get(key, "missing"), f"{key} of all loops and of one loop differ")
        return loop

    def stop(self):
        stop = self.loop()["stop"]
        self.assertLessEqual({"reason", "detail", "questions", "about", "wants", "command"}, set(stop), "keys of stop")
        for row in stop["wants"]:
            self.assertEqual(set(row), WANT_KEYS | ({"change", "change_command"} if row["limit"] == "files" else set()), row)
        return stop

    def wants(self, stop, about, *rows):
        def key(row):
            return row["limit"], str(row["wants"])
        self.assertEqual((stop["about"], sorted(stop["wants"], key=key)), (about, sorted(rows, key=key)))

    def obey(self, stop, files=(), **raised):
        """Run the printed command: it allows the files and raises the limits, and nothing else."""
        self.assertIsNotNone(stop["command"], stop)
        words = shlex.split(stop["command"])
        self.assertEqual(words[:4], ["ork", "loop", "resume", "L1"], stop["command"])
        before = self.config()
        self.ork(*words[1:])
        changed = {key: float(value) for key, value in self.config().items() if before[key] != value}
        self.assertEqual(changed, raised, f"the limits that {stop['command']} changed")
        self.assertEqual(sorted(p for (p,) in self.sql("SELECT path FROM loop_allowed")), sorted(files), stop["command"])
        self.assertEqual(self.loop_row()[1], "running", stop["command"])

    def next_round(self):
        self.tick(post=False)
        opened = self.sql("SELECT role FROM loop_units WHERE outcome IS NULL")
        self.assertEqual((opened, self.loop_row()[1]), ([("green",)], "running"), f"no green round follows: {self.loop_row()}")

    def unit(self, kind, role, said, outcome="ok", **out):
        self.seq += 10
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, ended, outcome) VALUES(1,?,?,?,?,?,?,?,?)", self.seq,
                 kind, role, role, self.udir(1, self.seq), "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z", outcome)
        if said is not None:
            fakelib.write_text(os.path.join(self.udir(1, self.seq), "out.json"), json.dumps(harness.result(said, **out)))

    def park(self, reason, said=None, phase="green", last="green", rounds=2, blocked=0, usd=1.0, before=("green",),
             blockers=()):
        """L1 as it parks with reason after a unit of the role last, whose result is said, and after the step that follows a round."""
        self.sql("DELETE FROM loop_units WHERE seq>1")
        self.sql("DELETE FROM loop_allowed")
        ends = {"timeout-twice": "timeout", "budget-hit-twice": "budget-hit"}
        for role in (*before, last):
            step, outcome = role in ("verify", "land"), ends.get(reason, "ok") if role == last else "ok"
            self.unit("step" if step else "round", role, said if role == last else None, outcome)
            if not step and outcome == "ok":
                self.unit("step", "commit" if role == "green" else "collect", {}, event="pass")
        config = json.dumps({key: {"value": value, "level": "S"} for key, value in self.frozen.items()})
        self.sql("UPDATE loops SET state='parked', park_reason=?, phase=?, seq=?, total_rounds=?, blocked_rounds=?, usd=?, config=?,"
                 " open_blockers=?", reason, phase, self.seq, rounds, blocked, usd, config, json.dumps([{"id": i} for i in blockers]))

    def stopped(self, blocked, *files):
        """The stop of L1 after a real course that ended at its blocked rounds."""
        self.assertEqual(self.loop_row()[1:3], ("parked", "max-rounds"), self.rounds())
        stop = self.stop()
        self.wants(stop, "limit", want(BLOCKED, "rounds", blocked), *files)
        return stop

    def test_files_that_verify_refused(self):
        self.begin("loop.max_rounds=1")
        marked = {LISTED: "<<<<<<< a\nx = 3\n=======\nx = 4\n>>>>>>> b\n"}
        self.scenario("green", [dict(harness.green(1), sh=f"mkdir -p more; echo 1 > {shlex.quote(OUT)}; echo 1 > {PROTECTED}"),
                                {"out": harness.result(asked(OUT, MORE, status="blocked"))},
                                dict(harness.green(3), write=marked, sh=f"echo old > {PROTECTED}; echo 2 >> {OLD}"),
                                harness.green(4)])
        self.scenario("review", [{"hang": True}])
        self.drive()
        refused = want("files", "file", OUT)
        stop = self.stopped(2, refused, want("files", "file", PROTECTED, answer="never"))
        self.assertIsNone(stop["command"], "no answer opens a protected file")
        self.ork("loop", "resume", "L1", "--phase", "green")
        self.drive()
        self.obey(self.stopped(3, refused, claimed(MORE, "allow")), [OUT, MORE], **{BLOCKED: 3})
        self.drive()
        self.assertIn("conflict markers left in", self.rounds()[-1])
        self.obey(self.stopped(4, want("files", "file", OLD)), [OUT, MORE, OLD], **{BLOCKED: 4})
        self.drive(stop_at=self.sql("SELECT MAX(seq) FROM loop_units")[0][0] + 4)
        self.assertEqual(self.loop_row()[:2], ("review", "running"), self.rounds()[-1])

    def test_a_stop_and_the_command_that_ends_it(self):
        self.begin()
        self.scenario("green", [{"hang": True}] * 9)
        total, blocked = want(TOTAL, "rounds", 13), want(BLOCKED, "rounds", 4)
        for name, how, rows, files, raised in (
                ("blocked rounds after a red check", dict(reason="max-rounds", phase="verify", last="verify", blocked=3), [blocked], [],
                 {BLOCKED: 4}),
                ("a judge, all used up", dict(reason="max-rounds", phase="judge", last="judge", blocked=3, rounds=12, usd=20.4,
                                              blockers=["F1"]), [blocked, total], [], {BLOCKED: 4, TOTAL: 13}),
                ("a claim, all used up", dict(reason="question", said=asked(OUT), blocked=3, rounds=12, usd=20.4),
                 [claimed(OUT, "allow"), blocked, total], [OUT], {BLOCKED: 4, TOTAL: 13}),
                ("money", dict(reason="loop-usd", usd=20.4), [], [], {}),
                ("rounds and money", dict(reason="max-total-rounds", rounds=12, blocked=1, usd=20.4), [total], [], {TOTAL: 13})):
            with self.subTest(name):
                self.park(**how)
                stop = self.stop()
                if "usd" in how:
                    [amount] = [row["wants"] for row in stop["wants"] if row["limit"] == USD] or [0]
                    self.assertTrue(20.4 < amount <= 25.4, f"one more round of at most 5 USD after 20.4: {stop}")
                    rows, raised = [*rows, want(USD, "usd", amount)], {**raised, USD: amount}
                self.wants(stop, "limit", *rows)
                self.obey(stop, files, **raised)
                self.next_round()

        self.sql("INSERT INTO issue_runs(job, n, repo, number, text, hash) VALUES('j', 1, 'r', 7, 't', 'h')")
        self.park("max-challenges", phase="challenge", last="challenge", before=("challenge", "challenge"), blockers=["F1"])
        self.assertIn({"limit": "challenges", "unit": "rounds", "used": 3, "allowed": 3}, self.loop()["limits"])
        stop = self.stop()
        self.wants(stop, "limit", want("challenges", "rounds", 4))
        self.obey(stop)
        self.assertEqual(self.loop_row()[0], "brief", stop["command"])

    def test_a_stop_without_a_command(self):
        self.begin()
        fakelib.write_text(os.path.join(self.wt, FIXED), "fixed\n")
        self.git(self.wt, "add", "-A")
        self.git(self.wt, "commit", "-qm", "brief")
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'brief')", self.git(self.wt, "rev-parse", "HEAD"))
        for name, how, about, rows in (
                ("red check", dict(reason="failed-ci", phase="land", last="land"), "other", []),
                ("question of design", dict(reason="question", said=asked()), "other", []),
                ("prose alone", dict(reason="question", said={"status": "question", "questions": ["which way?"]}), "unknown", []),
                ("protected", dict(reason="question", said=asked(PROTECTED)), "limit", [claimed(PROTECTED, "never")]),
                ("fixed", dict(reason="question", said=asked(FIXED, OUT)), "limit", [claimed(FIXED, "never"), claimed(OUT, "allow")]),
                ("listed already", dict(reason="question", said=asked(LISTED)), "unknown", [claimed(LISTED, "already")]),
                ("time of a round", dict(reason="timeout-twice"), "limit", [want("loop.round_timeout_min", "minutes", None, answer="unknown")]),
                ("time of a step", dict(reason="timeout-twice", last="verify", phase="verify"), "limit",
                 [want("loop.step_timeout_min", "minutes", None, answer="unknown")]),
                ("money of a round", dict(reason="budget-hit-twice"), "limit", [want("budget.round_usd", "usd", None, answer="never")]),
                ("no worktree", dict(reason="question", said=asked(OUT)), "unknown", [claimed(OUT, "unknown")])):
            with self.subTest(name):
                if name == "no worktree":
                    os.rename(self.wt, self.wt + "-gone")
                self.park(**how)
                stop = self.stop()
                self.wants(stop, about, *rows)
                self.assertIsNone(stop["command"], stop)
                self.assertEqual((stop["reason"], stop["questions"]),
                                 (how["reason"], ["which way?"] if how["reason"] == "question" else []))

    def test_the_limits_of_a_loop(self):
        self.begin()
        for outcome in ("ok", "failed"):
            self.unit("step", "sync", None, outcome)
        self.sql("UPDATE loops SET state='waiting:merge', total_rounds=7, blocked_rounds=2, usd=3.5")
        want_rows = {TOTAL: ("rounds", 7, 12), BLOCKED: ("rounds", 2, 3), "loop.max_syncs": ("syncs", 1, 2), USD: ("usd", 3.5, 20)}
        for cap, allowed in (("20", 20), ("none", None), ("unset", None)):
            config = json.dumps({key: {"value": value, "level": "S"} for key, value in {**self.frozen, USD: cap}.items()})
            self.sql("UPDATE loops SET config=?", config)
            rows = self.loop()["limits"]
            for row in rows:
                self.assertEqual(set(row), {"limit", "unit", "used", "allowed"}, row)
            found = {row["limit"]: (row["unit"], row["used"], row["allowed"]) for row in rows}
            self.assertEqual(found, {**want_rows, USD: ("usd", 3.5, allowed)}, f"budget.loop_usd {cap}")
        self.sql("UPDATE loops SET config='{', state='parked', park_reason='loop-error'")
        loop = self.loop()
        self.assertEqual((loop["limits"], loop["stop"]["command"]), (None, None), "a config that cannot be read")

    def test_a_round_can_name_the_files_and_the_docs_name_the_keys(self):
        contract = {"status": "question", "questions": ["which way?"], "criteria": [], "deps": [], "needs_files": [OUT]}
        for role, result in (("green", asked(OUT)), ("green", asked(OUT, status="blocked")), ("contract", contract)):
            self.assertEqual(prompt.validate_result(role, result, {"tdd": False, "open_blockers": []}), [], role)
        roles = "\n" + harness.read_file(os.path.join(harness.ROOT, "cli", "references", "loop-roles.md"))
        for role in ("green", "contract"):
            self.assertIn("needs_files", roles.partition(f"\n## {role}\n")[2].partition("\n## ")[0], f"the rules of {role}")
        docs = harness.read_file(os.path.join(harness.ROOT, "docs", "cli.md")).partition("\n## For programs\n")[2].partition("\n## ")[0]
        named = {word for span in re.findall(r"`([^`\n]+)`", docs) for word in re.findall(r"\w+", span)}
        self.assertEqual({"used", "allowed", "about", "command", *WANT_KEYS} - named, set(), "docs/cli.md, For programs, does not name these keys")


if __name__ == "__main__":
    unittest.main()
