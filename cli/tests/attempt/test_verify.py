#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/verify.py.
Run: python3 -I cli/tests/attempt/test_verify.py -v"""
import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import verify
from orkloop.state import core


class Issue361FailedVerify(harness.Base):
    """A failed `ork verify` takes the earlier pass back (#361), and a `--brief` other than the stored one is
    refused."""
    landing = "local"

    def show(self, aid):
        return json.loads(self.ork("attempt-show", aid))

    def head(self, wt):
        return harness.run("git", "-C", wt, "rev-parse", "HEAD")

    def main_head(self):
        return harness.run("git", "-C", self.repo, "rev-parse", "main")

    def query(self, q, *args):
        with contextlib.closing(sqlite3.connect(os.path.join(self.d, "state", "ork.db"))) as c:
            return c.execute(q, args).fetchall()

    def failures(self, aid):
        return self.query("SELECT COUNT(*) FROM events WHERE ref=? AND kind='verify-failed'", aid)[0][0]

    def drop(self, wt, name):
        os.remove(os.path.join(wt, *name.split("/")))
        subprocess.run(["git", "-C", wt, "commit", "-qam", f"drop {name}"], check=True, env=self.env)
        return self.head(wt)

    def stray(self, wt):
        path = os.path.join(wt, "src", "wip.txt")
        with open(path, "w") as f:
            f.write("wip\n")
        return path

    def brief_with(self, text):
        path = os.path.join(self.d, "other.md")
        with open(path, "w") as f:
            f.write(text)
        return path

    def verified(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        return at["attempt"], at["wt"]

    def test_broken_accept_after_approval_needs_a_new_pass_and_review(self):
        self.task(1)
        at = self.through_review(1)
        aid, wt = at["attempt"], at["wt"]
        before = self.main_head()
        broken = self.drop(wt, "src/t1.txt")
        self.assertIn("VERIFY FAILED", self.ork("verify", aid, code=1))
        row = self.show(aid)
        self.assertEqual((row["state"], row["head"], row["note"]),
                         ("live", broken, f"verify failed at {broken[:12]}"))
        self.ork("land", aid, code=3)
        self.assertEqual(self.main_head(), before)
        self.work(wt, "src/t1.txt")
        self.ork("verify", aid)
        self.ork("land", aid, code=3)
        self.assertEqual(self.main_head(), before)
        self.review(aid, "--round", "1", "--verdict", "pass")
        self.assertIn("MERGED", self.ork("land", aid))
        self.assertEqual(self.show(aid)["state"], "merged")

    def test_failure_on_the_approved_head_takes_the_approval_back(self):
        self.task(1)
        at = self.through_review(1)
        aid, wt = at["attempt"], at["wt"]
        head = self.head(wt)
        self.stray(wt)
        self.assertIn("uncommitted files", self.ork("verify", aid, code=1))
        row = self.show(aid)
        self.assertEqual((row["state"], row["head"]), ("live", head))
        self.ork("land", aid, code=3)

    def test_failure_on_a_verified_attempt_refuses_the_review(self):
        aid, wt = self.verified()
        self.drop(wt, "src/t1.txt")
        self.ork("verify", aid, code=1)
        self.assertEqual(self.show(aid)["state"], "live")
        self.ork("dispatch", aid, "--role", "review", code=3)
        self.ork("review", aid, "--round", "1", "--verdict", "pass", code=3)

    def test_review_block_stays_and_the_round_goes_on(self):
        aid, wt = self.verified()
        self.review(aid, "--round", "1", "--verdict", "block", "--blockers", "1")
        stray = self.stray(wt)
        self.ork("verify", aid, code=1)
        self.assertEqual(self.show(aid)["state"], "review_block")
        os.remove(stray)
        self.work(wt, "src/t1.txt", "fixed\n")
        self.ork("verify", aid)
        stray = self.stray(wt)
        self.ork("verify", aid, code=1)
        self.assertEqual(self.show(aid)["state"], "live")
        os.remove(stray)
        self.work(wt, "src/t1.txt", "repaired\n")
        self.ork("verify", aid)
        self.assertEqual(self.query("SELECT round, verdict FROM reviews WHERE attempt=?", aid), [(1, "block")])
        self.review(aid, "--round", "2", "--verdict", "pass")
        self.assertEqual(self.show(aid)["state"], "approved")

    def test_kept_stays_kept(self):
        aid, wt = self.verified()
        self.ork("attempt-set", aid, "--state", "kept")
        self.stray(wt)
        self.assertIn("VERIFY FAILED", self.ork("verify", aid, code=1))
        self.assertEqual(self.show(aid)["state"], "kept")

    def test_a_different_brief_is_refused_before_any_check(self):
        aid, wt = self.verified()
        checked_head = self.head(wt)
        self.work(wt, "a.txt", "changed\n")
        with open(self.brief) as f:
            wide = f.read().replace("EDIT: src/*", "EDIT: src/*, a.txt")
        out = self.ork("verify", aid, "--brief", self.brief_with(wide), code=3)
        for part in ("T1", "task-add", "brief-check"):
            self.assertIn(part, out)
        self.assertNotIn("VERIFY FAILED", out)
        self.assertNotIn("$ test -f", out)
        row = self.show(aid)
        self.assertEqual((row["state"], row["head"]), ("verified", checked_head))
        self.assertEqual(self.failures(aid), 0)

    def test_a_moved_file_counts_with_both_names(self):
        """git diff --name-only names the new path of a rename alone: a file out of scope was moved into scope unseen."""
        self.task(1)
        at = self.start(1)
        os.makedirs(os.path.join(at["wt"], "src"), exist_ok=True)
        for args in (("mv", "a.txt", "src/t1.txt"), ("commit", "-qm", "move")):
            subprocess.run(["git", "-C", at["wt"], *args], check=True, env=self.env)
        self.assertIn("files outside EDIT/CREATE: a.txt\n", self.ork("verify", at["attempt"], code=1))

    def test_a_brief_file_that_was_widened_since_does_not_widen_the_scope(self):
        self.task(1)
        at = self.start(1)
        [(brief,)] = self.query("SELECT brief FROM tasks")
        with open(brief, "a") as f:
            f.write("EDIT: src/*, a.txt\n")
        self.work(at["wt"], "src/t1.txt")
        self.work(at["wt"], "a.txt", "changed\n")
        self.assertIn("files outside EDIT/CREATE: a.txt", self.ork("verify", at["attempt"], code=1))

    def test_a_name_that_git_quotes_is_read_as_it_is(self):
        """src/ü.txt is below src/, and a folder whose name starts with a space is another folder than src (#599)."""
        self.task(1)
        at = self.start(1)
        os.makedirs(os.path.join(at["wt"], " src"))
        for name in ("src/ü.txt", " src/t1.txt"):
            self.work(at["wt"], name)
        self.assertIn("files outside EDIT/CREATE:  src/t1.txt\n", self.ork("verify", at["attempt"], code=1))

    def test_the_stored_brief_as_a_file_is_accepted(self):
        aid = self.verified()[0]
        shown = self.ork("attempt-show", aid, "--brief")
        for text in (shown, shown.rstrip("\n"), shown + "\n\n"):
            self.ork("verify", aid, "--brief", self.brief_with(text))
            self.assertEqual(self.show(aid)["state"], "verified")

    def test_a_brief_that_is_not_a_file_is_a_usage_error(self):
        aid = self.verified()[0]
        for path in (os.path.join(self.d, "missing.md"), self.d):
            self.assertIn(f"--brief takes a brief file; {path!r} is not a file",
                          self.ork("verify", aid, "--brief", path, code=2))
        self.assertEqual((self.show(aid)["state"], self.failures(aid)), ("verified", 0))

    def test_a_task_without_a_stored_brief_takes_the_file(self):
        self.ork("task-add", "j", "1", "--title", "task 1", "--accept", "test -f src/t1.txt")
        at = self.start(1, dispatch=False)
        aid = at["attempt"]
        self.work(at["wt"], "src/t1.txt")
        narrow = self.brief_with("EDIT: nothing.txt\nCREATE: none\n")
        self.assertIn("outside EDIT/CREATE", self.ork("verify", aid, "--brief", narrow, code=1))
        self.ork("verify", aid, "--brief", self.brief)
        self.assertEqual(self.show(aid)["state"], "verified")


class TreeProblems(unittest.TestCase):
    def test_each_problem_is_named(self):
        """verify.tree_problems, which ork verify and the verify step share: each state of a worktree has one problem."""
        with tempfile.TemporaryDirectory() as d:
            repo = harness.new_repo(d)[1]

            def git(*args):
                return harness.run("git", "-C", repo, *args)

            def write(name):
                with open(os.path.join(repo, name), "w") as f:
                    f.write("x\n")

            at = {"branch": "ork/t1", "base_sha": git("rev-parse", "HEAD")}
            git("checkout", "-q", "-b", "ork/t1")
            write("done.txt")
            git("add", "done.txt")
            git("commit", "-qm", "work")
            done, unrelated = git("rev-parse", "HEAD"), git("commit-tree", "HEAD^{tree}", "-m", "unrelated")
            for case, change, head, said in (
                    ("nothing is wrong", (), done, []), ("no commit", (), at["base_sha"], ["no commit"]),
                    ("not on top of the base", (), unrelated, ["descend"]),
                    ("another branch", ("checkout", "-q", "main"), done, ["ork/t1"]),
                    ("no branch", ("checkout", "-q", "--detach", done), done, ["ork/t1"])):
                with self.subTest(case):
                    if change:
                        git(*change)
                    self.assert_said(repo, at, head, said)
            git("checkout", "-q", "ork/t1")
            write("left.txt")
            self.assert_said(repo, at, done, ["left.txt"])

    def assert_said(self, repo, at, head, said):
        problems = verify.tree_problems(lambda *args: core.sh(["git", "-C", repo, *args], check=False), at, head)
        self.assertEqual(len(problems), len(said), problems)
        for problem, part in zip(problems, said):
            self.assertIn(part, problem)


class Issue365Verify(harness.Issue365Base):
    def move_base(self, *covers, name="src/other.txt"):
        """The base gets a commit between brief-check and attempt-new; the attempt's row from attempt-new."""
        self.tracked(*covers)
        self.check()
        moved = self.commit_main(name)
        self.ork("attempt-new", "j", "1")
        self.ork("dispatch", self.aid)
        wt, base = self.q("SELECT wt, base_sha FROM attempts")[0]
        self.assertEqual(base, moved)
        self.work(wt, "src/t1.txt")
        return base

    def head(self):
        return harness.run("git", "-C", self.q("SELECT wt FROM attempts")[0][0], "rev-parse", "HEAD")

    def test_a_passing_proof_is_recorded(self):
        self.ready(("S-1", self.red_proof))
        out, head = self.verify(), self.head()
        self.assertEqual(self.attempt(), ("verified", head))
        self.assertIn(f"PROOF S-1 at {head[:12]}: $ {self.red_proof} -> exit 0", out.splitlines())
        self.assertEqual(self.green(), [(self.key("S-1", self.red_proof), 1, head)])

    def test_two_passing_proofs(self):
        covers = (("S-1", self.red_proof), ("S-2", "grep x src/t1.txt"))
        self.ready(*covers)
        out, head = self.verify(), self.head()
        for pid, command in covers:
            self.assertIn(f"PROOF {pid} at {head[:12]}: $ {command} -> exit 0", out.splitlines())
        self.assertEqual(self.green(), [(self.key(*cover), 1, head) for cover in covers])

    def test_an_ignored_file_of_the_worker_does_not_count(self):
        self.commit_main(".gitignore", "*.ign\n")
        at = self.ready(("S-1", "test -f src/local.ign"))
        with open(os.path.join(at["wt"], "src", "local.ign"), "w") as f:
            f.write("x\n")
        self.assertIn("the proof of S-1 failed at the head (it runs in a fresh worktree after SETUP; git-ignored "
                      "files are not there)", self.verify(code=1))
        self.assertEqual(self.attempt()[0], "live")
        self.assertEqual(self.green(), [])

    def test_every_proof_must_pass(self):
        covers = (("S-1", "echo ran && test -f src/none.txt"), ("S-2", self.red_proof),
                  ("S-3", f"{self.red_proof} && {harness.SKIPPED}"), ("S-4", f"{self.red_proof} && {harness.NO_TEST}"))
        self.ready(*covers)
        out = self.verify(code=1)
        for (pid, command), code in zip(covers, (1, 0, 0, 0)):
            self.assertIn(f"PROOF {pid} at {self.head()[:12]}: $ {command} -> exit {code}", out)
        self.assertIn("the proof of S-1 failed at the head", out)
        self.assertIn("the proof of S-3 has only skipped tests at the head", out)
        self.assertIn("the proof of S-4 ran no test at the head", out)
        self.assertNotIn("the proof of S-2", out)
        self.assertEqual(self.attempt()[0], "live")
        self.assertEqual(self.green(), [])

    def test_one_proof_that_does_not_pass_is_enough(self):
        self.ready(("S-1", self.red_proof), ("S-2", f"{self.red_proof} && {harness.SKIPPED}"))
        self.assertIn("the proof of S-2 has only skipped tests at the head", self.verify(code=1))
        self.assertEqual(self.green(), [])

    def test_no_proof_runs_after_an_earlier_failure(self):
        marker = os.path.join(self.d, "marker")
        self.tracked(("S-1", f"touch {marker} && {self.red_proof}"))
        at = self.start(1)
        os.remove(marker)

        def refused(message):
            self.assertIn(message, self.verify(code=1))
            self.assertFalse(os.path.exists(marker))
            self.assertEqual(self.green(), [])

        self.work(at["wt"], "src/other.txt")
        refused("ACCEPT failed")
        self.work(at["wt"], "src/t1.txt")
        self.suite("false")
        refused("SUITE failed")
        self.suite("touch left.txt")
        refused("left files behind")
        os.remove(os.path.join(at["wt"], "left.txt"))
        self.suite("true")
        self.verify()
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(len(self.green()), 1)

    def test_a_newer_base_is_checked_and_recorded(self):
        covers = (("S-1", self.red_proof), ("S-2", f"{self.red_proof} || {harness.NO_TEST}"))
        base = self.move_base(*covers)
        self.assertNotIn(base, [detail for _, _, detail in self.red()])
        self.verify()
        self.assertEqual(self.red()[2:], [(self.key(*cover), 1, base) for cover in covers])
        self.assertEqual(self.green(), [(self.key(*cover), 1, self.head()) for cover in covers])

    def not_red_on_the_newer_base(self, command, words):
        base = self.move_base(("S-1", command))
        end = (f"; end the attempt (ork attempt-set {self.aid} --state failed), then change --covers or start a new "
               "attempt")
        out = self.verify(code=1)
        self.assertIn(f"- the proof of S-1 {words.format(base[:12])}{end}\n$ {command}\n", out)
        self.assertIn("shown", out.split(f"$ {command}\n")[1])
        self.assertEqual(self.red()[1:], [(self.key("S-1", command), 0, base)])
        out = self.verify(code=1)
        self.assertIn(f"- the proof of S-1 was not seen failing on the attempt's base {base[:12]}{end}",
                      out.splitlines())
        self.assertNotIn("PROOF S-1 at", out)
        self.assertEqual(len(self.red()), 2)
        self.assertEqual(self.green(), [])

    def test_a_newer_base_that_holds_the_promise(self):
        self.not_red_on_the_newer_base("test -f src/other.txt && echo shown",
                                       "passes on the attempt's base {} before any change")

    def test_a_newer_base_that_only_skips(self):
        self.not_red_on_the_newer_base(f"test -f src/other.txt && echo shown && {harness.SKIPPED}",
                                       "has only skipped tests on the attempt's base {}")

    def test_a_proof_never_seen_failing(self):
        self.ready(("S-1", self.red_proof))
        self.q("DELETE FROM checks WHERE kind='proof-red'")
        out = self.verify(code=1)
        self.assertIn("- the proof of S-1 was never seen failing: run ork brief-check j 1", out.splitlines())
        self.assertNotIn("end the attempt", out)
        self.assertEqual((self.red(), self.green()), ([], []))

    def test_every_proof_has_its_own_worktree(self):
        self.ready(("S-1", f"touch src/left && {self.red_proof}"), ("S-2", f"! test -e src/left && {self.red_proof}"))
        self.verify()
        self.assertEqual(len(self.green()), 2)

    def test_part_and_manual_run_nothing(self):
        self.ready(("S-1", "part"), ("S-2", "manual"))
        self.assertNotIn("PROOF S-", self.verify())
        self.assertEqual(self.green(), [])

    def test_failing_setup(self):
        self.ready(("S-1", self.red_proof))
        self.ork("plan-set", "j", "--setup", "false")
        self.assertRegex(self.verify(code=1), r"the proof of S-1 .*SETUP failed")
        self.assertEqual(self.green(), [])

    def test_failing_setup_on_a_newer_base(self):
        self.move_base(("S-1", self.red_proof))
        self.ork("plan-set", "j", "--setup", "false")
        self.assertRegex(self.verify(code=1), r"the proof of S-1 .*SETUP failed")
        self.assertEqual((len(self.red()), self.green()), (1, []))

    def test_an_attempt_merged_meanwhile_is_left_alone(self):
        self.ready(("S-1", self.red_proof))
        before = self.events()
        for then in ("true", "false"):
            self.q("UPDATE attempts SET state='live'")
            self.suite(self.sql("UPDATE attempts SET state='merged', head='of the merge'", then))
            self.assertIn(f"{self.aid} is merged now; this verify is not recorded", self.verify(code=3))
            self.assertEqual(self.attempt(), ("merged", "of the merge"))
            self.assertEqual((self.events(), self.green()), (before, []))

    def test_an_attempt_that_became_pr_open(self):
        self.ready(("S-1", self.red_proof))
        self.suite(self.sql("UPDATE attempts SET state='pr_open'"))
        self.assertIn(f"{self.aid} is pr_open now; this verify is not recorded", self.verify(code=3))
        self.assertEqual((self.attempt()[0], self.events("verify-failed"), self.green()), ("pr_open", [], []))
        self.q("UPDATE attempts SET state='live'")
        self.suite(self.sql("UPDATE attempts SET state='pr_open'", "false"))
        self.verify(code=1)
        self.assertEqual((self.attempt()[0], len(self.events("verify-failed")), self.green()), ("live", 1, []))

    def test_covers_that_changed_meanwhile(self):
        self.ready(("S-1", self.red_proof))
        self.ork("attempt-set", self.aid, "--state", "kept")
        before = self.attempt()
        self.suite(self.sql("UPDATE task_promises SET proof='test -f src/m.txt'"))
        self.assertIn("what T1 covers changed while verify ran; run it again", self.verify(code=3))
        self.assertEqual((self.attempt(), self.green()), (before, []))


if __name__ == "__main__":
    unittest.main()
