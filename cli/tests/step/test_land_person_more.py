#!/usr/bin/env python3
"""More tests for loop.merge_by=person, beside test_land_person.py.
Run: python3 -I cli/tests/step/test_land_person_more.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import test_land_person as fixed
from test_land_person import HOUR, PASS, WAIT

WORDS = {"close": "closed", "rebase": "was merged", "release": "was merged into release"}


def helpers(forge):
    """The helpers of the fixed test for one forge, without its tests."""
    return {name: value for cls in (fixed.Person, forge) for name, value in vars(cls).items()
            if not name.startswith(("test_", "__")) and name != "setUp"}


class Case:
    def setUp(self):
        super().setUp()
        self.ork("config-set", "loop.tick_s", "86400")
        self.head = self.begin()
        [(self.branch,)] = self.sql("SELECT branch FROM attempts")

    def settle_in(self):
        self.drive()
        self.waits(0)

    def act(self, what):
        self.push_other("src/other.txt", "o\n")
        if what == "close":
            self.close()
            return
        if what in ("rebase", "update"):
            self.update("rebase" if what == "rebase" else "merge", "-q", *([] if what == "rebase" else ["--no-edit"]))
        if what == "release":
            self.origin_git("branch", "release", "main")
            self.pr(base="release")
        self.merge()

    def ended(self, what, told):
        attempt = self.sql("SELECT state FROM attempts WHERE n=1")[0][0]
        if what in ("update", "plain"):
            self.assertEqual((attempt, self.loop_row()[1]), ("merged", "done"), self.said())
            return
        self.assertIn(self.loop_row()[1], ("parked", "cancelled"), self.said())
        self.assertNotEqual(attempt, "merged")
        self.assertEqual(len(self.said()), told, self.said())
        self.assertIn("#1", self.said()[-1])
        self.assertIn(WORDS[what], self.said()[-1])

    def outcome(self, what, ready, reconcile):
        self.settle_in()
        if ready:
            self.ready()
        told = len(self.said())
        self.act(what)
        if reconcile:
            self.ork("reconcile", "j")
        self.poll(HOUR, 24 * HOUR, 24 * HOUR)
        self.ended(what, told + 1)


class Seen(Case):
    """Who sees first what the person did: ork reconcile or the look of the loop."""

    def test_reconcile_sees_it_first_after_close(self):
        self.outcome("close", True, True)

    def test_reconcile_sees_it_first_after_rebase(self):
        self.outcome("rebase", True, True)

    def test_reconcile_sees_it_first_after_release(self):
        self.outcome("release", True, True)

    def test_reconcile_sees_it_first_after_update(self):
        self.outcome("update", True, True)

    def test_merge_at_the_verified_head(self):
        self.outcome("plain", True, False)


class Early(Case):
    """A close or a merge before the pull request is ready."""

    def test_close_before_ready(self):
        self.outcome("close", False, False)

    def test_update_and_merge_before_ready(self):
        self.outcome("update", False, False)

    def test_rebase_and_merge_before_ready(self):
        self.outcome("rebase", False, False)


class Due(Case):
    """The look at the time of the reminder."""

    def to_due(self):
        self.settle_in()
        self.ready()
        self.poll(HOUR, HOUR - 600)

    def test_no_reminder_for_a_pull_request_merged_before_it_is_due(self):
        self.to_due()
        self.merge()
        told = len(self.said())
        self.poll(HOUR)
        self.ended("plain", 0)
        self.assertFalse([t for t in self.said()[told:] if "still open" in t], self.said())

    def test_no_reminder_for_a_pull_request_closed_before_it_is_due(self):
        self.to_due()
        self.close()
        told = len(self.said())
        self.poll(HOUR)
        self.ended("close", told + 1)

    def test_a_failed_look_at_the_due_time_writes_the_reminder_later(self):
        self.to_due()
        told = len(self.said())
        for _ in self.bad_looks():
            self.poll(HOUR)
            self.waits(told)
        self.poll(HOUR)
        self.waits(told + 1)


class Looks(Case):
    def test_looks_are_5_to_60_minutes_apart(self):
        self.settle_in()
        self.ready()
        first = len(self.roles())
        for step in range(125):
            if step == 40:
                bad = self.bad_looks()
                next(bad)
            if step == 64:
                for _ in bad:
                    pass
            self.poll(150)
        starts = [harness.epoch(s) for (s,) in self.sql("SELECT started FROM loop_units WHERE role='land' AND seq>=?"
                                                         " ORDER BY seq", self.units()[first - 1][0])]
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        self.assertGreater(len(gaps), 4)
        self.assertGreaterEqual(min(gaps), 300, gaps)
        self.assertLessEqual(max(gaps), 3750, gaps)


def forge(case, base, person, **own):
    name = base.__name__ + case.__name__
    return type(name, (case, base), {**helpers(person), **own})


def github_fails(self):
    gh = self.env["ORK_GH"]
    os.rename(gh, gh + ".good")
    with open(gh, "w") as f:
        f.write("#!/bin/sh\necho oops >&2; exit 1\n")
    os.chmod(gh, 0o755)
    yield
    os.replace(gh + ".good", gh)


for case in (Seen, Early, Due, Looks):
    for made in (forge(case, harness.Land, fixed.GitHub, bad_looks=github_fails),
                 forge(case, harness.GiteaLand, fixed.Gitea)):
        globals()[made.__name__] = made
del made


class Once(harness.Land):
    """GitHub cases that need their own start."""

    def loop(self, checks=PASS, *sets, path="src/land.txt"):
        self.ork("config-set", "loop.tick_s", "86400")
        self.ork("config-set", "loop.merge_by", "person")
        self.gh(checks=checks)
        open(os.path.join(self.d, "gh-calls"), "a").close()
        return self.approved(path, "l\n", *sets)

    def said(self):
        return [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def poll(self, *seconds):
        for s in seconds:
            self.advance(s)
            self.drive()

    def held(self):
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.assertNotIn('["pr", "merge"', harness.read_file(os.path.join(self.d, "gh-calls")))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertNotEqual(self.loop_row()[1], "parked", self.said())

    def test_checks_green_at_once(self):
        for method in ("merge", "squash"):
            with self.subTest(method=method):
                if method == "squash":
                    self.ork("config-set", "loop.merge_method", method)
                    self.tearDown()
                    self.doCleanups()
                    self.setUp()
                    self.ork("config-set", "loop.merge_method", method)
                self.loop()
                self.drive()
                self.poll(60, 60, 60)
                self.held()
                self.assertEqual(len(self.said()), 1, self.said())
                self.assertIn("#1", self.said()[0])

    def test_reconcile_does_not_merge_while_paused(self):
        self.loop()
        self.drive()
        self.poll(60)
        self.ork("loop", "pause", "L1")
        self.ork("reconcile", "j")
        self.held()

    def test_a_missing_expected_check_is_not_ready(self):
        self.loop(PASS, "loop.ci.expect=other")
        self.drive()
        self.poll(*[120] * 3)
        self.assertEqual(self.said(), [])
        self.poll(HOUR, HOUR)
        self.assertEqual(self.loop_row()[1:3], ("parked", "ci-missing"), self.said())

    def test_pending_checks_still_park_at_the_limit(self):
        self.loop(WAIT)
        self.drive()
        self.poll(25 * HOUR, HOUR)
        self.assertEqual(self.loop_row()[1:3], ("parked", "merge-wait-max"), self.said())

    def test_a_ready_pull_request_past_the_limit_is_not_parked_while_running(self):
        self.loop()
        self.drive()
        self.poll(60)
        self.sql("UPDATE loops SET state='running', wait_since='2000-01-01T00:00:00Z'")
        self.poll(60)
        self.assertNotEqual(self.loop_row()[1], "parked", self.said())

    def test_an_open_pull_request_with_a_new_base_is_only_watched(self):
        self.loop()
        self.drive()
        self.poll(60)
        units = len(self.units())
        self.origin_git("branch", "release", "main")
        prs = self.prs()
        prs["1"]["base"] = "release"
        self.gh(prs=prs)
        self.poll(HOUR, HOUR, HOUR)
        self.held()
        self.assertEqual({r for r, _ in self.roles()[units:]}, {"land"})
        self.assertEqual(len(self.said()), 2, self.said())

    def test_a_loop_of_an_older_ork_merges_by_itself(self):
        self.loop(WAIT)
        config = json.loads(self.sql("SELECT config FROM loops")[0][0])
        del config["loop.merge_by"]
        self.sql("UPDATE loops SET config=?", json.dumps(config))
        self.drive()
        prs = self.prs()
        prs["1"]["checks"] = PASS
        self.gh(prs=prs)
        self.poll(60, 60, 60)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)], self.said())
        self.assertNotEqual(self.loop_row()[1], "parked")
        self.assertFalse([t for t in self.said() if "ready" in t], self.said())

    def origin_git(self, *args):
        return harness.run("git", "--git-dir", self.origin, *args)


class Local(harness.Land):
    landing = "local"

    def test_a_local_job_merges_by_itself(self):
        self.ork("config-set", "loop.merge_by", "person")
        head = self.approved()[2]
        self.drive()
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        harness.run("git", "-C", self.repo, "merge-base", "--is-ancestor", head, "main")
        self.assertFalse(self.sql("SELECT 1 FROM outbox WHERE kind='notify' AND"
                                  " json_extract(payload, '$.reason') LIKE 'merge-%'"))


class Wrong(harness.LoopJob):
    def test_every_level_refuses_a_wrong_value(self):
        for args in (("plan-set", "j", "--loop", "loop.merge_by=nobody"),
                     ("task-set", "j", "1", "--loop", "loop.merge_by=nobody")):
            with self.subTest(args=args[0]):
                self.assertIn("got 'nobody'", self.ork(*args, code=2))


if __name__ == "__main__":
    unittest.main()
