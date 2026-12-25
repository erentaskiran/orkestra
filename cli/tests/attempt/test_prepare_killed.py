#!/usr/bin/env python3
"""Tests for in_fresh_worktree in scripts/orkloop/attempt/prepare.py: the locked entry that a run killed during `git worktree add`
leaves in the user's repository is gone after the next start of the runner and the next run (#690). The tests write what git leaves
by hand and kill nothing. Run: python3 -I tests/attempt/test_prepare_killed.py -v"""
import contextlib
import fcntl
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.attempt import prepare
from orkloop.loop import service, tick
from orkloop.state import core, schema

NO_PROCESS = 4194305
KILLED = (f"p{NO_PROCESS}-x", f"p{NO_PROCESS}-k3_x9q2a")
CASES = {
    "the folders were removed before": {"gone"},
    "the caller holds the lock of the repository": {"held"},
    "the state folder is behind a symbolic link": {"link"},
    "git names the folders by relative paths": {"relative"},
    "the repository is a worktree itself": {"second"},
}
FLOCK = fcntl.flock


class Stop(BaseException):
    pass


def flock(f, how):
    """fcntl.flock that fails where the only process of a test would wait for ever, and for a repository lock that is taken
    under the state lock."""
    name = os.path.basename(str(getattr(f, "name", f)))
    try:
        if name.startswith("repo-"):
            with open(os.path.join(core.STATE, core.lock_name()), "a") as state:
                FLOCK(state, fcntl.LOCK_EX | fcntl.LOCK_NB)
        FLOCK(f, how | fcntl.LOCK_NB)
    except BlockingIOError:
        raise AssertionError(f"{name} is taken while this process holds it, or a repository lock under the state lock") from None


class KilledRun(unittest.TestCase):
    maxDiff = None

    def killed(self, path, gone=False, relative=False):
        """A worktree at path that git still holds locked."""
        harness.run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", path, self.sha)
        entry = harness.run("git", "-C", path, "rev-parse", "--absolute-git-dir")
        fakelib.write_text(os.path.join(entry, "locked"), "initializing\n")
        if relative:
            named = os.path.relpath(os.path.join(os.path.realpath(path), ".git"), entry)
            fakelib.write_text(os.path.join(entry, "gitdir"), named + "\n")
        if gone:
            shutil.rmtree(os.path.dirname(path))

    def known(self):
        return harness.run("git", "-C", self.repo, "worktree", "list", "--porcelain")

    def start_runner(self):
        with mock.patch.object(tick, "loop_tick", side_effect=Stop), self.assertRaises(Stop):
            service.run_ticks(False)

    def next_run(self, held):
        with core.locked(self.repo) if held else contextlib.nullcontext():
            head = prepare.in_fresh_worktree({"id": "j", "repo": self.repo, "setup": None}, self.sha,
                                             lambda wt: harness.run("git", "-C", wt, "rev-parse", "HEAD"), held=held)
        self.assertEqual(head, self.sha)

    def check(self, d, what):
        _, self.repo = harness.new_repo(d)
        self.sha = harness.run("git", "-C", self.repo, "rev-parse", "HEAD")
        cut = os.path.join(self.repo, ".git", "worktrees", "cut", "locked")
        if "second" in what:
            second = os.path.join(d, "second")
            harness.run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", second, self.sha)
            self.repo = second
        state = os.path.join(d, "state")
        os.mkdir(state)
        if "link" in what:
            os.symlink(state, os.path.join(d, "link"))
            state = os.path.join(d, "link")
        trials, live = os.path.join(state, "trial"), f"p{os.getpid()}-y"
        with mock.patch.object(core, "STATE", state), mock.patch.object(fcntl, "flock", flock):
            with contextlib.closing(schema.db()) as c, c:
                c.execute("INSERT INTO jobs(id, repo, base, created) VALUES('j', ?, 'main', '2100-01-01T00:00:00Z')", (self.repo,))
            self.killed(os.path.join(trials, live, "wt"))
            self.killed(os.path.join(trials, "p1-z", "wt"), gone=True)
            self.killed(os.path.join(d, "disk", "trial", KILLED[0], "wt"), gone=True)
            fakelib.write_text(cut, "initializing\n")
            before = self.known()
            for name in KILLED:
                self.killed(os.path.join(trials, name, "wt"), "gone" in what, "relative" in what)
            self.start_runner()
            self.assertEqual(os.listdir(trials), [live])
            self.next_run("held" in what)
            self.assertEqual(self.known(), before, "the worktrees that git knows, with their locks")
            self.assertTrue(os.path.isfile(cut), "the lock of an entry without the file gitdir is gone")

    def test_the_entry_is_gone_after_the_next_run(self):
        for name, what in CASES.items():
            with self.subTest(name), tempfile.TemporaryDirectory(prefix="ork-test-") as d:
                self.check(os.path.realpath(d), what)


if __name__ == "__main__":
    unittest.main()
