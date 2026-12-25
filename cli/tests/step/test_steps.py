#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/steps.py.
Run: python3 -I tests/step/test_steps.py -v"""
import glob
import inspect
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
import orkfork
from orkloop.loop import post
from orkloop.round import inputs
from orkloop.step import steps, verify


LOOP_CWD = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.round import launch
from orkloop.state import schema
c = schema.db()
print(launch.loop_cwd(c, c.execute("SELECT * FROM loops WHERE id=?", (int(sys.argv[2]),)).fetchone()))
"""


class Issue74LostStepCommandScopes(harness.Steps):
    def test_lost_step_command_scope_is_stopped(self):
        marker = os.path.join(self.d, "hang")
        open(marker, "w").close()
        self.preflight()
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd=[ -e {marker} ] && sleep 600; {harness.JUNIT}")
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


class Issue76SharedStepHelpers(harness.Steps):
    def test_duplicates_are_gone(self):
        found = {}
        for p in glob.glob(os.path.join(harness.SCRIPTS, "orkloop", "**", "*.py"), recursive=True):
            with open(p) as f:
                text = f.read()
            if p.endswith(os.path.join("loop", "post.py")):
                self.assertNotIn("systemd-run", text)
                self.assertNotIn("subprocess.Popen", text)
            for what in ("INSERT INTO outbox", "INSERT INTO dossier", 'step_git(repo, "worktree", "add"'):
                found.setdefault(what, []).extend(["/".join(p.split(os.sep)[-2:])] * text.count(what))
        self.assertEqual({k: sorted(v) for k, v in found.items()}, {
            "INSERT INTO outbox": ["loop/post.py"], "INSERT INTO dossier": ["loop/post.py"] * 2,
            'step_git(repo, "worktree", "add"': ["step/start.py", "step/trial.py"]})

    def test_signatures(self):
        params = inspect.signature(post.dossier_add).parameters
        for name, default in (("payload", None), ("once", False)):
            self.assertEqual((params[name].kind, params[name].default), (inspect.Parameter.KEYWORD_ONLY, default))
        flow_params = inspect.signature(inputs.dossier_add).parameters
        self.assertEqual(list(flow_params), ["c", "lid", "section", "author", "text", "unit"])
        self.assertTrue(all(p.kind == inspect.Parameter.POSITIONAL_OR_KEYWORD and p.default is inspect.Parameter.empty
                            for p in flow_params.values()))
        self.assertEqual(str(inspect.signature(verify.trial)), "(repo, lid, sha, name='')")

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


class Issue72ParentCheckout(harness.Steps):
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
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.tick()
        self.wait_rc(1, 2)
        self.assertEqual(self.calls("claude")[0]["cwd"], at[1])

    def test_loop_cwd_still_falls_back_to_the_repo(self):
        self.env.pop("ORK_TEST_PARENT_CWD")
        self.start(1)
        p = orkfork.run([harness.SCRIPTS, "1"], self.env, code=LOOP_CWD)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.strip(), self.repo)


if __name__ == "__main__":
    unittest.main()
