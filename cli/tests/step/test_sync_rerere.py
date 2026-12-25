#!/usr/bin/env python3
"""Tests for cli/orkloop/step/sync.py: a conflict for which git has a remembered resolution (#660).
Run: python3 -I cli/tests/step/test_sync_rerere.py -v"""
import glob
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

SECTION = "## RESOLVE: MERGE CONFLICTS WITH THE NEWEST BASE\n"
ODD = "src/\u00e4 b.txt"
CLEAN = "src/clean.txt"
LINES = "".join(f"line {n}\n" for n in range(20))
MY_CLEAN, THEIR_CLEAN = "my first line\n" + LINES, LINES + "their last line\n"


class RememberedResolution(harness.SyncBase):
    """rerere.enabled and rerere.autoupdate are on. git then stages a resolution that it remembers, so that no file is
    unmerged, and still ends with exit 1 and a MERGE_HEAD. In every test the attempt and the base also change CLEAN, in
    different places, and git merges it by itself."""

    def git(self, *args, cwd=None, code=0):
        p = subprocess.run(["git", "-C", cwd or self.repo, *args], env=self.env, capture_output=True, encoding="utf-8",
                           errors="replace")
        self.assertEqual(p.returncode, code, f"git {' '.join(args)}: {p.stdout}{p.stderr}")
        return p.stdout.strip()

    def fill(self, root, files):
        for path, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
            with open(os.path.join(root, path), "w") as f:
                f.write(text)

    def in_sync(self, mine, theirs):
        """L1 in phase sync: its attempt holds the files mine, the newest base the files theirs, and both changed CLEAN."""
        self.push_other(CLEAN, LINES)
        aid, wt, head = self.approved("src/land.txt")
        self.record(head)
        self.assertEqual(harness.read_file(os.path.join(wt, CLEAN)), LINES)
        self.fill(wt, {CLEAN: MY_CLEAN, **mine})
        self.git("add", "-A", cwd=wt)
        self.git("commit", "-qm", "more work", cwd=wt)
        head = self.git("rev-parse", "HEAD", cwd=wt)
        self.sql("UPDATE attempts SET head=? WHERE id=?", head, aid)
        self.record(head)
        for path, text in {CLEAN: THEIR_CLEAN, **theirs}.items():
            base = self.push_other(path, text)
        self.git("fetch", "-q", "origin", "main")
        self.sql("UPDATE loops SET phase='sync', state='running', verified_head=? WHERE id=1", head)
        self.git("config", "rerere.enabled", "true")
        self.git("config", "rerere.autoupdate", "true")
        self.scenario("green", [{"hang": True}])
        self.scenario("review", [{"hang": True}])
        return wt, head, base

    def remember(self, head, base, files, left=""):
        """Record a resolution for each of files, and see that git then leaves only the paths in left unmerged."""
        scratch = os.path.join(self.d, "scratch")
        self.git("worktree", "add", "-q", "--detach", scratch, head)
        self.git("merge", "--no-ff", "--no-edit", base, cwd=scratch, code=1)
        self.fill(scratch, files)
        self.git("rerere", cwd=scratch)
        self.git("reset", "-q", "--hard", head, cwd=scratch)
        self.git("merge", "--no-ff", "--no-edit", base, cwd=scratch, code=1)
        self.assertEqual(self.git("diff", "--name-only", "--diff-filter=U", cwd=scratch), left)
        for path, text in files.items():
            self.assertEqual(harness.read_file(os.path.join(scratch, path)), text)
        self.git("worktree", "remove", "--force", scratch)
        self.kept = self.resolutions()
        self.assertEqual(len(self.kept), len(files))

    def resolutions(self):
        """The remembered resolutions of the repository: {path: text}."""
        cache = os.path.join(self.git("rev-parse", "--absolute-git-dir"), "rr-cache")
        return {path: harness.read_file(path) for path in glob.glob(os.path.join(cache, "*", "postimage*"))}

    def settle(self):
        """Tick and collect until no unit is open or a round is."""
        self.tick(post=False)
        for _ in range(6):
            opened = self.sql("SELECT seq, kind FROM loop_units WHERE loop=1 AND outcome IS NULL ORDER BY seq")
            if not opened or opened[0][1] == "round":
                return
            self.round(1, opened[0][0], post=False)
        self.fail(f"the loop did not settle: {self.said()}")

    def merge_head(self, wt):
        return harness.read_file(os.path.join(self.git("rev-parse", "--absolute-git-dir", cwd=wt), "MERGE_HEAD"))

    def said(self):
        """What the loop did and said, for the message of a failed check."""
        return (f"loop {self.loop_row()[:3]}, units {self.units()}, "
                f"errors {self.sql('SELECT role, error FROM loop_units WHERE error IS NOT NULL')}")

    def assert_green_looks(self, wt, head, base, files):
        """A green round is open on the merge in progress, and its prompt names just the files that were in conflict."""
        self.assertEqual(self.loop_row()[:3], ("green", "running", None), self.said())
        [(seq,)] = self.sql("SELECT MAX(seq) FROM loop_units WHERE role='sync'")
        out = json.loads(harness.read_file(os.path.join(self.udir(1, seq), "out.json")))
        self.assertEqual((out["event"], sorted(out.get("files") or [])), ("sync-conflict", sorted(files)), out)
        [event] = self.events("sync-conflict")
        for path in files:
            self.assertIn(path, out["detail"])
            self.assertIn(path, event)
        self.assertEqual(harness.read_file(os.path.join(wt, CLEAN)), "my first line\n" + LINES + "their last line\n")
        self.assertNotIn(CLEAN, out["detail"], "git merged this file by itself, it was not in conflict")
        self.assertNotIn(CLEAN, event, "git merged this file by itself, it was not in conflict")
        self.assertEqual(self.resolutions(), self.kept, "the remembered resolutions of the user changed")
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("live", base, head)])
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=wt), head, "something was committed before the round saw it")
        self.assertEqual(self.merge_head(wt).strip(), base, "the merge is not in progress in the worktree")
        [(green,)] = self.sql("SELECT seq FROM loop_units WHERE role='green'")
        prompt = harness.read_file(os.path.join(self.udir(1, green), "prompt.txt"))
        self.assertIn(SECTION, prompt)
        section = prompt.partition(SECTION)[2].partition("\n## ")[0]
        named = [line[2:] for line in section.splitlines() if line.startswith("- ")]
        self.assertEqual(sorted(named), sorted(files), section)
        bare = [p for p in files if "<<<<<<< " not in harness.read_file(os.path.join(wt, p))]
        if bare:
            self.assertIn("rerere", section, f"no conflict markers are in {bare}, and the round is not told why:\n{section}")

    def killed(self, wt, base, left=""):
        """The worktree as a sync step leaves it that dies after git merged base and staged what it remembers."""
        self.git("merge", "--no-ff", "--no-edit", base, cwd=wt, code=1)
        self.assertEqual(self.merge_head(wt).strip(), base)
        self.assertEqual(self.git("diff", "--name-only", "--diff-filter=U", cwd=wt), left)

    def assert_step_fails(self, wt, head, why):
        """The sync step failed twice with why in what git said, no round saw a conflict and no merge is left."""
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "failed-twice"), self.said())
        self.assertEqual(self.sync_roles(), [("sync", "failed"), ("sync", "failed")])
        for (error,) in self.sql("SELECT error FROM loop_units WHERE role='sync'"):
            self.assertIn("git merge failed", error)
            self.assertIn(why, error)
        self.assertEqual(self.events("sync-conflict"), [])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE role='green'"), [(0,)], self.said())
        self.assertEqual(self.sql("SELECT state, head FROM attempts"), [("approved", head)])
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=wt), head)
        self.assertEqual(self.merge_head(wt), "", "the failed merge was not aborted")

    def test_a_remembered_resolution_goes_to_a_green_round(self):
        wt, head, base = self.in_sync({"a.txt": "mine\n"}, {"a.txt": "theirs\n", "other.txt": "o\n"})
        self.remember(head, base, {"a.txt": "both\n"})
        self.settle()
        self.assert_green_looks(wt, head, base, ["a.txt"])
        self.assertEqual(self.sync_roles(), [("sync", "ok")])
        self.assertEqual(self.notifies(), [])

    def test_a_remembered_resolution_beside_an_open_conflict_is_named_too(self):
        wt, head, base = self.in_sync({"a.txt": "mine\n", ODD: "my odd\n"}, {"a.txt": "theirs\n", ODD: "their odd\n"})
        self.remember(head, base, {ODD: "my odd\n"}, left="a.txt")
        self.settle()
        self.assert_green_looks(wt, head, base, ["a.txt", ODD])

    def test_a_remembered_resolution_that_keeps_the_text_of_the_attempt_is_named(self):
        wt, head, base = self.in_sync({ODD: "my odd\n"}, {ODD: "their odd\n"})
        self.remember(head, base, {ODD: "my odd\n"})
        self.settle()
        self.assert_green_looks(wt, head, base, [ODD])

    def test_the_text_of_the_round_is_what_the_merge_commit_gets(self):
        wt, head, base = self.in_sync({"a.txt": "mine\n"}, {"a.txt": "theirs\n"})
        self.remember(head, base, {"a.txt": "both\n"})
        self.scenario("green", [{"write": {"a.txt": "seen\n"},
                                 "out": harness.result({"status": "done", "summary": "s", "disputes": []})}])
        self.drive(6)
        self.assertEqual(self.roles()[1:], [("sync", "ok"), ("green", "ok"), ("commit", "ok"), ("verify", "ok"),
                                            ("review", None)],
                         self.said() + str(self.events("unit-end")))
        new = self.git("rev-parse", "HEAD", cwd=wt)
        self.assertEqual(self.git("rev-list", "--parents", "-n1", "HEAD", cwd=wt).split(), [new, head, base])
        self.assertEqual(self.git("show", "HEAD:a.txt", cwd=wt), "seen")
        self.assertEqual(self.sql("SELECT role FROM loop_commits WHERE sha=?", new), [("green",)])
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("verified", base, new)])

    def test_a_merge_left_by_a_killed_step_goes_to_a_green_round(self):
        wt, head, base = self.in_sync({"a.txt": "mine\n"}, {"a.txt": "theirs\n"})
        self.remember(head, base, {"a.txt": "both\n"})
        self.killed(wt, base)
        self.settle()
        self.assert_green_looks(wt, head, base, ["a.txt"])

    def test_a_merge_left_by_a_killed_step_names_the_remembered_file_beside_the_open_one(self):
        wt, head, base = self.in_sync({"a.txt": "mine\n", ODD: "my odd\n"}, {"a.txt": "theirs\n", ODD: "their odd\n"})
        self.remember(head, base, {ODD: "both odd\n"}, left="a.txt")
        self.killed(wt, base, left="a.txt")
        self.settle()
        self.assert_green_looks(wt, head, base, ["a.txt", ODD])

    def test_a_merge_left_by_a_killed_step_gives_way_to_a_newer_base(self):
        wt, head, old = self.in_sync({"a.txt": "mine\n"}, {"a.txt": "theirs\n"})
        self.remember(head, old, {"a.txt": "both\n"})
        self.killed(wt, old)
        base = self.push_other("later.txt", "l\n")
        self.settle()
        self.assert_green_looks(wt, head, base, ["a.txt"])
        self.assertEqual(harness.read_file(os.path.join(wt, "later.txt")), "l\n")

    def test_a_merge_left_by_a_killed_step_with_an_open_file_gives_way_to_a_newer_base(self):
        wt, head, old = self.in_sync({"a.txt": "mine\n", ODD: "my odd\n"}, {"a.txt": "theirs\n", ODD: "their odd\n"})
        self.remember(head, old, {ODD: "both odd\n"}, left="a.txt")
        self.killed(wt, old, left="a.txt")
        base = self.push_other("later.txt", "l\n")
        self.settle()
        self.assert_green_looks(wt, head, base, ["a.txt", ODD])
        self.assertEqual(harness.read_file(os.path.join(wt, "later.txt")), "l\n")

    def test_a_merge_that_git_cannot_sign_still_fails_the_step(self):
        wt, head, base = self.in_sync({}, {"other.txt": "o\n"})
        self.git("config", "commit.gpgSign", "true")
        self.git("config", "gpg.program", "false")
        self.settle()
        self.assert_step_fails(wt, head, "failed to write commit object")

    def test_a_merge_that_git_refuses_to_begin_fails_the_step_though_a_file_would_conflict(self):
        wt, head, base = self.in_sync({"a.txt": "mine\n"}, {"a.txt": "theirs\n", "block.txt": "theirs\n"})
        self.remember(head, base, {"a.txt": "both\n"})
        self.fill(wt, {"block.txt": "untracked\n"})
        self.settle()
        self.assert_step_fails(wt, head, "block.txt")
        self.assertEqual(harness.read_file(os.path.join(wt, "block.txt")), "untracked\n")
        self.assertEqual(harness.read_file(os.path.join(wt, "a.txt")), "mine\n")


if __name__ == "__main__":
    unittest.main()
