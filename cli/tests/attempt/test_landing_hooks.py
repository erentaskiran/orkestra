#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/landing.py: the git hooks of the user and a local merge.
Run: python3 -I cli/tests/attempt/test_landing_hooks.py -v"""
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.attempt import gate
from orkloop.state import core


class Issue614Hooks(harness.Land):
    landing = "local"

    def setUp(self):
        super().setUp()
        self.hooks = os.path.join(self.repo, ".git", "hooks")
        self.log = os.path.join(self.d, "hook.log")
        self.seen = os.path.join(self.d, "seen")
        self.look = (f"cd {shlex.quote(self.repo)} && git branch --show-current && git rev-parse HEAD main && "
                     "git ls-files -s && git status --porcelain && find . -name MERGE_HEAD")

    def git(self, *args):
        return harness.run("git", "-C", self.repo, *args)

    def hook(self, name, body):
        """The hook name of the checkout: it logs where it runs, then runs body without the variables that name a worktree."""
        os.makedirs(self.hooks, exist_ok=True)
        path = os.path.join(self.hooks, name)
        with open(path, "w") as f:
            f.write(f"#!/bin/sh\npwd -P >> {shlex.quote(self.log)}\nunset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE\n{body}\n")
        os.chmod(path, 0o755)
        return path

    def ran(self):
        """The folders in which hooks ran since the last call."""
        lines = harness.read_file(self.log) or ""
        if lines:
            os.remove(self.log)
        return lines.splitlines()

    def checkout(self):
        return harness.run("sh", "-c", self.look)

    def state_of(self):
        [(state,)] = self.sql("SELECT state FROM attempts")
        return state

    def branch(self):
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        return branch

    def holds(self, ref, head):
        return subprocess.run(["git", "-C", self.repo, "merge-base", "--is-ancestor", head, ref]).returncode == 0

    def parked(self, before):
        """The loop parked with its attempt approved and the checkout as before; returns the text of the notification."""
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        self.assertEqual((self.state_of(), self.checkout()), ("approved", before))
        ends = [detail for detail in self.events("unit-end") if " land " in detail]
        self.assertEqual(len([detail for detail in ends if "land failed" in detail]), 2, ends)
        self.assertNotIn("network:", "\n".join(ends))
        self.assertNotIn("checkout-busy", self.notifies())
        [payload] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        return json.loads(payload[0])["text"]

    def goes_on(self):
        self.ork("loop", "resume", "L1")
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.assertEqual(self.state_of(), "merged")
        self.assertIn("src/land.txt", self.git("ls-files"))
        self.assertEqual(self.git("rev-list", "--merges", "--count", "main"), "1")

    def test_a_loop_parks_with_the_text_of_the_hook_and_goes_on_without_it(self):
        self.approved()
        before = self.checkout()
        said = ["lint: 2 problems", "a.py: bad", "b.py: worse", "Connection refused", "see the log"]
        path = self.hook("pre-merge-commit", "\n".join(f"echo {shlex.quote(line)}" for line in said) + "\nexit 1")
        self.drive()
        text = self.parked(before)
        for part in (*said, "temporary worktree", "is as it was", f"git merge --no-ff {self.branch()}", "ork loop resume"):
            self.assertIn(part, text)
        os.remove(path)
        self.goes_on()

    def test_a_loop_goes_on_after_a_merge_by_hand(self):
        self.approved()
        before = self.checkout()
        self.hook("commit-msg", f'test "$(pwd -P)" = {shlex.quote(os.path.realpath(self.repo))} || '
                                "{ echo node_modules is missing; exit 1; }")
        self.drive()
        self.assertIn("node_modules is missing", self.parked(before))
        self.git("merge", "-q", "--no-ff", "--no-edit", self.branch())
        self.goes_on()

    def test_by_hand_a_refusal_and_a_kill_leave_everything_as_it_was(self):
        for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            self.env.pop(name)
        with mock.patch.dict(self.env, GIT_AUTHOR_NAME="w", GIT_AUTHOR_EMAIL="w@w", GIT_COMMITTER_NAME="w", GIT_COMMITTER_EMAIL="w@w"):
            aid, _wt, head = self.approved()
        before, base = self.checkout(), self.git("rev-parse", "main")
        self.assertEqual(self.git("status", "--porcelain"), "")
        for end, said in (("echo the hook says no\nexit 1", "the hook says no"), ("kill -9 $PPID", "git and the hook said: nothing")):
            with self.subTest(end=end):
                path = self.hook("pre-merge-commit", f"({self.look}) > {shlex.quote(self.seen)}\n{end}")
                out = self.ork("land", aid, code=1)
                for part in (said, "temporary worktree", f"the checkout {self.repo} is as it was", "ork loop resume",
                             f"git merge --no-ff {self.branch()} in the checkout", f"ork land {aid}"):
                    self.assertIn(part, out)
                for part in ("TRIAL MERGE FAILED", "conflict with the newest base", "MERGED"):
                    self.assertNotIn(part, out)
                [place] = self.ran()
                self.assertTrue(place.startswith(os.path.realpath(self.state_dir)), place)
                self.assertEqual(harness.read_file(self.seen).strip(), before)
                self.assertEqual((self.state_of(), self.checkout()), ("approved", before))
        os.remove(path)
        self.assertIn(f"MERGED {aid} into main", self.ork("land", aid))
        self.assertEqual(self.state_of(), "merged")
        [title] = self.sql("SELECT title FROM tasks WHERE n=1")
        self.assertEqual(self.git("log", "-1", "--format=%P|%s|%an <%ae>|%cn <%ce>", "main"),
                         f"{base} {head}|Merge j: T1 {title[0]}|t <t@t>|t <t@t>")
        self.assertEqual((self.git("branch", "--show-current"), self.git("status", "--porcelain")), ("main", ""))
        self.assertNotIn(os.path.join(self.state_dir, "trial"), self.git("worktree", "list"))
        self.assertEqual(os.listdir(os.path.join(self.state_dir, "trial")), [])

    def test_hooks_in_an_ignored_folder_and_a_hook_of_the_worktree(self):
        aid = self.approved()[0]
        self.git("config", "core.hooksPath", ".husky/_")
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as f:
            f.write(".husky\n")
        self.hooks = os.path.join(self.repo, ".husky", "_")
        for name in ("pre-merge-commit", "commit-msg"):
            with self.subTest(name=name):
                path, before = self.hook(name, "echo husky says no\nexit 1"), self.checkout()
                self.assertIn("husky says no", self.ork("land", aid, code=1))
                self.assertEqual((self.state_of(), self.checkout()), ("approved", before))
                os.remove(path)
        self.ran()
        self.hook("post-checkout", "exit 1")
        self.assertIn("MERGED", self.ork("land", aid))
        self.assertEqual((self.state_of(), self.ran()), ("merged", []))

    def test_what_happens_while_the_hook_runs_stops_the_merge(self):
        aid, _wt, head = self.approved()
        base, db = self.git("rev-parse", "main"), os.path.join(self.state_dir, "ork.db")
        write = (f"import sqlite3; c = sqlite3.connect({db!r}, timeout=0); "
                 "c.execute(\"UPDATE attempts SET state='verified'\"); c.commit()")
        cases = (
            (f"{shlex.quote(sys.executable)} -I -c {shlex.quote(write)}", 3, "changed before the merge: verified",
             lambda: self.assertEqual(self.state_of(), "verified"),
             lambda: self.sql("UPDATE attempts SET state='approved'")),
            ("echo mine > mine.txt && git add mine.txt", 3, "has changes that are not committed (mine.txt)",
             lambda: self.assertEqual(self.git("status", "--porcelain"), "A  mine.txt"),
             lambda: self.git("rm", "-qf", "mine.txt")),
            ("git checkout -q -b mine", 3, "is not on main but on mine",
             lambda: self.assertEqual(self.git("branch", "--show-current"), "mine"),
             lambda: self.git("checkout", "-q", "main")),
            ("git commit -q --allow-empty -m mine", 1, "base moved since the trial",
             lambda: self.assertEqual(self.git("log", "-1", "--format=%s %P", "main"), f"mine {base}"),
             lambda: None),
        )
        for change, code, said, kept, undo in cases:
            with self.subTest(change=change):
                self.hook("pre-merge-commit", f"cd {shlex.quote(self.repo)} && {change} && echo done >> {shlex.quote(self.log)}")
                out = self.ork("land", aid, code=code)
                self.assertIn(said, out)
                self.assertNotIn("MERGED", out)
                self.assertEqual(self.ran()[1:], ["done"])
                self.assertNotEqual(self.state_of(), "merged")
                self.assertFalse(self.holds("main", head) or self.holds("HEAD", head))
                kept()
                undo()

    def test_only_a_base_that_holds_the_merge_counts_as_merged(self):
        aid = self.approved()[0]
        real = gate.last_look
        for change, said in ((("commit", "-q", "--allow-empty", "-m", "mine"), "fast-forward"), (("checkout", "-q", "-b", "mine"), "")):
            def last_look(*args, change=change):
                why = real(*args)
                self.git(*change)
                return why
            out = io.StringIO()
            with (self.subTest(change=change), mock.patch.dict(os.environ, self.env, clear=True),
                  mock.patch.object(gate, "last_look", last_look),
                  mock.patch.multiple(core, STATE=self.state_dir, WT_ROOT=self.env["ORK_WORKTREES"]),
                  contextlib.redirect_stdout(out), contextlib.redirect_stderr(out)):
                self.assertEqual(cli.main(["land", aid]), 1, out.getvalue())
                self.assertIn("main in ", out.getvalue())
                self.assertIn(said, out.getvalue())
                self.assertNotIn("MERGED", out.getvalue())
                self.assertEqual(self.state_of(), "approved")
                self.assertEqual(self.sql("SELECT * FROM events WHERE detail LIKE '%local merge%'"), [])
                self.assertEqual(self.git("rev-list", "--merges", "--count", "main"), "0")

    def test_a_conflict_is_still_the_attempts_fault(self):
        aid = self.approved("src/m.txt", "theirs\n")[0]
        with open(os.path.join(self.repo, "src", "m.txt"), "w") as f:
            f.write("mine\n")
        self.git("commit", "-qam", "mine")
        self.hook("pre-merge-commit", "exit 1")
        self.assertIn("conflict with the newest base", self.ork("land", aid, code=1))
        self.assertEqual((self.state_of(), self.ran()), ("failed", []))


if __name__ == "__main__":
    unittest.main()
