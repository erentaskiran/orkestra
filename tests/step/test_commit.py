#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/commit.py.
Run: python3 -I tests/step/test_commit.py -v"""
import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib


class CommitStep(harness.Steps):
    def test_commit_records_the_sha(self):
        aid, wt, base = self.started()[:3]
        self.green_round({"write": {"src/x.py": "x = 1\n"}})
        self.step(1, 3)
        [(sha, unit, role)] = self.sql("SELECT sha, unit, role FROM loop_commits")
        self.assertEqual(harness.run("git", "-C", wt, "log", "-1", "--format=%H %an %b"), f"{sha} t L1 u2 green")
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD^"), base)
        self.assertEqual((unit, role), (self.sql("SELECT id FROM loop_units WHERE seq=2")[0][0], "green"))
        self.assertEqual(self.sql("SELECT attempt, role, head FROM dispatches"), [(aid, "implement", sha)])
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(self.units()[1:], [(2, "round", "green", "ok"), (3, "step", "commit", "ok"),
                                            (4, "step", "verify", None)])
        self.sql("DELETE FROM loop_commits")
        self.sql("UPDATE loops SET state='parked'")
        out = json.loads(self.ork("loop", "step", "L1", "commit", "--unit", "3"))
        self.assertEqual(out["event"], "pass")
        self.assertEqual(self.sql("SELECT sha FROM loop_commits"), [(sha,)])
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), sha)

    def test_secret_in_diff_parks_and_commits_nothing(self):
        wt, base = self.started()[1:3]
        self.green_round({"write": {"src/x.py": "TOKEN = 'tok-123'\n"}})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "secret-in-diff"))
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), base)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits"), [(0,)])
        self.assertEqual(harness.run("git", "-C", wt, "diff", "--cached", "--name-only"), "")
        ev = self.sql("SELECT detail FROM events WHERE kind='secret-in-diff'")[0][0]
        self.assertNotIn("tok-123", ev)

    def test_commit_killed_after_git_commit_is_recorded_by_the_retry(self):
        aid, wt, base = self.started()[:3]
        marker, bindir = os.path.join(self.d, "hang"), os.path.join(self.home, ".local", "bin")
        open(marker, "w").close()
        os.makedirs(bindir, exist_ok=True)
        with open(os.path.join(bindir, "git"), "w") as f:
            f.write(f"#!/bin/sh\n{shutil.which('git')} \"$@\"\nrc=$?\n"
                    f"for a; do [ \"$a\" = commit ] && [ -e {marker} ] && sleep 600; done\nexit $rc\n")
        os.chmod(os.path.join(bindir, "git"), 0o755)
        self.green_round({"write": {"src/x.py": "x = 1\n"}})
        self.until(lambda: harness.run("git", "-C", wt, "log", "-1", "--format=%b") == "L1 u2 green", "commit made")
        self.active("ork-L1-u3")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u3"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u3", {}).get("ActiveState") != "active",
                   "step scope ended")
        os.remove(marker)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits"), [(0,)])
        self.advance(20)
        self.collect()
        self.tick()
        self.step(1, 4)
        self.assertEqual(self.units()[1:], [(2, "round", "green", "ok"), (3, "step", "commit", "lost"),
                                            (4, "step", "commit", "ok"), (5, "step", "verify", None)])
        self.assertEqual(self.sql("SELECT retry_of FROM loop_units WHERE seq=4"), [(self.sql(
            "SELECT id FROM loop_units WHERE seq=3")[0][0],)])
        sha = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD^"), base)
        self.assertEqual(self.sql("SELECT sha, role FROM loop_commits"), [(sha, "green")])
        self.assertEqual(self.sql("SELECT attempt, role, head FROM dispatches"), [(aid, "implement", sha)])
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))

    def test_binary_with_the_token_parks(self):
        wt, base = self.started()[1:3]
        self.green_round({"sh": "printf '\\000\\377\\376tok-123\\000' > src/blob.bin"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "secret-in-diff"))
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), base)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits"), [(0,)])
        self.assertEqual(harness.run("git", "-C", wt, "diff", "--cached", "--name-only"), "")

    def test_non_utf8_binary_commits(self):
        wt, base = self.started()[1:3]
        self.green_round({"sh": "printf '\\000\\377\\376\\200x' > src/blob.bin"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        [(sha,)] = self.sql("SELECT sha FROM loop_commits")
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), sha)
        blob = subprocess.run(["git", "-C", wt, "show", f"{sha}:src/blob.bin"], capture_output=True).stdout
        self.assertEqual(blob, b"\x00\xff\xfe\x80x")

    def test_git_tamper_parks_before_any_git_call(self):
        wt, base = self.started()[1:3]
        common, marker = os.path.join(self.repo, ".git"), os.path.join(self.d, "hook-ran")
        self.green_round({"write": {"src/x.py": "x = 1\n"},
                          "sh": f"mkdir -p {common}/hooks && printf '#!/bin/sh\\ntouch {marker}\\n' > "
                                f"{common}/hooks/post-checkout && chmod +x {common}/hooks/post-checkout && "
                                f"git --git-dir {common} config core.fsmonitor true"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "git-tamper"))
        self.assertFalse(os.path.exists(marker))
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), base)

    def test_retried_round_keeps_the_first_hash(self):
        wt, base = self.started()[1:3]
        common = os.path.join(self.repo, ".git")
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.scenario("green", [{"sh": f"git --git-dir {common} config filter.x.clean cat", "out": "not json"},
                                {"write": {"src/x.py": "x = 1\n"}, "out": harness.result(harness.STEPS_GREEN)}])
        self.tick()
        self.round(1, 2)
        self.round(1, 3)
        self.step(1, 4)
        self.assertEqual(self.units()[1:4], [(2, "round", "green", "failed"), (3, "round", "green", "ok"),
                                             (4, "step", "commit", "ok")])
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "git-tamper"))
        self.assertEqual(harness.run("git", "-C", wt, "rev-parse", "HEAD"), base)

    def test_commit_runs_no_hook(self):
        wt = self.started()[1]
        hooks, marker = os.path.join(self.repo, ".git", "hooks"), os.path.join(self.d, "hook-ran")
        os.makedirs(hooks, exist_ok=True)
        for name in ("pre-commit", "post-commit"):
            with open(os.path.join(hooks, name), "w") as f:
                f.write(f"#!/bin/sh\ntouch {marker}\n")
            os.chmod(os.path.join(hooks, name), 0o755)
        self.green_round({"write": {"src/x.py": "x = 1\n"}})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(harness.run("git", "-C", wt, "log", "-1", "--format=%b"), "L1 u2 green")
        self.assertFalse(os.path.exists(marker))

    def test_rewritten_pointer_parks(self):
        wt = self.started()[1]
        other = os.path.join(self.d, "elsewhere")
        self.green_round({"sh": f"mkdir -p {other} && printf 'gitdir: {other}\\n' > .git"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "git-tamper"))

    def test_branch_keys_from_attempt_new_do_not_park(self):
        wt = self.started()[1]
        self.green_round({"write": {"src/x.py": "x = 1\n"},
                          "sh": f"git --git-dir {self.repo}/.git config branch.other.remote origin"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(len(self.sql("SELECT sha FROM loop_commits")), 1)


class CollectStep(harness.Steps):
    def test_read_only_round_that_writes_parks(self):
        self.started()
        self.scenario("contract", [{"write": {"notes.txt": "x\n"}, "bypass": True, "out": harness.result(harness.CONTRACT)}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "readonly-violation"))
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE kind='readonly-violation' AND detail LIKE '%notes.txt%'"))

    def test_policy_round_is_collected_before_it_parks(self):
        self.started()
        self.scenario("contract", [{"write": {"notes.txt": "x\n"}, "bypass": True,
                                    "out": {"type": "result", "is_error": True, "safety_stops": ["cyber"]}}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.units()[1:], [(2, "round", "contract", "policy"), (3, "step", "collect", "ok")])
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "readonly-violation"))

    def test_provider_limit_round_is_collected_before_it_waits(self):
        self.started()
        self.scenario("contract", [{"out": {"type": "result", "is_error": True, "api_error_status": 429}}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.units()[1:], [(2, "round", "contract", "provider-limit"),
                                            (3, "step", "collect", "ok")])
        self.assertEqual(self.loop_row()[:2], ("contract", "waiting:provider"))

    def test_held_invalid_round_is_retried_after_collect(self):
        self.started()
        self.scenario("contract", [{"out": harness.result({"status": "done"})}, {"out": harness.result(harness.CONTRACT)}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.round(1, 4)
        self.step(1, 5)
        self.assertEqual(self.units()[1:5], [(2, "round", "contract", "invalid"), (3, "step", "collect", "ok"),
                                            (4, "round", "contract", "ok"), (5, "step", "collect", "ok")])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_loop_without_attempt_runs_no_step(self):
        self.start()
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.tick()
        self.round(1, 1)
        loop_units = lambda: [c["unit"] for c in self.calls("systemd_run") if c["unit"].startswith("ork-L1-")]
        self.until(lambda: len(loop_units()) == 2, "green launched")
        self.assertEqual(loop_units(), ["ork-L1-u1", "ork-L1-u2"])
        self.assertEqual(harness.read_file(os.path.join(self.udir(1, 1), "githash")), "")


if __name__ == "__main__":
    unittest.main()
