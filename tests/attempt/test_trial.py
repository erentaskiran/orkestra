#!/usr/bin/env python3
"""Tests for scripts/orkloop/attempt/trial.py.
Run: python3 -I tests/attempt/test_trial.py -v"""
import inspect
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import trial as trial_mod
from orkloop.state import core


class Issue365Land(harness.Issue365Base):
    PENDING = {"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}
    PASS = {"name": "CI", "state": "SUCCESS", "bucket": "pass"}
    gh = harness.ReconcileSteps.gh
    push_main = harness.ReconcileSteps.push_main

    def late(self, n, then):
        """A proof that does `then` once the base holds src/late<n>.txt beside the change of T<n>."""
        return f"test -f src/t{n}.txt && if test -f src/late{n}.txt; then echo late{n}; {then}; fi"

    def test_a_proof_that_a_newer_base_breaks(self):
        cases = (("false", "failed"), (harness.SKIPPED, "has only skipped tests"), (harness.NO_TEST, "ran no test"))
        for n, (then, words) in enumerate(cases, 1):
            command = self.late(n, then)
            aid = self.approved((f"S-{n}", command), n=n)["attempt"]
            before = self.commit_main(f"src/late{n}.txt")
            out = self.ork("land", aid, code=1)
            self.assertIn("TRIAL MERGE FAILED", out)
            self.assertIn(f"the proof of S-{n} {words} on the newest base:\n$ {command}\nlate{n}\n", out)
            self.assertEqual(self.attempt(aid)[0], "failed")
            self.assertEqual(self.base(), before)
        aid = self.approved(n=4)["attempt"]
        before = self.commit_main("src/late4.txt")
        self.ork("land", aid)
        self.assertEqual(self.attempt(aid)[0], "merged")
        self.assertNotEqual(self.base(), before)

    def test_what_the_suite_leaves_does_not_reach_a_proof(self):
        self.commit_main(".gitignore", "*.ign\n")
        self.suite("touch src/left.ign")
        self.approved(("S-1", f"{self.red_proof} && ! test -e src/left.ign"))
        self.ork("land", self.aid)
        self.assertEqual(self.attempt()[0], "merged")

    def test_what_the_suite_commits_does_not_reach_a_proof(self):
        marker = os.path.join(self.d, "marker")
        self.suite("git symbolic-ref -q HEAD || { touch src/extra.txt && git add src/extra.txt && "
                   f"git -c user.name=t -c user.email=t@t commit -qm extra && touch {marker}; }}")
        self.approved(("S-1", f"{self.red_proof} && ! test -e src/extra.txt"))
        self.assertFalse(os.path.exists(marker))
        self.ork("land", self.aid)
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(self.attempt()[0], "merged")

    def test_a_setup_failure_is_not_the_attempts_fault(self):
        self.approved(("S-1", self.red_proof))
        runs, before = os.path.join(self.d, "runs"), self.base()
        self.ork("plan-set", "j", "--setup", f"echo x >> {runs} && test $(wc -l < {runs}) -eq 1")
        out = self.ork("land", self.aid, code=1)
        self.assertIn("TRIAL MERGE FAILED (not the attempt's fault; it stays approved)", out)
        self.assertIn("SETUP failed", out)
        self.assertEqual((self.attempt()[0], self.base()), ("approved", before))

    def test_an_attempt_that_changed_while_the_trial_ran(self):
        self.approved(("S-1", self.red_proof))
        before, (_, head) = self.base(), self.attempt()
        for change, state, now in (("state='live'", "live", head), (f"head='{'0' * 40}'", "approved", "0" * 40)):
            self.q("UPDATE attempts SET state='approved', head=?", head)
            self.suite(self.sql(f"UPDATE attempts SET {change}"))
            self.assertIn(f"{self.aid} changed while the trial merge ran: {state} {now[:12]}",
                          self.ork("land", self.aid, code=3))
            self.assertEqual((self.attempt(), self.base()), ((state, now), before))

    def test_a_local_landing_records_the_merged_head(self):
        self.approved(("S-1", self.red_proof))
        head, marker = self.attempt()[1], os.path.join(self.d, "marker")
        hook = os.path.join(self.repo, ".git", "hooks", "post-merge")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w") as f:
            f.write("#!/bin/sh\ntest -d .git || exit 0\n"
                    + self.sql(f"UPDATE attempts SET head='{'0' * 40}'", f"touch {marker}") + "\n")
        os.chmod(hook, 0o755)
        self.ork("land", self.aid)
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(self.attempt(), ("merged", head))
        self.assertEqual(harness.run("git", "-C", self.repo, "rev-parse", "main^2"), head)

    def pending(self, n, command):
        """T<n> covers S-<n>, and its GitHub PR waits for its checks."""
        self.gh(checks=[self.PENDING])
        aid = self.approved((f"S-{n}", command), n=n)["attempt"]
        self.assertIn("waiting for checks: CI", self.ork("land", aid))
        return aid

    def test_reconcile_runs_the_proofs(self):
        self.ork("plan-set", "j", "--landing", "pr")
        self.pending(1, self.late(1, "false"))
        self.push_main("src/late1.txt", "x\n")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("the proof of S-1 failed on the newest base:", out)
        self.assertEqual(self.attempt()[0], "failed")
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")

    def test_reconcile_goes_on_after_an_attempt_that_changed(self):
        self.ork("plan-set", "j", "--landing", "pr")
        for n in (1, 2):
            self.pending(n, f"test -f src/t{n}.txt")
        for n in (1, 2):
            self.gh(n, checks=[self.PASS])
        self.suite(self.sql(f"UPDATE attempts SET state='live' WHERE id='{self.aid}'"))
        out = self.ork("reconcile", "j")
        self.assertIn(f"{self.aid} changed while the trial merge ran: live", out)
        self.assertIn("MERGED j/T2.1 as PR #2", out)
        prs = self.gh()["prs"]
        self.assertEqual((prs["1"]["state"], prs["2"]["state"]), ("OPEN", "MERGED"))
        self.assertEqual(self.attempt()[0], "live")

    def test_interface_of_the_trial(self):
        parameters = inspect.signature(trial_mod.trial_merge).parameters
        self.assertEqual(list(parameters), ["job", "head", "proofs", "base"])
        self.assertEqual(parameters["proofs"].default, ())
        self.ready(("S-1", self.red_proof))
        self.verify()
        c = self.connect()
        self.addCleanup(c.close)
        job, at, calls = core.get_job(c, "j"), core.get_attempt(c, self.aid), []

        def trial(*args):
            calls.append(args)
            return True, self.base(), None

        def changing(*args):
            self.q("UPDATE attempts SET state='live'")
            return trial(*args)

        trial_mod.trial_gate(c, job, at, trial)
        with self.assertRaisesRegex(core.Refused, "changed while the trial merge ran: live"):
            trial_mod.trial_gate(c, job, at, changing)
        self.assertEqual(calls, [(job, at["head"])] * 2)


class RewrittenBase(harness.Base):
    """Somebody takes a commit out of the base that a hand attempt stands on: neither command brings it back."""

    def test_land_and_reconcile_refuse_it(self):
        secret = self.work(self.repo, "src/secret.txt")

        def base(sha):
            harness.run("git", "-C", self.repo, "push", "-qf", "origin", f"{sha}:refs/heads/main")
        base("main")
        self.task(1)
        aid = self.through_review(1)["attempt"]
        said = f" does not hold {secret[:12]}, on which {aid} stands"
        base("main~1")
        self.assertIn(said, self.ork("land", aid, code=3))
        self.assertEqual(json.loads(self.ork("attempt-show", aid))["state"], "approved")
        base("main")
        self.gh_state(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.assertIn("waiting for checks: CI", self.ork("land", aid))
        base("main~1")
        self.gh_state(checks=[])
        self.assertIn(said, self.ork("reconcile", "j"))
        self.assertEqual(json.loads(self.ork("attempt-show", aid))["state"], "pr_open")
        base("main")
        self.assertIn(f"MERGED {aid}", self.ork("reconcile", "j"))

    def gh_state(self, **knobs):
        path = self.env["FAKE_GH_STATE"]
        state = json.loads(harness.read_file(path) or '{"n": 0, "prs": {}}')
        with open(path, "w") as f:
            json.dump(dict(state, **knobs), f)


class Issue384EveryProof(unittest.TestCase):
    def test_the_second_proof_decides_too(self):
        """trial_merge at a merge whose suite passes, with the proof runs given: each proof must pass."""
        job, ran = {"suite": ""}, []

        def proof_run(_job, sha, cmd, held=False):
            ran.append((sha, cmd, held))
            return None, 0 if cmd == "good" else 1, f"{cmd} ran"

        with (mock.patch.object(trial_mod.tree_mod, "fresh_base", return_value="base"),
              mock.patch.object(trial_mod, "in_fresh_worktree", lambda _job, _sha, go, held: go("wt")),
              mock.patch.object(trial_mod, "sh", return_value=(0, "")),
              mock.patch.object(trial_mod, "git", return_value="merged\ntree"),
              mock.patch.object(trial_mod, "run_setup", return_value=None),
              mock.patch.object(trial_mod.proofs_mod, "proof_run", proof_run)):
            self.assertEqual(trial_mod.trial_merge(job, "head", [("S-1", "good")] * 2), (True, "tree", None))
            ran.clear()
            ok, info, blame = trial_mod.trial_merge(job, "head", [("S-1", "good"), ("S-2", "bad")])
        self.assertEqual((ok, blame), (False, "attempt"))
        self.assertIn("the proof of S-2 failed on the newest base:\n$ bad\nbad ran", info)
        self.assertEqual(ran, [("merged", "good", True), ("merged", "bad", True)])


if __name__ == "__main__":
    unittest.main()
