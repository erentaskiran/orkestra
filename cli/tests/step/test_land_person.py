#!/usr/bin/env python3
"""Tests for cli/orkloop/step/land.py: loop.merge_by=person leaves the merge of the pull request to a person.
Run: python3 -I cli/tests/step/test_land_person.py -v"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

HOUR = 3600
PASS = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]
WAIT = [{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}]


class Person:
    push_other = harness.SyncBase.push_other
    set_mem = harness.MergeClock.set_mem

    def setUp(self):
        """A tick may come a day after the last one, else ork takes the time between for a pause of the runner."""
        super().setUp()
        self.ork("config-set", "loop.tick_s", "86400")

    def said(self):
        return [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def poll(self, seconds):
        self.advance(seconds)
        self.drive()

    def waits(self, told):
        """The loop is not parked, the attempt is open after one trial, and told notifications were written."""
        phase, state, reason = self.loop_row()[:3]
        self.assertEqual((phase, reason), ("land", None), self.said())
        self.assertTrue(state.startswith("waiting:"), state)
        self.assertEqual(self.sql("SELECT state FROM attempts WHERE n=1"), [("pr_open",)])
        self.assertEqual({role for role, _ in self.roles()}, {"start", "land", "trial"})
        self.assertEqual(len(self.trials()), 1, self.roles())
        self.assertEqual(len(self.said()), told, self.said())

    def ready(self):
        """Look until ork has told something new; it names the pull request."""
        told = len(self.said())
        for _ in range(4):
            self.poll(60)
            if len(self.said()) > told:
                break
        self.waits(told + 1)
        self.assertIn("#1", self.said()[-1])

    def merged(self):
        self.assertEqual(self.sql("SELECT state FROM attempts WHERE n=1"), [("merged",)], self.said())
        self.assertEqual(self.loop_row()[:2], ("done", "done"), self.said())


class GitHub(Person, harness.Land):
    def setUp(self):
        super().setUp()
        self.ork("config-set", "loop.merge_by", "person")
        self.gh(checks=WAIT)
        self.head = self.approved()[2]
        [(self.branch,)] = self.sql("SELECT branch FROM attempts")

    def pr(self, **change):
        prs = self.prs()
        prs["1"].update(change)
        self.gh(prs=prs)

    def origin_git(self, *args):
        return harness.run("git", "--git-dir", self.origin, *args)

    def test_it_only_watches_until_a_person_merges(self):
        self.ork("task-add", "j", "20", "--title", "next", "--accept", "true", "--after", "1")
        self.ork("loop", "enqueue", "j", "20")
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.scenario("contract", [{"hang": True}])
        self.drive()
        self.waits(0)
        self.poll(3 * HOUR)
        self.waits(1)
        self.pr(checks=PASS)
        self.ready()
        self.push_other("src/other.txt", "o\n")
        self.pr(checks=harness.RED)
        self.poll(HOUR)
        self.poll(HOUR - 60)
        self.waits(2)
        self.poll(120)
        self.waits(3)
        self.assertIn("#1", self.said()[-1])
        broken = os.path.join(self.d, "broken-pr-view")
        with open(broken, "w"):
            self.poll(HOUR)
        os.remove(broken)
        self.set_mem(4)
        self.poll(30 * HOUR)
        self.poll(HOUR)
        self.waits(3)
        self.set_mem(16)
        self.poll(HOUR)
        self.ork("reconcile", "j")
        self.waits(3)
        state = json.loads(harness.read_file(self.gh_state))
        self.assertEqual((state["prs"]["1"]["state"], state.get("reruns")), ("OPEN", None))
        self.assertEqual(self.origin_git("rev-parse", self.branch), self.head)
        self.assertEqual(self.sql("SELECT state FROM loops WHERE id=2"), [("queued",)])
        self.person_updates_and_merges()
        self.poll(HOUR)
        self.merged()
        self.assertEqual(self.sql("SELECT state FROM loops WHERE id=2"), [("running",)])

    def person_updates_and_merges(self):
        """As the button "Update branch" does it, then the merge at that new head."""
        other = os.path.join(self.d, "other")
        for args in (("fetch", "-q"), ("checkout", "-q", self.branch), ("merge", "-q", "--no-edit", "origin/main"),
                     ("push", "-q", "origin", f"HEAD:{self.branch}", "HEAD:refs/pull/1/head")):
            subprocess.run(["git", "-C", other, *args], env=self.env, check=True)
        new = self.origin_git("rev-parse", self.branch)
        self.assertNotEqual(new, self.head)
        subprocess.run([self.env["ORK_GH"], "pr", "merge", "1", "--match-head-commit", new], env=self.env, check=True)

    def test_a_closed_pull_request_is_told_once_and_stays_closed(self):
        self.drive()
        self.pr(checks=PASS)
        self.ready()
        self.pr(state="CLOSED")
        for hours in (1, 24, 24):
            self.poll(hours * HOUR)
        self.assertIn(self.loop_row()[1], ("parked", "cancelled", "done"))
        self.assertEqual(self.sql("SELECT state FROM attempts WHERE n=1"), [("kept",)])
        self.assertEqual(len(self.said()), 2, self.said())
        self.assertIn("#1", self.said()[-1])
        self.assertIn("closed", self.said()[-1])
        self.assertEqual([(n, pr["state"]) for n, pr in self.prs().items()], [("1", "CLOSED")])


class Gitea(Person, harness.GiteaLand):
    def test_a_job_leaves_the_merge_to_a_person(self):
        head = self.approved("src/land.txt", "l\n", "loop.merge_by=person")[2]
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.waits(0)
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.ready()
        self.push_other("src/other.txt", "o\n")
        self.poll(HOUR)
        self.poll(30 * HOUR)
        self.waits(2)
        self.assertFalse(self.gitea.prs[1]["merged"])
        self.gitea.merge(1)
        self.poll(HOUR)
        self.merged()


class Setting(harness.LoopJob):
    def test_the_levels_the_default_and_a_wrong_value(self):
        key = "loop.merge_by"
        self.assertEqual(self.cfg().get(key), {"value": "ork", "level": "default"})
        self.assertIn("got 'nobody'", self.ork("config-set", key, "nobody", code=2))
        for level, value, args in (("P", "person", ("config-set", key, "person")),
                                   ("J", "ork", ("plan-set", "j", "--loop", f"{key}=ork")),
                                   ("T", "person", ("task-set", "j", "1", "--loop", f"{key}=person"))):
            self.ork(*args)
            self.assertEqual(self.cfg().get(key), {"value": value, "level": level})


if __name__ == "__main__":
    unittest.main()
