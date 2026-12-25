#!/usr/bin/env python3
"""Tests for cli/orkloop/step/start.py and trial.py: a trial folder with locked folders in it does not outlive the next step (#666).
Run: python3 -I cli/tests/step/test_start_locked.py -v"""
import contextlib
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.state import core, schema
from orkloop.step import start, steps, trial


LOCKED = {
    "a folder nobody may open": [(".ork-tmp/locked", 0)],
    "a locked folder in a locked folder": [(".ork-tmp/a/b/c", 0), (".ork-tmp/a/b", 0), (".ork-tmp/a", 0)],
    "a folder that is only readable": [(".ork-tmp/fixed/in", 0o500), (".ork-tmp/fixed", 0o500)],
    "a folder that cannot be listed": [(".ork-tmp/blind", 0o300)],
    "the folder for temporary files itself": [(".ork-tmp", 0)],
    "folders outside of .ork-tmp": [(".pytest_cache/v", 0), ("build/out", 0), ("src", 0o500)],
    "the trial folder itself": [(".ork-tmp/locked", 0), (".", 0)],
}


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


class LockedLeftover(unittest.TestCase):
    @contextlib.contextmanager
    def case(self, **what):
        """A subtest with a repository and a state folder of its own, whose locked folders are gone after it."""
        with self.subTest(**what), tempfile.TemporaryDirectory(prefix="ork-test-") as self.d:
            _, self.repo = harness.new_repo(self.d)
            self.trials = os.path.join(self.d, "state", "trial")
            self.path = os.path.join(self.trials, "L7")
            os.makedirs(self.trials)
            self.sha = harness.run("git", "-C", self.repo, "rev-parse", "HEAD")
            try:
                with mock.patch.object(core, "STATE", os.path.dirname(self.trials)):
                    yield
            finally:
                subprocess.run(["chmod", "-R", "u+rwx", self.d], check=False, capture_output=True)

    def each(self, check):
        """check(step, folders) for both steps that make the trial L<id> and for each entry of LOCKED."""
        for step in (self.with_start, self.with_trial):
            for what, folders in LOCKED.items():
                with self.case(step=step.__name__, what=what):
                    check(step, folders)

    def lock(self, top, folders):
        """Put a file into each of the folders below top, then lock them in the given order, the inner ones first."""
        for name, _ in folders:
            fakelib.write_text(os.path.join(top, name, "left.txt"), "left")
        for name, bits in folders:
            os.chmod(os.path.join(top, name), bits)

    def leftover(self, folders, path=None):
        """What a killed step leaves: a trial worktree that git knows, with locked folders in it."""
        path = path or self.path
        harness.run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", path, self.sha)
        self.lock(path, folders)

    def with_start(self, during=()):
        """What a step sees in the trial of start.trial_worktree; it locks the folders during before it ends."""
        with start.trial_worktree(self.repo, 7, self.sha) as path:
            seen = self.look(path)
            self.lock(path, during)
        return seen

    def with_trial(self, during=()):
        """The same for the trial merge of the step trial, whose suite looks and locks."""
        seen = []

        def suite(ctx, k, kind, path, command, junit_dir=None):
            seen.append(self.look(path))
            self.lock(path, during)
            return 0

        unit = os.path.join(self.d, "unit")
        os.makedirs(unit)
        ctx = {"loop": {"id": 7, "job": "j", "n": 1}, "unit": {"loop": 7, "seq": 1, "dir": unit, "unit": "x"},
               "cfg": {"job.setup": "none", "job.suite": "true"}}
        with contextlib.closing(schema.db()) as c, mock.patch.object(steps, "step_command", suite):
            got = trial.loop_trial(c, ctx, {"id": "j", "repo": self.repo, "base": "main"}, self.sha, self.sha)
        self.assertEqual(got, (True, self.sha, None, None))
        self.assertEqual(len(seen), 1, "the suite did not run once")
        return seen[0]

    def look(self, path):
        return {"path": path, "head": harness.run("git", "-C", path, "rev-parse", "HEAD"),
                "changed": harness.run("git", "-C", path, "status", "--porcelain", "--ignored"),
                "tmp": os.listdir(os.path.join(path, ".ork-tmp")), "cache": os.listdir(os.path.join(path, ".pytest_cache"))}

    def assert_fresh(self, seen):
        self.assertEqual(seen, {"path": self.path, "head": self.sha, "changed": "", "tmp": [], "cache": []})

    def assert_gone(self, stay=()):
        self.assertEqual(sorted(os.listdir(self.trials)), sorted(stay), "what is left in the folder of the trials")
        self.assertNotIn(self.path + "\n", harness.run("git", "-C", self.repo, "worktree", "list", "--porcelain") + "\n")

    def run_step(self, step, during=()):
        try:
            return step(during)
        except core.Failed as e:
            self.fail(f"the step failed: {e}")

    def test_the_next_step_gets_a_fresh_trial(self):
        def check(step, folders):
            self.leftover(folders)
            self.assert_fresh(self.run_step(step))
            self.assert_gone()
        self.each(check)

    def test_a_leftover_that_git_no_longer_knows(self):
        for step in (self.with_start, self.with_trial):
            with self.case(step=step.__name__):
                self.lock(self.path, LOCKED["a locked folder in a locked folder"])
                self.assert_fresh(self.run_step(step))
                self.assert_gone()

    def test_a_step_that_ends_leaves_no_trial(self):
        def check(step, folders):
            self.assert_fresh(self.run_step(step, folders))
            self.assert_gone()
        self.each(check)

    def test_an_error_in_the_step_comes_through_and_leaves_no_trial(self):
        with self.case():
            with self.assertRaises(ZeroDivisionError):
                with start.trial_worktree(self.repo, 7, self.sha) as path:
                    self.lock(path, LOCKED["a folder nobody may open"])
                    raise ZeroDivisionError
            self.assert_gone()

    def test_a_commit_that_does_not_exist_still_fails(self):
        with self.case():
            self.leftover(LOCKED["a folder nobody may open"])
            with self.assertRaises(core.Failed) as got:
                with start.trial_worktree(self.repo, 7, "0" * 40):
                    self.fail("a trial of a commit that does not exist")
            self.assertNotIn("already exists", str(got.exception))
            self.assert_gone()

    def test_nothing_outside_of_the_trial_changes(self):
        for step in (self.with_start, self.with_trial):
            with self.case(step=step.__name__):
                self.leftover([])
                outside, other = os.path.join(self.d, "outside"), os.path.join(self.trials, "L7h")
                self.leftover([(".ork-tmp/locked", 0)], other)
                self.link_out(outside)
                self.assert_fresh(self.run_step(step))
                self.assert_gone(stay=["L7h"])
                modes = {name: oct(mode(os.path.join(outside, name))) for name in (".", "in", "shared.txt")}
                self.assertEqual(modes, {".": "0o500", "in": "0o500", "shared.txt": "0o400"})
                texts = [harness.read_file(os.path.join(outside, name)) for name in ("in/kept.txt", "shared.txt")]
                self.assertEqual(texts, ["kept", "kept"])
                self.assertEqual(oct(mode(os.path.join(other, ".ork-tmp", "locked"))), "0o0")

    def link_out(self, outside):
        """Fill outside, and lead to it from the leftover trial: by symbolic links and by a second name of a file."""
        for name in ("in/kept.txt", "shared.txt"):
            fakelib.write_text(os.path.join(outside, name), "kept")
        locked = os.path.join(self.path, ".ork-tmp", "locked")
        os.makedirs(locked)
        for folder in (os.path.dirname(locked), locked):
            for name, target in (("link", outside), ("inner", os.path.join(outside, "in")), ("dangling", os.path.join(self.d, "nowhere"))):
                os.symlink(target, os.path.join(folder, name))
            os.link(os.path.join(outside, "shared.txt"), os.path.join(folder, "shared.txt"))
        for path, bits in ((locked, 0), (os.path.join(outside, "shared.txt"), 0o400), (os.path.join(outside, "in"), 0o500), (outside, 0o500)):
            os.chmod(path, bits)


if __name__ == "__main__":
    unittest.main()
