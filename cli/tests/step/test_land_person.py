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
BAD_GH = ("echo oops >&2; exit 1", "echo '<html>sign in to the network</html>'", "kill -9 $PPID")


class Person:
    """The tests for both forges. A class for one of them says how a person and the CI act there."""
    push_other = harness.SyncBase.push_other
    set_mem = harness.MergeClock.set_mem

    def setUp(self):
        """A tick may come a day after the last one, else ork takes the time between for a pause of the runner."""
        super().setUp()
        self.ork("config-set", "loop.tick_s", "86400")
        self.head = self.begin()
        [(self.branch,)] = self.sql("SELECT branch FROM attempts")

    def said(self):
        return [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def poll(self, *seconds):
        for s in seconds:
            self.advance(s)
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
        """The checks pass; look until ork has told something new, which names the pull request."""
        told = len(self.said())
        self.checks(True)
        for _ in range(4):
            self.poll(60)
            if len(self.said()) > told:
                break
        self.waits(told + 1)
        self.assertIn("#1", self.said()[-1])

    def origin_git(self, *args):
        return harness.run("git", "--git-dir", self.origin, *args)

    def update(self, *command):
        """The person takes the moved base into the branch with this git command, as the button "Update branch" does."""
        other = os.path.join(self.d, "other")
        for args in (("fetch", "-q"), ("checkout", "-q", self.branch), (*command, "origin/main"),
                     ("push", "-qf", "origin", f"HEAD:{self.branch}", "HEAD:refs/pull/1/head")):
            subprocess.run(["git", "-C", other, *args], env=self.env, check=True, stdout=subprocess.DEVNULL)
        self.assertNotEqual(self.origin_git("rev-parse", self.branch), self.head)

    def test_it_only_watches_until_a_person_merges(self):
        self.ork("task-add", "j", "20", "--title", "next", "--accept", "true", "--after", "1")
        self.ork("loop", "enqueue", "j", "20")
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.scenario("contract", [{"hang": True}])
        self.drive()
        self.waits(0)
        self.poll(3 * HOUR)
        self.waits(1)
        self.ready()
        self.ork("reconcile", "j")
        self.waits(2)
        looks = len(self.roles())
        self.push_other("src/other.txt", "o\n")
        self.checks(False)
        self.poll(60, 60, 60, 60)
        self.assertEqual(len(self.roles()), looks, "ork looked again within 4 minutes")
        self.poll(HOUR, HOUR - 300)
        self.waits(2)
        self.poll(120)
        self.waits(3)
        self.assertIn("#1", self.said()[-1])
        for _ in self.bad_looks():
            self.poll(HOUR, HOUR, HOUR)
            self.waits(3)
        self.set_mem(4)
        self.poll(30 * HOUR, HOUR)
        self.waits(3)
        self.set_mem(16)
        self.poll(HOUR)
        self.waits(3)
        self.assertEqual(self.pulls()["1"]["state"].lower(), "open")
        self.assertEqual(self.origin_git("rev-parse", self.branch), self.head)
        self.assertEqual(self.sql("SELECT state FROM loops WHERE id=2"), [("queued",)])
        self.update("merge", "-q", "--no-edit")
        self.merge()
        self.origin_git("branch", "-D", self.branch)
        self.poll(HOUR)
        self.assertEqual(self.sql("SELECT state FROM attempts WHERE n=1"), [("merged",)], self.said())
        self.assertEqual(self.loop_row()[:2], ("done", "done"), self.said())
        self.assertEqual(self.sql("SELECT state FROM loops WHERE id=2"), [("running",)])

    def ends(self, act, words):
        """What a person does ends the wait without a merge that counts, and ork says so once, with words."""
        self.drive()
        self.ready()
        self.push_other("src/other.txt", "o\n")
        act()
        self.poll(HOUR, 24 * HOUR, 24 * HOUR)
        self.assertIn(self.loop_row()[1], ("parked", "cancelled"), self.said())
        self.assertNotEqual(self.sql("SELECT state FROM attempts WHERE n=1"), [("merged",)])
        self.assertEqual(len(self.said()), 2, self.said())
        self.assertIn("#1", self.said()[-1])
        self.assertIn(words, self.said()[-1])
        self.assertEqual(list(self.pulls()), ["1"])

    def test_a_closed_pull_request(self):
        self.ends(self.close, "closed")
        self.assertEqual(self.sql("SELECT state FROM attempts WHERE n=1"), [("kept",)])

    def test_a_merge_into_another_base(self):
        def act():
            self.origin_git("branch", "release", "main")
            self.pr(base="release")
            self.merge()
        self.ends(act, "was merged into release")

    def test_a_merge_without_the_verified_commits(self):
        def act():
            self.update("rebase", "-q")
            self.merge()
        self.ends(act, "was merged")


class GitHub(Person, harness.Land):
    def begin(self):
        self.ork("config-set", "loop.merge_by", "person")
        self.gh(checks=WAIT)
        return self.approved()[2]

    pulls = harness.Land.prs

    def pr(self, **change):
        prs = self.prs()
        prs["1"].update(change)
        self.gh(prs=prs)

    def checks(self, green):
        self.pr(checks=PASS if green else harness.RED)

    def close(self):
        self.pr(state="CLOSED")

    def merge(self):
        subprocess.run([self.env["ORK_GH"], "pr", "merge", "1", "--squash", "--match-head-commit",
                        self.origin_git("rev-parse", self.branch)], env=self.env, check=True)

    def bad_looks(self):
        """gh does not work: it fails, it prints a page of a proxy, it takes the step down with it."""
        gh = self.env["ORK_GH"]
        os.rename(gh, gh + ".good")
        for script in BAD_GH:
            with open(gh, "w") as f:
                f.write(f"#!/bin/sh\n{script}\n")
            os.chmod(gh, 0o755)
            yield
        os.replace(gh + ".good", gh)
        self.assertNotIn("reruns", json.loads(harness.read_file(self.gh_state)))


class Gitea(Person, harness.GiteaLand):
    def begin(self):
        return self.approved("src/land.txt", "l\n", "loop.merge_by=person")[2]

    def pulls(self):
        return {str(n): pr for n, pr in self.gitea.prs.items()}

    def pr(self, **change):
        self.gitea.prs[1].update(change)

    def checks(self, green):
        self.gitea.statuses[self.head] = [{"context": "CI", "status": "success" if green else "failure"}]

    def close(self):
        self.pr(state="closed")

    def merge(self):
        self.gitea.merge(1)

    def bad_looks(self):
        """The file with the token is away."""
        env = self.env["ORK_GITEA_ENV"]
        os.rename(env, env + ".good")
        yield
        os.rename(env + ".good", env)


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
