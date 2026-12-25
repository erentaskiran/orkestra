#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/land.py.
Run: python3 -I tests/step/test_land.py -v"""
import contextlib
import fcntl
import glob
import io
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import prepare, settle
from orkloop.forge import gitea, gitea_pr, pull
from orkloop.guards import proof
from orkloop.loop import store
from orkloop.state import core
from orkloop.step import start, trial


class Issue375ReconcileLive(harness.Land):
    """#375: `ork reconcile` settles an attempt in repair whose PR a person merged."""

    set_checks = harness.RepairRedCI.set_checks
    state_of_attempt = harness.RepairRedCI.state_of_attempt
    park_red = harness.RepairRedCI.park_red
    red_ci_after_real_rounds = harness.RepairRedCI.red_ci_after_real_rounds

    def live(self):
        aid = self.red_ci_after_real_rounds()
        [(wt, branch, head)] = self.sql("SELECT wt, branch, head FROM attempts")
        self.ork("loop", "resume", "L1", "--phase", "green")
        self.assertEqual(self.state_of_attempt(), "live")
        return aid, wt, branch, head

    def person_merges(self, head):
        subprocess.run([self.env["ORK_GH"], "pr", "merge", "1", "--squash", "--match-head-commit", head],
                       env=self.env, check=True)

    def commit(self, wt, path="src/more.txt"):
        with open(os.path.join(wt, *path.split("/")), "w") as f:
            f.write("more\n")
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", wt, "commit", "-qm", "more"], env=self.env, check=True)
        return harness.run("git", "-C", wt, "rev-parse", "HEAD")

    def recorded(self):
        [row] = self.sql("SELECT state, head FROM attempts")
        return row

    def assert_kept_with_branch(self, wt, branch):
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(harness.run("git", "-C", self.repo, "rev-parse", "--verify", f"refs/heads/{branch}"))

    def add_review(self, aid, verdict, head):
        self.sql("INSERT INTO reviews(attempt, round, verdict, blockers, followups, dismissed, thread, ts, head)"
                 " VALUES(?, 9, ?, 0, 0, 0, '', ?, ?)", aid, verdict, harness.iso(0), head)

    def stays(self, aid, head, state="live"):
        return f"{aid}: PR #1: merged head {head[:12]} is not the verified head; the attempt stays {state}"

    def settle(self, head, commit="c0ffee"):
        """ork.settle_merged on the one attempt; returns the new state and what it printed."""
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                state = gitea_pr.settle_merged(c, c.execute("SELECT * FROM attempts").fetchone(), head, commit)
            c.commit()
            return state, out.getvalue()
        finally:
            c.close()

    def reset(self, state):
        self.sql("UPDATE attempts SET state=?, head=?, pr=1, note=NULL", state, harness.HEAD)
        self.sql("DELETE FROM reviews")

    def note(self):
        return self.sql("SELECT note FROM attempts")[0][0]

    def test_merged_at_the_reviewed_head(self):
        aid, wt, branch, head = self.live()
        out = self.ork("reconcile", "j")
        self.assertNotIn(aid, out)
        self.assertEqual(self.state_of_attempt(), "live")
        self.person_merges(head)
        out = self.ork("reconcile", "j")
        self.assertIn(f"{aid}: live -> merged", out)
        self.assertEqual(self.recorded(), ("merged", head))
        self.assertIn("j | 1/1 tasks merged", self.ork("status", "j"))
        self.assertTrue(os.path.isdir(wt))

    def test_a_newer_recorded_head_becomes_the_merged_head_again(self):
        aid, wt, branch, head = self.live()
        new = self.commit(wt)
        self.sql("UPDATE attempts SET head=?", new)
        self.person_merges(head)
        self.assertIn(f"{aid}: live -> merged", self.ork("reconcile", "j"))
        self.assertEqual(self.recorded(), ("merged", head))
        self.ork("loop", "cancel", "L1")
        self.assertIn("unreviewed commits", self.ork("reconcile", "j"))
        self.assert_kept_with_branch(wt, branch)

    def test_a_merged_head_no_review_passed_stays_live(self):
        aid, wt, branch, head = self.live()
        new = self.commit(wt)
        harness.run("git", "-C", wt, "push", "-q", "origin", branch)
        self.person_merges(new)
        out = self.ork("reconcile", "j")
        self.assertIn(self.stays(aid, new), out.splitlines())
        self.assertNotIn("live ->", out)
        self.assertEqual(self.recorded(), ("live", head))

    def test_a_later_block_takes_the_pass_back(self):
        aid, wt, branch, head = self.live()
        self.add_review(aid, "block", head)
        self.person_merges(head)
        self.assertIn(self.stays(aid, head), self.ork("reconcile", "j").splitlines())
        self.assertEqual(self.state_of_attempt(), "live")

    def test_settle_merged_of_an_attempt_in_repair(self):
        aid = self.approved()[0]
        for state in ("live", "verified", "review_block"):
            for verdict in ("pass", "skipped"):
                with self.subTest(state=state, verdict=verdict):
                    self.reset(state)
                    self.add_review(aid, "block", harness.OTHER_HEAD)
                    self.add_review(aid, verdict, harness.OTHER_HEAD)
                    self.assertEqual(self.settle(harness.OTHER_HEAD), ("merged", ""))
                    self.assertEqual(self.recorded(), ("merged", harness.OTHER_HEAD))
            with self.subTest(state=state, verdict=None):
                self.reset(state)
                self.add_review(aid, "pass", harness.OTHER_HEAD)
                self.assertEqual(self.settle(harness.HEAD), (state, self.stays(aid, harness.HEAD, state) + "\n"))
                self.assertEqual(self.recorded(), (state, harness.HEAD))

    def test_settle_merged_of_a_pr_open_or_approved_attempt(self):
        aid = self.approved()[0]
        note = f"merged head {harness.OTHER_HEAD[:12]} is not the verified head"
        for state in ("pr_open", "approved"):
            with self.subTest(state=state, head="recorded"):
                self.reset(state)
                self.assertEqual(self.settle(harness.HEAD), ("merged", ""))
                self.assertEqual(self.recorded(), ("merged", harness.HEAD))
            for reviewed in (False, True):
                with self.subTest(state=state, head="other", reviewed=reviewed):
                    self.reset(state)
                    if reviewed:
                        self.add_review(aid, "pass", harness.OTHER_HEAD)
                    self.assertEqual(self.settle(harness.OTHER_HEAD), ("kept", ""))
                    self.assertEqual(self.recorded(), ("kept", harness.HEAD))
                    self.assertEqual(self.note(), note)

    def test_the_note_names_the_merge_commit(self):
        self.approved()
        for commit, want in (("c0ffee", "c0ffee"), ("", proof.UNKNOWN), (None, proof.UNKNOWN)):
            with self.subTest(commit=commit):
                self.reset("approved")
                self.settle(harness.HEAD, commit)
                self.assertEqual(self.note(), f"pr #1 merge {want}")

    def test_settle_gitea_of_a_live_attempt(self):
        aid = self.approved()[0]
        info = {"merged": True, "head": {"sha": harness.OTHER_HEAD}, "base": {"ref": "main"}, "merge_commit_sha": "c0ffee"}
        for reviewed, want in ((False, ("live", harness.HEAD)), (True, ("merged", harness.OTHER_HEAD))):
            with self.subTest(reviewed=reviewed):
                self.reset("live")
                if reviewed:
                    self.add_review(aid, "pass", harness.OTHER_HEAD)
                c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
                c.row_factory = sqlite3.Row
                try:
                    with unittest.mock.patch.object(gitea, "Gitea") as api, contextlib.redirect_stdout(io.StringIO()), \
                            unittest.mock.patch.object(core, "STATE", self.state_dir):
                        api.return_value.call.return_value = (200, info)
                        state = settle.settle_gitea(c, core.get_job(c, "j"), core.get_attempt(c, aid))
                finally:
                    c.close()
                self.assertEqual(state, want[0])
                self.assertEqual(self.recorded(), want)

    def test_settle_gitea_of_a_pull_request_that_is_not_merged(self):
        """A closed one is kept, so no loop waits for it; an answer that says nothing changes nothing."""
        aid = self.approved()[0]
        closed, no_answer = {"state": "closed", "merged": False}, core.Failed("Gitea did not answer")
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c, \
                unittest.mock.patch.object(core, "STATE", self.state_dir):
            c.row_factory = sqlite3.Row
            for state, answer, want in (
                    ("pr_open", (200, closed), "kept"), ("live", (200, closed), "live"),
                    ("pr_open", (200, {"state": "open", "merged": False}), "pr_open"), ("pr_open", (500, closed), "pr_open"),
                    ("pr_open", (200, "<html>"), "pr_open"), ("pr_open", no_answer, "pr_open")):
                with self.subTest(state=state, answer=answer), unittest.mock.patch.object(gitea, "Gitea") as api:
                    c.execute("UPDATE attempts SET state=?, pr=1", (state,))
                    c.commit()
                    api.return_value.call.side_effect = [answer]
                    got = settle.settle_gitea(c, core.get_job(c, "j"), core.get_attempt(c, aid))
                    self.assertEqual((got, c.execute("SELECT state FROM attempts").fetchone()[0]), (want, want))

    def test_reconcile_reads_the_pull_request_of_every_state_with_one(self):
        """A person merged it at another head: approved and pr_open are kept, one in repair is named."""
        aid, _, head = self.approved()
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", f"{head}:refs/heads/{branch}")
        self.gh(n=1, prs={"1": {"base": "main", "head": branch, "state": "MERGED"}})
        self.sql("UPDATE attempts SET pr=1, head=?", harness.OTHER_HEAD)
        for state in ("approved", "pr_open", "live", "verified", "review_block"):
            with self.subTest(state=state):
                self.sql("UPDATE attempts SET state=?", state)
                self.assertIn(f"{aid}: {state} -> kept" if state in ("approved", "pr_open") else self.stays(aid, head, state),
                              self.ork("reconcile", "j"))

    def test_a_closed_pr_moves_only_a_pr_open_attempt(self):
        aid = self.approved()[0]
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        self.gh(n=1, prs={"1": {"base": "main", "head": branch, "state": "CLOSED"}})
        self.sql("UPDATE attempts SET pr=1")
        for state in ("live", "verified", "review_block"):
            with self.subTest(state=state):
                self.sql("UPDATE attempts SET state=?", state)
                self.assertNotIn(aid, self.ork("reconcile", "j"))
                self.assertEqual(self.state_of_attempt(), state)
        self.sql("UPDATE attempts SET state='pr_open'")
        self.assertIn(f"{aid}: pr_open -> kept", self.ork("reconcile", "j"))
        self.assertEqual(self.state_of_attempt(), "kept")

    def test_a_failing_verify_of_the_repair_cannot_change_the_merged_attempt(self):
        aid, wt, branch, head = self.live()
        self.person_merges(head)
        self.assertIn(f"{aid}: live -> merged", self.ork("reconcile", "j"))
        parked_at = self.units()[-1][0]
        self.sql("""UPDATE loops SET config=json_set(config, '$."job.suite".value', 'false')""")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("verify", "parked", "failed-twice"))
        errors = self.sql("SELECT error FROM loop_units WHERE loop=1 AND role='verify' AND seq>?", parked_at)
        self.assertTrue(errors)
        for (error,) in errors:
            self.assertIn(f"{aid} is merged already; ork loop resume L1 --phase land ends the loop", error)
        self.assertEqual(self.recorded(), ("merged", head))
        repair = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertNotEqual(repair, head)
        self.ork("loop", "cancel", "L1")
        self.ork("reconcile", "j")
        self.assert_kept_with_branch(wt, branch)
        self.assertEqual(harness.run("git", "-C", self.repo, "rev-parse", f"refs/heads/{branch}"), repair)
        self.assertEqual(self.state_of_attempt(), "merged")


class Issue420CommitSubject(harness.SyncBase):
    TITLE = "#420: A loop commit has the title of its task as subject"
    set_checks = harness.RepairRedCI.set_checks
    state_of_attempt = harness.RepairRedCI.state_of_attempt
    park_red = harness.RepairRedCI.park_red
    red_ci_after_real_rounds = harness.RepairRedCI.red_ci_after_real_rounds
    assert_merged = harness.RepairRedCI.assert_merged

    def setUp(self):
        super().setUp()
        self.ork("task-add", "j", "1", "--title", self.TITLE, "--accept", "true")
        harness.run("git", "-C", self.repo, "config", "commit.cleanup", "strip")

    def parked_after_green(self):
        aid = self.red_ci_after_real_rounds()
        [(wt, base)] = self.sql("SELECT wt, base_sha FROM attempts WHERE id=?", aid)
        return wt, base

    def commits(self, fmt, base, head):
        shas = harness.run("git", "-C", self.repo, "rev-list", "--reverse", f"{base}..{head}").split()
        return [harness.run("git", "-C", self.repo, "log", "-1", f"--format={fmt}", sha) for sha in shas]

    def rerun_commit(self):
        self.sql("DELETE FROM loop_commits")
        out = json.loads(self.ork("loop", "step", "L1", "commit", "--unit", "5"))
        self.assertEqual(out["event"], "pass")

    def test_first_green_commit_has_the_title_as_subject(self):
        wt, base = self.parked_after_green()
        self.assertEqual(self.commits("%B", base, harness.run("git", "-C", wt, "rev-parse", "HEAD")),
                         [f"{self.TITLE}\n\nL1 u4 green"])

    def test_both_green_commits_keep_the_title_and_the_pr_closes_the_issue(self):
        wt, base = self.parked_after_green()
        self.ork("loop", "resume", "L1", "--phase", "green")
        self.set_checks(harness.GREEN)
        self.drive()
        self.assert_merged()
        [(head,)] = self.sql("SELECT head FROM attempts")
        greens = [seq for seq, _, role, _ in self.units() if role == "green"]
        self.assertEqual(self.commits("%s", base, head), [self.TITLE] * 2)
        self.assertEqual(self.commits("%b", base, head), [f"L1 u{seq} green" for seq in greens])
        self.assertNotIn("Fixes #420", "\n".join(self.commits("%B", base, head)))
        self.assertTrue(self.prs()["1"]["body"].strip().endswith("Fixes #420"))

    def test_sync_commit_names_the_base(self):
        aid, wt, head = self.approved("src/land.txt")
        self.record(head)
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.scenario("review", [{"hang": True}])
        self.drive(4)
        self.assertEqual(self.sync_verdict(2), "synced")
        self.assertEqual(harness.run("git", "-C", wt, "log", "-1", "--format=%B"), f"Merge main {base[:12]}\n\nL1 u2 sync")

    def test_rerun_finds_the_commit_after_the_title_changed(self):
        wt = self.parked_after_green()[0]
        sha = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.ork("task-add", "j", "1", "--title", "#420: another title", "--accept", "true")
        self.rerun_commit()
        self.assertEqual(self.sql("SELECT sha FROM loop_commits"), [(sha,)])
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), sha)

    def test_rerun_finds_a_commit_of_an_older_ork(self):
        wt = self.parked_after_green()[0]
        subprocess.run(["git", "-C", wt, "commit", "-q", "--amend", "-m", "L1 u4 green"], env=self.env, check=True)
        sha = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.rerun_commit()
        self.assertEqual(self.sql("SELECT sha FROM loop_commits"), [(sha,)])
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), sha)

    def test_commit_text_puts_the_title_on_one_line(self):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute("CREATE TABLE tasks(job TEXT, n INTEGER, title TEXT)")
        c.executemany("INSERT INTO tasks VALUES('j', ?, ?)",
                      [(1, " a\ttitle\r\n of\n\nlines "), (2, ""), (3, " \n\t"), (4, None)])
        text = lambda n: start.commit_text(c, {"job": "j", "n": n}, "L1 u4 green")
        self.assertEqual(text(1), "a title of lines\n\nL1 u4 green")
        for n in (2, 3, 4, 5):
            self.assertEqual(text(n), "L1 u4 green")


class Gitea(harness.GiteaLand):
    def test_no_ci_waits_then_merges(self):
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("pr_open", 1)])
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(len(self.trials()), 1)
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(20)
        self.drive(7)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertTrue(self.gitea.prs[1]["merged"])
        self.assertEqual(len(self.trials()), 1)

    def test_a_trial_for_each_gate_state(self):
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.advance(10)
        self.drive()
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(20)
        self.drive(7)
        due, passed, pending = ("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending")
        self.assertEqual(harness.TrialSteps.steps(self), [due, passed, pending, pending, ("land", "merged")])
        self.assertEqual(harness.TrialSteps.suites(self), ["trial"])
        probe = json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])
        self.assertIn("gates", probe)
        self.assertIsNone(probe["gates"])

    def test_failed_ci_parks(self):
        aid, wt, head = self.approved()
        self.drive()
        self.gitea.statuses[head] = [{"context": "CI", "status": "failure"}]
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertFalse(self.gitea.prs[1]["merged"])


class Issue344GiteaOneTrial(harness.GiteaLand):
    test_no_ci_waits_then_merges = test_a_trial_for_each_gate_state = test_failed_ci_parks = None
    push_other = harness.SyncBase.push_other

    def pending_pr(self):
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("pr_open", 1)])
        self.assertFalse(self.gitea.prs[1]["merged"])
        return head

    def probe_base(self):
        return json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])["base"]

    def test_checks_turning_green_merge_without_a_second_trial(self):
        head = self.pending_pr()
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(10)
        self.drive(6)
        due, passed, pending = ("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending")
        self.assertEqual(harness.TrialSteps.steps(self), [due, passed, pending, ("land", "merged")])
        self.assertEqual(harness.TrialSteps.suites(self), ["trial"])
        self.assertTrue(self.gitea.prs[1]["merged"])

    def test_a_base_moved_while_pending_needs_one_more_trial(self):
        head = self.pending_pr()
        old = self.probe_base()
        new = self.push_other("other.txt", "other\n")
        self.assertNotEqual(old, new)
        self.advance(10)
        self.drive()
        due, passed, pending = ("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending")
        self.assertEqual(harness.TrialSteps.steps(self), [due, passed, pending, pending])
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(20)
        self.drive(7)
        self.assertEqual(harness.TrialSteps.steps(self)[:5], [due, passed, pending, pending, due])
        self.assertFalse(self.gitea.prs[1]["merged"])
        self.drive(9)
        self.assertEqual(harness.TrialSteps.steps(self),
                         [due, passed, pending, pending, due, passed, ("land", "merged")])
        self.assertEqual(harness.TrialSteps.suites(self), ["trial", "trial"])
        self.assertEqual(self.probe_base(), new)
        self.assertTrue(self.gitea.prs[1]["merged"])


class Issue172LandLock(harness.Land):
    PENDING = [{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}]
    PASS = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]

    def last_detail(self):
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' ORDER BY seq DESC LIMIT 1")
        return json.loads(harness.read_file(os.path.join(self.udir(1, seq), "out.json")))["detail"]

    def test_trial_suite_runs_outside_the_repo_lock(self):
        marker = os.path.join(self.d, "suite.started")
        fifo = os.path.join(self.d, "suite.fifo")
        os.mkfifo(fifo)
        self.approved()
        self.ork("plan-set", "j", "--suite", f": > {shlex.quote(marker)}; read x < {shlex.quote(fifo)}")
        self.take_suite()
        self.scenario("distill", [{"hang": True}])
        self.drive(3)
        self.until(lambda: os.path.exists(marker), "the trial suite started")
        locks = glob.glob(os.path.join(self.state_dir, "repo-*.lock"))
        self.assertTrue(locks)
        for path in locks:
            with open(path, "w") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def release():
            try:
                fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                return False
            os.write(fd, b"go\n")
            os.close(fd)
            return True
        self.until(release, "the suite reading the fifo")
        self.wait_rc(1, 3)
        self.tick()
        self.wait_rc(1, 4)
        self.tick()
        self.assertIn(self.verdicts()[0], ("merge-pending", "merged"))

    def test_base_moved_before_the_merge_waits_and_retrials(self):
        self.gh(checks=self.PENDING)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertTrue(self.sql("SELECT merge_probe FROM loops")[0][0])
        self.assertEqual(len(self.trials()), 1)
        before = harness.run("git", "--git-dir", self.origin, "rev-parse", "main")
        s = json.loads(harness.read_file(self.gh_state))
        s["prs"]["1"]["checks"] = self.PASS
        self.gh(prs=s["prs"], push_base_on_checks=True)
        self.advance(10)
        self.drive()
        self.assertNotEqual(harness.run("git", "--git-dir", self.origin, "rev-parse", "main"), before)
        self.assertFalse(json.loads(harness.read_file(self.gh_state)).get("push_base_on_checks"))
        self.assertEqual(self.verdicts()[-1], "merge-pending")
        self.assertIn("base moved", self.last_detail())
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(len(self.trials()), 1)
        self.advance(20)
        self.drive(9)
        self.assertEqual(len(self.trials()), 2)
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.verdicts()[-1], "merged")

    def test_loop_never_queues_auto_merge(self):
        self.gh(require_checks=True)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending"])
        self.assertFalse(self.prs()["1"].get("auto"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])


class RewrittenBase(harness.SyncBase):
    """Somebody takes a commit out of the base that the attempt stands on: no way of a loop to a merge brings it back."""

    def waiting_on(self, *plan):
        """L1 with an open PR that waits for its checks; the attempt stands on the commit that adds src/secret.txt."""
        self.ork("plan-set", "j", "--loop", "loop.max_syncs=1", *plan)
        self.secret = self.push_other("src/secret.txt", "s\n")
        self.gh(checks=harness.PENDING)
        self.aid = self.approved()[0]
        self.drive()

    def base(self, sha):
        harness.run("git", "--git-dir", self.origin, "update-ref", "refs/heads/main", sha)

    def files(self):
        return harness.run("git", "--git-dir", self.origin, "ls-tree", "-r", "--name-only", "main").split()

    def parked(self, phase="land"):
        self.assertEqual(self.loop_row()[:3], (phase, "parked", "failed-twice"))
        self.assertIn(f" does not hold {self.secret[:12]}, on which {self.aid} stands",
                      self.events("parked")[-1])
        self.assertNotIn("src/secret.txt", self.files())

    def test_a_waiting_pull_request_parks_and_goes_on_when_the_commit_is_back(self):
        self.waiting_on()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.base(f"{self.secret}~1")
        self.gh(checks=harness.GREEN)
        self.advance(70)
        self.drive()
        self.parked()
        self.assertEqual((self.prs()["1"]["state"], self.sql("SELECT state FROM attempts")), ("OPEN", [("pr_open",)]))
        self.base(self.secret)
        self.ork("loop", "resume", "L1")
        self.drive()
        self.assertEqual(self.prs()["1"]["state"], "MERGED")

    def test_a_squash_is_refused_and_a_new_loop_starts_on_the_new_base(self):
        self.waiting_on("--loop", "loop.merge_method=squash")
        self.base(f"{self.secret}~1")
        self.gh(checks=harness.GREEN)
        self.advance(70)
        self.drive()
        self.parked()
        self.ork("loop", "cancel", "L1")
        self.assertIn("L2", self.ork("loop", "enqueue", "j", "1"))
        self.tick(post=False)
        self.wait_rc(2, 1)
        [(base,)] = self.sql("SELECT base_sha FROM attempts ORDER BY rowid DESC LIMIT 1")
        self.assertEqual(base, harness.run("git", "--git-dir", self.origin, "rev-parse", "main"))

    def test_a_sync_does_not_merge_the_new_base(self):
        self.waiting_on()
        self.sql("UPDATE loops SET phase='sync', state='running', wait_kind=NULL")
        self.base(f"{self.secret}~1")
        self.drive()
        self.parked("sync")
        self.assertEqual(self.sql("SELECT base_sha FROM attempts"), [(self.secret,)])

    def test_a_trial_that_the_checks_did_not_prove_refuses_it_too(self):
        self.waiting_on()
        old = harness.run("git", "-C", self.repo, "rev-parse", f"{self.secret}~1")
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        loop = c.execute("SELECT * FROM loops").fetchone()
        ctx = {"loop": loop, "cfg": store.loop_cfg(c, loop)}
        with unittest.mock.patch.object(core, "STATE", self.env["ORK_STATE"]), \
                unittest.mock.patch.object(trial, "_left_to_ci", return_value=True), \
                unittest.mock.patch.object(trial.settle, "settle_pr", return_value="pr_open"), \
                unittest.mock.patch.object(trial.tree_mod, "fresh_base", return_value=old), \
                unittest.mock.patch.object(trial, "loop_trial", side_effect=AssertionError("a trial ran")):
            with self.assertRaisesRegex(core.Refused, "does not hold"):
                trial._trial(c, ctx)


class RewrittenLocalBase(harness.Land):
    landing = "local"

    def test_a_local_merge_is_refused(self):
        with open(os.path.join(self.repo, "src", "secret.txt"), "w") as f:
            f.write("s\n")
        for args in (("add", "-A"), ("commit", "-qm", "secret")):
            subprocess.run(["git", "-C", self.repo, *args], env=self.env, check=True)
        self.approved()
        harness.run("git", "-C", self.repo, "reset", "-q", "--hard", "HEAD~1")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        self.assertIn("main at ", self.events("parked")[-1])
        self.assertFalse(os.path.exists(os.path.join(self.repo, "src", "secret.txt")))


class RewrittenGiteaBase(harness.GiteaLand):
    push_other = harness.SyncBase.push_other

    def test_a_gitea_merge_is_refused(self):
        secret = self.push_other("src/secret.txt", "s\n")
        head = self.approved()[2]
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        harness.run("git", "--git-dir", self.origin, "update-ref", "refs/heads/main", f"{secret}~1")
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(70)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        self.assertIn("main at ", self.events("parked")[-1])
        self.assertFalse(self.gitea.prs[1]["merged"])


class Issue76LandingHelpers(harness.Land):
    def source(self, name):
        with open(os.path.join(harness.SCRIPTS, "orkloop", name), encoding="utf-8") as f:
            return f.read()

    def details(self):
        outs = [json.loads(harness.read_file(os.path.join(self.udir(1, s), "out.json")))
                for (s,) in self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' ORDER BY seq")]
        return [o["detail"] for o in outs if o["event"] != "trial-due"]

    def test_setup_cmd_reads_none_tokens(self):
        tokens = ["none", "-", "n/a", ""]
        samples = [None, "", "   ", "\t", "make setup", "  make setup  ", "uv sync\n"]
        for t in tokens:
            for form in (t, t.upper(), t.title()):
                for pad in ("", " ", "  \t"):
                    samples.append(pad + form + pad)
        for s in samples:
            want = None if s is None or s.strip().lower() in ("", "none", "-", "n/a") else s.strip()
            self.assertEqual(prepare.setup_cmd({"setup": s}), want, repr(s))

    def test_checks_failed_is_a_failed(self):
        self.assertTrue(issubclass(core.ChecksFailed, core.Failed))
        self.assertIsNot(core.ChecksFailed, core.Failed)

    def test_pr_merge_raises_checks_failed(self):
        with unittest.mock.patch.object(pull, "pr_checks", return_value=([], ["CI"])), \
                unittest.mock.patch.object(core, "event"):
            with self.assertRaises(core.ChecksFailed) as cm:
                pull.pr_merge(unittest.mock.MagicMock(), {"id": "j", "repo": "/x"},
                             {"pr": 1, "id": "a", "head": "h"}, "--merge", before_merge=None, still=None)
        self.assertIn("PR #1 checks failed: CI", str(cm.exception))

    def test_landing_source_has_no_copies(self):
        src = "".join(self.source(os.path.join("step", n)) for n in ("land.py", "pullrequest.py", "sync.py", "trial.py"))
        self.assertNotIn("checks failed: ", src)
        self.assertIn("ChecksFailed", src)
        self.assertNotIn("not the attempt's fault", src)
        self.assertIn("trial.trial_gate", src)
        self.assertNotIn('STEP_KINDS["collect"]', src)
        self.assertNotIn("_collect", src)

    def test_no_orkloop_module_imports_ork(self):
        import re
        pattern = re.compile(r"^\s*(import ork\b|from ork import)")
        for path in glob.glob(os.path.join(harness.SCRIPTS, "orkloop", "**", "*.py"), recursive=True):
            with open(path, encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    self.assertIsNone(pattern.match(line), f"{path}:{n}")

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
        self.assertEqual(self.details()[-1], "PR #1 checks failed: CI")
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_failed_checks_at_first_land_park(self):
        self.gh(checks=[{"name": "CI", "state": "CANCELLED", "bucket": "cancel"}])
        self.approved()
        self.drive()
        self.assertEqual(self.verdicts(), ["land-ci-failed"])
        self.assertEqual(self.details(), ["PR #1 checks failed: CI"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")


if __name__ == "__main__":
    unittest.main()
