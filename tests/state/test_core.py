#!/usr/bin/env python3
"""Tests for scripts/orkloop/state/core.py.
Run: python3 -I tests/state/test_core.py -v"""
import ast
import glob
import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import prompt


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
        for name in ("scripts", "references"):
            shutil.copytree(os.path.join(harness.ROOT, name), os.path.join(self.checkout, name), ignore=ignore)
        with open(os.path.join(self.checkout, "stamp.txt"), "w") as f:
            f.write("one\n")
        self.copy_script = os.path.join(self.checkout, "scripts", "ork.py")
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
        for path in sorted(glob.glob(os.path.join(harness.ROOT, "scripts", "orkloop", "**", "*.py"), recursive=True)):
            with open(path) as f:
                tree = ast.parse(f.read())
            hits = [n.value for n in ast.walk(tree)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and "INSERT INTO loop_units(" in n.value]
            if hits:
                found["/".join(path.split(os.sep)[-2:])] = hits
        self.assertEqual(sorted(found), ["claims/claimflow.py", "loop/post.py", "round/launch.py", "step/steps.py"])
        for name, hits in found.items():
            self.assertEqual(len(hits), 1, name)
            self.assertIn("runner_build", hits[0].split(")")[0], name)


if __name__ == "__main__":
    unittest.main()
