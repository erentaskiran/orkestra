#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/landing.py.
Run: python3 -I cli/tests/attempt/test_landing.py -v"""
import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues
from orkloop.state import schema

COLD_STARTS = 1, "the fake gh runs this command line itself while ork land waits for it"


class PRFlow(harness.Base):
    def test_happy_path_with_dependency_and_cleanup(self):
        self.task(1); self.task(2, after="1")
        self.assertIn("T1", self.ork("ready", "j"))
        self.assertNotIn("T2", self.ork("ready", "j"))
        at = self.through_review(1)
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertIn("T2", self.ork("ready", "j"))
        out = self.ork("reconcile", "j")
        self.assertIn("remove j/T1.1", out)
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertEqual(self.branches(), "")
        self.assertEqual(self.remote_branches(), "")

    def test_review_round_limit(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.assertIn("BLOCKED r1", self.review(at["attempt"], "--round", "1", "--verdict", "block",
                                              "--blockers", "1"))
        self.ork("review", at["attempt"], "--round", "2", "--verdict", "pass", code=3)
        self.work(at["wt"], "src/t1.txt", "fixed\n")
        self.ork("verify", at["attempt"])
        self.assertIn("Parked", self.review(at["attempt"], "--round", "2", "--verdict", "block"))
        self.assertIn("round limit", self.ork("review", at["attempt"], "--round", "3", "--verdict", "pass",
                                               code=3))

    def test_scope_violation(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.work(at["wt"], "a.txt", "changed\n")
        self.assertIn("outside EDIT/CREATE: a.txt", self.ork("verify", at["attempt"], code=1))

    def test_parent_written_by_worker(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        with open(os.path.join(self.repo, "stray.txt"), "w") as f:
            f.write("oops\n")
        self.assertIn("new uncommitted changes since dispatch (a worker wrote there, or you did): stray.txt",
                      self.ork("verify", at["attempt"], code=1))

    def test_moved_tip_blocks_land_and_clean(self):
        self.task(1)
        at = self.through_review(1)
        self.work(at["wt"], "src/t1.txt", "sneaky\n")
        self.assertIn("head moved", self.ork("land", at["attempt"], code=3))
        self.ork("attempt-set", at["attempt"], "--state", "discarded")
        self.assertIn("unreviewed commits", self.ork("clean", at["attempt"]))
        self.assertTrue(os.path.exists(at["wt"]))

    def test_dirty_worktree_is_kept(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("attempt-set", at["attempt"], "--state", "discarded")
        with open(os.path.join(at["wt"], "src", "wip.txt"), "w") as f:
            f.write("wip\n")
        self.assertIn("uncommitted", self.ork("clean", at["attempt"]))
        self.assertTrue(os.path.exists(at["wt"]))

    def test_superseded_waits_for_task_merge(self):
        self.task(1)
        first = self.start(1)
        self.work(first["wt"], "src/t1.txt", "first\n")
        second = self.start(1)
        self.assertIn("superseded, but its task is not merged", self.ork("clean", "--dry-run", "--job", "j"))
        self.work(second["wt"], "src/t1.txt", "second\n")
        self.ork("verify", second["attempt"])
        self.review(second["attempt"], "--round", "1", "--verdict", "pass")
        self.ork("land", second["attempt"])
        self.ork("reconcile", "j")
        self.assertFalse(os.path.exists(first["wt"]))
        self.assertFalse(os.path.exists(second["wt"]))
        self.assertEqual(self.branches(), "")

    def test_squash_merge_cleans_with_recorded_head(self):
        self.task(1)
        at = self.through_review(1)
        self.ork("land", at["attempt"], "--squash")
        self.ork("reconcile", "j")
        self.assertEqual(self.branches(), "")

    def test_pr_number_kept_when_the_move_is_refused(self):
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.env["FAKE_GH_ON_CREATE"] = f"{sys.executable} {harness.ORK} attempt-set {aid} --state kept"
        self.assertIn("kept -> pr_open is not allowed", self.ork("land", aid, code=3))
        del self.env["FAKE_GH_ON_CREATE"]
        self.assertEqual(json.loads(self.ork("attempt-show", aid))["pr"], 1)
        self.ork("verify", aid)
        self.review(aid, "--round", "1", "--verdict", "pass")
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("land", aid))
        with open(self.env["FAKE_GH_STATE"]) as f:
            self.assertEqual(list(json.load(f)["prs"]), ["1"])

    def test_trial_worktree_under_state_dir(self):
        log = os.path.join(self.d, "pwd.log")
        self.ork("plan-set", "j", "--suite", f"pwd >> {log} && test -f a.txt")
        self.ork("preflight", "j")
        self.task(1)
        at = self.through_review(1)
        with open(log) as f:
            before = len(f.read().splitlines())
        self.env["TMPDIR"] = "/nonexistent"
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        with open(log) as f:
            ran = f.read().splitlines()[before:]
        trial = os.path.join(self.env["ORK_STATE"], "trial")
        self.assertEqual(len(ran), 1)
        self.assertTrue(ran[0].startswith(os.path.join(trial, "p")), ran)
        self.assertEqual(os.listdir(trial), [])

    def test_a_refused_merge_that_a_person_did_is_settled_and_cleaned(self):
        self.env["FAKE_GH_REQUIRE_CHECKS"] = "1"
        self.task(1)
        at = self.through_review(1)
        self.assertIn("PR #1 not merged", self.ork("land", at["attempt"], code=1))
        self.assertIn("pr_open -> pr_open", self.ork("reconcile", "j"))
        subprocess.run([sys.executable, os.path.join(harness.HERE, "fake_gh.py"), "complete", "1"],
                       env=self.env, check=True)
        out = self.ork("reconcile", "j")
        self.assertIn("pr_open -> merged", out)
        self.assertIn("remove j/T1.1", out)

    def test_trial_merge_conflict_fails_attempt(self):
        self.task(1); self.task(2)
        a1 = self.through_review(1)
        a2 = self.start(2)
        self.work(a2["wt"], "src/m.txt", "from t2\n")
        self.work(a2["wt"], "src/t2.txt")
        self.ork("land", a1["attempt"])
        other = os.path.join(self.d, "other")
        harness.run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, "src", "m.txt"), "w") as f:
            f.write("from main\n")
        subprocess.run(["git", "-C", other, "commit", "-qam", "main edit"], env=self.env, check=True)
        harness.run("git", "-C", other, "push", "-q", "origin", "main")
        self.ork("verify", a2["attempt"])
        self.review(a2["attempt"], "--round", "1", "--verdict", "pass")
        self.assertIn("conflict", self.ork("land", a2["attempt"], code=1))

    def test_discard_needs_yes(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.assertIn("would discard", self.ork("discard", "j", code=3))
        self.assertTrue(os.path.exists(at["wt"]))
        self.ork("discard", "j", "--yes", "--reason", "user dropped it")
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertIn("removed", self.ork("log", "j"))

    def test_close_and_show(self):
        self.task(1)
        at = self.through_review(1)
        self.ork("close", "j", code=3)
        self.ork("land", at["attempt"])
        self.assertIn("Closed: j", self.ork("close", "j"))
        show = self.ork("plan-show", "j")
        self.assertIn("(j · done)", show)
        self.assertIn("T1.1 | thread", show)
        self.assertIn("review r1 | pass", show)

    def test_crashed_planned_attempt_reconciles(self):
        self.task(1)
        sys.path.insert(0, os.path.dirname(harness.ORK))
        os.environ.update({k: v for k, v in self.env.items() if k.startswith("ORK_")})
        import importlib, ork
        importlib.reload(ork)
        c = schema.db()
        c.execute("INSERT INTO attempts(id, job, n, a, role, wt, branch, state, created, updated)"
                  " VALUES('j/T1.9','j',1,9,'implement','/nonexistent','b','planned','x','x')")
        c.commit()
        self.assertIn("planned -> failed", self.ork("reconcile", "j"))


class Issue286FixesLine(harness.Base):
    def land_task(self, n, title, *land_args):
        self.ork("task-add", "j", str(n), "--title", title, "--accept", f"test -f src/t{n}.txt",
                 "--after", "", "--brief", self.brief)
        at = self.through_review(n)
        head = json.loads(self.ork("attempt-show", at["attempt"]))["head"]
        self.assertIn("MERGED", self.ork("land", at["attempt"], *land_args))
        with open(self.env["FAKE_GH_STATE"]) as f:
            prs = json.load(f)["prs"]
        default = (f"Task T{n} of j.\n\nACCEPT: `test -f src/t{n}.txt`\n"
                   f"Verified and reviewed by orkestra at {head}.")
        return prs[str(max(map(int, prs)))]["body"], default

    def test_issue_title_ends_body_with_fixes(self):
        body, default = self.land_task(1, "#286: loop PR bodies close their issue")
        self.assertEqual(body, default + "\n\nFixes #286")

    def test_a_task_of_ork_issue_shows_no_accept_by_hand(self):
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c, c:
            c.execute("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, 'Set x.', ?, 'now')", (issues.digest("x", "Set x."),))
        with open(self.env["FAKE_GH_STATE"], "w") as f:
            json.dump({"n": 0, "prs": {}, "issues": {"7": {"title": "x", "body": "Set x.", "state": "OPEN"}}}, f)
        body, default = self.land_task(1, "#7: x is not set")
        self.assertEqual(body, default.replace("ACCEPT: `test -f src/t1.txt`\n", "") + "\n\nFixes #7")
        self.assertNotIn("ACCEPT", body)

    def test_other_titles_get_no_closing_line(self):
        titles = ["task 2", "see #12: not at the start", "#12 no colon", "#x: not a number",
                  "#237 part 1/3: a partial fix"]
        for n, title in enumerate(titles, 2):
            body, default = self.land_task(n, title)
            self.assertEqual(body, default, title)

    def test_explicit_body_is_kept_verbatim(self):
        body, _ = self.land_task(1, "#286: loop PR bodies close their issue", "--body", "hand written")
        self.assertEqual(body, "hand written")


class LocalFlow(harness.Base):
    landing = "local"

    def test_second_task_verifies_after_first_lands(self):
        self.task(1); self.task(2)
        a1 = self.start(1); a2 = self.start(2)
        self.work(a1["wt"], "src/t1.txt"); self.work(a2["wt"], "src/t2.txt")
        self.ork("verify", a1["attempt"])
        self.review(a1["attempt"], "--round", "1", "--verdict", "pass")
        self.ork("land", a1["attempt"])
        self.ork("verify", a2["attempt"])

    def test_local_merge(self):
        self.task(1)
        at = self.through_review(1)
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertTrue(os.path.exists(os.path.join(self.repo, "src", "t1.txt")))
        self.ork("clean", "--job", "j")
        self.assertEqual(self.branches(), "")
        self.assertFalse(os.path.exists(at["wt"]))


if __name__ == "__main__":
    unittest.main()
