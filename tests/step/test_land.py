#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/land.py.
Run: python3 -I tests/step/test_land.py -v"""
import fcntl
import glob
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
from orkloop.attempt import setup
from orkloop.forge import pull
from orkloop.state import core
from orkloop.step import start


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
        self.drive(9)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertTrue(self.gitea.prs[1]["merged"])
        self.assertEqual(len(self.trials()), 2)

    def test_a_trial_for_each_gate_state(self):
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.advance(10)
        self.drive()
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(20)
        self.drive(9)
        due, passed, pending = ("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending")
        self.assertEqual(harness.TrialSteps.steps(self),
                         [due, passed, pending, pending, due, passed, ("land", "merged")])
        self.assertEqual(harness.TrialSteps.suites(self), ["trial", "trial"])
        self.assertEqual(json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])["gates"], "green")

    def test_failed_ci_parks(self):
        aid, wt, head = self.approved()
        self.drive()
        self.gitea.statuses[head] = [{"context": "CI", "status": "failure"}]
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertFalse(self.gitea.prs[1]["merged"])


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
            self.assertEqual(setup.setup_cmd({"setup": s}), want, repr(s))

    def test_checks_failed_is_a_failed(self):
        self.assertTrue(issubclass(core.ChecksFailed, core.Failed))
        self.assertIsNot(core.ChecksFailed, core.Failed)

    def test_pr_merge_raises_checks_failed(self):
        with unittest.mock.patch.object(pull, "pr_checks", return_value=([], ["CI"])), \
                unittest.mock.patch.object(core, "event"):
            with self.assertRaises(core.ChecksFailed) as cm:
                pull.pr_merge(unittest.mock.MagicMock(), {"id": "j", "repo": "/x"},
                             {"pr": 1, "id": "a", "head": "h"}, "--merge")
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
