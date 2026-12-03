#!/usr/bin/env python3
"""Tests for ork loop steps (design §3, §4, §7.2, §7.3, §14): the start, commit and collect steps, their launch in
orksteps.slice and their sandboxed command scopes (V-T1, V-L8, V-S4, V-S4b, V-B3 step parts, V-Q3c step re-run).
Run: python3 -I tests/test_loop_steps.py -v"""
import json, os, shutil, subprocess, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_loop import LEAK, Rounds, fakelib, read_file, result, run  # noqa: E402

SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
JUNIT = ("printf '<testsuite><testcase classname=\"t\" name=\"a\"/><testcase classname=\"t\" name=\"b\">"
         "<failure/></testcase><testcase classname=\"t\" name=\"c\"><error/></testcase></testsuite>' > {junit}")
CONTRACT = {"status": "done", "criteria": [], "deps": []}
GREEN = {"status": "done", "summary": "s", "disputes": []}
COLLECT = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import units
c = ork.db()
with ork.locked():
    units.loop_collect(c, int(sys.argv[2]), units.loop_profile(c))
    c.commit()
"""


class Steps(Rounds):
    def setUp(self):
        super().setUp()
        self.ork("plan-set", "j", "--suite", "true", "--done", "true", "--done-cond", "done", "--landing", "local")
        self.ork("plan-move", "j", "next")
        self.state_dir = self.env["ORK_STATE"]

    def preflight(self):
        self.ork("preflight", "j")

    def collect(self, lid=1):
        """The runner's collect pass for one loop (runner.py's tick only lists loops with open rounds)."""
        p = subprocess.run([sys.executable, "-I", "-c", COLLECT, SCRIPTS, str(lid)], env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def step(self, lid, seq):
        """Wait for the step's rc, collect it, then tick (start what comes next)."""
        self.wait_rc(lid, seq)
        self.collect(lid)
        return self.tick()

    def started(self, *plan_loop):
        """A loop through its start step (phase start -> contract); returns the attempt row."""
        self.preflight()
        for kv in plan_loop:
            self.ork("plan-set", "j", "--loop", kv)
        self.start(1, "start")
        self.tick()
        self.wait_rc(1, 1)
        self.collect()
        [at] = self.sql("SELECT id, wt, base_sha, collapsed, state FROM attempts")
        return at

    def green_round(self, step):
        """From contract, put the loop in green and run one green round (u2); its commit step is u3."""
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.scenario("green", [dict(step, out=result(GREEN))])
        self.tick()
        self.round(1, 2)  # collects green (held) and launches the commit step

    def units(self):
        return [(u["seq"], u["kind"], u["role"], u["outcome"]) for u in self.show()["units"]]


class StartStep(Steps):
    def test_attempt_baseline_and_launch(self):  # V-T1 (TDD on), V-B3 step parts
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd={JUNIT}")
        self.start(1, "start")
        self.tick()
        self.wait_rc(1, 1)
        calls = {c["unit"]: c for c in self.calls("systemd_run")}
        self.assertEqual(sorted(calls), ["ork-L1-u1", "ork-L1-u1-c1"])
        sup, cmd = calls["ork-L1-u1"], calls["ork-L1-u1-c1"]
        self.assertEqual((sup["slice"], sup["properties"]), ("orksteps.slice", {"RuntimeMaxSec": str(30 * 60 + 60)}))
        env, rest = self.wrapper_env(sup)
        self.assertFalse([k for k in env if k.startswith(("CLAUDE_", "ORK_ROUND"))], env)
        tmp = os.path.join(self.state_dir, "tmp", "L1")
        for k in ("TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache"):
            self.assertTrue(env[k].startswith(tmp + os.sep), (k, env[k]))
        self.assertEqual((env["HOME"], env["ORK_STATE"], env["ORK_BWRAP"]),
                         (self.home, self.state_dir, self.bin("fake_bwrap.py")))
        self.assertIn("ulimit -c 0", rest[2])
        self.assertEqual(rest[6], self.bin("fake_timeout.py"))
        self.assertEqual(rest[-6:], ["loop", "step", "L1", "start", "--unit", "1"])
        self.assertEqual((cmd["slice"], cmd["properties"]["BindsTo"], cmd["properties"]["RuntimeMaxSec"]),
                         ("ork.slice", "ork-L1-u1.scope", str(30 * 60 + 60)))
        cenv, crest = self.wrapper_env(cmd)
        self.assertIn("ulimit -c 0", crest[2])
        self.assertEqual(crest[6], self.bin("fake_timeout.py"))
        self.assertNotIn(LEAK, json.dumps([c["command"] for c in self.calls("systemd_run")]))
        self.assertNotIn(LEAK, json.dumps([c["child_env"] for c in self.calls("bwrap")]))
        [b] = self.calls("bwrap")
        trial = os.path.join(self.state_dir, "trial", "L1-u1")
        flags = [o[0] for o in b["options"]]
        self.assertIn("--unshare-net", flags)
        self.assertIn(["--ro-bind", trial, trial], b["options"])
        self.assertEqual(b["setenv"]["TMPDIR"], os.path.join(trial, ".ork-tmp"))
        self.assertTrue(b["setenv"]["PIP_CACHE_DIR"].startswith(os.path.join(self.state_dir, "pkgcache", "repo")))
        self.collect()
        aid, wt, base, collapsed, astate = self.sql("SELECT id, wt, base_sha, collapsed, state FROM attempts")[0]
        self.assertEqual((collapsed, astate), ("loop", "live"))
        self.assertEqual(self.sql("SELECT attempt, phase, state FROM loops"), [(aid, "contract", "running")])
        [(bbase, ids, failing, count)] = self.sql("SELECT base, test_ids, failing, count FROM baseline")
        self.assertEqual((bbase, json.loads(failing), count), (base, ["t.b", "t.c"], 3))
        self.assertFalse(os.path.exists(trial))
        self.assertNotIn(trial, run("git", "-C", self.repo, "worktree", "list"))
        self.assertEqual(run("git", "-C", wt, "status", "--porcelain"), "")
        self.assertEqual(self.units(), [(1, "step", "start", "ok")])
        # the contract round runs in the loop worktree; its collect step passes; TDD auto is on -> red
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.calls("claude")[0]["cwd"], wt)
        self.assertEqual(self.units()[1:3], [(2, "round", "contract", "ok"), (3, "step", "collect", "ok")])
        self.assertEqual(self.loop_row()[:2], ("red", "running"))

    def test_no_suite_means_tdd_off(self):  # V-T1 (unset)
        self.started()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM baseline"), [(0,)])
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE kind='unit-end' AND detail LIKE '%TDD auto off%'"))
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_attempt_new_refusal_parks(self):  # design §14
        self.start(1, "start")  # no preflight
        self.tick()
        self.step(1, 1)
        self.assertEqual(self.loop_row()[:3], ("start", "parked", "start-refused"))
        self.assertEqual(self.sql("SELECT attempt FROM loops"), [(None,)])
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE detail LIKE '%no passed preflight%'"))

    def test_killed_step_is_lost_and_rerun(self):  # V-Q3c for steps
        marker = os.path.join(self.d, "hang")
        open(marker, "w").close()
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd=[ -e {marker} ] && sleep 600; {JUNIT}")
        self.start(1, "start")
        self.tick()
        self.active("ork-L1-u1-c1")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u1"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u1", {}).get("ActiveState") != "active",
                   "step scope ended")
        os.remove(marker)
        self.sql("UPDATE loops SET attempt=NULL")  # killed before the attempt was recorded: the re-run adopts it
        self.advance(20)
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", "lost")])
        self.tick()
        self.step(1, 2)
        self.assertEqual(self.units()[:2], [(1, "step", "start", "lost"), (2, "step", "start", "ok")])
        self.assertEqual(self.sql("SELECT retry_of FROM loop_units WHERE seq=2"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM attempts"), [(1,)])
        self.assertEqual(self.sql("SELECT count FROM baseline"), [(3,)])
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))


class CommitStep(Steps):
    def test_commit_records_the_sha(self):  # L8
        aid, wt, base = self.started()[:3]
        self.green_round({"write": {"src/x.py": "x = 1\n"}})
        self.step(1, 3)
        [(sha, unit, role)] = self.sql("SELECT sha, unit, role FROM loop_commits")
        self.assertEqual(run("git", "-C", wt, "log", "-1", "--format=%H %an %s"), f"{sha} t L1 u2 green")
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD^"), base)
        self.assertEqual((unit, role), (self.sql("SELECT id FROM loop_units WHERE seq=2")[0][0], "green"))
        self.assertEqual(self.sql("SELECT attempt, role, head FROM dispatches"), [(aid, "implement", sha)])
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(self.units()[1:], [(2, "round", "green", "ok"), (3, "step", "commit", "ok")])
        # re-run after a kill between the commit and its record: the commit is found, not made twice
        self.sql("DELETE FROM loop_commits")
        self.sql("UPDATE loops SET state='parked'")  # the re-run below is the step alone
        out = json.loads(self.ork("loop", "step", "L1", "commit", "--unit", "3"))
        self.assertEqual(out["event"], "pass")
        self.assertEqual(self.sql("SELECT sha FROM loop_commits"), [(sha,)])
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), sha)

    def test_secret_in_diff_parks_and_commits_nothing(self):  # V-L8
        wt, base = self.started()[1:3]
        self.green_round({"write": {"src/x.py": "TOKEN = 'tok-123'\n"}})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "secret-in-diff"))
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), base)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits"), [(0,)])
        self.assertEqual(run("git", "-C", wt, "diff", "--cached", "--name-only"), "")
        ev = self.sql("SELECT detail FROM events WHERE kind='secret-in-diff'")[0][0]
        self.assertNotIn("tok-123", ev)

    def test_commit_killed_after_git_commit_is_recorded_by_the_retry(self):  # V-Q3c, L8
        aid, wt, base = self.started()[:3]
        marker, bindir = os.path.join(self.d, "hang"), os.path.join(self.home, ".local", "bin")
        open(marker, "w").close()
        os.makedirs(bindir, exist_ok=True)
        with open(os.path.join(bindir, "git"), "w") as f:  # first on loop.step_path: hangs after `git commit`
            f.write(f"#!/bin/sh\n{shutil.which('git')} \"$@\"\nrc=$?\n"
                    f"for a; do [ \"$a\" = commit ] && [ -e {marker} ] && sleep 600; done\nexit $rc\n")
        os.chmod(os.path.join(bindir, "git"), 0o755)
        self.green_round({"write": {"src/x.py": "x = 1\n"}})
        self.until(lambda: run("git", "-C", wt, "log", "-1", "--format=%s") == "L1 u2 green", "commit made")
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
                                            (4, "step", "commit", "ok")])
        self.assertEqual(self.sql("SELECT retry_of FROM loop_units WHERE seq=4"), [(self.sql(
            "SELECT id FROM loop_units WHERE seq=3")[0][0],)])
        sha = run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD^"), base)
        self.assertEqual(self.sql("SELECT sha, role FROM loop_commits"), [(sha, "green")])
        self.assertEqual(self.sql("SELECT attempt, role, head FROM dispatches"), [(aid, "implement", sha)])
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))

    def test_binary_with_the_token_parks(self):  # V-L8: binary diffs are scanned
        wt, base = self.started()[1:3]
        self.green_round({"sh": "printf '\\000\\377\\376tok-123\\000' > src/blob.bin"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "secret-in-diff"))
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), base)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits"), [(0,)])
        self.assertEqual(run("git", "-C", wt, "diff", "--cached", "--name-only"), "")

    def test_non_utf8_binary_commits(self):
        wt, base = self.started()[1:3]
        self.green_round({"sh": "printf '\\000\\377\\376\\200x' > src/blob.bin"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        [(sha,)] = self.sql("SELECT sha FROM loop_commits")
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), sha)
        blob = subprocess.run(["git", "-C", wt, "show", f"{sha}:src/blob.bin"], capture_output=True).stdout
        self.assertEqual(blob, b"\x00\xff\xfe\x80x")

    def test_git_tamper_parks_before_any_git_call(self):  # V-S4b
        wt, base = self.started()[1:3]
        common, marker = os.path.join(self.repo, ".git"), os.path.join(self.d, "hook-ran")
        self.green_round({"write": {"src/x.py": "x = 1\n"},
                          "sh": f"mkdir -p {common}/hooks && printf '#!/bin/sh\\ntouch {marker}\\n' > "
                                f"{common}/hooks/post-checkout && chmod +x {common}/hooks/post-checkout && "
                                f"git --git-dir {common} config core.fsmonitor true"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "git-tamper"))
        self.assertFalse(os.path.exists(marker))
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), base)

    def test_retried_round_keeps_the_first_hash(self):  # S4: an unchecked round cannot reset the baseline
        wt, base = self.started()[1:3]
        common = os.path.join(self.repo, ".git")
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.scenario("green", [{"sh": f"git --git-dir {common} config filter.x.clean cat", "out": "not json"},
                                {"write": {"src/x.py": "x = 1\n"}, "out": result(GREEN)}])
        self.tick()
        self.round(1, 2)  # failed: retried at once as u3, with no step between
        self.round(1, 3)
        self.step(1, 4)
        self.assertEqual(self.units()[1:4], [(2, "round", "green", "failed"), (3, "round", "green", "ok"),
                                             (4, "step", "commit", "ok")])
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "git-tamper"))
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), base)

    def test_commit_runs_no_hook(self):  # L8: hooks off for ork's own commit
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
        self.assertEqual(run("git", "-C", wt, "log", "-1", "--format=%s"), "L1 u2 green")
        self.assertFalse(os.path.exists(marker))

    def test_rewritten_pointer_parks(self):  # V-S4b
        wt = self.started()[1]
        other = os.path.join(self.d, "elsewhere")
        self.green_round({"sh": f"mkdir -p {other} && printf 'gitdir: {other}\\n' > .git"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "git-tamper"))

    def test_branch_keys_from_attempt_new_do_not_park(self):  # V-S4b
        wt = self.started()[1]
        self.green_round({"write": {"src/x.py": "x = 1\n"},
                          "sh": f"git --git-dir {self.repo}/.git config branch.other.remote origin"})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(len(self.sql("SELECT sha FROM loop_commits")), 1)


class CollectStep(Steps):
    def test_read_only_round_that_writes_parks(self):  # V-S4 SIM, R7
        self.started()
        self.scenario("contract", [{"write": {"notes.txt": "x\n"}, "out": result(CONTRACT)}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "readonly-violation"))
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE kind='readonly-violation' AND detail LIKE '%notes.txt%'"))

    def test_held_invalid_round_is_retried_after_collect(self):
        self.started()
        self.scenario("contract", [{"out": result({"status": "done"})}, {"out": result(CONTRACT)}])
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
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.tick()
        self.round(1, 1)
        self.until(lambda: len(self.calls("systemd_run")) == 2, "green launched")
        self.assertEqual([c["unit"] for c in self.calls("systemd_run")], ["ork-L1-u1", "ork-L1-u2"])
        self.assertEqual(read_file(os.path.join(self.udir(1, 1), "githash")), "")


if __name__ == "__main__":
    unittest.main()
