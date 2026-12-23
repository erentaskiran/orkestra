#!/usr/bin/env python3
"""Tests for scripts/orkloop/forge/pull.py.
Run: python3 -I tests/forge/test_pull.py -v"""
import contextlib
import json
import os
import shlex
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import gate
from orkloop.forge import pull


class LandChecks(harness.Base):
    """D15: ork land merges a GitHub PR only once every check on its verified head passed."""
    PENDING = {"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}
    PASS = {"name": "lint", "state": "SUCCESS", "bucket": "pass"}

    def gh(self, pr=None, **knobs):
        """Knobs of the fake gh's state file; with pr, knobs of that PR."""
        path = self.env["FAKE_GH_STATE"]
        s = {"n": 0, "prs": {}}
        if os.path.exists(path):
            with open(path) as f:
                s = json.load(f)
        (s["prs"][str(pr)] if pr else s).update(knobs)
        with open(path, "w") as f:
            json.dump(s, f)
        return s

    def state(self, aid):
        return json.loads(self.ork("attempt-show", aid))["state"]

    def test_pending_waits_and_reconcile_merges_once_all_pass(self):
        self.gh(checks=[self.PENDING, self.PASS])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("PR #1 open, waiting for checks: CI", self.ork("land", aid, "--squash"))
        self.assertEqual(self.state(aid), "pr_open")
        self.assertIn("PR #1 open, waiting for checks: CI", self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.gh(1, checks=[{"name": "CI", "state": "SKIPPED", "bucket": "skipping"}, self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("MERGED j/T1.1 as PR #1", out)
        self.assertIn("remove j/T1.1", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "MERGED")
        self.assertIn("squash", harness.run("git", "--git-dir", self.origin, "log", "-1", "--format=%s", "main"))

    def test_failed_or_cancelled_checks_refuse(self):
        self.gh(checks=[{"name": "CI", "state": "FAILURE", "bucket": "fail"}, self.PASS,
                        {"name": "deploy", "state": "CANCELLED", "bucket": "cancel"}, self.PENDING])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("PR #1 checks failed: CI, deploy", self.ork("land", aid, code=1))
        self.assertEqual(self.state(aid), "pr_open")
        self.assertIn("PR #1 checks failed: CI, deploy", self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")

    def test_no_checks_yet_waits_when_the_head_has_workflows(self):
        os.makedirs(os.path.join(self.repo, ".github", "workflows"))
        with open(os.path.join(self.repo, ".github", "workflows", "ci.yml"), "w") as f:
            f.write("on: pull_request\n")
        harness.run("git", "-C", self.repo, "add", ".")
        harness.run("git", "-C", self.repo, "commit", "-qm", "ci")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")
        self.gh(checks=[])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("PR #1 open, waiting for checks: none posted yet", self.ork("land", aid))
        self.assertIn("waiting for checks: none posted yet", self.ork("reconcile", "j"))
        self.gh(1, checks=[self.PASS])
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("reconcile", "j"))

    def test_no_checks_and_no_workflows_merges_at_once(self):
        self.gh(checks=[])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("land", aid))
        self.assertEqual(self.state(aid), "merged")

    def test_reconcile_refuses_a_moved_head(self):
        self.gh(checks=[self.PENDING])
        self.task(1)
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        self.gh(1, checks=[self.PASS])
        moved = self.work(at["wt"], "src/t1.txt", "after review\n")
        harness.run("git", "-C", at["wt"], "push", "-q", "origin", "HEAD:refs/heads/" + self.gh()["prs"]["1"]["head"])
        self.assertIn(f"PR head {moved[:12]} is not the verified head", self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(at["attempt"]), "pr_open")

    def test_reconcile_leaves_a_no_merge_pr_open(self):
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("not merged (--no-merge)", self.ork("land", aid, "--no-merge"))
        self.assertIn("pr_open -> pr_open", self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "pr_open")

    def test_squash_kept_after_failed_checks_rerun(self):
        self.gh(checks=[{"name": "CI", "state": "FAILURE", "bucket": "fail"}])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("PR #1 checks failed: CI", self.ork("land", aid, "--squash", code=1))
        self.gh(1, checks=[self.PASS])
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("reconcile", "j"))
        self.assertIn("squash", harness.run("git", "--git-dir", self.origin, "log", "-1", "--format=%s", "main"))


class Issue507OtherBase(harness.Base):
    PENDING, PASS, gh, state = LandChecks.PENDING, LandChecks.PASS, LandChecks.gh, LandChecks.state

    def test_a_pull_request_into_another_base_is_not_merged(self):
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main:refs/heads/dev")
        self.gh(checks=[self.PENDING])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.ork("land", aid)
        for pr_base, job_base in (("dev", "main"), ("main", "dev")):
            with self.subTest(pr=pr_base, job=job_base):
                self.gh(1, checks=[self.PASS], base=pr_base)
                self.ork("plan-set", "j", "--base", job_base)
                self.assertIn(f"PR #1 not merged: it goes into {pr_base}, and the base of job j is {job_base}",
                              self.ork("reconcile", "j"))
                self.assertEqual((self.gh()["prs"]["1"]["state"], self.state(aid)), ("OPEN", "pr_open"))
        self.ork("plan-set", "j", "--base", "main")
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("reconcile", "j"))

    def test_a_base_that_moves_during_the_trial_is_refused(self):
        job, at = {"repo": "/r", "id": "j", "base": "main", "landing": "pr"}, {"id": "j/T1.1", "pr": 4, "head": "a" * 40}
        base, calls = ["main"], []

        def gh(*args, **kwargs):
            calls.append(args[1])
            return 0, json.dumps({"headRefOid": at["head"], "baseRefName": base[0]} if args[1] == "view" else
                                 [dict(self.PASS)])
        with mock.patch.object(pull, "gh", side_effect=gh), mock.patch.object(pull.core, "event"), \
                self.assertRaisesRegex(pull.Failed, "it goes into dev, and the base of job j is main"):
            pull.pr_merge(mock.Mock(), job, at, "--merge", still=None, before_merge=lambda: base.__setitem__(0, "dev") or gate.request(None, job, at, None, None))
        self.assertEqual(calls, ["view", "checks", "view"])

    def test_an_answer_without_the_base_is_refused(self):
        job, at = {"repo": "/r", "id": "j", "base": "main"}, {"pr": 4, "head": "a" * 40}
        with mock.patch.object(pull, "gh", return_value=(0, json.dumps({"headRefOid": at["head"]}))), \
                self.assertRaisesRegex(pull.Failed, "it goes into \\?, and the base of job j is main"):
            pull.pr_checks(job, at)


class Issue507NoAutoMerge(harness.Base):
    PASS, gh, state = LandChecks.PASS, LandChecks.gh, LandChecks.state

    def test_a_refused_merge_is_not_queued_and_reconcile_asks_again(self):
        self.gh(checks=[self.PASS], require_checks=True)
        self.task(1)
        aid = self.through_review(1)["attempt"]
        for command in (("land", aid), ("reconcile", "j")):
            with self.subTest(command=command[0]):
                out = self.ork(*command, code=int(command[0] == "land"))
                self.assertIn("PR #1 not merged; ork reconcile asks again:\nrequired status checks pending\n", out)
                self.assertNotIn("add the `--", out)
                pr = self.gh()["prs"]["1"]
                self.assertEqual((pr["state"], "auto" in pr, self.state(aid)), ("OPEN", False, "pr_open"))
        self.gh(require_checks=False)
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("reconcile", "j"))

    def test_a_pull_request_that_was_closed_meanwhile_is_not_reported_as_merged(self):
        self.gh(checks=[self.PASS], merge_queue="CLOSED")
        self.task(1)
        aid = self.through_review(1)["attempt"]
        out = self.ork("land", aid, code=1)
        self.assertIn("PR #1 not merged: the attempt is kept (pr #1 closed without merge)", out)
        self.assertEqual((self.state(aid), "MERGED" in out), ("kept", False))

    def test_a_merge_queue_and_the_auto_merge_of_an_older_ork_are_named(self):
        self.gh(checks=[self.PASS], merge_queue="OPEN")
        self.task(1)
        aid = self.through_review(1)["attempt"]
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c:
            for command in (("land", aid), ("reconcile", "j")):
                with self.subTest(command=command[0]):
                    out = self.ork(*command)
                    self.assertIn(f"PR #1 open, waiting for checks: {pull.QUEUED}", out)
                    self.assertEqual(("MERGED" in out, "--disable-auto" in out, self.state(aid)), (False, False, "pr_open"))
            c.execute("INSERT INTO events(job, ref, kind, detail) VALUES('j', ?, 'auto-merge', 'pr #1')", (aid,))
            c.commit()
        self.assertIn("gh pr merge 1 --disable-auto takes it back", self.ork("reconcile", "j"))
        self.gh(merge_queue=False)
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("reconcile", "j"))


class Issue578NotMerged(harness.Base):
    """#578: what `ork land` says when a fact changed during its trial, and that what it says leads to the merge."""

    def land(self, change):
        """The first line that ork land prints with exit 1 when the shell command change runs once, in the suite of its trial."""
        self.task(1)
        aid, once = self.through_review(1)["attempt"], os.path.join(self.d, "once")
        self.ork("plan-set", "j", "--suite", f"test -e {once} || {{ touch {once}; {change}; }}")
        return self.ork("land", aid, code=1).splitlines()[0]

    def test_the_base_moved(self):
        git = f"git -C {self.origin} -c user.name=o -c user.email=o@x"
        said = self.land(f"{git} update-ref refs/heads/main $({git} commit-tree 'main^{{tree}}' -p main -m other)")
        self.assertRegex(said, "PR #1 open, not merged: base moved since the trial: .*; run ork reconcile j for a new trial$")
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("reconcile", "j"))

    def test_the_job_got_another_base(self):
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main:refs/heads/dev")
        code = f"import sqlite3; c = sqlite3.connect('{self.env['ORK_STATE']}/ork.db'); c.execute('UPDATE jobs SET base=\\'dev\\''); c.commit()"
        said = self.land(f"{sys.executable} -I -c {shlex.quote(code)}")
        ways = "change the base of PR #1 to dev or run ork plan-set j --base main"
        self.assertTrue(said.endswith(f"PR #1 open, not merged: job j now lands with pr into dev; {ways}, then run ork reconcile j"), said)
        self.assertIn(f"PR #1 not merged: it goes into main, and the base of job j is dev; {ways}\n", self.ork("reconcile", "j"))
        path = os.path.join(self.d, "gh.json")
        state = json.loads(harness.read_file(path))
        state["prs"]["1"]["base"] = "dev"
        with open(path, "w") as f:
            json.dump(state, f)
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("reconcile", "j"))


if __name__ == "__main__":
    unittest.main()
