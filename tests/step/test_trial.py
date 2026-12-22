#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/trial.py.
Run: python3 -I tests/step/test_trial.py -v"""
import json
import os
import shlex
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.loop import store


class Issue340TrialStep(harness.TrialSteps):
    def test_the_suite_runs_in_a_trial_step(self):
        aid, wt, head = self.approved()
        base = self.push_other("other.txt", "o\n")
        self.scenario("distill", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.steps(), [self.DUE, self.PASSED, ("land", "merged")])
        self.assertEqual(self.suites(), ["trial"])
        self.assertEqual(list(self.probe().items()), [("head", head), ("base", base), ("gates", None),
                                                      ("suite", "true"), ("setup", "")])
        self.assertEqual(self.parents(), [base, head])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_polls_run_no_trial_until_the_base_moves(self):
        self.gh(checks=self.CI)
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        since = self.waiting()[0]
        self.assertEqual(since, self.ended(2))
        for backoff in (10, 20):
            self.assertEqual(self.waiting(), (since, "merge", backoff))
            self.advance(backoff)
            self.drive()
        self.assertEqual(self.steps(), [self.DUE, self.PASSED] + [("land", "merge-pending")] * 3)
        base = self.push_other("other.txt", "o\n")
        self.pass_checks()
        self.advance(40)
        self.drive(10)
        self.assertEqual(self.steps()[5:], [self.DUE, self.PASSED, ("land", "merged")])
        self.assertEqual(self.suites(), ["trial", "trial"])
        self.assertEqual(self.probe()["base"], base)
        self.assertEqual(self.parents(), [base, head])

    def test_a_red_suite_parks_and_ends_the_wait(self):
        self.ork("plan-set", "j", "--suite", "echo boom; test ! -f src/land.txt")
        self.approved("src/land.txt", "l\n", "loop.max_syncs=0")
        self.drive()
        self.assertEqual(self.steps(), [self.DUE, ("trial", "land-suite-red")])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "red-suite"))
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertIsNone(self.sql("SELECT merge_probe FROM loops")[0][0])
        self.assertIn("boom", json.loads(harness.read_file(os.path.join(self.udir(1, 3), "out.json")))["detail"])

    def test_a_red_suite_syncs_and_ends_the_wait(self):
        self.ork("plan-set", "j", "--suite", "test ! -f src/land.txt")
        self.approved()
        self.drive(4)
        self.assertEqual(self.steps(), [self.DUE, ("trial", "land-suite-red"), ("sync", None)])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_a_conflict_syncs_and_ends_the_wait(self):
        self.approved("a.txt", "mine\n")
        self.push_other("a.txt", "theirs\n")
        self.scenario("green", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.steps(), [self.DUE, ("trial", "land-conflict"), ("sync", "sync-conflict")])
        self.assertEqual(self.suites(), [])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_a_setup_failure_parks_and_a_resume_starts_with_land(self):
        broken = os.path.join(self.d, "broken")
        self.ork("plan-set", "j", "--setup",
                 f"test ! -e {shlex.quote(broken)} || {{ echo Connection refused; exit 7; }}")
        self.approved()
        open(broken, "w").close()
        os.makedirs(os.path.join(self.state_dir, "pkgcache", "repo"))
        self.drive()
        self.assertEqual(self.steps(), [self.DUE, ("trial", "failed"), ("trial", "failed")])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertIn("\nConnection refused", self.sql("SELECT error FROM loop_units WHERE role='trial'")[0][0])
        os.remove(broken)
        self.ork("loop", "resume", "L1")
        self.advance(3600)
        self.scenario("distill", [{"hang": True}])
        self.drive(6)
        self.assertEqual(self.waiting()[0], self.ended(5))
        self.drive(8)
        self.assertEqual(self.steps()[3:], [self.DUE, self.PASSED, ("land", "merged")])

    def test_a_lost_trial_runs_again_on_the_same_clock(self):
        self.approved()
        self.ork("plan-set", "j", "--suite", f"test -e {shlex.quote(self.d)}/go || sleep 600")
        self.take_suite()
        self.drive(3)
        since = self.waiting()
        self.assertEqual(since, (self.ended(2), "merge", 10))
        self.active("ork-L1-u3-c2")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u3"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u3", {}).get("ActiveState") != "active",
                   "step scope ended")
        open(os.path.join(self.d, "go"), "w").close()
        self.advance(20)
        self.scenario("distill", [{"hang": True}])
        self.drive(4)
        self.assertEqual(self.waiting(), since)
        self.drive(6)
        self.assertEqual(self.steps(), [self.DUE, ("trial", "lost"), self.PASSED, ("land", "merged")])

    def test_a_trial_that_passed_before_runs_no_suite(self):
        aid, wt, head = self.approved()
        self.drive(2)
        self.ork("loop", "pause", "L1")
        self.wait_rc(1, 2)
        self.tick()
        base = harness.run("git", "--git-dir", self.origin, "rev-parse", "main")
        self.sql("UPDATE loops SET state='running', merge_probe=? WHERE id=1",
                 json.dumps({"head": head, "base": base, "gates": None, "suite": "true", "setup": ""}))
        self.scenario("distill", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.steps(), [self.DUE, self.PASSED, ("land", "merged")])
        self.assertEqual(self.suites(), [])

    def test_a_base_that_always_moves_keeps_one_clock_and_parks(self):
        self.approved()
        self.moving_suite()
        self.drive(3)
        since = self.ended(2)
        self.advance(60)
        self.drive(7)
        self.assertEqual(self.steps()[:5], [self.DUE, self.PASSED] * 2 + [self.DUE])
        self.assertEqual(self.waiting(), (since, "merge", 10))
        self.assertEqual(self.notifies(), [])
        self.wait_rc(1, 7)
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','86400','test')")
        self.set_clock(since + 3 * 3600)
        self.drive(9)
        self.assertEqual(self.notifies(), ["wait-long"])
        self.assertEqual(self.waiting()[0], since)
        self.wait_rc(1, 9)
        self.set_clock(since + 24 * 3600)
        self.drive(11)
        self.assertEqual(self.loop_row()[:2], ("land", "running"))
        self.wait_rc(1, 11)
        self.set_clock(since + 24 * 3600 + 1)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))
        self.assertEqual(self.notifies(), ["wait-long", "merge-wait-max"])
        self.assertEqual(self.waiting(), (None, None, None))
        n = len(self.units())
        self.sql("DELETE FROM config WHERE key='loop.tick_s'")
        self.ork("loop", "resume", "L1")
        self.drive(n + 2)
        self.assertEqual(self.steps()[n - 1], self.DUE)
        self.assertEqual(self.waiting(), (self.ended(n + 1), "merge", 10))
        self.assertEqual(self.loop_row()[:2], ("land", "running"))

    def test_the_limit_spares_a_running_trial(self):
        go = self.held_trial()
        self.sql("UPDATE loops SET wait_since='1970-01-10T13:00:00Z'")
        self.tick()
        self.assertEqual((self.loop_row()[:2], self.roles()[-1]), (("land", "running"), ("trial", None)))
        open(go, "w").close()
        self.wait_rc(1, 3)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))

    def test_a_new_time_limit_of_a_live_loop_keeps_the_clock(self):
        go = self.held_trial()
        since = self.waiting()
        self.assertEqual(since[1], "merge")
        self.ork("loop", "resume", "L1", "--set", "loop.step_timeout_min=90")
        self.assertEqual(self.waiting(), since)
        open(go, "w").close()

    def test_a_pull_request_merged_by_hand_gets_no_trial(self):
        self.gh(checks=self.CI)
        self.approved("a.txt", "mine\n")
        self.drive()
        self.push_other("other.txt", "o\n")
        self.advance(10)
        self.drive(5)
        self.wait_rc(1, 5)
        harness.MergeClock.set_mem(self, 1)
        self.tick()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.assertEqual(self.steps()[-1], self.DUE)
        self.push_other("a.txt", "mine\n")
        self.push_other("a.txt", "later\n")
        s = json.loads(harness.read_file(self.gh_state))
        s["prs"]["1"]["state"] = "MERGED"
        self.gh(prs=s["prs"])
        harness.MergeClock.set_mem(self, 24)
        self.scenario("distill", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.steps()[4:], [self.PASSED, ("land", "merged")])
        self.assertEqual(self.suites(), ["trial"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])

    def test_a_resumed_pause_starts_with_land_on_a_new_clock(self):
        self.approved()
        self.drive(2)
        self.ork("loop", "pause", "L1")
        self.wait_rc(1, 2)
        self.tick()
        self.assertEqual(self.loop_row()[:2], ("land", "paused"))
        self.assertEqual(self.waiting()[1], "merge")
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.waiting(), (None, None, None))
        self.advance(3600)
        self.drive(4)
        self.assertEqual(self.steps()[:2], [self.DUE, self.DUE])
        self.assertEqual(self.waiting(), (self.ended(3), "merge", 10))

    def test_refusals_are_counted_over_trials(self):
        self.gh(refuse="GraphQL: something odd (mergePullRequest)")
        self.approved()
        self.drive()
        for n, backoff in enumerate((10, 20, 40, 60), 1):
            self.push_other("other.txt", f"{n}\n")
            self.advance(backoff)
            self.drive()
        self.assertEqual(self.steps(), [self.DUE, self.PASSED, ("land", "merge-pending")] * 4
                         + [self.DUE, self.PASSED, ("land", "land-refused")])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "refused-5-times"))

    def test_every_park_ends_a_merge_wait_only(self):
        self.approved()
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        for kind, left in (("merge", (None, None, None)), ("provider", ("2026-01-01T00:00:00Z", "provider", 10))):
            with self.subTest(kind=kind):
                c.execute("UPDATE loops SET state='running', wait_since='2026-01-01T00:00:00Z', wait_kind=?,"
                          " backoff_s=10", (kind,))
                store.loop_park(c, 1, "loop-error", "x")
                row = c.execute("SELECT wait_since, wait_kind, backoff_s FROM loops").fetchone()
                self.assertEqual(tuple(row), left)


class Issue340TrialLocal(harness.Land):
    landing = "local"
    steps, suites, probe = harness.TrialSteps.steps, harness.TrialSteps.suites, harness.TrialSteps.probe

    def test_local_landing_merges_what_the_trial_passed(self):
        aid, wt, head = self.approved()
        self.drive(3)
        old = self.probe()["base"] if self.sql("SELECT merge_probe FROM loops")[0][0] else None
        self.wait_rc(1, 3)
        harness.run("git", "-C", self.repo, "-c", "user.name=o", "-c", "user.email=o@x", "commit", "-q", "--allow-empty",
            "-m", "moved")
        base = harness.run("git", "-C", self.repo, "rev-parse", "main")
        self.scenario("distill", [{"hang": True}])
        self.drive(7)
        self.assertNotEqual(old, base)
        self.assertEqual(self.steps(), [("land", "trial-due"), ("trial", "trial-pass")] * 2 + [("land", "merged")])
        self.assertEqual(self.suites(), ["trial", "trial"])
        self.assertEqual(self.probe(), {"head": head, "base": base, "gates": None, "suite": "true", "setup": ""})
        self.assertEqual(harness.run("git", "-C", self.repo, "log", "-1", "--format=%P", "main").split(), [base, head])


if __name__ == "__main__":
    unittest.main()
