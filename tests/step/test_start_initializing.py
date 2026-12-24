#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/start.py and trial.py: the lock that git keeps on a worktree while `git worktree add` runs, left by a
killed step, does not stop the next trial (#677). The tests write what git leaves by hand and kill nothing.
Run: python3 -I tests/step/test_start_initializing.py -v"""
import contextlib
import fcntl
import os
import shutil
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

GIT_SAYS = "initializing"


def whole(path, entry):
    """Killed after the files were written and before git took its lock away."""


def half(path, entry):
    """Killed while git wrote the files."""
    os.remove(os.path.join(path, "a.txt"))
    os.remove(os.path.join(entry, "index"))
    fakelib.write_text(os.path.join(entry, "index.lock"), "")


def bare(path, entry):
    """Killed before git wrote the file .git into the new folder."""
    shutil.rmtree(path)
    os.mkdir(path)
    os.remove(os.path.join(entry, "index"))


def gone(path, entry):
    """The folder was removed since, by an older ork or by the runner, and the entry of git stayed."""
    shutil.rmtree(path)


def closed(path, entry):
    """A folder that nobody may open is in it too (#666)."""
    os.makedirs(os.path.join(path, ".ork-tmp", "in"))
    os.chmod(os.path.join(path, ".ork-tmp", "in"), 0)


LEFT = (whole, half, bare, gone, closed)
WATCHERS = []


def audit(event, args):
    for watcher in WATCHERS:
        watcher(event, args)


sys.addaudithook(audit)


def free(lock):
    """Whether nobody holds the lock file."""
    try:
        fd = os.open(lock, os.O_RDWR)
    except FileNotFoundError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


def change_of(event, args, entries):
    """What the audited event changes in the worktrees of a repository that keeps them in entries, None for nothing."""
    if event == "subprocess.Popen" and "worktree" in args[1][:-1]:
        sub = args[1][list(args[1]).index("worktree") + 1]
        return None if sub == "list" else f"git worktree {sub}"
    if event in ("os.remove", "os.rmdir", "os.rename", "shutil.rmtree") and not isinstance(args[0], int):
        path = os.path.abspath(os.fsdecode(args[0]))
        return f"{event} {path}" if path.startswith(entries + os.sep) else None
    return None


class KilledAdd(unittest.TestCase):
    maxDiff = None

    @contextlib.contextmanager
    def case(self, **what):
        """A subtest with a repository and a state folder of its own."""
        with self.subTest(**what), tempfile.TemporaryDirectory(prefix="ork-test-") as d:
            self.d = os.path.realpath(d)
            _, self.repo = harness.new_repo(self.d)
            self.sha = harness.run("git", "-C", self.repo, "rev-parse", "HEAD")
            self.use_state(os.path.join(self.d, "state"))
            try:
                yield
            finally:
                subprocess.run(["chmod", "-R", "u+rwx", self.d], check=False, capture_output=True)

    def use_state(self, state):
        self.trials = os.path.join(state, "trial")
        self.path = os.path.join(self.trials, "L7")
        os.makedirs(self.trials, exist_ok=True)
        patch = mock.patch.object(core, "STATE", state)
        patch.start()
        self.addCleanup(patch.stop)

    def killed(self, path, left=whole, reason=GIT_SAYS):
        """A worktree at path that git still holds locked; left changes it to what the kill left. Returns its entry in git."""
        harness.run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", path, self.sha)
        entry = harness.run("git", "-C", path, "rev-parse", "--absolute-git-dir")
        fakelib.write_text(os.path.join(entry, "locked"), reason and reason + "\n")
        left(path, entry)
        return entry

    def with_start(self, sha=None, lid=7, name=""):
        """What a step sees in the trial of start.trial_worktree."""
        with start.trial_worktree(self.repo, lid, sha or self.sha, name) as path:
            return self.look(path)

    def with_trial(self, sha=None):
        """What the suite sees in the trial merge of the step trial."""
        seen = []

        def suite(ctx, k, kind, path, command, junit_dir=None):
            seen.append(self.look(path))
            return 0

        unit = os.path.join(self.d, "unit")
        os.makedirs(unit, exist_ok=True)
        ctx = {"loop": {"id": 7, "job": "j", "n": 1}, "unit": {"loop": 7, "seq": 1, "dir": unit, "unit": "x"},
               "cfg": {"job.setup": "none", "job.suite": "true"}}
        base = sha or self.sha
        with contextlib.closing(schema.db()) as c, mock.patch.object(steps, "step_command", suite):
            got = trial.loop_trial(c, ctx, {"id": "j", "repo": self.repo, "base": "main"}, self.sha, base)
        self.assertEqual(got, (True, base, None, None))
        self.assertEqual(len(seen), 1, "how often the suite ran")
        return seen[0]

    def look(self, path):
        return {"path": path, "head": harness.run("git", "-C", path, "rev-parse", "HEAD"),
                "changed": harness.run("git", "-C", path, "status", "--porcelain", "--ignored"),
                "files": sorted(os.listdir(path))}

    @contextlib.contextmanager
    def watched(self):
        """A list of (change, whether the lock of the repository was free) for each change of its worktrees in the block."""
        seen, entries = [], os.path.join(self.repo, ".git", "worktrees")
        lock = os.path.join(core.STATE, core.lock_name(self.repo))

        def watcher(event, args):
            change = change_of(event, args, entries)
            if change:
                seen.append((change, free(lock)))

        WATCHERS.append(watcher)
        try:
            yield seen
        finally:
            WATCHERS.remove(watcher)

    def known(self):
        """What git says about each worktree of the repository, by path."""
        text = harness.run("git", "-C", self.repo, "worktree", "list", "--porcelain")
        return {block.split("\n")[0][len("worktree "):]: block.split("\n")[1:] for block in text.split("\n\n")}

    def works(self, step, path=None, **args):
        """step gets a fresh trial at path."""
        try:
            seen = step(**args)
        except core.Failed as e:
            self.fail(f"the step failed: {e}")
        self.assertEqual(seen, {"path": path or self.path, "head": self.sha, "changed": "",
                                "files": [".git", ".ork-tmp", ".pytest_cache", "a.txt", "src"]})

    def assert_only(self, before, entry):
        """Git knows the worktrees of before and no other one, each as it was, and entry is no longer there."""
        self.assertEqual(self.known(), before, "the worktrees that git knows after the step")
        self.assertFalse(os.path.exists(self.path), "the folder of the trial is still there")
        if entry:
            self.assertFalse(os.path.exists(entry), "git still has the entry of the killed trial")

    def test_each_later_trial_works(self):
        for step in (self.with_start, self.with_trial):
            for left in LEFT:
                with self.case(step=step.__name__, left=left.__name__):
                    before = self.known()
                    entry = self.killed(self.path, left)
                    for _ in range(2):
                        self.works(step)
                        self.assert_only(before, entry)

    def test_the_text_of_the_lock_does_not_matter(self):
        for reason in ("wird initialisiert", ""):
            for left in (whole, gone):
                with self.case(reason=reason, left=left.__name__):
                    before = self.known()
                    entry = self.killed(self.path, left, reason)
                    self.works(self.with_start)
                    self.assert_only(before, entry)

    def test_the_other_trials_of_a_step(self):
        for lid, name, folder in ((7, "h", "L7h"), (None, "p", "Rp")):
            with self.case(folder=folder):
                before = self.known()
                path = os.path.join(self.trials, folder)
                entry = self.killed(path, gone)
                self.works(self.with_start, path, lid=lid, name=name)
                self.assert_only(before, entry)

    def test_a_step_that_fails_still_removes_the_entry(self):
        for step in (self.with_start, self.with_trial):
            for left in LEFT:
                with self.case(step=step.__name__, left=left.__name__):
                    before = self.known()
                    entry = self.killed(self.path, left)
                    with self.assertRaises(core.Failed) as got:
                        step(sha="0" * 40)
                    self.assertNotIn("locked", str(got.exception))
                    self.assert_only(before, entry)

    def test_other_locked_worktrees_stay(self):
        for step in (self.with_start, self.with_trial):
            for left in (whole, bare, gone):
                with self.case(step=step.__name__, left=left.__name__):
                    others = {os.path.join(self.d, "mine", "L7"): (whole, "I work here"),
                              os.path.join(self.d, "disk", "L7"): (gone, "on a disk that is not plugged in"),
                              os.path.join(self.d, "new"): (gone, GIT_SAYS),
                              os.path.join(self.trials, "L7h"): (whole, GIT_SAYS),
                              os.path.join(self.trials, "L70"): (gone, GIT_SAYS)}
                    entries = [self.killed(path, *how) for path, how in others.items()]
                    fakelib.write_text(os.path.join(self.d, "mine", "L7", "work.txt"), "mine")
                    before = self.known()
                    entry = self.killed(self.path, left)
                    self.assertNotEqual(os.path.basename(entry), "L7")
                    self.works(step)
                    self.assert_only(before, entry)
                    self.assertEqual([os.path.isfile(os.path.join(e, "locked")) for e in entries], [True] * len(entries))
                    self.assertEqual(harness.read_file(os.path.join(self.d, "mine", "L7", "work.txt")), "mine")

    def test_an_entry_that_does_not_name_its_folder_stays(self):
        for step in (self.with_start, self.with_trial):
            for what in ("no gitdir", "an empty gitdir", "a gitdir that is cut off"):
                with self.case(step=step.__name__, what=what):
                    entry = self.killed(self.path, bare)
                    os.remove(os.path.join(entry, "gitdir"))
                    if what != "no gitdir":
                        fakelib.write_text(os.path.join(entry, "gitdir"), self.path[:-1] if "cut" in what else "")
                    before = self.known()
                    for _ in range(2):
                        self.works(step)
                        self.assert_only(before, None)
                        self.assertTrue(os.path.isfile(os.path.join(entry, "locked")), "the entry or its lock is gone")

    def test_the_cleanup_holds_the_lock_of_the_repository(self):
        for step in (self.with_start, self.with_trial):
            for left in LEFT:
                with self.case(step=step.__name__, left=left.__name__):
                    self.killed(self.path, left)
                    with self.watched() as seen:
                        self.works(step)
                    self.assertIn(("git worktree add", False), seen)
                    self.assertEqual([change for change, unlocked in seen if unlocked], [], "changed without the lock of the repository")

    def test_a_repository_that_is_a_worktree_itself(self):
        for left in (whole, gone):
            with self.case(left=left.__name__):
                second = os.path.join(self.d, "second")
                harness.run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", second, self.sha)
                self.repo = second
                before = self.known()
                entry = self.killed(self.path, left)
                self.works(self.with_start)
                self.assert_only(before, entry)

    def test_a_state_folder_behind_a_symbolic_link(self):
        for left in (whole, gone):
            with self.case(left=left.__name__):
                link = os.path.join(self.d, "link")
                os.symlink(os.path.join(self.d, "state"), link)
                self.use_state(link)
                before = self.known()
                entry = self.killed(self.path, left)
                self.works(self.with_start)
                self.assert_only(before, entry)


if __name__ == "__main__":
    unittest.main()
