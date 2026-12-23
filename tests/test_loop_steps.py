#!/usr/bin/env python3
"""Tests for ork loop steps (design §3, §4, §7.2, §7.3, §14): the start, commit and collect steps, their launch in
orksteps.slice and their sandboxed command scopes (V-T1, V-L8, V-S4, V-S4b, V-B3 step parts, V-Q3c step re-run).
Run: python3 -I tests/test_loop_steps.py -v"""
import inspect, json, os, shutil, subprocess, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_loop import LEAK, Rounds, fakelib, orkfork, read_file, result, run

SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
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
LOOP_CWD = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import units
c = ork.db()
print(units.loop_cwd(c, c.execute("SELECT * FROM loops WHERE id=?", (int(sys.argv[2]),)).fetchone()))
"""


class Steps(Rounds):
    def setUp(self):
        super().setUp()
        self.orks(["plan-set", "j", "--suite", "true", "--done", "true", "--done-cond", "done", "--landing", "local"],
                  ["plan-move", "j", "next"])
        self.state_dir = self.env["ORK_STATE"]

    def preflight(self):
        self.ork("preflight", "j")

    def take_suite(self):
        """L1 takes the SUITE and SETUP that the test gave the job after L1 was created (#368)."""
        self.ork("loop", "resume", "L1", "--take-job-suite")

    def collect(self, lid=1):
        """The runner's collect pass for one loop alone, without the tick's start pass."""
        p = orkfork.run([SCRIPTS, str(lid)], self.env, code=COLLECT)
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
        self.round(1, 2)

    def units(self):
        return [(u["seq"], u["kind"], u["role"], u["outcome"]) for u in self.show()["units"]]


class StartStep(Steps):
    def test_attempt_baseline_and_launch(self):
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd={JUNIT}")
        self.start(1, "start")
        self.tick()
        self.wait_rc(1, 1)
        calls = {c["unit"]: c for c in self.calls("systemd_run")}
        self.assertEqual(sorted(calls), ["ork-L1-u1", "ork-L1-u1-c1"])
        sup, cmd = calls["ork-L1-u1"], calls["ork-L1-u1-c1"]
        self.assertEqual((sup["slice"], sup["properties"]), ("orksteps.slice", {"RuntimeMaxSec": str(60 * 60 + 60)}))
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
                         ("ork.slice", "ork-L1-u1.scope", str(60 * 60 + 60)))
        cenv, crest = self.wrapper_env(cmd)
        self.assertIn("ulimit -c 0", crest[2])
        self.assertEqual(crest[6], self.bin("fake_timeout.py"))
        self.assertNotIn(LEAK, json.dumps([c["command"] for c in self.calls("systemd_run")]))
        self.assertNotIn(LEAK, json.dumps([c["child_env"] for c in self.calls("bwrap")]))
        [b] = self.calls("bwrap")
        trial = os.path.join(self.state_dir, "trial", "L1")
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
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='tdd-off'"), [(0,)])
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.calls("claude")[0]["cwd"], wt)
        self.assertEqual(self.units()[1:3], [(2, "round", "contract", "ok"), (3, "step", "collect", "ok")])
        self.assertEqual(self.loop_row()[:2], ("red", "running"))

    def test_no_suite_means_tdd_off(self):
        self.started()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM baseline"), [(0,)])
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE kind='unit-end' AND detail LIKE '%TDD auto off%'"))
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='tdd-off'"),
                         [("L1", "loop.tdd auto is off: loop.suite_junit_cmd is unset (T1); no red round, "
                                 "no hidden tests, no canaries")])
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.tick()
        self.round(1, 2)
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_attempt_new_refusal_parks(self):
        self.start(1, "start")
        self.tick()
        self.step(1, 1)
        self.assertEqual(self.loop_row()[:3], ("start", "parked", "start-refused"))
        self.assertEqual(self.sql("SELECT attempt FROM loops"), [(None,)])
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE detail LIKE '%no passed preflight%'"))

    def test_killed_step_is_lost_and_rerun(self):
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
        self.assertTrue(os.listdir(os.path.join(self.state_dir, "trial")))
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
        self.assertEqual(os.listdir(os.path.join(self.state_dir, "trial")), [])
        self.assertNotIn(os.path.join(self.state_dir, "trial"), run("git", "-C", self.repo, "worktree", "list"))

    def test_started_loop_runs_its_start_step(self):
        self.preflight()
        self.assertEqual(self.ork("loop", "start", "j", "1").strip(), "L1")
        self.assertEqual(self.loop_row()[:2], ("start", "running"))
        self.scenario("contract", [{"hang": True}])
        self.tick()
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        self.wait_rc(1, 1)
        self.tick()
        [(aid,)] = self.sql("SELECT id FROM attempts")
        self.assertEqual(self.sql("SELECT attempt, phase, state FROM loops"), [(aid, "contract", "running")])
        self.assertEqual(self.units(), [(1, "step", "start", "ok"), (2, "round", "contract", None)])
        self.assertEqual(self.sql("SELECT kind, detail FROM events WHERE ref='L1' AND kind IN ('loop-started', "
                                  "'phase') ORDER BY rowid"), [("loop-started", "T1"), ("phase", "start -> contract")])

    def test_enqueued_loop_runs_its_start_step(self):
        self.preflight()
        self.ork("loop", "enqueue", "j", "1")
        self.tick()
        self.assertEqual(self.loop_row()[:2], ("start", "running"))
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        self.wait_rc(1, 1)
        self.tick()
        self.assertEqual(self.units()[0], (1, "step", "start", "ok"))
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))

    def test_attempt_of_another_loop_is_not_adopted(self):
        aid = self.started()[0]
        self.sql("UPDATE loops SET attempt=NULL WHERE id=1")
        self.ork("loop", "cancel", "L1")
        self.start(1, "start")
        self.tick()
        self.step(2, 1)
        [(new,)] = self.sql("SELECT attempt FROM loops WHERE id=2")
        self.assertNotEqual(new, aid)
        self.assertEqual(self.sql("SELECT state FROM attempts WHERE id=?", new), [("live",)])

    def test_cancel_keeps_the_attempt_the_start_step_made(self):
        marker = os.path.join(self.d, "hang")
        open(marker, "w").close()
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd=[ -e {marker} ] && sleep 600; {JUNIT}")
        self.start(1, "start")
        self.tick()
        self.active("ork-L1-u1-c1")
        self.ork("loop", "cancel", "L1")
        self.assertEqual(self.sql("SELECT a.state FROM loops l JOIN attempts a ON a.id=l.attempt"), [("kept",)])


class CommitStep(Steps):
    def test_commit_records_the_sha(self):
        aid, wt, base = self.started()[:3]
        self.green_round({"write": {"src/x.py": "x = 1\n"}})
        self.step(1, 3)
        [(sha, unit, role)] = self.sql("SELECT sha, unit, role FROM loop_commits")
        self.assertEqual(run("git", "-C", wt, "log", "-1", "--format=%H %an %b"), f"{sha} t L1 u2 green")
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD^"), base)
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
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), sha)

    def test_secret_in_diff_parks_and_commits_nothing(self):
        wt, base = self.started()[1:3]
        self.green_round({"write": {"src/x.py": "TOKEN = 'tok-123'\n"}})
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "secret-in-diff"))
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), base)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits"), [(0,)])
        self.assertEqual(run("git", "-C", wt, "diff", "--cached", "--name-only"), "")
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
        self.until(lambda: run("git", "-C", wt, "log", "-1", "--format=%b") == "L1 u2 green", "commit made")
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
        sha = run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD^"), base)
        self.assertEqual(self.sql("SELECT sha, role FROM loop_commits"), [(sha, "green")])
        self.assertEqual(self.sql("SELECT attempt, role, head FROM dispatches"), [(aid, "implement", sha)])
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))

    def test_binary_with_the_token_parks(self):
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
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), base)

    def test_retried_round_keeps_the_first_hash(self):
        wt, base = self.started()[1:3]
        common = os.path.join(self.repo, ".git")
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.scenario("green", [{"sh": f"git --git-dir {common} config filter.x.clean cat", "out": "not json"},
                                {"write": {"src/x.py": "x = 1\n"}, "out": result(GREEN)}])
        self.tick()
        self.round(1, 2)
        self.round(1, 3)
        self.step(1, 4)
        self.assertEqual(self.units()[1:4], [(2, "round", "green", "failed"), (3, "round", "green", "ok"),
                                             (4, "step", "commit", "ok")])
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "git-tamper"))
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), base)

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
        self.assertEqual(run("git", "-C", wt, "log", "-1", "--format=%b"), "L1 u2 green")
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


class CollectStep(Steps):
    def test_read_only_round_that_writes_parks(self):
        self.started()
        self.scenario("contract", [{"write": {"notes.txt": "x\n"}, "bypass": True, "out": result(CONTRACT)}])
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
        loop_units = lambda: [c["unit"] for c in self.calls("systemd_run") if c["unit"].startswith("ork-L1-")]
        self.until(lambda: len(loop_units()) == 2, "green launched")
        self.assertEqual(loop_units(), ["ork-L1-u1", "ork-L1-u2"])
        self.assertEqual(read_file(os.path.join(self.udir(1, 1), "githash")), "")


class Issue74LostStepCommandScopes(Steps):
    def test_lost_step_command_scope_is_stopped(self):
        marker = os.path.join(self.d, "hang")
        open(marker, "w").close()
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd=[ -e {marker} ] && sleep 600; {JUNIT}")
        self.start(1, "start")
        self.tick()
        self.active("ork-L1-u1-c1")
        pgid = self.state("units.json")["ork-L1-u1-c1"]["pgid"]
        self.assertTrue(fakelib.tree(pgid))
        fakelib.kill_tree(self.state("units.json")["ork-L1-u1"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u1", {}).get("ActiveState") != "active",
                   "step scope ended")
        os.remove(marker)
        self.advance(20)
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", "lost")])
        self.assertNotEqual(self.state("units.json")["ork-L1-u1-c1"]["ActiveState"], "active")
        self.until(lambda: not fakelib.tree(pgid), "command scope process tree gone")
        stops = [c for c in self.calls("systemctl") if c["command"] == ["stop"]]
        self.assertTrue(any("ork-L1-u1-c1.scope" in c["args"] for c in stops), stops)


class Issue76SharedStepHelpers(Steps):
    def test_duplicates_are_gone(self):
        import ork
        from orkloop import flow, post, steps
        self.assertNotIn("systemd-run", inspect.getsource(post))
        self.assertNotIn("subprocess.Popen", inspect.getsource(post))
        self.assertNotIn("INSERT INTO outbox", inspect.getsource(flow))
        self.assertNotIn("INSERT INTO dossier", inspect.getsource(flow))
        self.assertEqual(inspect.getsource(flow).count('"worktree", "add"')
                         + inspect.getsource(steps).count('"worktree", "add"'), 1)

    def test_signatures(self):
        import ork
        from orkloop import flow, post
        params = inspect.signature(post.dossier_add).parameters
        for name, default in (("payload", None), ("once", False)):
            self.assertEqual((params[name].kind, params[name].default), (inspect.Parameter.KEYWORD_ONLY, default))
        flow_params = inspect.signature(flow.dossier_add).parameters
        self.assertEqual(list(flow_params), ["c", "lid", "section", "author", "text", "unit"])
        self.assertTrue(all(p.kind == inspect.Parameter.POSITIONAL_OR_KEYWORD and p.default is inspect.Parameter.empty
                            for p in flow_params.values()))
        self.assertEqual(str(inspect.signature(flow.trial)), "(repo, lid, sha, name='')")

    def test_post_and_loop_step_launch_alike(self):
        self.preflight()
        self.start(1, "start")
        self.tick()
        self.ork("loop", "say", "L1", "a note")
        self.tick()
        calls = self.until(lambda: {"ork-L1-u1", "ork-L0-u1"} <= {c["unit"] for c in self.calls("systemd_run")}
                           and {c["unit"]: c for c in self.calls("systemd_run")}, "both launches")
        loop_call, post_call = calls["ork-L1-u1"], calls["ork-L0-u1"]
        self.assertEqual(loop_call["slice"], post_call["slice"])
        self.assertEqual(post_call["slice"], "orksteps.slice")
        self.assertEqual(sorted(loop_call["properties"]), sorted(post_call["properties"]))
        self.assertEqual(loop_call["properties"]["RuntimeMaxSec"], str(60 * 60 + 60))
        self.assertEqual(post_call["properties"]["RuntimeMaxSec"], str(60 * 60 + 60))
        loop_env, loop_rest = self.wrapper_env(loop_call)
        post_env, post_rest = self.wrapper_env(post_call)
        self.assertEqual(sorted(loop_env), sorted(post_env))
        for env in (loop_env, post_env):
            for k in ("TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache"):
                self.assertTrue(env[k].startswith(os.path.join(self.state_dir, "tmp", "L") + ("1" if env is loop_env
                                                                                          else "0") + os.sep),
                                (k, env[k]))
        self.assertEqual(loop_rest[:3], post_rest[:3])
        self.assertIn("ulimit -c 0", loop_rest[2])
        self.assertEqual(loop_rest[6:8], post_rest[6:8])
        self.assertEqual(len(loop_rest), len(post_rest))
        self.assertEqual(loop_rest[-6:], ["loop", "step", "L1", "start", "--unit", "1"])
        self.assertEqual(post_rest[-6:], ["loop", "step", "L0", "post", "--unit", "1"])

    def test_outcome_classifier(self):
        import ork
        from orkloop import steps
        D = os.path.join(self.d, "unit")
        os.makedirs(D)
        for rc in ("124", "137"):
            for verdict in (False, True):
                self.assertEqual(steps.unit_outcome(D, rc, verdict), ("timeout", f"timeout(1) exit {rc}"))
        self.assertEqual(steps.unit_outcome(D, "0", False), ("ok", None))
        self.assertEqual(steps.unit_outcome(D, "0", True)[0], "failed")
        with open(os.path.join(D, "err.log"), "w") as f:
            f.write("boom\n")
        self.assertEqual(steps.unit_outcome(D, "3", False), ("failed", "exit 3; boom"))
        self.assertEqual(steps.unit_outcome(D, "x", True), ("failed", "exit x; boom"))
        with open(os.path.join(D, "out.json"), "w") as f:
            json.dump({"event": "pass", "detail": "d"}, f)
        self.assertEqual(steps.unit_outcome(D, "0", True), ("ok", None))
        self.assertEqual(steps.unit_outcome(D, "2", True)[0], "failed")
        with open(os.path.join(D, "out.json"), "w") as f:
            json.dump({"event": "tamper", "detail": "d"}, f)
        self.assertEqual(steps.unit_outcome(D, "0", True), ("ok", "d"))


class Issue72ParentCheckout(Steps):
    def test_no_attempt_is_refused_without_the_opt_out(self):
        self.env.pop("ORK_TEST_PARENT_CWD")
        self.start(1)
        out = self.tick()
        self.assertIn("L1: parked loop-error", out)
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "loop-error"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE ref='L1' AND kind='parked'")
        self.assertIn("has no attempt worktree", detail)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units"), [(0,)])
        self.assertEqual([a for c in self.calls("systemd_run") for a in c["argv"]
                          if a.startswith("--unit=") and not a.startswith("--unit=ork-L0-")], [])
        self.assertFalse(os.path.exists(self.udir(1, 1)))
        with self.subTest(value="0"):
            self.env["ORK_TEST_PARENT_CWD"] = "0"
            self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
            lid = self.start(2)
            self.tick()
            self.assertEqual(self.loop_row(lid)[1:3], ("parked", "loop-error"))
            [(detail,)] = self.sql("SELECT detail FROM events WHERE ref=? AND kind='parked'", f"L{lid}")
            self.assertIn("has no attempt worktree", detail)
            self.assertEqual([a for c in self.calls("systemd_run") for a in c["argv"]
                              if a.startswith("--unit=") and not a.startswith("--unit=ork-L0-")], [])

    def test_opt_out_launches_in_the_repo(self):
        self.start(1)
        self.tick()
        self.wait_rc(1, 1)
        self.assertEqual(len(self.calls("systemd_run")), 1)
        self.assertEqual(self.calls("claude")[0]["cwd"], self.repo)

    def test_attempt_worktree_launches_without_the_opt_out(self):
        self.env.pop("ORK_TEST_PARENT_CWD")
        at = self.started()
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.tick()
        self.wait_rc(1, 2)
        self.assertEqual(self.calls("claude")[0]["cwd"], at[1])

    def test_loop_cwd_still_falls_back_to_the_repo(self):
        self.env.pop("ORK_TEST_PARENT_CWD")
        self.start(1)
        p = orkfork.run([SCRIPTS, "1"], self.env, code=LOOP_CWD)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.strip(), self.repo)


TRIAL295 = """import os, sys, time
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import steps
with steps.trial_worktree(sys.argv[2], int(sys.argv[3]), sys.argv[4]) as path:
    if len(sys.argv) > 6:
        with open(sys.argv[5], "w") as f:
            f.write(path)
        end = time.time() + 300
        while not os.path.exists(sys.argv[6]) and time.time() < end:
            time.sleep(0.02)
"""
SHIM295 = """#!{exe}
import fcntl, glob, os, sys
args = sys.argv[1:]
if "worktree" in args:
    i = args.index("worktree")
    sub = args[i + 1] if i + 1 < len(args) else ""
    if sub in ("add", "remove", "prune"):
        state = "held"
        for name in glob.glob(os.path.join(os.environ["ORK_STATE"], "repo-*.lock")):
            f = open(name, "a")
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                state = "free"
            except BlockingIOError:
                pass
            f.close()
        with open("{log}", "a") as out:
            out.write(sub + " " + state + "\\n")
os.execv("{git}", ["git"] + args)
"""


class Issue295TrialWorktreeLock(Steps):
    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.d, "shim.log")
        shimdir = os.path.join(self.d, "gitshim")
        os.makedirs(shimdir)
        with open(os.path.join(shimdir, "git"), "w") as f:
            f.write(SHIM295.format(exe=sys.executable, log=self.log, git=shutil.which("git")))
        os.chmod(os.path.join(shimdir, "git"), 0o755)
        self.shim_env = dict(self.env, PATH=shimdir + os.pathsep + self.env["PATH"])
        self.sha = run("git", "-C", self.repo, "rev-parse", "HEAD")

    def trial(self, lid, *extra, env=None, timeout=120):
        return subprocess.run([sys.executable, "-I", "-c", TRIAL295, SCRIPTS, self.repo, str(lid), self.sha, *extra],
                              env=env or self.shim_env, capture_output=True, text=True, timeout=timeout)

    def lines(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().split("\n")[:-1]

    def registered(self):
        return run("git", "-C", self.repo, "worktree", "list", "--porcelain")

    def locks(self):
        return [n for n in os.listdir(self.state_dir) if n.startswith("repo-") and n.endswith(".lock")]

    def test_add_remove_prune_hold_the_repo_lock(self):
        stale = os.path.join(self.d, "stale-wt")
        leftover = os.path.join(self.state_dir, "trial", "L7")
        run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", stale, self.sha)
        shutil.rmtree(stale)
        run("git", "-C", self.repo, "worktree", "add", "-q", "--detach", leftover, self.sha)
        p = self.trial(7)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        lines = self.lines()
        subs = [x.split()[0] for x in lines]
        self.assertEqual(subs.count("add"), 1, lines)
        self.assertGreaterEqual(subs.count("remove"), 2, lines)
        self.assertGreaterEqual(subs.count("prune"), 1, lines)
        self.assertEqual([x.split()[1] for x in lines], ["held"] * len(lines), lines)
        self.assertEqual(len(self.locks()), 1, self.locks())
        listed = self.registered()
        self.assertNotIn(stale, listed)
        self.assertNotIn(leftover, listed)
        self.assertFalse(os.path.exists(leftover))

    def test_no_previous_trial_still_locked(self):
        p = self.trial(3)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        lines = self.lines()
        subs = [x.split()[0] for x in lines]
        self.assertEqual(subs.count("add"), 1, lines)
        self.assertIn("prune", subs[:subs.index("add")], lines)
        self.assertIn("prune", subs[subs.index("add"):], lines)
        self.assertEqual([x.split()[1] for x in lines], ["held"] * len(lines), lines)
        self.assertEqual(len(self.locks()), 1, self.locks())

    def test_lock_not_held_inside_the_block(self):
        inside, go = os.path.join(self.d, "inside"), os.path.join(self.d, "go")
        first = subprocess.Popen([sys.executable, "-I", "-c", TRIAL295, SCRIPTS, self.repo, "1", self.sha, inside, go],
                                 env=self.shim_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def reap():
            if first.poll() is None:
                first.kill()
            first.wait()

        self.addCleanup(reap)
        self.until(lambda: os.path.exists(inside), "lid 1 inside its block")
        with open(inside) as f:
            path1 = f.read()
        p = self.trial(2, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(path1, self.registered())
        self.assertTrue(os.path.isdir(path1))
        open(go, "w").close()
        self.assertEqual(first.wait(timeout=120), 0)
        listed = self.registered()
        self.assertNotIn(os.path.join(self.state_dir, "trial", "L1"), listed)
        self.assertNotIn(os.path.join(self.state_dir, "trial", "L2"), listed)


class Issue270LiveLoopWorktree(Steps):
    def merged(self):
        aid, wt = self.started()[:2]
        [(branch,)] = self.sql("SELECT branch FROM attempts WHERE id=?", aid)
        tip = run("git", "-C", self.repo, "rev-parse", f"refs/heads/{branch}")
        self.sql("UPDATE attempts SET state='merged', head=? WHERE id=?", tip, aid)
        return aid, wt

    def attempt_state(self, aid):
        [(s,)] = self.sql("SELECT state FROM attempts WHERE id=?", aid)
        return s

    def set_loop(self, phase, state):
        self.sql("UPDATE loops SET phase=?, state=? WHERE id=1", phase, state)

    def test_clean_cleanup_and_reconcile_keep_a_live_loops_worktree(self):
        aid, wt = self.merged()
        commands = (("clean", aid), ("clean", "--job", "j"), ("cleanup",), ("reconcile", "j"))
        for phase, state in (("distill", "running"), ("distill", "parked"), ("land", "waiting:merge"),
                             ("contract", "paused")):
            self.set_loop(phase, state)
            for cmd in commands:
                with self.subTest(loop=f"{phase}/{state}", cmd=cmd):
                    out = self.ork(*cmd)
                    self.assertIn(f"keep   {aid} (loop live", out)
                    self.assertNotIn(f"remove {aid}", out)
                    self.assertTrue(os.path.isdir(wt))
                    self.assertTrue(os.path.isfile(os.path.join(wt, ".git")))
                    self.assertEqual(self.attempt_state(aid), "merged")
        self.assertIn(f"keep   {aid} (loop live", self.ork("cleanup", "--dry-run"))

    def test_cancelled_loop_lets_clean_remove_it(self):
        aid, wt = self.merged()
        self.set_loop("distill", "parked")
        self.ork("loop", "cancel", "L1")
        self.assertEqual(self.attempt_state(aid), "merged")
        self.assertIn(f"remove {aid} (merged)", self.ork("clean", aid))
        self.assertFalse(os.path.exists(wt))
        self.assertEqual(self.attempt_state(aid), "cleaned")

    def test_done_loop_lets_reconcile_remove_it(self):
        aid, wt = self.merged()
        self.set_loop("done", "done")
        self.assertIn(f"remove {aid} (merged)", self.ork("reconcile", "j"))
        self.assertFalse(os.path.exists(wt))
        self.assertEqual(self.attempt_state(aid), "cleaned")

    def in_collect_step(self):
        aid, wt = self.started()[:2]
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.tick()
        self.wait_rc(1, 2)
        return aid, wt

    def test_removed_worktree_parks_worktree_missing(self):
        aid, wt = self.in_collect_step()
        run("git", "-C", self.repo, "worktree", "remove", "--force", wt)
        self.assertFalse(os.path.exists(wt))
        self.tick()
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "worktree-missing"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='worktree-missing'")
        self.assertIn(wt, detail)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='git-tamper'"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE detail LIKE '%does not point to%'"), [(0,)])

    def test_deleted_dotgit_in_an_existing_worktree_is_still_git_tamper(self):
        aid, wt = self.in_collect_step()
        os.unlink(os.path.join(wt, ".git"))
        self.tick()
        self.step(1, 3)
        self.assertEqual(self.loop_row()[:3], ("contract", "parked", "git-tamper"))
        self.assertTrue(self.sql("SELECT 1 FROM events WHERE kind='git-tamper' AND detail LIKE '%does not point to%'"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='worktree-missing'"), [(0,)])

    def test_discard_keeps_a_live_loops_attempt_discarded(self):
        aid, wt = self.started()[:2]
        out = self.ork("discard", "j", "--yes", "--reason", "x")
        self.assertIn(f"keep   {aid} (loop live", out)
        self.assertTrue(os.path.isdir(wt))
        self.assertEqual(self.attempt_state(aid), "discarded")
        self.sql("UPDATE loops SET state='cancelled' WHERE id=1")
        self.assertIn(f"remove {aid} (discarded", self.ork("clean", aid))
        self.assertFalse(os.path.exists(wt))
        self.assertEqual(self.attempt_state(aid), "cleaned")


class Issue337ShowFails(Steps):
    """#337: a `systemctl show` that fails says nothing about the unit, so its row stays open."""

    def fail_show(self, on=True):
        """Point ORK_SYSTEMCTL at a wrapper whose `show` exits 1, or back at the fake."""
        fake = self.bin("fake_systemctl.py")
        wrapper = os.path.join(self.d, "show-fails")
        with open(wrapper, "w") as f:
            f.write("#!/bin/sh\ncase \" $* \" in *\" show \"*) echo 'Failed to connect to bus' >&2; exit 1;; esac\n"
                    f"exec {fake} \"$@\"\n")
        os.chmod(wrapper, 0o755)
        self.env["ORK_SYSTEMCTL"] = wrapper if on else fake

    def lost(self):
        return self.sql("SELECT detail FROM events WHERE kind='unit-lost'")

    def test_running_step_survives_a_failing_show(self):
        marker = os.path.join(self.d, "hang")
        open(marker, "w").close()
        self.preflight()
        self.ork("plan-set", "j", "--loop",
                 f"loop.suite_junit_cmd=while [ -e {marker} ]; do sleep 0.1; done; {JUNIT}")
        self.start(1, "start")
        self.tick()
        self.active("ork-L1-u1-c1")
        self.advance(20)
        self.fail_show()
        self.collect()
        self.tick()
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        self.assertEqual(self.lost(), [])
        self.assertEqual([c["args"] for c in self.calls("systemctl") if c["command"] == ["stop"]], [])
        self.fail_show(False)
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        os.remove(marker)
        self.wait_rc(1, 1)
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", "ok")])

    def test_dead_step_is_lost_once_show_answers(self):
        self.preflight()
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=sleep 600")
        self.start(1, "start")
        self.tick()
        self.active("ork-L1-u1-c1")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u1"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u1", {}).get("ActiveState") != "active",
                   "step scope ended")
        self.advance(20)
        self.fail_show()
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        self.fail_show(False)
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", "lost")])

    def test_running_round_survives_a_failing_show(self):
        self.scenario("contract", [{"hang": True}])
        self.start(1, "contract")
        self.tick()
        self.active("ork-L1-u1")
        self.advance(20)
        self.fail_show()
        self.tick()
        self.assertEqual([(u[1], u[3]) for u in self.units()], [("round", None)])
        self.assertEqual(self.lost(), [])

    def test_scope_tells_unknown_from_gone(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import ork; from orkloop import units; "
                "print(units.loop_scope('nope'))")

        def scope():
            p = self.sh(sys.executable, "-I", "-c", code, os.path.join(os.path.dirname(HERE), "scripts"))
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout.strip()
        self.assertEqual(scope(), "(False, False)")
        self.fail_show()
        self.assertEqual(scope(), "(None, False)")


if __name__ == "__main__":
    unittest.main()
