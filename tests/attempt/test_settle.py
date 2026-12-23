#!/usr/bin/env python3
"""Tests for scripts/orkloop/attempt/settle.py.
Run: python3 -I tests/attempt/test_settle.py -v"""
import contextlib
import io
import json
import os
import shlex
import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import landing, states
from orkloop.forge import gitea_pr
from orkloop.plan import recheck
from orkloop.round import inputs
from orkloop.state import core


class Issue86ReconcileTrial(harness.ReconcileSteps):
    def test_conflict_fails_the_attempt_and_leaves_the_pr_open(self):
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.push_main("src/t1.txt", "from main\n")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("conflict with the newest base", out)
        self.assertNotIn("MERGED j/T1.1", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "failed")

    def test_passing_trial_merges_as_before(self):
        self.counting_suite()
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.push_main("src/other.txt", "other\n")
        self.gh(1, checks=[self.PASS])
        before = self.runs()
        out = self.ork("reconcile", "j")
        self.assertIn("MERGED j/T1.1 as PR #1", out)
        self.assertNotIn("TRIAL MERGE FAILED", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "MERGED")
        self.assertEqual(self.runs() - before, 1)
        self.assertIn("remove j/T1.1", out)

    def test_red_suite_on_the_newest_base_fails_the_attempt(self):
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.push_main("a.txt", None)
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("suite fails on the newest base", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "failed")

    def test_setup_failure_is_blamed_on_the_environment(self):
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.ork("plan-set", "j", "--setup", "test ! -f src/late.txt")
        self.push_main("src/late.txt", "late\n")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("not the attempt's fault", out)
        self.assertIn("SETUP failed", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "pr_open")

    def test_no_trial_while_checks_are_pending_or_failed(self):
        self.counting_suite()
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        before = self.runs()
        self.assertIn("waiting for checks", self.ork("reconcile", "j"))
        self.assertEqual(self.runs(), before)
        self.gh(1, checks=[self.FAIL])
        out = self.ork("reconcile", "j")
        self.assertIn("checks failed", out)
        self.assertNotIn("TRIAL MERGE FAILED", out)
        self.assertEqual(self.runs(), before)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "pr_open")

    def test_a_failed_trial_does_not_stop_the_next_attempt(self):
        self.gh(checks=[self.PENDING])
        a1 = self.land_pending(1)
        a2 = self.land_pending(2)
        self.push_main("src/t1.txt", "from main\n")
        self.gh(1, checks=[self.PASS])
        self.gh(2, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("MERGED j/T2.1 as PR #2", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.gh()["prs"]["2"]["state"], "MERGED")
        self.assertEqual(self.state(a1), "failed")


class Issue487BlockedHead(harness.RepairRedCI):
    """#487: ork does not merge a head that the loop's latest review or acceptance did not pass."""

    def test_a_blocked_head_is_merged_only_after_a_new_pass(self):
        """A red CI park with its PR open is resumed in review, the review blocks and the loop parks; then the same
        head passes a second review."""
        aid = self.red_ci_after_real_rounds()
        [(head,)] = self.sql("SELECT head FROM attempts")
        seen = [{"criterion": "K1", "manual": "m"}]
        ok = harness.review("pass", coverage=seen)
        self.scenario("review", [ok, harness.review("block", harness.finding("F1"), coverage=seen), ok])
        self.set_checks(harness.GREEN)
        self.sql("UPDATE loops SET blocked_rounds=9, judged_at_max=1")
        self.ork("loop", "resume", "L1", "--phase", "review")
        seq = self.units()[-1][0] + 1
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("review", "parked", "max-rounds"))
        self.assertEqual(self.sql("SELECT verdict, head FROM reviews ORDER BY rowid DESC LIMIT 1"), [("block", head)])
        out = self.ork("reconcile", "j")
        self.assertEqual(self.prs()["1"]["state"], "OPEN", f"ork reconcile merged the blocked head:\n{out}")
        why = f"approval taken back: review-block in L1 u{seq} at {head[:12]}; "
        self.assertIn(f"{aid}: verified, PR #1: {why}", out)
        self.assertIn("ork loop resume L1", out)
        self.assertIn(f"{aid} is verified; only an approved attempt lands; {why}", self.ork("land", aid, code=3))
        self.ork("loop", "resume", "L1", "--phase", "review")
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual(self.sql("SELECT head FROM attempts"), [(head,)])
        self.assert_merged()

    def database(self):
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        return c

    def test_a_blocked_head_that_a_person_merged_is_settled(self):
        aid, _, head = self.approved()
        c = self.database()
        states.unapprove(c, aid, 1, "review-block")
        at = c.execute("SELECT * FROM attempts").fetchone()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gitea_pr.settle_merged(c, at, harness.OTHER_HEAD, "c0ffee"), "verified")
        self.assertEqual(gitea_pr.settle_merged(c, at, head, "c0ffee"), "merged")

    def test_a_block_while_ork_land_pushes_is_not_overwritten(self):
        """The attempt was approved again with its PR open and green; the block is recorded during the push."""
        aid, _, head = self.approved()
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        self.gh(n=1, prs={"1": {"base": "main", "head": branch, "state": "OPEN", "checks": harness.GREEN}})
        self.sql("UPDATE attempts SET pr=1, collapsed=NULL")
        hook = os.path.join(self.repo, ".git", "hooks", "pre-push")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        block = "UPDATE attempts SET state='verified', note='approval taken back: review-block'"
        db = os.path.join(self.state_dir, "ork.db")
        code = f"import sqlite3; c = sqlite3.connect({db!r}); c.execute({block!r}); c.commit()"
        with open(hook, "w") as f:
            f.write(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -c {shlex.quote(code)}\n")
        os.chmod(hook, 0o755)
        self.assertIn(f"{aid}: verified -> pr_open is not allowed", self.ork("land", aid, code=3))
        self.assertEqual((self.prs()["1"]["state"], self.state_of_attempt()), ("OPEN", "verified"))

    def test_which_results_take_an_approval_back(self):
        """inputs.recorded on the attempt of a loop, per state and event."""
        self.approved()
        c = self.database()
        loop, u = c.execute("SELECT * FROM loops").fetchone(), {"role": "acceptance", "seq": 9, "model": "m", "id": 1}
        result = {"per_criterion": [], "request_met": "not-met", "evidence": "e"}
        back = ("acceptance-not-met", "acceptance-request-gap", "acceptance-cannot-tell")
        for state in ("approved", "pr_open", "live", "verified", "merged"):
            for ev in (*back, "acceptance-met"):
                with self.subTest(state=state, ev=ev):
                    c.execute("UPDATE attempts SET state=?, note='before'", (state,))
                    inputs.recorded(c, loop, u, result, ev, None)
                    now, note = c.execute("SELECT state, note FROM attempts").fetchone()
                    taken = state in ("approved", "pr_open") and ev in back
                    self.assertEqual((now, note != "before"), ("verified" if taken else state, taken))


class Issue432Reminder(harness.Issue365Base):
    LINE = "1 built promises are not checked since the last merge: ork spec recheck "

    def test_land_and_reconcile(self):
        self.assertNotIn("not checked", self.ork("reconcile"))
        c = self.connect()
        self.addCleanup(c.close)
        with mock.patch.object(core, "sh", side_effect=AssertionError), mock.patch.object(core, "git", side_effect=AssertionError):
            self.assertIsNone(recheck.reminder(c, None))
            self.assertIsNone(recheck.reminder(c, ""))
            self.assertIsNone(recheck.reminder(c, self.repo))
        self.approved(("S-1", self.red_proof))
        self.assertNotIn("not checked", self.ork("land", self.aid))
        self.assertNotIn("not checked", self.ork("reconcile"))
        self.approved(n=2)
        out = self.ork("land", "j/T2.1")
        self.assertEqual(out.count(self.LINE), 1, out)
        self.ork("plan-new", "Other job", "--id", "k")
        self.ork("plan-set", "k", "--repo", self.repo, "--landing", "local", "--suite", "true", "--done", "true", "--done-cond", "d")
        self.ork("plan-move", "k", "next")
        self.assertEqual(self.ork("reconcile").count(self.LINE), 1)
        self.assertIn("not checked since the last merge", self.ork("spec", "show", "S"))
        printed = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(core, "STATE", self.env["ORK_STATE"]), \
                mock.patch.object(landing, "try_land"), contextlib.redirect_stdout(printed):
            landing.cmd_land(SimpleNamespace(id="j/T2.1", trial=True))
        self.assertNotIn("not checked since the last merge", printed.getvalue())
        [(job, n, key)] = self.q("SELECT job, n, key FROM checks WHERE kind='proof-merged'")
        row = {"sha": "a" * 40, "good": "b" * 40, "word": "broken", "broken": "a" * 40, "why": "", "merge": 0}
        self.q("INSERT INTO checks VALUES(?, ?, 'proof-again', ?, 0, ?, '')", job, n, key, json.dumps(row))
        self.assertNotIn("not checked", self.ork("reconcile"))


if __name__ == "__main__":
    unittest.main()
