#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/start.py and trial.py: which locked entry of git counts as the trial's by what its file gitdir
holds, and a cleanup of such an entry that is itself killed half way (#677).
Run: python3 -I tests/step/test_start_gitdir.py -v"""
import contextlib
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.state import core, schema
from orkloop.step import start, steps, trial

WATCHERS = []


def audit(event, args):
    for watcher in WATCHERS:
        watcher(event, args)


sys.addaudithook(audit)


class Killed(BaseException):
    pass


class LockedEntry(unittest.TestCase):
    @contextlib.contextmanager
    def case(self, **what):
        """A subtest with a repository and a state folder of its own."""
        with self.subTest(**what), tempfile.TemporaryDirectory(prefix="ork-test-") as d:
            self.d = os.path.realpath(d)
            _, self.repo = harness.new_repo(self.d)
            self.sha = harness.run("git", "-C", self.repo, "rev-parse", "HEAD")
            state = os.path.join(self.d, "state")
            self.path = os.path.join(state, "trial", "L7")
            os.makedirs(os.path.dirname(self.path))
            with mock.patch.object(core, "STATE", state):
                yield

    def killed(self, path, there=False, reason="initializing"):
        """A worktree at path that git still holds locked, its folder removed unless there. Returns its entry in git."""
        harness.run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", path, self.sha)
        entry = harness.run("git", "-C", path, "rev-parse", "--absolute-git-dir")
        fakelib.write_text(os.path.join(entry, "locked"), reason + "\n")
        if not there:
            shutil.rmtree(path)
        return entry

    def names(self, entry, text):
        fakelib.write_text(os.path.join(entry, "gitdir"), text)

    def relative(self, entry, path):
        self.names(entry, os.path.relpath(os.path.join(path, ".git"), entry) + "\n")

    def known(self):
        return harness.run("git", "-C", self.repo, "worktree", "list", "--porcelain")

    def with_start(self):
        with start.trial_worktree(self.repo, 7, self.sha) as path:
            self.fresh(path)

    def with_trial(self):
        def suite(ctx, k, kind, path, command, junit_dir=None):
            self.fresh(path)
            return 0

        unit = os.path.join(self.d, "unit")
        os.makedirs(unit, exist_ok=True)
        ctx = {"loop": {"id": 7, "job": "j", "n": 1}, "unit": {"loop": 7, "seq": 1, "dir": unit, "unit": "x"},
               "cfg": {"job.setup": "none", "job.suite": "true"}}
        with contextlib.closing(schema.db()) as c, mock.patch.object(steps, "step_command", suite):
            got = trial.loop_trial(c, ctx, {"id": "j", "repo": self.repo, "base": "main"}, self.sha, self.sha)
        self.assertEqual(got, (True, self.sha, None, None))

    def fresh(self, path):
        self.assertEqual(path, self.path)
        self.assertEqual(harness.run("git", "-C", path, "rev-parse", "HEAD"), self.sha)
        self.assertEqual(harness.run("git", "-C", path, "status", "--porcelain", "--ignored"), "")

    def assert_only(self, before, entry):
        self.assertEqual(self.known(), before)
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(os.path.exists(entry))

    def test_a_relative_gitdir(self):
        for step in (self.with_start, self.with_trial):
            for there in (True, False):
                with self.case(step=step.__name__, there=there):
                    mine = os.path.join(self.d, "mine", "L7")
                    other = self.killed(mine, True, "I work here")
                    self.relative(other, mine)
                    before = self.known()
                    entry = self.killed(self.path, there)
                    self.relative(entry, self.path)
                    for _ in range(2):
                        step()
                        self.assert_only(before, entry)
                    self.assertEqual(harness.read_file(os.path.join(other, "locked")), "I work here\n")

    def test_a_cut_gitdir(self):
        for step in (self.with_start, self.with_trial):
            for cut, stays in (("", False), ("/.git", False), ("/.gi", True), (None, True), ("/", None)):
                with self.case(step=step.__name__, cut=cut):
                    before = self.known()
                    entry = self.killed(self.path)
                    self.names(entry, self.path[:-1] if cut is None else self.path + cut)
                    for _ in range(2):
                        step()
                    if stays:
                        self.assertTrue(os.path.isfile(os.path.join(entry, "locked")))
                    elif stays is False:
                        self.assert_only(before, entry)

    def drop_killed_at(self, stop):
        """drop_trial, killed just before its change number stop; False when it has fewer changes."""
        count = [0]

        def watcher(event, args):
            worktree = event == "subprocess.Popen" and "worktree" in args[1][:-1]
            if worktree or event in ("os.remove", "os.rmdir", "shutil.rmtree"):
                count[0] += 1
                if count[0] == stop:
                    raise Killed

        WATCHERS.append(watcher)
        try:
            with core.locked(self.repo):
                start.drop_trial(self.repo, self.path)
        except Killed:
            return True
        finally:
            WATCHERS.remove(watcher)
        return False

    def test_a_cleanup_that_is_killed_half_way(self):
        for there in (True, False):
            stop, killed = 0, True
            while killed:
                stop += 1
                with self.case(there=there, stop=stop):
                    before = self.known()
                    entry = self.killed(self.path, there)
                    killed = self.drop_killed_at(stop)
                    self.with_start()
                    self.assert_only(before, entry)
            self.assertGreater(stop, 2, "the changes of the cleanup were not seen")


if __name__ == "__main__":
    unittest.main()
