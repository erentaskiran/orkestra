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
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.attempt import landing, settle, states, trial
from orkloop.forge import gitea, gitea_pr, pull
from orkloop.plan import recheck
from orkloop.round import inputs
from orkloop.state import core, schema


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


class Issue558OwedReview(harness.RepairRedCI):
    """#558: ork reconcile and the review of checks that failed and passed on the loop's rerun (#484)."""

    def test_who_merges(self):
        """Per case: the state of the loop, its units after the ci-rerun event, what ork reconcile says, whether it merges."""
        aid, _, head = self.approved()
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", f"{head}:refs/heads/{branch}")
        self.gh(n=1, prs={"1": {"base": "main", "head": branch, "state": "OPEN", "checks": harness.GREEN}})
        self.sql("UPDATE attempts SET pr=1, state='pr_open', collapsed=NULL")
        self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', 'j', ?, 'merge-asked', '--merge')", aid)
        self.sql("DELETE FROM loop_units")
        for name, event, sha in (("went-away", "land-ci-went-away", head), ("other", "land-ci-went-away", harness.OTHER_HEAD)):
            os.makedirs(os.path.join(self.d, name))
            with open(os.path.join(self.d, name, "out.json"), "w") as f:
                json.dump({"event": event, "head": sha}, f)
        path, core_db = os.path.join(self.state_dir, "ork.db"), self.database()
        saved, forge = sqlite3.connect(":memory:"), harness.read_file(self.gh_state)
        self.addCleanup(saved.close)
        core_db.backup(saved)
        asked, lost, done = ("land", "went-away", "ok"), ("review", "x", "lost"), ("review", "recorded", "ok")
        held = ("review", "x", "ok")
        left, without = "PR #1 left to L1, which is {} in review: the review of the checks", "PR #1: merging without the review"
        for state, rerun, units, said in (
                ("running", head, [], left), ("waiting:merge", head, [], left), ("paused", head, [], left),
                ("running", head, [asked], left), ("running", head, [done, asked, lost], left),
                ("running", head, [asked, held], left), ("parked", head, [asked, held], without),
                ("parked", head, [], without), ("parked", head, [asked, lost], without),
                ("running", head, [asked, done], ""), ("parked", head, [asked, done], ""),
                ("running", head, [("land", "other", "ok"), done], left),
                ("waiting:merge", None, [], ""), ("running", harness.OTHER_HEAD, [], ""),
                ("resumed", head, [asked, lost], left)):
            with self.subTest(state=state, rerun=rerun and rerun[:4], units=units):
                saved.backup(core_db)
                self.gh(**json.loads(forge))
                self.sql("UPDATE loops SET phase='review', state=?", "parked" if state == "resumed" else state)
                if rerun:
                    self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', 'j', 'L1', 'ci-rerun', ?)",
                             f"{rerun} test (3.14): runs 77 jobs 1")
                for seq, (role, d, outcome) in enumerate(units, 1):
                    self.sql("INSERT INTO loop_units(loop, seq, kind, role, outcome, dir) VALUES(1, ?, 'step', ?, ?, ?)",
                             seq, role, outcome, os.path.join(self.d, d))
                    if d == "recorded":
                        self.sql("INSERT INTO reviews(attempt, verdict, thread, head) VALUES(?, 'pass', ?, ?)", aid, f"L1 u{seq}", head)
                out, trials = self.reconcile(state == "resumed")
                merged = said != left
                self.assertEqual(self.prs()["1"]["state"], "MERGED" if merged else "OPEN", out)
                self.assertEqual(trials, int(merged or state == "resumed"), "a trial for a merge that the loop makes")
                self.assertIn(said.format("running" if state == "resumed" else state), out)
                self.assertEqual("ork loop resume L1" in out, state == "paused")
                events = self.sql("SELECT ref, detail FROM events WHERE kind='review-skipped'")
                if said == without:
                    self.assertEqual([ref for ref, _ in events], [aid])
                    self.assertIn(events[0][1] + "\n", out)
                    self.assertIn(f"(test (3.14)) at {head[:12]}, because L1 is parked in review and has not done it", out)
                else:
                    self.assertEqual(events, [])
                    self.assertNotIn("without", out)
        with self.subTest("GitHub refuses the merge"):
            saved.backup(core_db)
            self.gh(**json.loads(forge), refuse="is not mergeable")
            self.sql("UPDATE loops SET phase='review', state='parked'")
            self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', 'j', 'L1', 'ci-rerun', ?)", f"{head} t: runs 77 jobs 1")
            self.assertIn("PR #1 not merged", self.reconcile(False)[0])
            self.assertEqual((self.sql("SELECT ref FROM events WHERE kind='review-skipped'"), self.prs()["1"]["state"]), ([], "OPEN"))

    def test_a_merge_queue_records_the_skipped_review_once_per_head(self):
        """#578: GitHub's queue holds the PR over several calls of ork reconcile."""
        aid, wt, old = self.approved()
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        self.gh(n=1, merge_queue="OPEN", prs={"1": {"base": "main", "head": branch, "state": "OPEN", "checks": harness.GREEN}})
        self.sql("UPDATE attempts SET pr=1, state='pr_open', collapsed=NULL")
        self.sql("UPDATE loops SET phase='review', state='parked'")
        self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', 'j', ?, 'merge-asked', '--merge')", aid)
        harness.run("git", "-C", wt, "commit", "-q", "--allow-empty", "-m", "a repair")
        new = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        want = []
        for head, queue in ((old, "OPEN"), (old, "OPEN"), (new, "OPEN"), (new, None)):
            harness.run("git", "-C", wt, "push", "-q", "origin", f"{head}:refs/heads/{branch}")
            self.sql("UPDATE attempts SET head=?", head)
            self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', 'j', 'L1', 'ci-rerun', ?)", f"{head} t: runs 77 jobs 1")
            self.gh(merge_queue=queue)
            out = self.reconcile(False)[0]
            self.assertIn(f"on the rerun (t) at {head[:12]}, because L1 is parked", out)
            want += [head[:12]] * (head[:12] not in want)
            events = self.sql("SELECT detail FROM events WHERE kind='review-skipped' ORDER BY rowid")
            self.assertEqual([d.split(" at ")[1][:12] for (d,) in events], want)
        self.assertEqual(self.prs()["1"]["state"], "MERGED")

    def reconcile(self, resumed):
        """(what ork reconcile prints, how many trials it runs); resumed: the parked loop runs again when the trial ends."""
        real, trials, out = trial.trial_merge, [], io.StringIO()

        def trial_merge(*args, **kwargs):
            got = real(*args, **kwargs)
            trials.append(args)
            if resumed:
                self.sql("UPDATE loops SET state='running'")
            return got
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(trial, "trial_merge", trial_merge), \
                mock.patch.multiple(core, STATE=self.env["ORK_STATE"], GH=self.env["ORK_GH"], WT_ROOT=self.env["ORK_WORKTREES"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(cli.main(["reconcile", "j"]), 0, out.getvalue())
        return out.getvalue(), len(trials)

    database = Issue487BlockedHead.database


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


class MergedElsewhereAnswers(unittest.TestCase):
    def test_an_answer_without_a_base_or_a_merge_commit_is_not_merged(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        place = mock.patch.object(core, "STATE", state.name)
        place.start()
        self.addCleanup(place.stop)
        c = schema.db()
        self.addCleanup(c.close)
        c.execute("INSERT INTO jobs(id, repo, base) VALUES('j', 'unused', 'main')")
        c.execute("INSERT INTO attempts(id, job, n, pr, state) VALUES('j/T1.1', 'j', 1, 1, 'pr_open')")
        c.commit()
        for base, shown in ((None, "it was merged into ?"), ("dev", "--base dev")):
            github = {"state": "MERGED", "headRefOid": harness.HEAD, "baseRefName": base, "mergeCommit": None}
            gitea_answer = {"merged": True, "head": {"sha": harness.HEAD}, "base": {"ref": base}, "merge_commit_sha": None}
            for landing_kind in ("pr", "gitea"):
                with self.subTest(base=base, landing=landing_kind):
                    c.execute("UPDATE jobs SET landing=?", (landing_kind,))
                    c.commit()
                    said = io.StringIO()
                    with mock.patch.object(pull, "gh", return_value=(0, json.dumps(github))), \
                            mock.patch.object(gitea, "Gitea") as api, contextlib.redirect_stderr(said):
                        api.return_value.call.return_value = (200, gitea_answer)
                        self.assertEqual(settle.settle_pr(c, core.get_job(c, "j"), core.get_attempt(c, "j/T1.1")), "pr_open")
                    self.assertIn(shown, said.getvalue())
                    self.assertEqual("plan-set" in said.getvalue(), base is not None)


class MergedElsewhere(harness.SyncBase):
    def test_the_loop_waits_for_the_base(self):
        """A person merges the PR into dev: the loop parks and names the ways on, and lands once dev is in main."""
        self.gh(checks=harness.PENDING)
        head = self.approved()[2]
        self.drive()
        origin = ("git", "--git-dir", self.origin)
        harness.run(*origin, "branch", "dev", "main")
        prs = self.prs()
        prs["1"].update(base="dev")
        self.gh(prs=prs)
        self.sh(self.env["ORK_GH"], "pr", "merge", "1", "--merge", "--match-head-commit", head)
        for _ in range(9):
            self.advance(70)
            self.drive()
        said = ("it was merged into dev, and the base of job j is main: merge dev into main with a merge commit (no squash, no rebase), "
                "or run ork plan-set j --base dev if the job belongs there, or cancel the loop and run the task again")
        self.assertEqual((self.sql("SELECT state FROM attempts"), self.events("landed")), ([("pr_open",)], []))
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "refused-5-times"))
        self.assertIn(said, self.events("parked")[0])
        self.assertIn(f"j/T1.1: PR #1: {said}", self.ork("reconcile", "j"))
        squash = harness.run(*origin, "-c", "user.name=p", "-c", "user.email=p@x", "commit-tree", "dev^{tree}", "-p", "main", "-m", "squash")
        harness.run(*origin, "update-ref", "refs/heads/main", squash)
        harness.run("git", "-C", self.repo, "fetch", "-q", "origin")
        self.assertIn("j/T1.1: pr_open -> pr_open", self.ork("reconcile", "j"))
        harness.run(*origin, "update-ref", "refs/heads/main", "dev")
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.ork("loop", "resume", "L1")
        self.drive()
        self.assertEqual((self.sql("SELECT state FROM attempts"), len(self.events("landed"))), ([("merged",)], 1))


class MergedElsewhereGitea(harness.GiteaBase):
    def test_reconcile_keeps_the_attempt_open(self):
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.ork("land", aid, "--no-merge")
        harness.run("git", "--git-dir", self.origin, "branch", "dev", "main")
        self.gitea.prs[1]["base"] = "dev"
        self.gitea.merge(1)
        self.assertIn("PR #1: it was merged into dev, and the base of job j is main", self.ork("reconcile", "j"))
        self.assertEqual(self.state(aid), "pr_open")
        self.assertIn("PR #1 not merged: it was merged into dev", self.ork("land", aid, code=1))
        harness.run("git", "--git-dir", self.origin, "update-ref", "refs/heads/main", "dev")
        harness.run("git", "-C", self.repo, "fetch", "-q", "origin")
        self.assertIn("pr_open -> merged", self.ork("reconcile", "j"))

    def test_a_base_changed_in_the_last_moment(self):
        """Gitea takes the merge after a person gave the PR another base: ork does not say MERGED. When the job gets that
        base too, the attempt is merged."""
        self.task(1)
        aid = self.through_review(1)["attempt"]
        harness.run("git", "--git-dir", self.origin, "branch", "dev", "main")
        self.gitea.hook = lambda method, path: path.endswith("/merge") and self.gitea.prs[1].update(base="dev")
        out = self.ork("land", aid)
        self.assertIn(f"Gitea took the merge of PR #1, but {aid} is pr_open", out)
        self.assertNotIn("MERGED", out)
        self.ork("plan-set", "j", "--base", "dev")
        self.assertIn("pr_open -> merged", self.ork("reconcile", "j"))


if __name__ == "__main__":
    unittest.main()
