#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/tick.py: four reliability promises through the commands and ticks a user runs.
Run: python3 -I tests/loop/test_tick_reliability.py -v"""
import fcntl
import json
import os
import shlex
import sqlite3
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import phase, store


class TakenOut:
    """`ork land` by hand while the commit the attempt stands on is gone from the base."""

    def test_land_refuses_it_until_the_commit_is_back(self):
        old = harness.run("git", "-C", self.repo, "rev-parse", "main")
        secret = self.work(self.repo, "src/secret.txt")
        self.put_main(secret)
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.put_main(old)
        said = self.ork("land", aid, code=3)
        self.assertIn(f" does not hold {secret[:12]}, on which {aid} stands", said)
        self.assertEqual(self.base(), old)
        self.assertEqual(json.loads(self.ork("attempt-show", aid))["state"], "approved")
        self.assert_no_pull_request()
        self.put_main(secret)
        self.assertIn(f"MERGED {aid}", self.ork("land", aid))
        self.assertNotEqual(self.base(), secret)
        self.assertEqual(json.loads(self.ork("attempt-show", aid))["state"], "merged")


class TakenOutByHand(TakenOut, harness.Base):
    landing = "local"

    def put_main(self, sha):
        harness.run("git", "-C", self.repo, "reset", "-q", "--hard", sha)

    def base(self):
        return harness.run("git", "-C", self.repo, "rev-parse", "main")

    def assert_no_pull_request(self):
        self.assertEqual(self.remote_branches(), "")


class TakenOutByHandGitea(TakenOut, harness.GiteaBase):
    def put_main(self, sha):
        harness.run("git", "-C", self.repo, "push", "-qf", "origin", f"{sha}:refs/heads/main")

    def base(self):
        return harness.run("git", "--git-dir", self.origin, "rev-parse", "main")

    def assert_no_pull_request(self):
        self.assertEqual((self.gitea.prs, self.remote_branches()), ({}, ""))


class CheckEachHour(harness.CheckRounds):
    def state_path(self, name="runner-check.json"):
        return os.path.join(self.env["ORK_STATE"], name)

    def age(self, seconds):
        t = time.time() - seconds
        os.utime(self.state_path(), (t, t))

    def verdict(self):
        return json.loads(harness.read_file(self.state_path()))

    def failures(self):
        return self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'")[0][0]

    def free(self):
        with open(self.state_path("runner-check.lock"), "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

    def ended(self, cond, what):
        self.until(cond, what)
        self.until(self.free, "the check lets its lock go")

    def units(self):
        return self.sql("SELECT seq, kind, role FROM loop_units WHERE loop=1")

    def test_a_failed_check_runs_again_each_hour_and_holds_the_loop(self):
        self.check(1)
        self.assertEqual(self.failures(), 1)
        self.start(1, "start")
        self.assertNotIn("runs detached", self.tick())
        self.assertEqual(self.units(), [])
        self.age(3500)
        self.assertNotIn("runs detached", self.tick())
        self.assertEqual(self.units(), [])
        self.age(3600)
        self.assertIn("runs detached", self.tick())
        self.ended(lambda: self.failures() == 2, "the hourly check fails")
        self.assertNotIn("runs detached", self.tick())
        self.assertEqual(self.units(), [])
        self.sealed()
        self.age(3600)
        self.assertIn("runs detached", self.tick())
        self.ended(lambda: self.verdict()["ok"], "the hourly check passes")
        self.assertEqual((self.failures(), self.units()), (2, []))
        self.tick()
        self.assertEqual(self.units(), [(1, "step", "start")])
        self.wait_rc(1, 1)


class SystemdBack(harness.Rounds):
    def resumes(self):
        return self.sql("SELECT COUNT(*) FROM events WHERE kind='auto-resumed'")[0][0]

    def test_a_loop_parked_by_failing_starts_resumes_by_itself(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"out": harness.result({"status": "done", "summary": "s", "disputes": []})}])
        double = self.env["ORK_SYSTEMD_RUN"]
        self.env["ORK_SYSTEMD_RUN"] = "/bin/false"
        for _ in range(10):
            self.tick()
            if self.loop_row()[1] == "parked":
                break
            self.advance(16)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        [(ended,)] = self.sql("SELECT ended FROM loop_units WHERE loop=1 AND seq=2")
        lost = store.loop_epoch(ended)
        for after in (600, 2400, 9000, 20000, 6 * 3600, 6 * 3600 + 16):
            self.set_clock(lost + after)
            self.tick()
            self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"), after)
        self.assertEqual(self.resumes(), 0)
        self.env["ORK_SYSTEMD_RUN"] = double
        for _ in range(5):
            self.advance(1800)
            self.tick()
            if self.resumes():
                break
            for (seq,) in self.sql("SELECT seq FROM loop_units WHERE loop IS NULL AND outcome IS NULL"):
                self.wait_rc(0, seq)
        self.assertEqual(self.resumes(), 1)
        self.round(1, 3)
        self.assertEqual(self.sql("SELECT phase, outcome FROM loop_units WHERE loop=1 AND seq=3"), [("green", "ok")])
        self.assertEqual(self.resumes(), 1)


class EveryParkIsTold(harness.Land):
    def test_every_park_reason_reaches_notify_cmd_with_its_detail(self):
        log = os.path.join(self.d, "notify.log")
        self.sql("INSERT INTO config VALUES('notify.cmd',?,'sim')",
                 f'echo "$ORK_NOTIFY_REASON" >> {shlex.quote(log)}')
        self.start(1)
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)

        def exhausted(row, at):
            return dict(row, phase=at, state="running", tdd=False, reached=None, blocked_rounds=99, syncs=99,
                        challenges=99, judged_at_max=1, open_blockers=[{"id": "F1"}])

        def parked(at):
            self.sql("UPDATE loops SET phase=?, state='running', park_reason=NULL", at)
            return c.execute("SELECT * FROM loops").fetchone()

        tables = [*phase.PHASE_EDGES.values(), phase.BLOCKED_EDGES]
        reasons = {t[5:] for edges in tables for _, t in edges if t.startswith("park:")}
        reasons |= set(phase.LOOP_PARK_ANYWHERE)
        cases = {reason: ("green", reason) for reason in phase.LOOP_PARK_ANYWHERE}
        row = c.execute("SELECT * FROM loops").fetchone()
        for at, event in phase.PHASE_EDGES:
            new = phase.loop_transition(exhausted(row, at), event, {})
            if new["state"] == "parked":
                cases[new["park_reason"]] = (at, event)
        self.assertEqual(set(cases), reasons)
        self.assertIn("max-rounds", cases)

        for reason, (at, event) in cases.items():
            row = parked(at)
            new = phase.loop_transition(exhausted(row, at), event, {})
            store.loop_apply(c, row, new, f"cause-of-{reason}-end")
            c.commit()
        parked("green")
        store.loop_park(c, row["id"], "loop-error", "Traceback\ncause-of-loop-error-end")
        c.commit()
        self.posts()

        said = harness.read_file(log).splitlines()
        for reason in [*cases, "loop-error"]:
            with self.subTest(reason=reason):
                [line] = [text for text in said if f"cause-of-{reason}-end" in text]
                self.assertIn(f": {reason}: cause-of-{reason}-end", line)


if __name__ == "__main__":
    unittest.main()
