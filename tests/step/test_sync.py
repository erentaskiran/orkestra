#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/sync.py.
Run: python3 -I tests/step/test_sync.py -v"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.guards import gaming


class Issue164LandSync(harness.SyncBase):
    def test_conflict_leaves_the_merge_for_green(self):
        aid, wt, head = self.approved("a.txt", "mine\n")
        base = self.push_other("a.txt", "theirs\n")
        self.scenario("green", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT state, base_sha FROM attempts"), [("live", base)])
        self.assertEqual(self.sync_roles(), [("land", "ok"), ("sync", "ok")])
        self.assertEqual(self.sync_verdict(4), "sync-conflict")
        gitdir = harness.run("git", "-C", wt, "rev-parse", "--absolute-git-dir")
        self.assertTrue(os.path.exists(os.path.join(gitdir, "MERGE_HEAD")))
        self.assertIn("<<<<<<< ", harness.read_file(os.path.join(wt, "a.txt")))
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), head)
        self.assertEqual(self.prs(), {})
        self.assertEqual(self.notifies(), [])

    def test_clean_sync_merges_and_verifies(self):
        aid, wt, head = self.approved("src/land.txt")
        self.record(head)
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.scenario("review", [{"hang": True}])
        self.drive(4)
        self.assertEqual(self.sync_verdict(2), "synced")
        new = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(harness.run("git", "-C", wt, "rev-list", "--parents", "-n1", "HEAD").split(), [new, head, base])
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("verified", base, new)])
        self.assertEqual(self.sql("SELECT role FROM loop_commits WHERE loop=1 AND sha=?", new), [("sync",)])
        self.assertEqual([r[0] for r in self.sql("SELECT role FROM loop_units WHERE kind='step' ORDER BY seq")][:3],
                         ["start", "sync", "verify"])
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-pass%'")
        self.assertIn(new, detail)
        self.assertEqual(self.loop_row()[0], "review")
        self.assertEqual(self.events("synced"), [f"u2 {base[:12]}: merged {base[:12]} into {head[:12]}: {new}"])

    def test_sync_leaves_the_attempt_live_with_the_new_base(self):
        aid, wt, head = self.approved("src/land.txt")
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.tick()
        self.wait_rc(1, 2)
        self.collect()
        new = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("live", base, new)])
        self.assertEqual(self.sql("SELECT role FROM loop_commits WHERE sha=?", new), [("sync",)])
        self.assertEqual(self.sync_verdict(2), "synced")

    def test_base_already_in_head_syncs_without_a_commit(self):
        aid, wt, head = self.approved("src/land.txt")
        base = harness.run("git", "--git-dir", self.origin, "rev-parse", "main")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.tick()
        self.wait_rc(1, 2)
        self.collect()
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("live", base, head)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits"), [(0,)])
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), head)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))

    def test_max_syncs_zero_parks_in_land(self):
        aid, wt, head = self.approved("a.txt", "mine\n", "loop.max_syncs=0")
        self.push_other("a.txt", "theirs\n")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "conflict"))
        self.assertEqual([r for r in self.roles() if r[0] == "sync"], [])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        self.assertEqual(self.notifies(), ["conflict"])

    def test_pr_open_conflict_goes_to_green(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved("a.txt", "mine\n")
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.push_other("a.txt", "theirs\n")
        self.advance(10)
        self.scenario("green", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.assertEqual(self.sync_roles(), [("land", "ok"), ("land", "ok"), ("land", "ok"), ("sync", "ok")])

    def test_reland_after_sync_is_a_fast_forward(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        aid, wt, head = self.approved("src/land.txt")
        self.drive()
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "rev-parse", f"refs/heads/{branch}"), head)
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running', wait_since=NULL, wait_kind=NULL, backoff_s=NULL"
                 " WHERE id=1")
        self.tick()
        self.wait_rc(1, 5)
        self.collect()
        new = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("live", base, new)])
        self.sql("UPDATE attempts SET state='approved' WHERE id=?", aid)
        self.sql("UPDATE loops SET phase='land', state='running', verified_head=? WHERE id=1", new)
        self.drive()
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "rev-parse", f"refs/heads/{branch}"), new)
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "merge-base", "--is-ancestor", head, new) or "ok", "ok")
        self.assertEqual(list(self.prs()), ["1"])
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("pr_open", 1)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_resume_phase_sync_after_max_syncs(self):
        self.approved("a.txt", "mine\n", "loop.max_syncs=0")
        self.push_other("a.txt", "theirs\n")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "conflict"))
        self.ork("loop", "resume", "L1", "--phase", "sync", code=3)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome) VALUES(1, 50,"
                 " 'step', 'sync', 'sync', 'x', 'x', '2100-01-01T00:00:00Z', 'ok')")
        self.ork("loop", "resume", "L1", "--phase", "sync")
        self.assertEqual(self.loop_row()[:2], ("sync", "running"))


class Issue298SyncNothingToResolve(harness.SyncBase):
    """#298: a sync step with nothing to resolve never starts a green round. A moved worktree head parks
    git-tamper at once; a merge that fails with no conflicted files fails the step (one retry, then failed-twice)."""

    def settle(self):
        """Tick and collect until no unit is open or a round (green, review) is open."""
        self.tick()
        for _ in range(20):
            open_ = self.sql("SELECT seq, kind FROM loop_units WHERE loop=1 AND outcome IS NULL ORDER BY seq")
            if not open_ or open_[0][1] == "round":
                return
            self.wait_rc(1, open_[0][0])
            self.tick()
        self.fail("the loop did not settle")

    def in_sync(self):
        aid, wt, head = self.approved("src/land.txt")
        self.record(head)
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.scenario("green", [{"hang": True}])
        self.scenario("review", [{"hang": True}])
        return aid, wt, head, base

    def greens(self):
        return self.sql("SELECT COUNT(*) FROM loop_units WHERE role='green'")

    def test_moved_head_parks_git_tamper_without_a_green_round(self):
        aid, wt, head, base = self.in_sync()
        with open(os.path.join(wt, "src", "sneak.txt"), "w") as f:
            f.write("s\n")
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", wt, "commit", "-qm", "outside the loop"], env=self.env, check=True)
        moved = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.settle()
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "git-tamper"))
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.sync_roles(), [("sync", "ok")])
        self.assertEqual(self.sync_verdict(2), "git-tamper")
        [detail] = self.events("git-tamper")
        self.assertTrue(detail.startswith("u2 sync: worktree head moved"), detail)
        self.assertEqual(self.events("sync-conflict"), [])
        self.assertEqual(self.notifies(), ["git-tamper"])
        self.assertEqual(self.sql("SELECT state, head FROM attempts"), [("approved", head)])
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), moved)

    def test_sync_merge_left_by_a_killed_step_still_syncs(self):
        aid, wt, head, base = self.in_sync()
        harness.run("git", "-C", wt, "fetch", "-q", "origin", "main")
        harness.run("git", "-C", wt, "merge", "-q", "--no-ff", "--no-edit", base)
        new = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.settle()
        self.assertEqual(self.sync_verdict(2), "synced")
        self.assertEqual(self.sql("SELECT base_sha, head FROM attempts"), [(base, new)])
        self.assertEqual(self.events("git-tamper"), [])
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))

    def test_sync_merge_of_an_older_base_left_by_a_killed_step_still_syncs(self):
        aid, wt, head, base = self.in_sync()
        harness.run("git", "-C", wt, "fetch", "-q", "origin", "main")
        harness.run("git", "-C", wt, "merge", "-q", "--no-ff", "--no-edit", base)
        new = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.push_other("later.txt", "l\n")
        self.settle()
        self.assertEqual(self.sync_verdict(2), "synced")
        self.assertEqual(self.sql("SELECT base_sha, head FROM attempts"), [(base, new)])
        self.assertEqual(self.sql("SELECT role FROM loop_commits WHERE sha=?", new), [("sync",)])
        self.assertEqual(self.events("git-tamper"), [])
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))

    def test_merge_failure_without_conflicted_files_fails_twice_without_a_green_round(self):
        aid, wt, head, base = self.in_sync()
        base = self.push_other("new.txt", "theirs\n")
        with open(os.path.join(wt, "new.txt"), "w") as f:
            f.write("mine\n")
        self.settle()
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "failed-twice"))
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.sync_roles(), [("sync", "failed"), ("sync", "failed")])
        errors = [e for (e,) in self.sql("SELECT error FROM loop_units WHERE role='sync' ORDER BY seq")]
        for e in errors:
            self.assertIn("no conflicted files", e)
            self.assertIn("new.txt", e)
        self.assertEqual(self.events("sync-conflict"), [])
        self.assertEqual(self.notifies(), ["failed-twice"])
        self.assertEqual(self.sql("SELECT state, head FROM attempts"), [("approved", head)])
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), head)
        self.assertFalse(os.path.exists(os.path.join(harness.run("git", "-C", wt, "rev-parse", "--absolute-git-dir"),
                                                     "MERGE_HEAD")))
        self.assertEqual(harness.read_file(os.path.join(wt, "new.txt")), "mine\n")

    def test_merge_of_a_commit_not_in_the_base_parks_git_tamper(self):
        aid, wt, head, base = self.in_sync()
        harness.run("git", "-C", wt, "checkout", "-q", "-b", "side", head + "~1")
        with open(os.path.join(wt, "src", "side.txt"), "w") as f:
            f.write("s\n")
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", wt, "commit", "-qm", "side"], env=self.env, check=True)
        side = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        harness.run("git", "-C", wt, "checkout", "-q", "--detach", head)
        harness.run("git", "-C", wt, "merge", "-q", "--no-ff", "--no-edit", side)
        moved = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.settle()
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "git-tamper"))
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.sql("SELECT state, head FROM attempts"), [("approved", head)])
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), moved)

    def test_merge_of_a_base_already_in_the_attempt_head_parks_git_tamper(self):
        aid, wt, head, base = self.in_sync()
        [(old,)] = self.sql("SELECT base_sha FROM attempts")
        with open(os.path.join(wt, "src", "evil.txt"), "w") as f:
            f.write("e\n")
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        tree = harness.run("git", "-C", wt, "write-tree")
        forged = harness.run("git", "-C", wt, "commit-tree", tree, "-p", head, "-p", old, "-m", "L1 u2 sync")
        harness.run("git", "-C", wt, "reset", "-q", "--soft", forged)
        self.settle()
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "git-tamper"))
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits WHERE sha=?", forged), [(0,)])
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), forged)


RESOLVE_HEAD = "RESOLVE: MERGE CONFLICTS WITH THE NEWEST BASE"
MARKED = "<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> origin\n"


class Issue164Resolve(harness.SyncBase):
    def prompt(self, seq):
        return harness.read_file(os.path.join(self.udir(1, seq), "prompt.txt"))

    def gitdir(self, wt):
        return harness.run("git", "-C", wt, "rev-parse", "--absolute-git-dir")

    def conflicted(self, *plan_loop):
        aid, wt, head = self.approved("a.txt", "mine\n", *plan_loop)
        base = self.push_other("a.txt", "theirs\n")
        return aid, wt, head, base

    def resolved(self, text="mine\ntheirs\n", extra=None, reviews=True):
        aid, wt, head, base = self.conflicted()
        self.record(head)
        if extra:
            for path in extra:
                base = self.push_other(path, "o\n")
            self.sql("UPDATE attempts SET base_sha=? WHERE id=?", base, aid)
        self.scenario("green", [{"write": {"a.txt": text}, "out": harness.result({"status": "done", "summary": "s",
                                                                         "disputes": []})}])
        self.scenario("review", [{"hang": True}])
        return aid, wt, head, base

    def verify_out(self):
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE role='verify' ORDER BY seq DESC LIMIT 1")
        return json.loads(harness.read_file(os.path.join(self.udir(1, seq), "out.json")))

    def test_conflict_leaves_the_merge_and_prompts_green(self):
        aid, wt, head, base = self.conflicted()
        self.scenario("green", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT state, base_sha FROM attempts"), [("live", base)])
        self.assertTrue(os.path.exists(os.path.join(self.gitdir(wt), "MERGE_HEAD")))
        self.assertIn("<<<<<<< ", harness.read_file(os.path.join(wt, "a.txt")))
        out = json.loads(harness.read_file(os.path.join(self.udir(1, 4), "out.json")))
        self.assertEqual((out["event"], out["files"], out["detail"]), ("sync-conflict", ["a.txt"], "conflict in a.txt"))
        self.assertEqual(self.events("sync-conflict"), [f"u4 {base[:12]}: conflict in a.txt"])
        self.assertEqual(self.notifies(), [])
        p = self.prompt(5)
        for want in (RESOLVE_HEAD, "- a.txt", base, "Do not run git", "ork commits the merge"):
            self.assertIn(want, p)
        self.assertLess(p.index("## " + RESOLVE_HEAD), p.index("## FINDINGS TO ADDRESS"))

    def test_resolved_merge_is_committed_and_verified(self):
        aid, wt, head, base = self.resolved()
        self.drive(8)
        self.assertEqual(self.units()[4:], [(5, "round", "green", "ok"), (6, "step", "commit", "ok"),
                                            (7, "step", "verify", "ok"), (8, "round", "review", None)])
        new = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(harness.run("git", "-C", wt, "rev-list", "--parents", "-n1", "HEAD").split(), [new, head, base])
        self.assertEqual(harness.run("git", "-C", wt, "log", "-1", "--format=%b"), "L1 u5 green")
        self.assertEqual(self.sql("SELECT role FROM loop_commits WHERE sha=?", new), [("green",)])
        self.assertFalse(os.path.exists(os.path.join(self.gitdir(wt), "MERGE_HEAD")))
        self.assertEqual(harness.run("git", "-C", wt, "status", "--porcelain"), "")
        self.assertEqual(harness.read_file(os.path.join(wt, "a.txt")), "mine\ntheirs\n")
        self.assertEqual(self.verify_out()["event"], "verify-pass")
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("verified", base, new)])
        self.assertEqual(self.sql("SELECT verified_head FROM loops"), [(new,)])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))
        self.assertIn(RESOLVE_HEAD, self.prompt(5))
        self.assertNotIn("RESOLVE:", self.prompt(8))

    def test_markers_left_fail_verify_and_go_back_to_green(self):
        aid, wt, head, base = self.resolved(MARKED)
        self.scenario("green", [{"write": {"a.txt": MARKED}, "out": harness.result({"status": "done", "summary": "s",
                                                                          "disputes": []})},
                                {"hang": True}])
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-fail")
        self.assertIn("conflict markers left in: a.txt", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(1,)])
        [(text,)] = self.sql("SELECT text FROM dossier WHERE section='Rounds' AND author='ork'")
        self.assertIn("conflict markers left in: a.txt", text)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        self.assertNotIn("RESOLVE:", self.prompt(8))

    def test_base_only_files_are_not_green_changes_with_red_head(self):
        aid, wt, head, base = self.resolved(extra=["other.txt", "tests/test_o.py"])
        self.sql("UPDATE loops SET red_head=? WHERE id=1", head)
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-pass", out)
        self.assertNotIn("test_o.py", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))
        self.assertEqual(self.sql("SELECT red_head FROM loops"), [(head,)])

    def test_green_edits_beside_the_resolve_stay_checked_with_red_head(self):
        aid, wt, head, base = self.resolved()
        self.sql("UPDATE loops SET red_head=? WHERE id=1", head)
        self.scenario("green", [{"write": {"a.txt": "mine\ntheirs\n", "tests/test_sneak.py": "x = 1\n",
                                           "outside.txt": "o\n"},
                                 "out": harness.result({"status": "done", "summary": "s", "disputes": []})},
                                {"hang": True}])
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-fail")
        self.assertIn("(T5): tests/test_sneak.py", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_markers_left_fail_verify_with_red_head(self):
        aid, wt, head, base = self.resolved(MARKED)
        self.sql("UPDATE loops SET red_head=? WHERE id=1", head)
        self.scenario("green", [{"write": {"a.txt": MARKED}, "out": harness.result({"status": "done", "summary": "s",
                                                                          "disputes": []})},
                                {"hang": True}])
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-fail")
        self.assertIn("conflict markers left in: a.txt", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_wrong_git_pointer_parks_without_a_green_round(self):
        aid, wt, head = self.approved("a.txt", "mine\n")
        self.push_other("a.txt", "theirs\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        with open(os.path.join(wt, ".git"), "w") as f:
            f.write("gitdir: /nonexistent\n")
        self.drive()
        self.assertEqual(self.loop_row()[1], "parked")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE role='green'"), [(0,)])

    def test_marker_lines(self):
        for line, hit in (("<<<<<<< HEAD", True), (">>>>>>> x", True), ("=======", False), ("=======\r", False),
                          ("==== ", False), ("x<<<<<<< ", False), ("<<<<<<<", False), ("======= x", False),
                          ("  =======", False), ("", False)):
            with self.subTest(line=line):
                self.assertEqual(gaming.has_conflict_marker(f"a\n{line}\nb\n".encode()), hit)
        self.assertFalse(gaming.has_conflict_marker(b"\0\n=======\n"))
        self.assertTrue(gaming.has_conflict_marker(b"<<<<<<< x\nx"))

    def test_marker_files_skip_missing_and_binary(self):
        d = os.path.join(self.d, "mf")
        os.makedirs(d)
        for name, data in (("b.txt", MARKED.encode()), ("a.txt", b"=======\n"), ("ok.txt", b"x\n"),
                           ("bin.dat", b"\0" + MARKED.encode())):
            with open(os.path.join(d, name), "wb") as f:
                f.write(data)
        self.assertEqual(gaming.conflict_marker_files(d, ["b.txt", "gone.txt", "a.txt", "ok.txt", "bin.dat", ""]),
                         ["b.txt"])


class Issue608Names(harness.SyncBase):
    def test_a_conflict_names_files_with_a_space_or_a_non_ascii_name_as_they_are(self):
        aid, wt, head = self.approved("a b.txt", "mine\n")
        with open(os.path.join(wt, "ü.txt"), "w") as f:
            f.write("mine\n")
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", wt, "commit", "-qm", "more work"], env=self.env, check=True)
        head = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.sql("UPDATE attempts SET head=? WHERE id=?", head, aid)
        self.sql("UPDATE loops SET verified_head=? WHERE id=1", head)
        self.push_other("a b.txt", "theirs\n")
        base = self.push_other("ü.txt", "theirs\n")
        self.scenario("green", [{"hang": True}])
        self.drive(5)
        out = json.loads(harness.read_file(os.path.join(self.udir(1, 4), "out.json")))
        self.assertEqual((out["event"], out["files"], out["detail"]),
                         ("sync-conflict", ["a b.txt", "ü.txt"], "conflict in a b.txt, ü.txt"))
        self.assertEqual(self.events("sync-conflict"), [f"u4 {base[:12]}: conflict in a b.txt, ü.txt"])
        prompt = harness.read_file(os.path.join(self.udir(1, 5), "prompt.txt"))
        section = prompt.split("## " + RESOLVE_HEAD, 1)[1].split("\n## ", 1)[0]
        self.assertEqual([x for x in section.splitlines() if x.startswith("- ")], ["- a b.txt", "- ü.txt"])


class Issue297HeadingUnderline(harness.SyncBase):
    conflicted = Issue164Resolve.conflicted
    resolved = Issue164Resolve.resolved
    verify_out = Issue164Resolve.verify_out

    def test_heading_underline_is_not_a_marker(self):
        for data in (b"Changes\n=======\n\n- fixed\n", b"Changes\r\n=======\r\n", b"=======\n", b"=======",
                     b"a\n=======\nb\n=======\n"):
            with self.subTest(data=data):
                self.assertFalse(gaming.has_conflict_marker(data))

    def test_real_markers_still_hit(self):
        for data in (MARKED.encode(), b"Changes\n=======\n" + MARKED.encode(), b"x\n<<<<<<< HEAD\nmine\n",
                     b"mine\n>>>>>>> origin\n", b"<<<<<<< HEAD\r\nmine\r\n",
                     b"<<<<<<< HEAD\nmine\n||||||| base\nold\n=======\ntheirs\n>>>>>>> origin\n"):
            with self.subTest(data=data):
                self.assertTrue(gaming.has_conflict_marker(data))

    def test_marker_files_skip_a_heading_file(self):
        d = os.path.join(self.d, "mf")
        os.makedirs(d)
        for name, data in (("README.md", b"Changes\n=======\n"), ("doc.rst", b"Title\r\n=======\r\n"),
                           ("a.txt", MARKED.encode())):
            with open(os.path.join(d, name), "wb") as f:
                f.write(data)
        self.assertEqual(gaming.conflict_marker_files(d, ["README.md", "doc.rst", "a.txt"]), ["a.txt"])

    def test_heading_in_a_resolved_file_passes_verify(self):
        text = "Changes\n=======\n\nmine\ntheirs\n"
        aid, wt, head, base = self.resolved(text)
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-pass", out)
        self.assertNotIn("conflict markers", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))
        self.assertEqual(harness.read_file(os.path.join(wt, "a.txt")), text)


if __name__ == "__main__":
    unittest.main()
