#!/usr/bin/env python3
"""Tests for cli/orkloop/step/trial.py.
Run: python3 -I cli/tests/step/test_trial.py -v"""
import contextlib
import inspect
import itertools
import json
import os
import random
import shlex
import sqlite3
import string
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.attempt import tree as tree_mod
from orkloop.forge import pull
from orkloop.guards import proof
from orkloop.loop import store
from orkloop.state import config, core
from orkloop.step import pullrequest, trial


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


TODAY = ["head", "base", "gates", "suite", "setup"]
LIGHT = " without the suite, which the PR's checks run"
BY_CI = "; its checks ran the suite on the merge"
UNPROVEN = "the PR's checks do not prove the merge: "
DUE, PASSED, PENDING, MERGED = (("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending"),
                                ("land", "merged"))


def check(bucket="pass", name="CI", run_id=7):
    entry = {"name": name, "state": bucket.upper(), "bucket": bucket}
    return {**entry, "link": f"https://github.com/o/r/actions/runs/{run_id}/job/1"} if run_id else entry


class Setting(unittest.TestCase):
    def test_only_always_and_moved_are_accepted(self):
        for value in ("always", "moved"):
            config.check_value("loop.trial_suite", value)
        rng = random.Random(342)
        made = ["".join(rng.choices(string.printable, k=rng.randrange(9))) for _ in range(300)]
        for value in ["", "often", "Always", "moved ", " always", "moved\n", "always,moved", *made]:
            with self.subTest(value=value), self.assertRaises(core.Usage) as e:
                config.check_value("loop.trial_suite", value)
            self.assertIn("loop.trial_suite must be", str(e.exception))

    def test_the_key_and_its_help(self):
        default, levels, live, text = config.LOOP_KEYS["loop.trial_suite"]
        self.assertEqual((default, levels, live), ("always", "PJ", False))
        for part in ("always", "moved", "loop.ci.expect", "merge commit"):
            self.assertIn(part, text)
        keys = list(config.LOOP_KEYS)
        self.assertEqual(keys[keys.index("loop.merge_method") + 1], "loop.trial_suite")

    def test_the_signature_of_loop_trial(self):
        params = inspect.signature(trial.loop_trial).parameters
        self.assertEqual(list(params), ["c", "ctx", "job", "head", "base", "ci"])
        self.assertIs(params["ci"].default, False)


class FakeRunList(harness.Land):
    RUNS = [{"id": 1, "sha": "a", "branch": "x", "event": "push"},
            {"id": 2, "sha": "a", "branch": "y", "event": "pull_request"},
            {"id": 3, "sha": "b", "branch": "y", "event": "pull_request"}]

    def runs(self, *args):
        p = subprocess.run([self.env["ORK_GH"], "run", "list", *args, "--json", "databaseId"], capture_output=True,
                           text=True)
        return p.returncode, [x["databaseId"] for x in json.loads(p.stdout)] if p.stdout else p.stderr.strip()

    def test_run_list(self):
        self.assertEqual(self.runs(), (0, []))
        self.gh(runs=self.RUNS)
        self.assertEqual(self.runs("--limit", "2"), (0, [1, 2]))
        values = (("--commit", "sha", (None, "a", "b", "c")), ("--branch", "branch", (None, "x", "y")),
                  ("--event", "event", (None, "push", "pull_request")))
        for picked in itertools.product(*(v for _, _, v in values)):
            chosen = [(opt, key, v) for (opt, key, _), v in zip(values, picked) if v]
            want = [r["id"] for r in self.RUNS if all(r[key] == v for _, key, v in chosen)]
            with self.subTest(picked=picked):
                self.assertEqual(self.runs(*[a for opt, _, v in chosen for a in (opt, v)]), (0, want))
        self.gh(refuse_runs="HTTP 500")
        self.assertEqual(self.runs(), (1, "HTTP 500"))
        text = harness.read_file(os.path.join(harness.HERE, "fake_gh.py")).split('"""')[1]
        for part in ("run list", '"runs"', '"refuse_runs"'):
            self.assertIn(part, text)


class Issue342ModeMoved(harness.Proofs, harness.SyncBase):
    steps, suites = harness.TrialSteps.steps, harness.TrialSteps.suites
    probe, parents = harness.TrialSteps.probe, harness.TrialSteps.parents

    def begin(self, path="src/land.txt", text="l\n", *plan, mode="moved", expect="CI", checks=None):
        """L1 approved and in land, with a SETUP and a suite that leave a trace and a pending check on every PR."""
        self.traced = os.path.join(self.d, "trace")
        name = shlex.quote(self.traced)
        self.ork("plan-set", "j", "--setup", f"echo setup >> {name}", "--suite", f"echo suite >> {name}")
        self.gh(checks=checks or [check("pending")])
        plan = [f"loop.trial_suite={mode}", *([f"loop.ci.expect={expect}"] if expect else []), *plan]
        self.aid, self.wt, self.head = self.approved(path, text, *plan)
        self.branch = self.sql("SELECT branch FROM attempts")[0][0]
        self.start_base = self.tip()
        os.makedirs(os.path.join(self.state_dir, "pkgcache", "repo"), exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.traced)
        self.scenario("distill", [{"hang": True}])

    def pushed(self, *args, **kw):
        """begin, then the light trial and the land step that opens the PR."""
        self.begin(*args, **kw)
        self.go(0)
        self.assertEqual(self.steps(), [DUE, PASSED, PENDING])
        self.assertEqual(self.trace(), [])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.tip(), self.start_base)

    def tip(self, ref="main"):
        return harness.run("git", "--git-dir", self.origin, "rev-parse", ref)

    def remote_branch(self):
        return harness.run("git", "--git-dir", self.origin, "for-each-ref", f"refs/heads/{self.branch}")

    def trace(self):
        return (harness.read_file(self.traced) or "").split()

    def on_pr(self, *checks, **knobs):
        """The PR has these checks, and GitHub knows run 7 for its head."""
        prs = self.prs()
        prs["1"]["checks"] = list(checks)
        self.gh(prs=prs, runs=[{"id": 7, "sha": self.head, "branch": self.branch, "event": "pull_request"}], **knobs)

    def go(self, seconds=60):
        """Advance and drive until the loop waits, is parked or distills."""
        if seconds:
            self.advance(seconds)
        self.tick()
        for _ in range(20):
            open_ = self.sql("SELECT seq, role FROM loop_units WHERE loop=1 AND outcome IS NULL")
            if not open_ or open_[0][1] in ("distill", "green"):
                return
            self.wait_rc(1, open_[0][0])
            self.tick()
        self.fail("the loop did not settle")

    def outs(self, role="land"):
        return [json.loads(harness.read_file(os.path.join(self.udir(1, seq), "out.json"))) for (seq,) in
                self.sql("SELECT seq FROM loop_units WHERE role=? AND outcome='ok' ORDER BY seq", role)]

    def assert_merged(self, base, detail="PR #1 merged"):
        self.assertEqual(self.steps()[-1], MERGED)
        self.assertEqual(self.outs()[-1]["detail"], detail)
        self.assertEqual(self.parents(), [base, self.head])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))

    def assert_full_probe(self, base):
        self.assertEqual(list(self.probe()), TODAY)
        self.assertEqual((self.probe()["head"], self.probe()["base"]), (self.head, base))

    def db(self):
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        return c

    def test_a_the_checks_prove_the_merge(self):
        self.pushed(checks=[check()])
        self.on_pr(check("pending"))
        probe = self.probe()
        self.assertEqual(list(probe), [*TODAY, "ci"])
        self.assertEqual((probe["head"], probe["base"], probe["ci"]), (self.head, self.start_base, True))
        self.assertTrue(self.events("merge-probe")[0].endswith("passed" + LIGHT))
        self.assertEqual(self.tip(self.branch), self.head)
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.go()
        self.assertEqual(self.steps()[3:], [PENDING])
        self.on_pr(check())
        self.go()
        self.assertEqual(self.steps(), [DUE, PASSED, PENDING, PENDING, MERGED])
        self.assertEqual((self.trace(), self.suites()), ([], []))
        self.assert_merged(self.start_base, "PR #1 merged" + BY_CI)

    def test_b_a_proof_runs_once_and_holds_for_the_merge(self):
        self.begin()
        command = "test -f src/land.txt"
        self.cover(command)
        key = proof.key("S-1", command)
        self.sql("INSERT INTO checks VALUES('j', 1, 'proof-green', ?, 1, ?, '2026-01-01 00:00')", key, self.head)
        self.go(0)
        self.assertEqual(self.proof_runs(), [command])
        [(_, ok, tree)] = self.rows("proof-trial")
        self.on_pr(check())
        self.go()
        self.assert_merged(self.start_base, "PR #1 merged" + BY_CI)
        self.assertEqual((ok, tree), (1, self.tip("main^{tree}")))
        self.assertEqual(self.proof_runs(), [command])
        self.assertNotIn("suite", self.trace())
        self.assertEqual(self.rows("proof-merged"), [(key, 1, self.tip())])

    def test_b_a_proof_broken_by_the_base_pushes_nothing(self):
        self.begin("src/land.txt", "l\n", "loop.max_syncs=0")
        self.cover("test ! -e broken.txt")
        self.push_other("broken.txt", "b\n")
        self.go(0)
        self.assertEqual(self.steps(), [DUE, ("trial", "land-suite-red")])
        self.assertNotIn("suite", self.trace())
        self.assertEqual((self.prs(), self.remote_branch()), ({}, ""))
        self.assertEqual(self.sql("SELECT merge_probe FROM loops"), [(None,)])

    def assert_one_full_trial(self, base):
        self.assertEqual(self.trace(), ["setup", "suite"])
        self.assertEqual(self.suites(), ["trial"])
        self.assertEqual(self.steps().count(PASSED), 2)
        self.assert_full_probe(base)
        self.assert_merged(base)

    def test_c_the_base_moves_before_the_checks_are_green(self):
        self.pushed()
        base = self.push_other("other.txt", "o\n")
        self.go()
        self.assertEqual(self.steps()[3:], [DUE, PASSED, PENDING])
        self.on_pr(check())
        self.go()
        self.assert_one_full_trial(base)

    def test_c_the_base_moves_after_the_checks_are_green(self):
        self.pushed()
        self.on_pr(check())
        base = self.push_other("other.txt", "o\n")
        self.go()
        self.assertEqual(self.steps()[3:], [DUE, PASSED, MERGED])
        self.assert_one_full_trial(base)

    def test_c_the_base_moves_while_the_checks_are_read(self):
        self.pushed()
        self.on_pr(check(), push_base_on_checks=True)
        self.go()
        base = self.tip()
        self.assertNotEqual(base, self.start_base)
        self.assertEqual(self.steps()[3:], [PENDING])
        self.assertIn("base moved since the trial", self.outs()[-1]["detail"])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.go()
        self.assertEqual(self.steps()[4:], [DUE, PASSED, MERGED])
        self.assert_one_full_trial(base)

    def test_d_a_skipped_check_proves_nothing(self):
        self.pushed()
        self.on_pr(check("skipping"))
        self.go()
        self.assertEqual(self.steps()[3:], [DUE, PASSED, MERGED])
        self.assertEqual(self.outs()[-2]["detail"], f"{UNPROVEN}CI did not pass (skipping)")
        self.assert_one_full_trial(self.start_base)

    AT = {"pr": 4, "head": "a" * 40, "branch": "ork/j/T1", "state": "pr_open"}

    def unproven(self, checks, runs, expect="CI"):
        """landing._ci_unproven with gh giving these answers: a list of runs is filtered as GitHub does, any other
        value is what gh returns; the result and the calls."""
        calls = []

        def gh(*a, **k):
            calls.append((a, k))
            answer = {"checks": checks, "list": [{"number": 4, "baseRefName": "main"}]}[a[1]] if a[0] == "pr" else runs
            if not isinstance(answer, list):
                return answer
            if a[:2] == ("run", "list"):
                want = {key: a[a.index(name) + 1] for key, name in
                        (("sha", "--commit"), ("branch", "--branch"), ("event", "--event"))}
                answer = [{"databaseId": r["id"]} for r in runs if all(r[key] == v for key, v in want.items())]
            return 0, json.dumps(answer)
        with mock.patch.object(pull, "gh", gh):
            got = trial._ci_unproven(config.expected_checks({"loop.ci.expect": expect}),
                                     {"repo": "/r", "base": "main"}, self.AT)
        return got, calls

    def test_d_what_proves_the_merge(self):
        good = {"id": 7, "sha": self.AT["head"], "branch": self.AT["branch"], "event": "pull_request"}
        got, calls = self.unproven([check()], [good])
        self.assertIsNone(got)
        self.assertEqual(calls[:2], [
            (("pr", "checks", "4", "--json", "name,bucket,link"), {"repo": "/r", "check": False}),
            (("run", "list", "--commit", self.AT["head"], "--branch", self.AT["branch"], "--event", "pull_request",
              "--limit", "100", "--json", "databaseId"), {"repo": "/r", "check": False})])
        cases = {"event": ([check()], [{**good, "event": "push"}]), "head": ([check()], [{**good, "sha": "b" * 40}]),
                 "branch": ([check()], [{**good, "branch": "other"}]), "no run": ([check()], []),
                 "no link": ([check(run_id=None)], [good]), "other run": ([check(run_id=77)], [good]),
                 "one of two": ([check(), check(run_id=8)], [good]),
                 "one of two skipped": ([check(), check("skipping")], [good]),
                 "missing": ([check(name="lint")], [good])}
        for name, (checks, runs) in cases.items():
            with self.subTest(name):
                (reason, read), _ = self.unproven(checks, runs)
                self.assertTrue(reason)
                self.assertIs(read, True)
        for expect in ("unset", "", " ; "):
            with self.subTest(expect=expect):
                self.assertIs(self.unproven([check()], [good], expect)[0][1], True)
        for bad in ((1, "HTTP 502"), (1, json.dumps([check()])), (0, "no list"), (0, "{}"), (0, "")):
            for checks, runs in ((bad, [good]), ([check()], bad)):
                with self.subTest(checks=checks, runs=runs):
                    (reason, read), _ = self.unproven(checks, runs)
                    self.assertIn("GitHub did not answer", reason)
                    self.assertIs(read, False)

    def test_d_generated_lists_of_checks_and_runs(self):
        rng = random.Random(1)
        proven = 0
        for _ in range(3000):
            checks = [check(rng.choice(("pass",) * 5 + ("skipping", "fail", "pending", "cancel")),
                            rng.choice(("A", "B", "C")), rng.choice((7, 7, 8, 8, 9, None)))
                      for _ in range(rng.randrange(6))]
            runs = [{"id": i, "sha": rng.choice((self.AT["head"],) * 5 + ("b" * 40,)),
                     "branch": rng.choice((self.AT["branch"],) * 5 + ("other",)),
                     "event": rng.choice(("pull_request",) * 5 + ("push",))} for i in (7, 8)]
            names = rng.sample(("A", "B"), rng.randrange(3))
            ids = [str(r["id"]) for r in runs if (r["sha"], r["branch"], r["event"]) ==
                   (self.AT["head"], self.AT["branch"], "pull_request")]
            holds = bool(names) and all(
                any(x["name"] == n for x in checks) and all(
                    x["bucket"] == "pass" and any(f"/runs/{i}/" in x.get("link", "") for i in ids)
                    for x in checks if x["name"] == n) for n in names)
            got, _ = self.unproven(checks, runs, ";".join(names))
            with self.subTest(checks=checks, runs=runs, names=names):
                self.assertEqual(got is None, holds)
            proven += holds
        self.assertGreater(proven, 20)

    def suite_first(self):
        """The first trial runs the suite, and the loop merges as with always."""
        self.go(0)
        self.assertEqual(self.steps(), [DUE, PASSED, MERGED])
        self.assertEqual((self.trace(), self.suites()), (["setup", "suite"], ["trial"]))
        self.assertNotIn("without the suite", self.events("merge-probe")[0])
        self.assert_full_probe(self.start_base)
        self.assert_merged(self.start_base)

    def workflow_on_base(self):
        os.makedirs(os.path.join(self.repo, ".github"))
        with open(os.path.join(self.repo, ".github", "ci.yml"), "w") as f:
            f.write("on: pull_request\n")
        for a in (("add", "-A"), ("commit", "-qm", "ci"), ("push", "-q", "origin", "main")):
            harness.run("git", "-C", self.repo, *a)

    def test_e_a_change_of_a_workflow(self):
        self.workflow_on_base()
        self.begin(".github/ci.yml", "on: push\n", checks=[check()])
        self.suite_first()

    def test_e_a_workflow_moved_away(self):
        self.workflow_on_base()
        self.begin(checks=[check()])
        for a in (("mv", ".github/ci.yml", "src/ci.yml"), ("commit", "-qm", "move")):
            subprocess.run(["git", "-C", self.wt, *a], env=self.env, check=True)
        self.head = harness.run("git", "-C", self.wt, "rev-parse", "HEAD")
        self.sql("UPDATE attempts SET head=?", self.head)
        self.sql("UPDATE loops SET verified_head=?", self.head)
        self.suite_first()

    def test_e_a_run_of_the_head_before_the_push(self):
        self.begin(checks=[check()])
        self.gh(runs=[{"id": 3, "sha": self.head, "branch": "other", "event": "push"}])
        self.suite_first()

    def test_e_the_head_is_on_the_branch(self):
        self.begin(checks=[check()])
        harness.run("git", "-C", self.wt, "push", "-q", "origin", f"HEAD:refs/heads/{self.branch}")
        self.suite_first()

    def test_e_gh_does_not_answer(self):
        self.begin(checks=[check()])
        self.gh(refuse_runs="HTTP 500")
        self.suite_first()

    def test_e_no_expected_check(self):
        self.begin(expect=None, checks=[check()])
        self.suite_first()

    def test_e_the_setting_always(self):
        self.begin(mode="always", checks=[check()])
        self.suite_first()

    def test_e_each_condition_of_ci_can_prove(self):
        git = lambda *a: harness.run("git", "-C", self.repo, *a)
        base = git("rev-parse", "HEAD")
        git("checkout", "-q", "-b", "work")
        git("commit", "-q", "--allow-empty", "-m", "work")
        head = git("rev-parse", "HEAD")
        calls = []

        def can(answer=(0, "[]"), base=base, cfg=None, job=None, at=None):
            def gh(*a, **k):
                calls.append(a)
                return answer
            with mock.patch.object(pull, "gh", gh):
                return trial._ci_can_prove(
                    {"cfg": {"loop.trial_suite": "moved", "loop.ci.expect": "CI", **(cfg or {})}},
                    {"repo": self.repo, "landing": "pr", **(job or {})},
                    {"state": "approved", "head": head, "branch": "work", "pr": None, **(at or {})}, base)
        self.assertIs(can(), True)
        self.assertEqual(calls, [("run", "list", "--commit", head, "--limit", "1", "--json", "databaseId")])
        broken = [{"cfg": {"loop.trial_suite": "always"}}, {"cfg": {"loop.ci.expect": "unset"}},
                  {"cfg": {"loop.ci.expect": ";"}}, {"job": {"landing": "gitea"}}, {"job": {"landing": "local"}},
                  {"at": {"state": "pr_open"}}]
        broken += [{"answer": a} for a in ((0, '[{"databaseId": 3}]'), (1, "[]"), (1, "HTTP 500"), (0, ""),
                                           (0, "{}"), (0, "null"), (0, "no list"))]
        for kw in broken:
            with self.subTest(kw):
                self.assertIs(can(**kw), False)
        with self.subTest("a failed git call"):
            with self.assertRaises((core.Failed, subprocess.CalledProcessError)):
                can(base="0" * 39 + "1")
            git("remote", "set-url", "origin", os.path.join(self.d, "nowhere"))
            with self.assertRaises((core.Failed, subprocess.CalledProcessError)):
                can()
            git("remote", "set-url", "origin", self.origin)
        git("push", "-q", "origin", "work")
        self.assertIs(can(), False)
        self.assertIs(can(at={"branch": "wor"}), True)
        os.makedirs(os.path.join(self.repo, ".github"))
        with open(os.path.join(self.repo, ".github", "x"), "w") as f:
            f.write("x\n")
        git("add", "-A")
        git("commit", "-qm", "ci")
        head = git("rev-parse", "HEAD")
        self.assertIs(can(), False)

    def test_f_the_names_are_taken_away_while_the_pr_is_open(self):
        self.pushed()
        self.on_pr(check())
        self.ork("loop", "resume", "L1", "--set", "loop.ci.expect=unset")
        self.go()
        self.assertEqual(self.steps()[3:], [DUE, PASSED, MERGED])
        self.assertEqual(self.outs()[-2]["detail"], f"{UNPROVEN}loop.ci.expect names no check")
        self.assert_one_full_trial(self.start_base)

    def test_g_gh_does_not_answer_before_the_merge(self):
        self.pushed()
        self.on_pr(check(), refuse_runs="HTTP 500")
        self.go()
        self.assertEqual(self.steps()[3:], [PENDING])
        self.assertIn("GitHub did not answer", self.outs()[-1]["detail"])
        self.assertEqual(self.tip(), self.start_base)
        self.gh(refuse_runs=None)
        self.go()
        self.assertEqual(self.steps()[4:], [MERGED])
        self.assertEqual(self.trace(), [])
        self.assert_merged(self.start_base, "PR #1 merged" + BY_CI)

    def test_h_a_conflict_pushes_nothing(self):
        self.begin("a.txt", "mine\n", "loop.max_syncs=0")
        self.push_other("a.txt", "theirs\n")
        self.go(0)
        self.assertEqual(self.steps(), [DUE, ("trial", "land-conflict")])
        self.assertEqual((self.prs(), self.remote_branch(), self.trace()), ({}, "", []))

    def test_h_a_red_check_does_not_merge(self):
        self.pushed()
        self.on_pr(check("fail"))
        for _ in range(2):
            self.go()
            self.assertEqual(self.tip(), self.start_base)
            self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.assertTrue(self.outs()[2]["detail"].startswith("ci-rerun: "))
        self.assertEqual(self.trace(), [])

    def test_i_another_value_is_refused(self):
        for args in (("config-set", "loop.trial_suite", "often"),
                     ("plan-set", "j", "--loop", "loop.trial_suite=often")):
            self.assertIn("loop.trial_suite must be", self.ork(*args, code=2))
            now = json.loads(self.ork("loop", "config", "j", "1", "--json"))["loop.trial_suite"]
            self.assertEqual(now, {"value": "always", "level": "default"})
        for value in ("moved", "always"):
            self.ork("plan-set", "j", "--loop", f"loop.trial_suite={value}")
            now = json.loads(self.ork("loop", "config", "j", "1", "--json"))["loop.trial_suite"]
            self.assertEqual(now, {"value": value, "level": "J"})

    def test_j_the_landing_becomes_local_before_the_push(self):
        self.begin()
        self.drive(3)
        self.wait_rc(1, 3)
        self.ork("plan-set", "j", "--landing", "local")
        self.go(0)
        self.assertEqual(self.steps(), [DUE, PASSED, DUE, PASSED, MERGED])
        self.assertEqual((self.trace(), self.suites()), (["setup", "suite"], ["trial"]))
        self.assert_full_probe(self.start_base)
        self.assertEqual(self.prs(), {})
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("merged", None)])

    def stored_light_probe(self):
        self.begin()
        self.newer = harness.run("git", "-C", self.wt, "commit-tree", "HEAD^{tree}", "-p", self.start_base, "-m", "newer")
        c = self.db()
        loop = c.execute("SELECT * FROM loops").fetchone()
        cfg = store.loop_cfg(c, loop)
        self.sql("UPDATE loops SET merge_probe=?", trial._probe(self.head, self.start_base, cfg, ci=True))
        return c, {"loop": dict(loop), "cfg": cfg}

    def test_j_a_light_probe_counts_only_for_pull_requests(self):
        c, ctx = self.stored_light_probe()
        moved = lambda how, base: trial._moved(c, ctx, {"landing": how, "repo": self.repo}, self.head, base)
        self.assertIsNone(moved("pr", self.start_base))
        self.assertIn("base moved", moved("pr", self.newer))
        for how in ("local", "gitea"):
            self.assertIsInstance(moved(how, self.start_base), str)

    def test_c_the_base_is_read_last(self):
        c, ctx = self.stored_light_probe()
        at = {**self.AT, "head": self.head, "id": self.aid}
        for moves in (False, True):
            calls, base = [], [self.start_base]

            def gh(*a, **k):
                calls.append(a[:2])
                if a[:2] == ("pr", "checks"):
                    return 0, json.dumps([check()])
                if moves:
                    base[0] = self.newer
                return 0, json.dumps([{"databaseId": 7, "number": at["pr"], "baseRefName": "main"}])

            def fresh_base(job):
                calls.append("base")
                return base[0]

            def pr_merge(*a, before_merge, **k):
                if before_merge():
                    return "waiting", []
                calls.append("merge")
                return "merged", []
            with self.subTest(moves=moves), mock.patch.object(core, "STATE", self.state_dir), \
                    mock.patch.object(pullrequest, "_merged", lambda c, loop, at, how: {"event": "merged", "detail": how}), \
                    mock.patch.object(pull, "gh", gh), mock.patch.object(tree_mod, "fresh_base", fresh_base), \
                    mock.patch.object(pull, "pr_merge", pr_merge), mock.patch.object(pullrequest.gate, "last_look", return_value=None):
                got = pullrequest._github(c, ctx, {"repo": self.repo, "landing": "pr", "id": "j", "base": "main"}, at, {})
                self.assertEqual(calls, [("pr", "checks"), ("run", "list"), ("pr", "list"), "base"] +
                                 ([] if moves else ["merge"]))
                self.assertEqual(got["event"], "merge-pending" if moves else "merged")


if __name__ == "__main__":
    unittest.main()
