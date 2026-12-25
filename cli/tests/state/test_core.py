#!/usr/bin/env python3
"""Tests for cli/orkloop/state/core.py.
Run: python3 -I cli/tests/state/test_core.py -v"""
import ast
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import prompt
from orkloop.sandbox import probe
from orkloop.state import core

COLD_STARTS = 2, "these tests run the ork.py of a copied checkout, once as a runner that stays, to see its build"


class Issue234RunnerBuild(harness.Steps):
    copy_ork = False
    GIT = ("git", "-c", "user.name=t", "-c", "user.email=t@t")

    def setUp(self):
        super().setUp()
        self.outer = os.path.join(self.d, "outer")
        os.makedirs(self.outer)
        harness.run(*self.GIT, "init", "-q", "-b", "main", self.outer)
        with open(os.path.join(self.outer, "o.txt"), "w") as f:
            f.write("o\n")
        harness.run(*self.GIT, "-C", self.outer, "add", "o.txt")
        harness.run(*self.GIT, "-C", self.outer, "commit", "-qm", "outer")
        self.checkout = os.path.join(self.outer, "checkout")
        os.makedirs(self.checkout)
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        for name in ("cli", "scripts"):
            shutil.copytree(os.path.join(harness.ROOT, name), os.path.join(self.checkout, name), ignore=ignore)
        with open(os.path.join(self.checkout, "stamp.txt"), "w") as f:
            f.write("one\n")
        self.copy_script = os.path.join(self.checkout, "cli", "ork.py")
        self.copy_ork = True

    def ork(self, *a, code=0):
        if not self.copy_ork:
            return super().ork(*a, code=code)
        p = subprocess.run([sys.executable, self.copy_script, *a], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, f"ork {' '.join(a)}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def commit_copy(self):
        harness.run(*self.GIT, "init", "-q", "-b", "main", self.checkout)
        harness.run(*self.GIT, "-C", self.checkout, "add", "-A")
        harness.run(*self.GIT, "-C", self.checkout, "commit", "-qm", "copy")
        return harness.run(*self.GIT, "-C", self.checkout, "rev-parse", "HEAD")

    def launch_round(self, n):
        if n > 1:
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
        lid = self.start(n)
        self.tick()
        return lid

    def builds(self, lid):
        return {u["seq"]: u["runner_build"] for u in self.show(lid)["units"]}

    def hang(self):
        self.ork("config-set", "loop.parallel", "2")
        self.scenario("contract", [{"hang": True}, {"hang": True}])

    def test_clean_checkout_records_the_sha_on_every_unit(self):
        sha = self.commit_copy()
        self.started()
        self.scenario("contract", [{"hang": True}])
        self.tick()
        self.assertEqual(self.sql("SELECT seq, kind, runner_build FROM loop_units WHERE loop=1 ORDER BY seq"),
                         [(1, "step", sha), (2, "round", sha)])
        show = self.show()
        self.assertEqual(prompt.schema_errors(harness.schema("cli-loop-show.json"), show), [])
        self.assertEqual([u["runner_build"] for u in show["units"]], [sha, sha])
        self.assertNotIn("runner_build", json.dumps(show["claim_rounds"]))
        lines = self.ork("loop", "show", "L1").splitlines()
        for seq in (1, 2):
            [head] = [ln for ln in lines if ln.startswith(f"  u{seq} ")]
            self.assertTrue(head.endswith(f"  build {sha}"), head)

    def test_untracked_is_clean_and_a_tracked_change_is_dirty(self):
        sha = self.commit_copy()
        with open(os.path.join(self.checkout, "untracked.txt"), "w") as f:
            f.write("u\n")
        self.hang()
        self.launch_round(1)
        self.assertEqual(self.builds(1), {1: sha})
        with open(os.path.join(self.checkout, "stamp.txt"), "w") as f:
            f.write("two\n")
        self.launch_round(2)
        self.assertEqual(self.builds(2), {1: f"{sha}+dirty"})

    def test_a_checkout_inside_another_work_tree_or_none_is_unknown(self):
        self.hang()
        self.launch_round(1)
        self.assertEqual(self.builds(1), {1: "unknown"})
        self.env["GIT_CEILING_DIRECTORIES"] = self.outer
        self.launch_round(2)
        self.assertEqual(self.builds(2), {1: "unknown"})

    def test_post_unit_records_the_build(self):
        sha = self.commit_copy()
        self.start(1)
        self.ork("loop", "pause", "L1")
        self.ork("loop", "say", "L1", "a note")
        self.tick()
        self.assertEqual(self.sql("SELECT role, runner_build FROM loop_units WHERE loop IS NULL"), [("post", sha)])

    def test_an_older_row_without_a_build_shows_a_dash(self):
        self.commit_copy()
        self.start(1)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started) VALUES(1, 1, 'step',"
                 " 'start', 'start', 'ork-L1-u1', ?, '2100-01-01T00:00:00Z')", self.udir(1, 1))
        show = self.show()
        self.assertEqual(prompt.schema_errors(harness.schema("cli-loop-show.json"), show), [])
        self.assertEqual([u["runner_build"] for u in show["units"]], [None])
        text = self.ork("loop", "show", "L1")
        self.assertNotIn("None", text)
        [head] = [ln for ln in text.splitlines() if ln.startswith("  u1 ")]
        self.assertTrue(head.endswith("  build -"), head)

    def test_runner_start_event_names_the_build(self):
        sha = self.commit_copy()
        self.seed_check()
        self.spawn(sys.executable, self.copy_script, "loop", "runner")
        [(_, detail)] = self.until(lambda: self.sql("SELECT ref, detail FROM events WHERE kind='runner-start'"),
                                     "runner start")
        self.assertTrue(detail.startswith(f"build {sha}; pid "), detail)

    def test_every_insert_site_names_the_build(self):
        found = {}
        for path in sorted(glob.glob(os.path.join(harness.ROOT, "cli", "orkloop", "**", "*.py"), recursive=True)):
            with open(path) as f:
                tree = ast.parse(f.read())
            hits = [n.value for n in ast.walk(tree)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and "INSERT INTO loop_units(" in n.value]
            if hits:
                found["/".join(path.split(os.sep)[-2:])] = hits
        self.assertEqual(sorted(found), ["claims/claimflow.py", "loop/post.py", "loop/recheck.py", "round/launch.py", "step/steps.py"])
        for name, hits in found.items():
            self.assertEqual(len(hits), 1, name)
            self.assertIn("runner_build", hits[0].split(")")[0], name)


class Issue376InheritedGit(harness.SpecBase):
    """ork started by a git hook of another repository: its variables name that repository."""

    def setUp(self):
        super().setUp()
        self.other = os.path.join(self.d, "other")
        harness.run("git", "init", "-q", "-b", "main", self.other)
        self.git = os.path.join(self.other, ".git")

    def test_a_spec_is_stored_for_the_named_repository(self):
        self.env.update(GIT_DIR=self.git)
        self.new("A")
        self.env.update(GIT_WORK_TREE=self.other, GIT_COMMON_DIR=self.git)
        self.new("B")
        self.assertEqual(self.q("SELECT DISTINCT repo FROM specs"), [(os.path.realpath(self.repo),)])

    def test_an_attempt_gets_its_worktree_from_the_repository_of_its_job(self):
        index = os.path.join(self.git, "index")
        self.env.update(GIT_DIR=self.git, GIT_WORK_TREE=self.other, GIT_INDEX_FILE=index,
                        GIT_OBJECT_DIRECTORY=os.path.join(self.git, "objects"), GIT_NAMESPACE="n")
        self.task(1)
        wt = self.start(1)["wt"]
        self.assertIn(wt, harness.run("git", "-C", self.repo, "worktree", "list", "--porcelain"))
        self.assertEqual(harness.run("git", "-C", wt, "status", "--porcelain"), "")
        self.assertFalse(os.path.exists(index))

    def test_the_names_of_a_repository_go_and_the_settings_of_the_user_stay(self):
        gone = ["GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE"]
        kept = ["GIT_AUTHOR_NAME", "GIT_COMMITTER_EMAIL", "GIT_SSH_COMMAND", "GIT_ASKPASS", "GIT_CONFIG_GLOBAL",
                "GIT_CEILING_DIRECTORIES"]
        with mock.patch.dict(os.environ, dict.fromkeys(gone + kept, "x")):
            core.load_env(core.ORK_SCRIPT)
            self.assertEqual([name for name in gone + kept if name in os.environ], kept)
        for name in gone:
            with mock.patch.dict(os.environ, {name: "x"}):
                core.load_env(core.ORK_SCRIPT)
                self.assertNotIn(name, os.environ)


class NewWorktreeKept(harness.Base):
    """A folder under .git/worktrees without its files is a worktree that `git worktree add` is still making. A git whose
    maintenance has no task worktree-prune does not remove it, and has no reflog-expire that would show a run (#534)."""

    def setUp(self):
        super().setUp()
        p = subprocess.run(["git", "-C", self.repo, "maintenance", "run", "--task=worktree-prune"], capture_output=True,
                           text=True, env=dict(os.environ, LC_ALL="C"))
        if "is not a valid task" in p.stderr:
            self.skipTest("the maintenance of this git has no task worktree-prune")
        self.assertEqual(p.returncode, 0, p.stderr)
        config = os.path.join(self.d, "gitconfig")
        with open(config, "w") as f:
            f.write("[maintenance]\n\tautoDetach = false\n[gc]\n\tautoDetach = false\n"
                    "[maintenance \"reflog-expire\"]\n\tenabled = true\n\tauto = -1\n")
        self.env.update(GIT_CONFIG_GLOBAL=config, GIT_TRACE=os.path.join(self.d, "trace"))

    def half_made(self, repo):
        path = os.path.join(repo, ".git", "worktrees", "half")
        os.makedirs(path)
        return path

    def maintained(self):
        """Another task of the same maintenance ran: the config above asks for it each time."""
        with open(self.env["GIT_TRACE"]) as f:
            return "git reflog expire --all" in f.read()

    def test_the_fetch_before_a_new_attempt_keeps_it(self):
        self.task(1)
        self.ork("brief-check", "j", "1")
        half = self.half_made(self.repo)
        os.remove(self.env["GIT_TRACE"])
        self.start(1, dispatch=False)
        self.assertTrue(self.maintained())
        self.assertTrue(os.path.isdir(half), "the maintenance of git removed a worktree that is being made")

    def test_the_commit_of_the_runner_check_keeps_it(self):
        repo = os.path.join(self.d, "probe")
        with mock.patch.dict(os.environ, self.env, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="user.name",
                             GIT_CONFIG_VALUE_0="someone"):
            core.keep_new_worktrees()
            core.keep_new_worktrees()
            self.assertEqual(os.environ["GIT_CONFIG_COUNT"], "2")
            self.assertEqual(harness.run("git", "config", "user.name"), "someone")
            probe.git("init", "-q", "-b", "main", repo)
            half = self.half_made(repo)
            probe.git("-C", repo, "commit", "-q", "--allow-empty", "-m", "probe")
        self.assertTrue(self.maintained())
        self.assertTrue(os.path.isdir(half), "the maintenance of git removed a worktree that is being made")


class Issue534OldGit(unittest.TestCase):
    """The tests of NewWorktreeKept under a git without the task reflog-expire that answers a run of worktree-prune as told."""

    def kept(self, answer):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "git"), "w") as f:
                f.write(f"#!/bin/sh\ncase \"$*\" in *--task=worktree-prune*) {answer};; esac\n"
                        f"exec {shutil.which('git')} -c maintenance.reflog-expire.enabled=false \"$@\"\n")
            os.chmod(f.name, 0o755)
            with mock.patch.dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"]):
                result = unittest.TestResult()
                unittest.defaultTestLoader.loadTestsFromTestCase(NewWorktreeKept).run(result)
        return result

    def test_they_skip_with_the_reason_without_the_task(self):
        result = self.kept("echo \"error: 'worktree-prune' is not a valid task\" >&2; exit 129")
        self.assertEqual((result.testsRun, result.failures, result.errors), (2, [], []))
        self.assertEqual([why for _, why in result.skipped], ["the maintenance of this git has no task worktree-prune"] * 2)

    def test_they_fail_when_the_task_fails_or_no_maintenance_runs(self):
        for answer, message in (("echo 'fatal: broken' >&2; exit 128", "fatal: broken"), ("exit 0", "False is not true")):
            result = self.kept(answer)
            self.assertEqual((result.skipped, len(result.failures), result.errors), ([], 2, []), answer)
            self.assertIn(message, result.failures[0][1])


if __name__ == "__main__":
    unittest.main()
