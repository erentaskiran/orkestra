#!/usr/bin/env python3
"""Tests for in_fresh_worktree in scripts/orkloop/attempt/prepare.py: a process that ork may not signal, because it belongs to
another user, lives, so the locked entry of its run stays (#690). The refusal is made by hand, because a sandbox with its own
process namespace gives none. Run: python3 -I tests/attempt/test_prepare_killed_refused.py -v"""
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
from orkloop.attempt import prepare
from orkloop.loop import service, tick
from orkloop.state import core, schema

NO_PROCESS = 4194305
REFUSED = 4194306
ENTRIES = (
    (f"p{REFUSED}-there", False, True),
    (f"p{REFUSED}-gone", True, True),
    (f"p{NO_PROCESS}-gone", True, False),
)
KILL = os.kill


class Stop(BaseException):
    pass


def kill(pid, sig):
    if (pid, sig) == (REFUSED, 0):
        raise PermissionError
    KILL(pid, sig)


class RefusedSignal(unittest.TestCase):
    def test_the_entry_of_a_process_of_another_user_stays(self):
        with tempfile.TemporaryDirectory(prefix="ork-test-") as d:
            d = os.path.realpath(d)
            _, repo = harness.new_repo(d)
            sha = harness.run("git", "-C", repo, "rev-parse", "HEAD")
            state = os.path.join(d, "state")
            entries = {}
            with mock.patch.object(core, "STATE", state), mock.patch.object(os, "kill", kill):
                with contextlib.closing(schema.db()) as c, c:
                    c.execute("INSERT INTO jobs(id, repo, base, created) VALUES('j', ?, 'main', '2100-01-01T00:00:00Z')", (repo,))
                for name, gone, _ in ENTRIES:
                    path = os.path.join(state, "trial", name, "wt")
                    harness.run("git", "-C", repo, "worktree", "add", "-q", "--detach", path, sha)
                    entries[name] = harness.run("git", "-C", path, "rev-parse", "--absolute-git-dir")
                    fakelib.write_text(os.path.join(entries[name], "locked"), "initializing\n")
                    if gone:
                        shutil.rmtree(os.path.dirname(path))
                with mock.patch.object(tick, "loop_tick", side_effect=Stop), self.assertRaises(Stop):
                    service.run_ticks(False)
                prepare.in_fresh_worktree({"id": "j", "repo": repo, "setup": None}, sha, lambda wt: None)
            for name, _, stays in ENTRIES:
                with self.subTest(name):
                    self.assertEqual(os.path.isfile(os.path.join(entries[name], "locked")), stays)
                    self.assertEqual(os.path.isdir(entries[name]), stays)


if __name__ == "__main__":
    unittest.main()
