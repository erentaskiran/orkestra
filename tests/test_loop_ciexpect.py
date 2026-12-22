#!/usr/bin/env python3
"""Tests for loop.ci.expect and loop.ci.missing_min (#245): a PR is not merged while a named check is not on it, and
a loop that misses one for too long parks as ci-missing.
Run: python3 -I tests/test_loop_ciexpect.py -v"""
import json, os, shlex, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_loop_land as land
import test_ork
from test_loop import result

sys.path.insert(0, land.SCRIPTS)
from orkloop import config

A = "test (3.14) 1/3"
B = "test (3.14, slow) 2/3"
BOTH = f"{A};{B}"
ABSENT = f"{B} (expected, not posted)"


def check(name, bucket="pass", state="SUCCESS"):
    return {"name": name, "state": state, "bucket": bucket}


def status(context, state="success"):
    return {"context": context, "status": state}


def parked_detail(*names):
    return f"PR #1: expected check not posted within 5 min: {', '.join(names)}"


class Names(unittest.TestCase):
    def test_expected_checks(self):
        comma = "CI / fmt, clippy, test (pull_request)"
        got = config.expected_checks({"loop.ci.expect": f" {comma} ;x [1];; x [1] ;y;"})
        self.assertEqual(got, [comma, "x [1]", "y"])
        for cfg in ({}, {"loop.ci.expect": "unset"}, {"loop.ci.expect": ""}):
            self.assertEqual(config.expected_checks(cfg), [])
        self.assertEqual(config.not_posted(comma), f"{comma} (expected, not posted)")


class Loop:
    def loop_waits(self, checks, expect=BOTH):
        """An approved loop past the land step that opened the PR; returns (attempt, head)."""
        self.gh(checks=checks)
        plan = [f"loop.ci.expect={expect}"] if expect else []
        aid, _, head = self.approved("src/land.txt", "l\n", "loop.ci.missing_min=5", *plan)
        self.drive()
        return aid, head

    def step(self, seconds):
        self.advance(seconds)
        self.drive()
        return self.last()

    def last(self):
        [(s,)] = self.sql("SELECT MAX(seq) FROM loop_units WHERE role='land' AND outcome='ok'")
        return json.loads(land.read_file(os.path.join(self.udir(1, s), "out.json")))

    def notify_rows(self):
        return [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]

    def assert_waiting(self):
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.events("parked"), [])

    def assert_parked(self, *names):
        self.assertEqual(self.last(), {"event": "land-ci-missing", "detail": parked_detail(*names)})
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "ci-missing"))

    def frozen(self):
        return json.loads(self.sql("SELECT config FROM loops WHERE id=1")[0][0])


class Issue245GitHub(Loop, land.Land):
    def setUp(self):
        super().setUp()
        self.flag = os.path.join(self.d, "broken")
        gh = self.env["ORK_GH"]
        os.rename(gh, gh + ".real")
        with open(gh, "w") as f:
            f.write(f'#!/bin/sh\nif [ -e {shlex.quote(self.flag)}-"$1-$2" ]; then echo oops >&2; exit 1; fi\n'
                    f'exec {shlex.quote(gh + ".real")} "$@"\n')
        os.chmod(gh, 0o755)

    def broken(self, what):
        path = f"{self.flag}-pr-{what}"
        with open(path, "w"):
            pass
        return path

    def waits_for_b(self):
        aid, head = self.loop_waits([check(A)])
        self.assertEqual(self.step(60)["missing"], [B])
        return aid, head

    def merges(self):
        self.scenario("distill", [result(land.DISTILL)])

    def assert_merged(self):
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertIn(self.sql("SELECT state FROM attempts")[0][0], ("merged", "cleaned"))

    def test_missing_check_parks_after_the_limit_and_is_named(self):
        _, head = self.waits_for_b()
        waiting = {"event": "merge-pending", "detail": f"PR #1 open, waiting for checks: {ABSENT}", "head": head,
                   "missing": [B]}
        self.assertEqual(self.last(), waiting)
        self.assertEqual(self.step(300), waiting)
        self.assert_waiting()
        self.step(60)
        self.assert_parked(B)
        text = f"ci-missing: {parked_detail(B)}"
        self.assertEqual(self.events("parked"), [text])
        self.assertEqual(self.notify_rows(), [{"loop": 1, "reason": "ci-missing",
                                               "text": f"L1 j T1 parked in land: {text}"}])
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_no_check_at_all_names_every_expected_one(self):
        self.loop_waits([])
        self.assertEqual(self.step(60)["missing"], [A, B])
        self.assertIn(f"{A} (expected, not posted), {ABSENT}", self.last()["detail"])
        self.step(300)
        self.step(60)
        self.assert_parked(A, B)
        [row] = self.notify_rows()
        self.assertIn(f"{A}, {B}", row["text"])

    def test_pending_counts_as_posted(self):
        self.waits_for_b()
        self.step(300)
        self.gh(checks=[check(A), check(B, "pending", "IN_PROGRESS")])
        for _ in range(3):
            self.assertEqual(self.step(300), {"event": "merge-pending",
                                              "detail": f"PR #1 open, waiting for checks: {B}"})
            self.assert_waiting()
        self.merges()
        self.gh(checks=[check(A), check(B)])
        self.step(60)
        self.assert_merged()

    def test_skipped_counts_as_passed(self):
        self.waits_for_b()
        self.merges()
        self.gh(checks=[check(A), check(B, "skipping", "SKIPPED")])
        self.assertEqual(self.step(60)["event"], "merged")
        self.assert_merged()

    def test_failed_check_parks_failed_ci(self):
        self.waits_for_b()
        self.gh(checks=[check(A, "fail", "FAILURE")])
        self.assertEqual(self.step(60)["event"], "land-ci-failed")
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.events("parked"), ["failed-ci"])
        self.assertEqual([r["text"] for r in self.notify_rows()], ["L1 j T1 parked in land: failed-ci"])

    def test_time_without_the_runner_does_not_count(self):
        self.waits_for_b()
        self.step(36000)
        self.assert_waiting()
        self.step(300)
        self.assert_waiting()
        self.step(60)
        self.assert_parked(B)

    def test_resume_starts_anew_and_set_corrects_the_names(self):
        self.waits_for_b()
        self.step(300)
        self.step(60)
        self.ork("loop", "resume", "L1")
        self.drive()
        self.step(300)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.step(60)
        self.assert_parked(B)
        self.assertEqual([r["reason"] for r in self.notify_rows()], ["ci-missing", "ci-missing"])
        before = self.frozen()
        out = self.ork("loop", "resume", "L1", "--set", "loop.ci.missing_min=0", code=2)
        self.assertIn("a whole number from 1 to 9999", out)
        self.assertEqual(self.frozen(), before)
        self.assertEqual(self.loop_row()[1], "parked")
        out = self.ork("loop", "resume", "L1", "--set", "loop.max_rounds=9", code=3)
        for key in ("loop.round_timeout_min", "loop.step_timeout_min", "loop.ci.expect", "loop.ci.missing_min"):
            self.assertIn(key, out)
        out = self.ork("loop", "resume", "--help")
        self.assertIn("loop.ci.expect", out)
        self.assertIn("loop.ci.missing_min", out)
        self.merges()
        self.ork("loop", "resume", "L1", "--set", f"loop.ci.expect={A}")
        self.assertEqual(self.frozen()["loop.ci.expect"], {"value": A, "level": "resume"})
        self.drive()
        self.assert_merged()

    def old_loop(self):
        self.gh(checks=[check(A)])
        self.approved("src/land.txt", "l\n")
        cfg = self.frozen()
        del cfg["loop.ci.expect"], cfg["loop.ci.missing_min"]
        self.sql("UPDATE loops SET config=? WHERE id=1", json.dumps(cfg))
        self.ork("plan-set", "j", "--loop", f"loop.ci.expect={B}")
        self.merges()

    def test_loop_without_the_keys_ignores_the_live_setting(self):
        self.old_loop()
        self.drive()
        self.assert_merged()

    def test_resume_set_on_a_loop_without_the_keys(self):
        self.old_loop()
        self.ork("loop", "resume", "L1", "--set", f"loop.ci.expect={B}")
        self.assertIn(f"loop.ci.expect unset -> {B}", self.events("loop-config"))
        self.drive()
        self.assertEqual(self.step(60)["missing"], [B])
        self.ork("loop", "resume", "L1", "--set", "loop.ci.expect=unset")
        self.step(60)
        self.assert_merged()

    def test_unset_is_as_before(self):
        self.loop_waits([check("CI", "pending", "IN_PROGRESS")], expect=None)
        self.assertEqual(self.step(60), {"event": "merge-pending", "detail": "PR #1 open, waiting for checks: CI"})

    def test_unreadable_answers_keep_the_time(self):
        self.waits_for_b()
        flag = self.broken("view")
        self.assertIn("PR head ? is not", self.step(60)["detail"])
        os.remove(flag)
        flag = self.broken("checks")
        self.assertIn("did not answer", self.step(60)["detail"])
        os.remove(flag)
        self.step(180)
        self.assert_waiting()
        self.step(60)
        self.assert_parked(B)

    def test_skipped_verdict_does_not_start_the_time(self):
        self.loop_waits([check(A)])
        flag = self.broken("checks")
        self.step(60)
        os.remove(flag)
        self.step(60)
        self.step(300)
        self.assert_waiting()
        self.step(60)
        self.assert_parked(B)

    def test_ci_rerun_starts_the_time_anew(self):
        self.waits_for_b()
        red = check(A, "fail", "FAILURE")
        red["link"] = land._link(77, 1)
        self.gh(checks=[red])
        self.assertTrue(self.step(60)["detail"].startswith("ci-rerun:"))
        self.gh(checks=[check(A)])
        self.step(60)
        self.step(300)
        self.assert_waiting()
        self.step(60)
        self.assert_parked(B)

    def test_verdict_for_another_head_does_not_count(self):
        self.waits_for_b()
        [(seq,)] = self.sql("SELECT MAX(seq) FROM loop_units WHERE role='land' AND outcome='ok'")
        path = os.path.join(self.udir(1, seq), "out.json")
        other = dict(self.last(), head="0" * 40)
        with open(path, "w") as f:
            json.dump(other, f)
        self.step(300)
        self.step(300)
        self.assert_waiting()
        self.step(60)
        self.assert_parked(B)

    def test_a_check_that_vanished_gets_the_full_time_again(self):
        self.waits_for_b()
        self.gh(checks=[check(A), check(B, "pending", "IN_PROGRESS")])
        self.step(300)
        self.gh(checks=[check(A)])
        self.step(60)
        self.step(300)
        self.assert_waiting()
        self.step(60)
        self.assert_parked(B)

    def test_pause_keeps_the_time(self):
        self.waits_for_b()
        self.ork("loop", "pause", "L1")
        for _ in range(2):
            self.advance(200)
            self.tick()
        self.ork("loop", "resume", "L1")
        self.drive()
        self.assert_parked(B)

    def test_reconcile_takes_the_names_of_the_loop(self):
        self.gh(checks=[check(A)])
        self.approved("src/land.txt", "l\n", "loop.ci.missing_min=5")
        self.ork("loop", "resume", "L1", "--set", f"loop.ci.expect={B}")
        self.drive()
        self.assertIn(ABSENT, self.ork("reconcile", "j"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.step(60)
        self.step(300)
        self.step(60)
        self.assert_parked(B)
        self.assertIn(ABSENT, self.ork("reconcile", "j"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.gh(checks=[check(A), check(B)])
        self.ork("reconcile", "j")
        self.assertEqual(self.prs()["1"]["state"], "MERGED")


class Issue245Gitea(Loop, land.Gitea):
    test_no_ci_waits_then_merges = None
    test_a_trial_for_each_gate_state = None
    test_failed_ci_parks = None

    def open_pr(self, statuses, expect=BOTH):
        aid, _, head = self.approved("src/land.txt", "l\n", "loop.ci.missing_min=5", f"loop.ci.expect={expect}")
        self.gitea.statuses[head] = statuses
        self.scenario("distill", [result(land.DISTILL)])
        return head

    def test_missing_status_parks(self):
        head = self.open_pr([status(A)])
        self.drive()
        self.assertEqual(self.last(), {"event": "merge-pending", "head": head, "missing": [B],
                                       "detail": f"PR #1 not merged: waiting for CI: {ABSENT}"})
        self.step(300)
        self.assert_waiting()
        self.step(60)
        self.assert_parked(B)
        text = f"ci-missing: {parked_detail(B)}"
        self.assertEqual(self.events("parked"), [text])
        self.assertEqual(self.notify_rows(), [{"loop": 1, "reason": "ci-missing",
                                               "text": f"L1 j T1 parked in land: {text}"}])
        self.assertFalse(self.gitea.prs[1]["merged"])

    def test_all_succeeded_merges(self):
        self.open_pr([status(A), status(B)])
        self.drive()
        self.assertTrue(self.gitea.prs[1]["merged"])

    def test_the_trial_before_the_pr_does_not_count(self):
        self.ork("plan-set", "j", "--suite", "sleep 5")
        self.open_pr([status(A)])
        self.drive(stop_at=3)
        for _ in range(3):
            self.advance(280)
            self.tick()
        self.drive()
        self.assertEqual(self.last()["event"], "merge-pending")
        self.assertEqual(self.last()["missing"], [B])
        self.assert_waiting()

    def test_ignored_status_counts_as_posted(self):
        with open(self.env["ORK_GITEA_ENV"], "a") as f:
            f.write("GITEA_IGNORE_CHECKS=lint\n")
        self.open_pr([status(A), status("lint", "error")], expect=f"{A};lint")
        self.drive()
        self.assertTrue(self.gitea.prs[1]["merged"])


class Issue245ByHand(test_ork.Base):
    def gh(self, **knobs):
        path = self.env["FAKE_GH_STATE"]
        s = {"n": 0, "prs": {}}
        if os.path.exists(path):
            with open(path) as f:
                s = json.load(f)
        s.update(knobs)
        with open(path, "w") as f:
            json.dump(s, f)
        return s

    def test_land_and_reconcile_wait_for_the_missing_check(self):
        self.gh(checks=[check(A)])
        self.ork("plan-set", "j", "--loop", f"loop.ci.expect={BOTH}")
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn(ABSENT, self.ork("land", aid))
        self.assertIn(ABSENT, self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.gh(checks=[check(A), check(B)])
        self.assertIn(f"MERGED {aid} as PR #1", self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "MERGED")

    def test_missing_min_takes_a_whole_number(self):
        self.task(1)
        setters = (("config-set", "loop.ci.missing_min"), ("plan-set", "j", "--loop"),
                   ("task-set", "j", "1", "--loop"))
        def args(setter, value):
            if setter[0] == "config-set":
                return (*setter, value)
            return (*setter, f"loop.ci.missing_min={value}")
        for setter in setters:
            for value in ("1", "9999"):
                self.ork(*args(setter, value))
            before = self.ork("loop", "config", "j", "1", "--json")
            for value in ("0", "10000", "-1", "1.5", "abc", ""):
                with self.subTest(setter=setter[0], value=value):
                    self.assertIn("a whole number from 1 to 9999", self.ork(*args(setter, value), code=2))
            self.assertEqual(self.ork("loop", "config", "j", "1", "--json"), before)


class Issue245ByHandGitea(test_ork.GiteaBase):
    def setUp(self):
        super().setUp()
        self.gitea.auto_green = False

    def test_land_and_pr_wait_for_the_missing_status(self):
        self.ork("plan-set", "j", "--loop", f"loop.ci.expect={BOTH}")
        self.task(1)
        aid = self.through_review(1)["attempt"]
        head = json.loads(self.ork("attempt-show", aid))["head"]
        self.gitea.statuses[head] = [status(A)]
        self.gitea.reviews[1] = [self.gitea.review("review-bot", head)]
        self.assertIn(f"waiting for CI: {ABSENT}", self.ork("land", aid, code=1))
        self.assertIn(f"GATES: waiting for CI: {ABSENT}", self.ork("pr", aid))
        self.assertFalse([r for r in self.gitea.requests if r[1].endswith("/merge")])
        self.gitea.statuses[head] = [status(A), status(B)]
        self.assertIn(f"MERGED {aid} as PR #1", self.ork("land", aid))
        self.assertTrue(self.gitea.prs[1]["merged"])


if __name__ == "__main__":
    unittest.main()
