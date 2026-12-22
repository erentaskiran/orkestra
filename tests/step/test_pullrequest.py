#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/pullrequest.py.
Run: python3 -I tests/step/test_pullrequest.py -v"""
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.forge import pull
from orkloop.state import config, core
from orkloop.step import land, pullrequest, steps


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
        return json.loads(harness.read_file(os.path.join(self.udir(1, s), "out.json")))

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


class Issue245GitHub(Loop, harness.Land):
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
        self.scenario("distill", [harness.result(harness.LAND_DISTILL)])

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
        red["link"] = _link(77, 1)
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


class Issue245Gitea(Loop, harness.GiteaLand):
    test_no_ci_waits_then_merges = None
    test_a_trial_for_each_gate_state = None
    test_failed_ci_parks = None

    def open_pr(self, statuses, expect=BOTH):
        aid, _, head = self.approved("src/land.txt", "l\n", "loop.ci.missing_min=5", f"loop.ci.expect={expect}")
        self.gitea.statuses[head] = statuses
        self.scenario("distill", [harness.result(harness.LAND_DISTILL)])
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


class Issue245ByHand(harness.Base):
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


class Issue245ByHandGitea(harness.GiteaBase):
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


class GitHub(harness.Land):
    def test_merge_method_squash(self):
        aid, wt, head = self.approved("src/land.txt", "l\n", "loop.merge_method=squash")
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "log", "-1", "--format=%P", "main").count(" "), 0)
        self.assertEqual(self.events("merge-asked"), ["--squash"])

    def test_land_distill_done_and_archive(self):
        self.env["TMPDIR"] = "/nonexistent"
        aid, wt, head = self.approved()
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.assertEqual(self.roles(), [("start", "ok"), ("land", "ok"), ("trial", "ok"), ("land", "ok"),
                                        ("distill", "ok"), ("collect", "ok")])
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("merged", 1)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "rev-parse", "main^2"), head)
        [t] = self.trials()
        self.assertEqual((t["command"][-1], t["options"][-1]), ("true", ["--chdir", self.trial]))
        self.assertFalse(os.path.exists(self.trial))
        self.assertEqual(len(self.events("landed")), 1)
        self.assertEqual(json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])["head"], head)
        self.assertEqual(self.sql("SELECT file, text, state FROM memory_entries ORDER BY id"),
                         [("lessons", "pin the venv", "proposed"), ("reviewer", "look for retries", "proposed")])
        self.posts()
        archived = os.path.join(self.mem, "archive", "j T1 L1 t.md")
        self.assertIn("# j T1 t", harness.read_file(archived))
        self.assertFalse(os.path.exists(os.path.join(self.mem, "tasks", "j T1 t.md")))
        self.assertEqual(self.events("distilled"), [f"dossier archived to {archived}"])
        self.assertIn("## Proposed\n\n- [L1] pin the venv\n", harness.read_file(os.path.join(self.mem, "lessons.md")))
        self.assertEqual(self.notifies(), ["landed", "memory-proposed"])

    def test_auto_merge_waits_until_merged(self):
        self.gh(require_checks=True)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        since, kind, backoff = self.waiting()
        self.assertEqual((kind, backoff), ("merge", 10))
        self.advance(9)
        self.drive()
        self.assertEqual(len(self.units()), 4)
        self.advance(1)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting(), (since, "merge", 20))
        self.assertFalse(self.prs()["1"].get("auto"))
        self.gh(require_checks=False)
        self.advance(20)
        self.drive(7)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertEqual(len(self.trials()), 1)

    def test_five_identical_refusals_park(self):
        self.gh(refuse="GraphQL: something odd (mergePullRequest)")
        self.approved()
        self.drive()
        for runs, backoff in enumerate((10, 20, 40, 60), 1):
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
            self.assertEqual(self.waiting()[2], backoff)
            self.advance(backoff - 1)
            self.drive()
            self.assertEqual(len(self.verdicts()), runs)
            self.advance(1)
            self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending"] * 4 + ["land-refused"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "refused-5-times"))
        self.assertEqual(len(self.events("merge-refused")), 5)
        self.assertEqual(len(self.trials()), 1)
        self.assertEqual(self.notifies(), ["refused-5-times"])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_conflict_goes_to_green(self):
        aid, wt, head = self.approved("a.txt", "mine\n")
        other = os.path.join(self.d, "other")
        harness.run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, "a.txt"), "w") as f:
            f.write("theirs\n")
        subprocess.run(["git", "-C", other, "commit", "-qam", "theirs"], env=self.env, check=True)
        harness.run("git", "-C", other, "push", "-q", "origin", "main")
        self.scenario("green", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        self.assertEqual(self.prs(), {})
        self.assertEqual(self.notifies(), [])

    def test_red_suite_syncs_then_fails_verify(self):
        self.ork("plan-set", "j", "--suite", "test ! -f src/land.txt")
        aid, wt, head = self.approved()
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'green')", head)
        self.scenario("green", [{"hang": True}])
        self.drive(6)
        self.assertEqual(self.roles()[:5], [("start", "ok"), ("land", "ok"), ("trial", "ok"), ("sync", "ok"),
                                            ("verify", "ok")])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        self.assertEqual([t["command"][-1] for t in self.trials()][:1], ["test ! -f src/land.txt"])

    def test_red_suite_parks_without_syncs(self):
        self.ork("plan-set", "j", "--suite", "test ! -f src/land.txt")
        self.approved("src/land.txt", "l\n", "loop.max_syncs=0")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "red-suite"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        self.assertEqual([t["command"][-1] for t in self.trials()], ["test ! -f src/land.txt"])
        self.assertEqual([r for r in self.roles() if r[0] == "sync"], [])

    def test_merge_wait_max_parks_and_wait_long_notifies(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.drive()
        since = self.waiting()[0]
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','86400','test')")
        self.set_clock(since + 3 * 3600)
        self.drive()
        self.assertEqual(self.notifies(), ["wait-long"])
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.set_clock(since + 24 * 3600)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.set_clock(since + 24 * 3600 + 1)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))
        self.assertEqual(self.notifies(), ["wait-long", "merge-wait-max"])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_pending_checks_wait_then_merge(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        s = json.loads(harness.read_file(self.gh_state))
        s["prs"]["1"]["checks"] = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]
        self.gh(prs=s["prs"])
        self.advance(20)
        self.drive(7)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(len(self.trials()), 1)

    def test_failed_checks_park(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.drive()
        s = json.loads(harness.read_file(self.gh_state))
        s["prs"]["1"]["checks"] = [{"name": "CI", "state": "FAILURE", "bucket": "fail"}]
        self.gh(prs=s["prs"])
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_failed_checks_at_first_land_park(self):
        self.gh(checks=[{"name": "CI", "state": "CANCELLED", "bucket": "cancel"}])
        self.approved()
        self.drive()
        self.assertEqual(self.verdicts(), ["land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_killed_after_the_merge_reruns_to_distill(self):
        self.gh(hang_after_merge=True)
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive(4)
        self.until(lambda: self.prs().get("1", {}).get("state") == "MERGED", "the fake forge merged")
        self.active("ork-L1-u4")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u4"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u4", {}).get("ActiveState") != "active",
                   "step scope ended")
        self.gh(hang_after_merge=False)
        self.advance(20)
        self.drive(6)
        self.assertEqual(self.roles(), [("start", "ok"), ("land", "ok"), ("trial", "ok"), ("land", "lost"),
                                        ("land", "ok"), ("distill", None)])
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "rev-list", "--merges", "--count", "main"), "1")


def _link(run, job):
    return f"https://github.com/o/r/actions/runs/{run}/job/{job}"


RED = [{"name": "test (3.14)", "state": "FAILURE", "bucket": "fail", "link": _link(77, 1)},
       {"name": "test (3.10)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 2)}]
GREEN = [{"name": "test (3.14)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 3)},
         {"name": "test (3.10)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 4)}]
PENDING = [{"name": "test (3.14)", "state": "IN_PROGRESS", "bucket": "pending", "link": _link(77, 1)},
           {"name": "test (3.10)", "state": "IN_PROGRESS", "bucket": "pending", "link": _link(77, 2)}]
RED_AGAIN = [{"name": "test (3.14)", "state": "FAILURE", "bucket": "fail", "link": _link(77, 3)},
             {"name": "test (3.10)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 2)}]
RED_RUNNING = RED + [{"name": "lint", "state": "IN_PROGRESS", "bucket": "pending", "link": _link(77, 5)}]
RED_NO_LINK = [{"name": "test (3.14)", "state": "FAILURE", "bucket": "fail"}]
HEAD = "a" * 40
OTHER_HEAD = "b" * 40


class Issue214FlakeRerun(harness.Land):
    def setUp(self):
        super().setUp()
        self.patched = None

    def tearDown(self):
        if self.patched is not None:
            self.patched.stop()
        super().tearDown()

    def set_checks(self, checks, **knobs):
        s = json.loads(harness.read_file(self.gh_state))
        for pr in s["prs"].values():
            pr["checks"] = checks
        s.update(knobs)
        with open(self.gh_state, "w") as f:
            json.dump(s, f)

    def gh_state_now(self):
        return json.loads(harness.read_file(self.gh_state))

    def reruns(self):
        return self.gh_state_now().get("reruns", [])

    def last(self):
        [(s,)] = self.sql("SELECT MAX(seq) FROM loop_units WHERE role='land' AND outcome='ok'")
        return json.loads(harness.read_file(os.path.join(self.udir(1, s), "out.json")))

    def parked(self):
        return self.sql("SELECT 1 FROM events WHERE kind='parked'")

    def rerun_events(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='ci-rerun'")

    def waiting_pr(self, checks=PENDING):
        self.gh(checks=checks)
        aid, wt, head = self.approved()
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        return head

    def test_flake_reruns_once_then_merges(self):
        head = self.waiting_pr()
        self.set_checks(RED, after_rerun=GREEN)
        self.advance(10)
        self.drive()
        self.assertEqual(self.last()["event"], "merge-pending")
        self.assertTrue(self.last()["detail"].startswith("ci-rerun:"))
        self.assertEqual(self.reruns(), [["77", True]])
        [(ref, detail)] = self.rerun_events()
        self.assertEqual(ref, "L1")
        self.assertTrue(detail.startswith(head + " "))
        self.assertIn("runs 77 jobs 1", detail)
        [comment] = self.prs()["1"]["comments"]
        for part in ("Reran the failed jobs once", "test (3.14)", "77"):
            self.assertIn(part, comment)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.parked(), [])
        self.scenario("distill", [{"hang": True}])
        self.advance(20)
        self.drive(7)
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(len(self.rerun_events()), 1)

    def test_red_twice_parks(self):
        self.waiting_pr()
        self.set_checks(RED, after_rerun=RED_AGAIN)
        self.advance(10)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.advance(20)
        self.drive()
        self.assertEqual(self.last()["event"], "land-ci-failed")
        self.assertIn("red again after one rerun", self.last()["detail"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(len(self.reruns()), 1)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])

    def test_run_in_progress_waits_for_it(self):
        self.waiting_pr()
        self.set_checks(RED_RUNNING)
        self.advance(10)
        self.drive()
        self.assertEqual(self.last()["event"], "merge-pending")
        self.assertIn("waiting for run", self.last()["detail"])
        self.assertEqual(self.reruns(), [])
        self.assertEqual(self.rerun_events(), [])
        self.set_checks(RED)
        self.advance(20)
        self.drive()
        self.assertEqual(self.reruns(), [["77", True]])
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))

    def test_rerun_not_visible_yet(self):
        self.waiting_pr()
        self.set_checks(RED)
        self.advance(10)
        self.drive()
        self.assertEqual(len(self.reruns()), 1)
        self.advance(20)
        self.drive()
        self.assertEqual(self.last()["event"], "merge-pending")
        self.assertIn("rerun not visible yet", self.last()["detail"])
        self.assertEqual(self.parked(), [])
        self.assertEqual(len(self.reruns()), 1)

    def in_process(self, stub):
        self.patched = unittest.mock.patch.object(pull, "gh", stub)
        self.patched.start()
        self.approved()
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        ctx = {"loop": dict(id=1, job="j")}
        job = {"repo": self.repo, "landing": "pr", "id": "j"}
        at = {"pr": 1, "head": HEAD}
        verdict = {"event": "land-ci-failed", "detail": "PR #1 failed"}
        return pullrequest._ci_rerun(c, ctx, job, at, verdict)

    def test_no_failed_checks_on_the_second_read(self):
        out = self.in_process(lambda *a, **k: (0, json.dumps(GREEN)))
        self.assertEqual(out["event"], "merge-pending")
        self.assertIn("checks changed since pr_merge read them", out["detail"])
        self.assertEqual(self.rerun_events(), [])

    def test_network_error_on_the_checks_read(self):
        def stub(*a, **k):
            return 1, "error connecting to api.github.com"
        out = self.in_process(stub)
        self.assertEqual(out["event"], "merge-pending")
        self.assertTrue(out["detail"].startswith("network: "))
        self.assertEqual(self.rerun_events(), [])

    def test_unreadable_checks_keep_the_verdict(self):
        out = self.in_process(lambda *a, **k: (1, "GraphQL: Could not resolve to a PullRequest"))
        self.assertEqual(out, {"event": "land-ci-failed", "detail": "PR #1 failed"})
        self.assertEqual(self.rerun_events(), [])

    def test_network_error_on_the_rerun(self):
        def stub(*a, **k):
            if a[:2] == ("pr", "checks"):
                return 0, json.dumps(RED)
            return 1, "error connecting to api.github.com"
        out = self.in_process(stub)
        self.assertEqual(out["event"], "merge-pending")
        self.assertTrue(out["detail"].startswith("network: "))
        self.assertEqual(self.rerun_events(), [])

    def test_new_head_gets_its_own_rerun(self):
        self.waiting_pr()
        self.sql("INSERT INTO events VALUES('2026-01-01T00:00:00Z', 'j', 'L1', 'ci-rerun', ?)",
                 f"{OTHER_HEAD} test (3.14): runs 77 jobs 1")
        self.set_checks(RED, after_rerun=GREEN)
        self.advance(10)
        self.drive()
        self.assertEqual(len(self.reruns()), 1)
        self.assertEqual(self.parked(), [])
        self.assertTrue(self.last()["detail"].startswith("ci-rerun:"))

    def test_no_run_link_parks(self):
        self.waiting_pr()
        self.set_checks(RED_NO_LINK)
        self.advance(10)
        self.drive()
        self.assertEqual(self.last()["event"], "land-ci-failed")
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.reruns(), [])

    def test_refused_rerun_parks(self):
        self.waiting_pr()
        self.set_checks(RED, refuse_rerun="run 77 cannot be rerun")
        self.advance(10)
        self.drive()
        self.assertEqual(self.last()["event"], "land-ci-failed")
        self.assertIn("rerun failed", self.last()["detail"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.rerun_events(), [])

    def test_first_land_reruns(self):
        self.gh(checks=RED)
        self.approved()
        self.drive()
        self.assertEqual(self.reruns(), [["77", True]])
        self.assertTrue(self.last()["detail"].startswith("ci-rerun:"))
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))


class RepairRedCI(harness.Land):
    """#375: a loop parked after its PR was opened is repaired with `ork loop resume L1 --phase green`: the pr_open
    attempt is live again, so the verify after the repair is recorded."""

    def set_checks(self, checks):
        s = json.loads(harness.read_file(self.gh_state))
        for pr in s["prs"].values():
            pr["checks"] = checks
        self.gh(prs=s["prs"])

    def state_of_attempt(self):
        [(state,)] = self.sql("SELECT state FROM attempts")
        return state

    def moves(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='live' AND detail LIKE '%resumed in%'")

    def rounds_run(self):
        return self.sql("SELECT COUNT(*) FROM loop_units WHERE kind='round'")[0][0]

    def park_red(self):
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.advance(10)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.state_of_attempt(), "pr_open")

    def red_ci_after_real_rounds(self):
        k1 = {"id": "K1", "text": "x is set", "proof": "manual", "how": "read src/x.py", "generatable": False}
        green = [{"write": {"src/x.py": f"x = {i}\n"},
                  "out": harness.result({"status": "done", "summary": f"green {i}", "disputes": []})} for i in (1, 2)]
        review = {"out": harness.result({"status": "done", "verdict": "pass", "findings": [], "gaming_check": [],
                                 "coverage": [{"criterion": "K1", "manual": "m"}]})}
        met = {"out": harness.result({"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"}],
                              "request_met": "met", "evidence": "all met"})}
        self.scenario("contract", [{"out": harness.result({"status": "done", "criteria": [k1], "deps": []})}])
        self.scenario("green", green)
        self.scenario("review", [review] * 2)
        self.scenario("acceptance", [met] * 2)
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        aid = self.started()[0]
        self.gh(checks=RED, after_rerun=RED_AGAIN)
        self.park_red()
        return aid

    def red_ci(self):
        self.gh(checks=RED, after_rerun=RED_AGAIN)
        aid, wt, head = self.approved()
        self.park_red()
        return aid, head

    def assert_merged(self):
        self.assertEqual(list(self.prs()), ["1"])
        self.assertEqual(json.loads(harness.read_file(self.gh_state))["n"], 1)
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.state_of_attempt(), "merged")

    def park_with(self, phase, attempt_state):
        self.sql("UPDATE loops SET phase=?, state='parked', park_reason='failed-twice' WHERE id=1", phase)
        self.sql("UPDATE attempts SET state=?", attempt_state)


class Issue375RepairRedCI(RepairRedCI):
    def test_resume_green_repairs_and_merges_the_same_pr(self):
        aid = self.red_ci_after_real_rounds()
        [(first,)] = self.sql("SELECT head FROM attempts")
        parked_at = self.units()[-1][0]
        self.ork("loop", "resume", "L1", "--phase", "green")
        self.assertEqual(self.state_of_attempt(), "live")
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.assertEqual(self.moves(), [(aid, "L1 resumed in green")])
        self.set_checks(GREEN)
        self.drive()
        after = [(role, outcome) for seq, _, role, outcome in self.units() if seq > parked_at]
        for role in ("green", "verify", "review", "acceptance", "land"):
            self.assertIn((role, "ok"), after)
        self.assertEqual({outcome for _, outcome in after}, {"ok"}, after)
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        [(new,)] = self.sql("SELECT head FROM attempts")
        self.assertNotEqual(new, first)
        self.assertEqual(self.prs()["1"]["headRefOid"], new)
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "rev-parse", "main^2"), new)
        self.assert_merged()

    def test_plain_resume_of_a_loop_parked_in_verify_records_the_verify(self):
        aid, head = self.red_ci()
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'green')", head)
        self.sql("UPDATE loops SET phase='verify', state='parked', park_reason='failed-twice' WHERE id=1")
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.state_of_attempt(), "live")
        self.assertEqual(self.moves(), [(aid, "L1 resumed in verify")])
        self.tick()
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE loop=1 AND outcome IS NULL")
        self.wait_rc(1, seq)
        self.collect()
        self.assertEqual(self.units()[-1][2:], ("verify", "ok"))
        self.assertEqual(self.state_of_attempt(), "verified")
        self.assertEqual(self.loop_row()[:2], ("review", "running"))

    def test_plain_resume_of_the_red_ci_park_stays_in_land(self):
        self.red_ci()
        rounds = self.rounds_run()
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.loop_row()[0], "land")
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.drive()
        self.assertEqual(self.loop_row()[0], "land")
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.assertEqual(self.moves(), [])
        self.assertEqual(self.rounds_run(), rounds)

    def test_resume_of_a_paused_merge_wait_keeps_pr_open(self):
        self.gh(checks=PENDING)
        self.approved()
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.ork("loop", "pause", "L1")
        self.assertEqual(self.loop_row()[:2], ("land", "paused"))
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.loop_row()[:2], ("land", "running"))
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.assertEqual(self.moves(), [])

    def test_resume_review_keeps_pr_open_and_merges(self):
        self.red_ci_after_real_rounds()
        self.set_checks(GREEN)
        self.ork("loop", "resume", "L1", "--phase", "review")
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.drive()
        self.assertEqual(self.moves(), [])
        self.assert_merged()

    def test_resume_moves_a_pr_open_attempt_only_when_verify_is_ahead(self):
        self.approved()
        ahead = ("start", "contract", "red", "green", "verify", "judge")
        for phase in ahead + ("review", "acceptance", "land", "sync", "distill"):
            with self.subTest(phase=phase):
                self.park_with(phase, "pr_open")
                self.ork("loop", "resume", "L1", "--phase", phase)
                self.assertEqual(self.state_of_attempt(), "live" if phase in ahead else "pr_open")

    def test_resume_keeps_an_attempt_that_is_not_pr_open(self):
        self.approved()
        for state in ("live", "verified", "approved"):
            for phase in ("green", "verify"):
                with self.subTest(state=state, phase=phase):
                    self.park_with(phase, state)
                    self.ork("loop", "resume", "L1", "--phase", phase)
                    self.assertEqual(self.state_of_attempt(), state)
                    self.assertEqual(self.moves(), [])


class Issue375OtherPhaseStep(harness.Land):
    """#375: a loop retries a lost, timed-out or failed step only while it is in the phase of that step."""

    set_checks = RepairRedCI.set_checks
    state_of_attempt = RepairRedCI.state_of_attempt
    red_ci_after_real_rounds = RepairRedCI.red_ci_after_real_rounds
    assert_merged = RepairRedCI.assert_merged

    def park_red(self):
        """Where red_ci_after_real_rounds parks, here with no red CI: the PR waits with pending checks, then gh is
        gone, so the land step fails twice."""
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.set_checks(PENDING)
        gh = self.env["ORK_GH"]
        os.rename(gh, gh + ".away")
        self.advance(10)
        self.drive()
        os.rename(gh + ".away", gh)
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        self.assertEqual(self.state_of_attempt(), "pr_open")

    def resume_after_failed_land(self, *phase):
        """Park with a failed land step, resume, drive to the end; returns the id of the last failed land step and
        the (id, kind, role, outcome, retry_of) of every unit after it."""
        self.red_ci_after_real_rounds()
        [(last, seq, role, outcome)] = self.sql("SELECT id, seq, role, outcome FROM loop_units ORDER BY seq DESC"
                                                " LIMIT 1")
        self.assertEqual((role, outcome), ("land", "failed"))
        self.set_checks(GREEN)
        self.ork("loop", "resume", "L1", *phase)
        self.drive()
        after = self.sql("SELECT id, kind, role, outcome, retry_of FROM loop_units WHERE loop=1 AND seq>?"
                         " ORDER BY seq", seq)
        self.assertEqual({u[3] for u in after}, {"ok"}, after)
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assert_merged()
        return last, after

    def test_resume_green_runs_the_green_round_and_merges_the_same_pr(self):
        _, after = self.resume_after_failed_land("--phase", "green")
        self.assertEqual(after[0][1:3], ("round", "green"))

    def test_resume_verify_runs_verify_and_merges_the_same_pr(self):
        _, after = self.resume_after_failed_land("--phase", "verify")
        self.assertEqual(after[0][1:3], ("step", "verify"))
        self.assertIsNone(after[0][4])

    def test_plain_resume_retries_the_land_step(self):
        last, after = self.resume_after_failed_land()
        self.assertEqual(after[0][1:3], ("step", "land"))
        self.assertEqual(after[0][4], last)

    def add_step(self, phase, role, outcome):
        [(seq,)] = self.sql("SELECT MAX(seq) + 1 FROM loop_units WHERE loop=1")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome)"
                 " VALUES(1, ?, 'step', ?, ?, ?, ?, ?, ?)",
                 seq, role, phase, f"ork-L1-u{seq}", self.udir(1, seq), harness.iso(0), outcome)
        [(uid,)] = self.sql("SELECT id FROM loop_units WHERE loop=1 AND seq=?", seq)
        return uid

    def due_in(self, phase):
        """steps.step_due of L1 in phase, the retry unit given as its id."""
        self.sql("UPDATE loops SET phase=? WHERE id=1", phase)
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        try:
            due = steps.step_due(c, c.execute("SELECT * FROM loops WHERE id=1").fetchone())
            return due and (due[0], due[1] and due[1]["id"])
        finally:
            c.close()

    def test_a_step_of_another_phase_is_not_retried(self):
        self.started()
        for outcome in ("failed", "lost", "timeout"):
            for started_in, role, phase, want in (("land", "land", "verify", ("verify", None)),
                                                  ("land", "land", "sync", ("sync", None)),
                                                  ("land", "land", "review", None),
                                                  ("verify", "verify", "land", ("land", None))):
                with self.subTest(outcome=outcome, role=role, phase=phase):
                    self.add_step(started_in, role, outcome)
                    self.assertEqual(self.due_in(phase), want)

    def test_a_step_of_the_current_phase_is_retried(self):
        self.started()
        for outcome in ("failed", "lost", "timeout"):
            for phase, role in (("verify", "verify"), ("sync", "sync"), ("land", "land"), ("green", "commit")):
                with self.subTest(outcome=outcome, role=role, phase=phase):
                    uid = self.add_step(phase, role, outcome)
                    self.assertEqual(self.due_in(phase), (role, uid))


NET_LINE = "fatal: unable to access 'https://github.com/x/y.git/': Could not resolve host: github.com"
GH_NET = "error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com"
PATTERNS = (
    "Could not resolve host", "Failed to connect", "Connection timed out", "Connection reset", "Connection refused",
    "Operation timed out", "The requested URL returned error: 5", "TLS handshake",
    "Temporary failure in name resolution", "Name or service not known", "Network is unreachable",
    "No route to host", "error connecting to", "no such host", "Bad Gateway", "Service Unavailable",
    "Gateway Timeout", "HTTP 502", "HTTP 503", "HTTP 504", "rate limit", "i/o timeout",
)
SHIM = """#!/bin/sh
D=%s
prev=
sub=
for a in "$@"; do
  if [ "$prev" = "-C" ] || [ "$prev" = "-c" ]; then prev=; continue; fi
  case "$a" in
    -C|-c) prev=$a;;
    -*) ;;
    *) sub=$a; break;;
  esac
done
if [ "$sub" = fetch ]; then
  s=$(cat "$D/skip" 2>/dev/null || echo 0)
  f=$(cat "$D/fail" 2>/dev/null || echo 0)
  if [ "$s" -gt 0 ]; then
    echo $((s-1)) > "$D/skip"
  elif [ "$f" -gt 0 ]; then
    echo $((f-1)) > "$D/fail"
    cat "$D/msg" >&2
    exit 128
  fi
fi
exec %s "$@"
"""


class Issue197NetworkTransient(harness.Land):
    PENDING = [{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}]
    PASS = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]

    def setUp(self):
        super().setUp()
        self.shimdir = os.path.join(self.d, "gitshim")
        os.makedirs(self.shimdir)
        git = os.path.join(self.shimdir, "git")
        with open(git, "w") as f:
            f.write(SHIM % (shlex.quote(self.shimdir), shlex.quote(shutil.which("git"))))
        os.chmod(git, 0o755)
        self.ork("config-set", "loop.step_path", f"{self.shimdir}:~/.local/bin:/usr/local/bin:/usr/bin:/bin")

    def fetch_fails(self, count, msg=NET_LINE, skip=0):
        for name, text in (("fail", str(count)), ("skip", str(skip)), ("msg", msg + "\n")):
            with open(os.path.join(self.shimdir, name), "w") as f:
                f.write(text)

    def land_outcomes(self):
        return [r[0] for r in self.sql("SELECT outcome FROM loop_units WHERE role='land' ORDER BY seq")]

    def out(self, seq):
        return json.loads(harness.read_file(os.path.join(self.udir(1, seq), "out.json")))

    def land_outs(self):
        outs = [self.out(s) for (s,) in self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' "
                                                 "ORDER BY seq")]
        return [o for o in outs if o["event"] != "trial-due"]

    def assert_never_parked(self):
        self.assertNotEqual(self.loop_row()[1], "parked")
        self.assertEqual(self.events("parked"), [])
        everything = json.dumps(self.sql("SELECT kind, detail FROM events")) + json.dumps(
            self.sql("SELECT park_reason, state FROM loops"))
        self.assertNotIn("failed-twice", everything)

    def test_approved_path_waits_then_lands(self):
        self.approved()
        self.fetch_fails(1)
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting()[1], "merge")
        self.assertEqual(self.land_outcomes(), ["ok"])
        [v] = self.land_outs()
        self.assertEqual(v["event"], "merge-pending")
        self.assertTrue(v["detail"].startswith("network: "))
        self.assertIn("Could not resolve host", v["detail"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        self.advance(10)
        self.drive(6)
        self.assertEqual(self.verdicts(), ["merge-pending", "merged"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assert_never_parked()

    def test_pr_open_path_waits_and_doubles_backoff(self):
        self.gh(checks=self.PENDING)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        since, kind, backoff = self.waiting()
        self.assertEqual((kind, backoff), ("merge", 10))
        self.fetch_fails(1)
        self.advance(10)
        self.drive()
        last = self.land_outs()[-1]
        self.assertEqual(last["event"], "merge-pending")
        self.assertTrue(last["detail"].startswith("network: "))
        self.assertEqual(self.waiting(), (since, "merge", 20))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        s = json.loads(harness.read_file(self.gh_state))
        s["prs"]["1"]["checks"] = self.PASS
        self.gh(prs=s["prs"])
        self.advance(20)
        self.drive(7)
        self.assertEqual(self.verdicts()[-1], "merged")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assert_never_parked()

    def test_later_fetch_in_cmd_land_is_network_too(self):
        self.approved()
        self.fetch_fails(1, skip=3)
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.land_outcomes(), ["ok", "ok"])
        [v] = self.land_outs()
        self.assertEqual(v["event"], "merge-pending")
        self.assertTrue(v["detail"].startswith("network: "))
        self.assertIn(self.sql("SELECT state FROM attempts")[0][0], ("approved", "pr_open"))
        self.advance(10)
        self.drive(6)
        self.assertEqual(self.verdicts()[-1], "merged")
        self.assert_never_parked()

    def test_network_error_in_the_trial_step(self):
        self.approved()
        self.fetch_fails(1, skip=1)
        self.scenario("distill", [{"hang": True}])
        self.drive(3)
        since = self.waiting()[0]
        self.wait_rc(1, 3)
        self.advance(5)
        self.drive()
        v = self.out(3)
        self.assertEqual(v["event"], "merge-pending")
        self.assertTrue(v["detail"].startswith("network: "), v)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting(), (since, "merge", 10))
        self.advance(9)
        self.drive()
        self.assertEqual(len(self.units()), 3)
        self.advance(1)
        self.drive(7)
        self.assertEqual(harness.TrialSteps.steps(self), [
            ("land", "trial-due"), ("trial", "merge-pending"), ("land", "trial-due"), ("trial", "trial-pass"),
            ("land", "merged")])
        self.assert_never_parked()

    def test_non_network_fetch_failure_still_fails(self):
        self.approved()
        self.fetch_fails(1000, msg="fatal: couldn't find remote ref loop-fixes")
        self.drive()
        self.assertEqual(self.land_outcomes(), ["failed", "failed"])
        self.assertEqual(self.loop_row()[1], "parked")
        self.assertIn("failed-twice", self.loop_row()[2])

    def test_gh_network_error_is_classified_on_the_full_text(self):
        self.gh(refuse=GH_NET)
        self.approved()
        self.drive()
        for backoff in (10, 20, 40, 60, 60, 60):
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
            self.assertEqual(self.waiting()[2], backoff)
            self.advance(backoff)
            self.drive()
        outs = self.land_outs()
        self.assertEqual(len(outs), 7)
        for v in outs:
            self.assertEqual(v["event"], "merge-pending")
            self.assertTrue(v["detail"].startswith("network: error connecting to"), v)
            self.assertNotIn("refusal", v)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assert_never_parked()

    def test_network_classification(self):
        self.assertEqual(pullrequest.NETWORK, PATTERNS)
        for p in PATTERNS:
            for text in (p, p.upper(), p.lower()):
                line = f"git said: {text} while talking"
                self.assertEqual(pullrequest._network(f"fatal: ok\n{line}\nnext line"), line)
        self.assertEqual(pullrequest._network(GH_NET), "error connecting to api.github.com")
        self.assertEqual(pullrequest._network(NET_LINE), NET_LINE)
        for text in ("", "fatal: couldn't find remote ref x", "Permission denied (publickey)"):
            self.assertIsNone(pullrequest._network(text))
        for code in (401, 403, 404):
            self.assertIsNone(pullrequest._network(
                f"fatal: unable to access 'https://github.com/x/y.git/': The requested URL returned error: {code}"))
        self.assertEqual(pullrequest._network("x\nThe requested URL returned error: 503\ny"),
                         "The requested URL returned error: 503")

    def test_step_land_classification(self):
        failed = core.Failed
        with unittest.mock.patch.object(land, "_land", side_effect=failed(NET_LINE)):
            self.assertEqual(land.step_land(None, None),
                             {"event": "merge-pending", "detail": f"network: {NET_LINE}"})
        trial = failed("TRIAL MERGE FAILED (not the attempt's fault)\nConnection refused")
        marked = failed("SETUP failed\nConnection refused")
        marked.no_network = True
        plain = failed("fatal: couldn't find remote ref x")
        refused = core.Refused("PR #1 is closed without merge\nConnection refused")
        for exc in (trial, marked, plain, refused):
            with unittest.mock.patch.object(land, "_land", side_effect=exc):
                with self.assertRaises(type(exc)) as cm:
                    land.step_land(None, None)
                self.assertIs(cm.exception, exc)


if __name__ == "__main__":
    unittest.main()
