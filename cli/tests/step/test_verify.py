#!/usr/bin/env python3
"""Tests for cli/orkloop/step/verify.py.
Run: python3 -I cli/tests/step/test_verify.py -v"""
import contextlib
import itertools
import json
import os
import random
import shlex
import sqlite3
import string
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import create, states
from orkloop.forge import pull
from orkloop.loop import store
from orkloop.round import launch
from orkloop.state import config, core
from orkloop.step import mutation, proofrun, redphase, trial as trial_mod, verify as verify_mod


NAME = "test (3.14)"
RERUN = "if they fail again, the loop reads their log."


class Setting(unittest.TestCase):
    def test_the_values(self):
        self.assertEqual(config.LOOP_KEYS["loop.trial_suite"][0], "always")
        for value in ("always", "moved", "ci"):
            config.check_value("loop.trial_suite", value)
        rng = random.Random(344)
        made = ["".join(rng.choices(string.printable, k=rng.randrange(9))) for _ in range(300)]
        for value in ["", "often", "CI", "ci ", " ci", "ci\n", "moved,ci", *made]:
            if value in ("always", "moved", "ci"):
                continue
            with self.subTest(value=value), self.assertRaises(core.Usage) as e:
                config.check_value("loop.trial_suite", value)
            for part in ("loop.trial_suite must be", "always", "moved", "ci"):
                self.assertIn(part, str(e.exception))

    def test_the_help(self):
        text = config.LOOP_KEYS["loop.trial_suite"][3]
        for part in ("always", "moved", "ci does", "verify", "loop.ci.expect", "whole suite"):
            self.assertIn(part, text)


class Issue344SuiteInCi(harness.Land):
    prompts = harness.Flow.prompts
    rounds = harness.Flow.rounds
    push_other = harness.SyncBase.push_other

    def begin(self, red_on_first=False, mode="ci", checks=harness.PENDING, **knobs):
        """L1 at its start with an ACCEPT and a SUITE that leave a trace; with red_on_first the SUITE fails on the
        first green round's content."""
        self.traced = os.path.join(self.d, "trace")
        name = shlex.quote(self.traced)
        self.gh(checks=checks, **knobs)
        self.started(f"loop.trial_suite={mode}", f"loop.ci.expect={NAME}")
        self.accept = f"test -f src/x.py && echo accept >> {name}"
        suite = f"echo suite >> {name}" + (" && ! grep -q 'x = 1' src/x.py" if red_on_first else "")
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", self.accept)
        self.sql("UPDATE jobs SET suite=? WHERE id='j'", suite)
        self.take_suite()
        review = harness.review("pass", coverage=[{"criterion": "K1", "manual": "m"}])
        self.scenario("contract", [{"out": harness.result({"status": "done", "criteria": [harness.K1], "deps": []})}])
        self.scenario("green", [harness.green(1), harness.green(2)])
        self.scenario("review", [review] * 2)
        self.scenario("acceptance", [{"out": harness.result(harness.MET)}] * 2)
        self.scenario("distill", [{"hang": True}])

    def go(self, seconds=300):
        """Advance and drive until the loop waits, is parked or distills."""
        if seconds:
            self.advance(seconds)
        self.tick()
        for _ in range(60):
            open_ = self.sql("SELECT seq, role FROM loop_units WHERE loop=1 AND outcome IS NULL")
            if not open_ or open_[0][1] == "distill":
                return
            self.wait_rc(1, open_[0][0])
            self.tick()
        self.fail("the loop did not settle")

    def ci(self, checks):
        """The PR has these checks, and GitHub knows run 77 for the attempt's head."""
        [(head, branch)] = self.sql("SELECT head, branch FROM attempts")
        prs = self.prs()
        for pr in prs.values():
            pr["checks"] = checks
        self.gh(checks=checks, prs=prs, runs=[{"id": 77, "sha": head, "branch": branch, "event": "pull_request"}])

    def outs(self, role):
        return [json.loads(harness.read_file(os.path.join(self.udir(1, seq), "out.json"))) for (seq,) in
                self.sql("SELECT seq FROM loop_units WHERE role=? AND outcome='ok' ORDER BY seq", role)]

    def trace(self):
        return (harness.read_file(self.traced) or "").split()

    def comments(self):
        return self.prs()["1"].get("comments", [])

    def ran_roles(self, *roles):
        return [u[2] for u in self.units() if u[2] in roles]

    def waiting_on_pr(self):
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def assert_merged(self):
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(json.loads(harness.read_file(self.gh_state))["n"], 1)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        [(head,)] = self.sql("SELECT head FROM attempts")
        self.assertEqual(self.prs()["1"]["headRefOid"], head)
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "rev-parse", "main^2"), head)
        self.assertEqual(self.events("parked"), [])

    def test_a_green_checks_and_no_suite_anywhere(self):
        self.begin()
        self.go(0)
        self.waiting_on_pr()
        self.ci(harness.GREEN)
        self.go()
        self.assert_merged()
        self.assertNotIn("suite", self.trace())
        self.assertIn("accept", self.trace())
        [verify] = self.outs("verify")
        self.assertEqual(verify["event"], "verify-pass")
        self.assertIn("ACCEPT passed", verify["detail"])
        self.assertNotIn("SUITE", verify["detail"])

    def red_twice(self):
        """To the second red CI: the one rerun happened and the loop went on."""
        self.go(0)
        self.waiting_on_pr()
        self.go()
        self.waiting_on_pr()
        self.assertEqual(json.loads(harness.read_file(self.gh_state))["reruns"], [["77", True]])
        self.assertEqual(len(self.events("ci-rerun")), 1)
        [comment] = self.comments()
        self.assertTrue(comment.endswith(RERUN), comment)
        self.go()
        [red] = [v for v in self.outs("land") if v["event"] == "land-suite-red"]
        self.assertIn("red again after one rerun", red["detail"])
        steps = [u[2] for u in self.units()]
        at = steps.index("sync")
        self.assertEqual((steps[at - 1], steps[at + 1]), ("land", "verify"))

    def test_b_red_checks_and_a_red_suite_are_repaired_on_the_same_pr(self):
        self.begin(red_on_first=True, checks=harness.RED, after_rerun=harness.RED_AGAIN)
        self.red_twice()
        verdicts = self.outs("verify")
        self.assertEqual([v["event"] for v in verdicts], ["verify-pass", "verify-fail", "verify-pass"])
        self.assertIn("SUITE failed", verdicts[1]["detail"])
        self.assertIn("ACCEPT and SUITE passed", verdicts[2]["detail"])
        self.assertIn("SUITE failed", self.prompts("green")[1])
        self.assertEqual((len(self.prompts("review")), len(self.prompts("acceptance"))), (2, 2))
        self.waiting_on_pr()
        self.ci(harness.GREEN)
        self.go()
        self.assert_merged()
        self.assertEqual(self.trace().count("suite"), 2)

    def test_c_a_suite_that_passes_here_parks_failed_ci_after_one_more_review(self):
        self.begin(checks=harness.RED, after_rerun=harness.RED_AGAIN)
        self.red_twice()
        verdicts = self.outs("verify")
        self.assertEqual([v["event"] for v in verdicts], ["verify-pass", "verify-pass"])
        self.assertIn("ACCEPT and SUITE passed", verdicts[1]["detail"])
        self.go()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.outs("land")[-1]["event"], "land-ci-failed")
        self.assertEqual(len(self.prompts("review")), 2)
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.assertEqual(self.trace().count("suite"), 1)

    def test_d_a_moved_base_brings_one_trial_with_the_suite(self):
        self.begin()
        self.go(0)
        self.waiting_on_pr()
        self.assertNotIn("suite", self.trace())
        before = len(self.units())
        base = self.push_other("other.txt", "o\n")
        self.go()
        self.assertEqual(self.trace().count("suite"), 1)
        self.assertIn(("trial", "ok"), [u[2:] for u in self.units()[before:]])
        self.assertNotIn("verify", [u[2] for u in self.units()[before:]])
        self.assertEqual(json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])["base"], base)
        self.ci(harness.GREEN)
        self.go()
        self.assert_merged()
        self.assertEqual(self.trace().count("suite"), 1)
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "rev-parse", "main^1"), base)

    def test_e_moved_and_each_condition_of_suite_waits(self):
        self.begin(mode="moved", checks=harness.RED, after_rerun=harness.RED_AGAIN)
        self.go(0)
        [verify] = self.outs("verify")
        self.assertIn("ACCEPT and SUITE passed", verify["detail"])
        self.assertEqual(self.trace().count("suite"), 1)
        self.go()
        [comment] = self.comments()
        self.assertTrue(comment.endswith(RERUN), comment)
        self.go()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.ran_roles("sync"), [])
        self.each_condition()

    def each_condition(self):
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        loop = c.execute("SELECT * FROM loops").fetchone()
        full = {**store.loop_cfg(c, loop), "loop.trial_suite": "ci", "loop.ci.expect": NAME,
                "loop.suite_junit_cmd": "unset"}
        keys = {"loop.trial_suite": ("ci", "always", "moved", None), "loop.ci.expect": (NAME, "unset", ";", None),
                "loop.suite_junit_cmd": ("unset", "", "run {junit}")}
        holds = {"loop.trial_suite": ("ci",), "loop.ci.expect": (NAME,), "loop.suite_junit_cmd": ("unset", "")}
        for how, accept, sync in itertools.product(("pr", "local", "gitea"), ("true", "", "  ", None),
                                                   (None, 1, 2)):
            self.sql("UPDATE jobs SET landing=? WHERE id='j'", how)
            self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", accept)
            self.sql("DELETE FROM loop_units WHERE role='sync'")
            if sync:
                self.sql("INSERT INTO loop_units(loop, seq, kind, role, outcome) VALUES(?, 999, 'step', 'sync', 'ok')",
                         sync)
            for picked in itertools.product(*keys.values()):
                cfg = {**full, **dict(zip(keys, picked))}
                cfg = {k: v for k, v in cfg.items() if v is not None}
                want = how == "pr" and accept == "true" and sync != 1 and all(
                    v in holds[k] for k, v in zip(keys, picked))
                with self.subTest(how=how, accept=accept, sync=sync, picked=picked):
                    self.assertIs(proofrun.suite_waits(c, loop, cfg), want)
        self.sql("DELETE FROM loop_units WHERE role='sync'")
        self.sql("UPDATE jobs SET landing='pr' WHERE id='j'")
        self.sql("UPDATE tasks SET accept='true' WHERE job='j' AND n=1")
        self.commands_of_verify(c, loop, full)

    def commands_of_verify(self, c, loop, full):
        suite = full["job.suite"]
        old = {k: v for k, v in full.items() if k != "loop.trial_suite"}
        self.assertEqual(self.suite_accept(c, loop, full), ([], ["ACCEPT"], ["true"]))
        both = ([], ["ACCEPT", "SUITE"], ["true", suite])
        for cfg in (old, {**full, "loop.trial_suite": "moved"}, {**full, "loop.ci.expect": "unset"}):
            self.assertEqual(self.suite_accept(c, loop, cfg), both)
        problems, ran, commands = self.suite_accept(c, loop, full, rc=3)
        self.assertEqual((ran, commands, len(problems)), (["ACCEPT"], ["true"], 1))
        self.assertTrue(problems[0].startswith("ACCEPT failed (exit 3)"), problems)
        self.sql("UPDATE jobs SET landing='local' WHERE id='j'")
        self.assertEqual(self.suite_accept(c, loop, full), both)
        self.sql("UPDATE jobs SET landing='pr' WHERE id='j'")
        self.sql("UPDATE tasks SET accept='' WHERE job='j' AND n=1")
        self.assertEqual(self.suite_accept(c, loop, full, accept=""), ([], ["SUITE"], [suite]))

    def suite_accept(self, c, loop, cfg, accept="true", rc=0):
        """flow._suite_accept without a sandbox: its problems, the names it ran and their commands."""
        ran, commands = [], []

        def step_cmd(ctx, role, tree, cmd):
            commands.append(cmd)
            return 1, rc
        with mock.patch.object(verify_mod, "trial", lambda *a: contextlib.nullcontext(self.d)), \
                mock.patch.object(redphase, "setup_trial", lambda *a: None), \
                mock.patch.object(mutation, "env_hash", lambda tree: ""), \
                mock.patch.object(redphase, "step_cmd", step_cmd):
            problems = verify_mod._suite_accept(c, {"loop": loop, "cfg": cfg, "unit": {"dir": self.d}}, self.repo, "head",
                                          accept, ran)
        return problems, ran, commands

    def test_f_red_checks_right_after_a_trial_with_the_suite(self):
        self.begin(checks=harness.RED, after_rerun=harness.RED_AGAIN, refuse_runs="HTTP 500")
        self.go(0)
        self.waiting_on_pr()
        self.assertEqual(self.trace().count("suite"), 1)
        self.assertEqual(self.ran_roles("land", "trial"), ["land", "trial", "land"])
        [comment] = self.comments()
        self.assertTrue(comment.endswith(RERUN), comment)

    def test_g_the_light_trial_applies_as_with_moved(self):
        git = lambda *a: harness.run("git", "-C", self.repo, *a)
        base = git("rev-parse", "HEAD")
        git("checkout", "-q", "-b", "work")
        git("commit", "-q", "--allow-empty", "-m", "work")
        head = git("rev-parse", "HEAD")

        def can(answer=(0, "[]"), cfg=None, job=None, at=None):
            with mock.patch.object(pull, "gh", lambda *a, **k: answer):
                return trial_mod._ci_can_prove(
                    {"cfg": {"loop.trial_suite": "ci", "loop.ci.expect": "CI", **(cfg or {})}},
                    {"repo": self.repo, "landing": "pr", **(job or {})},
                    {"state": "approved", "head": head, "branch": "work", "pr": None, **(at or {})}, base)
        self.assertIs(can(), True)
        for kw in ({"cfg": {"loop.trial_suite": "always"}}, {"cfg": {"loop.ci.expect": "unset"}},
                   {"job": {"landing": "local"}}, {"job": {"landing": "gitea"}}, {"at": {"state": "pr_open"}},
                   {"answer": (0, '[{"databaseId": 3}]')}, {"answer": (1, "HTTP 500")}):
            with self.subTest(kw):
                self.assertIs(can(**kw), False)
        git("push", "-q", "origin", "work")
        self.assertIs(can(), False)
        os.makedirs(os.path.join(self.repo, ".github"))
        with open(os.path.join(self.repo, ".github", "x"), "w") as f:
            f.write("x\n")
        git("add", "-A")
        git("commit", "-qm", "ci")
        head = git("rev-parse", "HEAD")
        self.assertIs(can(), False)


class HappyPath(harness.Flow):
    def test_tdd_off_reaches_land(self):
        aid, wt, base = self.started()[:3]
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [harness.review("pass", harness.finding("N1", blocks=False))])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.roles(), ["start", "contract", "collect", "green", "commit", "verify", "review",
                                        "collect", "proofs", "acceptance", "collect", "land", "trial", "land",
                                        "distill", "collect"])
        self.assertTrue(all(u[3] == "ok" for u in self.units()), self.units())
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        head = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(self.sql("SELECT verified_head FROM loops"), [(head,)])
        self.assertEqual(self.sql("SELECT state, head FROM attempts"), [("merged", head)])
        self.assertEqual(harness.run("git", "-C", self.repo, "rev-parse", "main^2"), head)
        self.assertEqual(self.sql("SELECT kind FROM events WHERE ref=? AND kind IN ('verified', 'approved') "
                                  "ORDER BY rowid", aid), [("verified",), ("approved",)])
        self.assertEqual(self.sql("SELECT role, round, head FROM dispatches ORDER BY id"),
                         [("implement", None, head), ("review", 1, head)])
        self.assertEqual(self.sql("SELECT round, verdict, blockers, followups, dismissed, thread, head FROM reviews"),
                         [(1, "pass", 0, 1, 0, "L1 u7", head)])
        self.assertEqual(self.sql("SELECT kind, source, text FROM notes"),
                         [("followup", "L1", "text of N1 (L1 u7 review N1)")])
        sessions = {c["role"]: c["session"] for c in self.calls("claude")}
        self.assertEqual(len(set(sessions.values())), 5)
        [(ctext, cunit)] = self.sql("SELECT text, unit FROM dossier WHERE section='Contract'")
        self.assertIn("K1 [cmd] x is set", ctext)
        self.assertEqual(json.loads(self.sql("SELECT payload FROM outbox WHERE kind='render'")[0][0]), {"loop": 1})
        [rp] = self.prompts("review")
        self.assertIn("+x = 1", rp)
        [ap] = self.prompts("acceptance")
        self.assertIn("K1 $ cat src/x.py\nx = 1\nexit: 0", ap)
        self.assertIn("- src/x.py", ap)
        self.assertNotIn("## BRIEF", ap)
        self.assertNotIn("text of N1", ap)
        proofs = [b for b in self.calls("bwrap") if b["command"][-1] == "cat src/x.py"]
        trial = os.path.join(self.state_dir, "trial", "L1")
        self.assertEqual(len(proofs), 1)
        self.assertIn(["--ro-bind", trial, trial], proofs[0]["options"])
        self.assertFalse(os.path.exists(trial))
        self.assertEqual([n["reason"] for n in self.notifies()], ["landed"])

    def test_acceptance_off_goes_to_land(self):
        self.started("loop.acceptance=off")
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [harness.review("pass")])
        self.scenario("distill", [{"hang": True}])
        self.drive(13)
        self.assertNotIn("acceptance", self.roles())
        self.assertEqual(self.roles()[-5:], ["proofs", "land", "trial", "land", "distill"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])


class Verify(harness.Flow):
    def test_commit_not_made_by_ork_fails(self):
        wt = self.started()[1]
        sneak = "git add -A && git -c user.name=x -c user.email=x@x commit -qm sneaky && echo y > src/y.py"
        self.scenario("green", [dict(harness.green(1), sh=sneak), {"hang": True}])
        self.drive(7)
        sneaky = harness.run("git", "-C", wt, "rev-parse", "HEAD^")
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase FROM loops"), [(1, "green")])
        self.assertIn(f"not made by ork (L8): {sneaky}", self.rounds()[0])
        self.assertIn(sneaky, self.prompts("green")[1])

    def test_protected_and_test_files_fail(self):
        self.started()
        self.sql("UPDATE tasks SET brief_text=? WHERE job='j' AND n=1", "EDIT: src/x.py\nCREATE: none\n")
        self.scenario("green", [{"write": {"src/x.py": "x\n", "tests/test_x.py": "t\n", "pyproject.toml": "p\n",
                                           "src/x.pth": "p\n", "AGENTS.md": "a\n", ".github/ü.yml": "y\n",
                                           ".github/a\nb.yml": "y\n", "tests/ü/test_y.py": "t\n"},
                                 "out": harness.result({"status": "done", "summary": "s", "disputes": []})},
                                {"hang": True}])
        self.drive(7)
        [r] = self.rounds()
        self.assertIn("(T5): .github/a\nb.yml, .github/ü.yml, AGENTS.md, pyproject.toml, src/x.pth, tests/test_x.py, "
                      "tests/ü/test_y.py\n", r)
        self.assertNotIn("src/x.py,", r)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])

    def test_tdd_off_allows_brief_listed_test_files(self):
        self.started()
        self.sql("UPDATE tasks SET brief_text=? WHERE job='j' AND n=1",
                 "EDIT: src/x.py, tests/test_x.py, pyproject.toml\nCREATE: none\n")
        self.scenario("green", [dict(harness.green(1), write={"src/x.py": "x\n", "tests/test_x.py": "t\n",
                                                       "pyproject.toml": "p\n"}), {"hang": True}])
        self.drive(7)
        [r] = self.rounds()
        self.assertIn("(T5): pyproject.toml", r)
        self.assertNotIn("tests/test_x.py", r)
        self.assertIn("TDD IS OFF in this loop", self.prompts("green")[0])

    def test_scope_from_the_brief(self):
        self.started()
        self.sql("UPDATE tasks SET brief_text=? WHERE job='j' AND n=1", "EDIT: src/x.py\nCREATE: none\n")
        self.scenario("green", [dict(harness.green(1), write={"src/x.py": "x\n", "a.txt": "b\n"}), {"hang": True}])
        self.sql("UPDATE attempts SET branch='ork/other'")
        self.drive(7)
        self.assertIn("files outside EDIT/CREATE: a.txt", self.rounds()[0])
        self.assertIn("worktree is not on ork/other", self.rounds()[0], "the loop does not ask attempt/verify.tree_problems")

    def test_visible_report_against_baseline(self):
        suite = (f"if [ -e src/x.py ] && grep -q drop src/x.py; then printf '<testsuite><testcase classname=\"t\" "
                 f"name=\"a\"/></testsuite>' > {{junit}}; else {harness.JUNIT}; fi")
        self.started("loop.tdd=off", f"loop.suite_junit_cmd={suite}")
        self.assertEqual(self.sql("SELECT count FROM baseline"), [(3,)])
        self.scenario("green", [dict(harness.green(1), write={"src/x.py": "drop\n"}), harness.green(2), {"hang": True}])
        bad = [{"criterion": "K1", "test_id": "t.zzz"}, {"criterion": "K2", "manual": "m"}]
        self.scenario("review", [harness.review("pass", coverage=bad),
                                 harness.review("pass", coverage=[{"criterion": "K1", "test_id": "t.a"},
                                                          {"criterion": "K2", "manual": "m"}])])
        self.scenario("acceptance", [{"hang": True}])
        self.drive(15)
        r = self.rounds()[0]
        self.assertIn("2 expected test id(s) missing from the report: t.b, t.c", r)
        self.assertIn("collects 1 tests, fewer than the baseline's 3", r)
        self.assertIn("## VISIBLE TEST RESULTS\n- t.a: passed\n\n", self.prompts("green")[1])
        units = self.units()
        self.assertEqual([(u[2], u[3]) for u in units if u[1] == "round"][-3:],
                         [("review", "invalid"), ("review", "ok"), ("acceptance", None)])
        self.assertIn("t.zzz", self.sql("SELECT error FROM loop_units WHERE role='review' AND outcome='invalid'")[0][0])


class VerifyNoJunit(harness.Flow):
    """#88: with loop.suite_junit_cmd unset, verify runs the task's ACCEPT and the job's SUITE in the step sandbox
    on a trial worktree at head."""

    def commands(self):
        return [b for b in self.calls("bwrap") if b["command"][-1] in (self.accept, self.suite)]

    def test_suite_and_accept_pass(self):
        self.accept, self.suite = "grep -q 'x = 1' src/x.py", "test -f src/x.py && echo suite-ok"
        self.started()
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", self.accept)
        self.sql("UPDATE jobs SET suite=? WHERE id='j'", self.suite)
        self.take_suite()
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "review"])
        self.assertEqual(self.rounds(), [])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("verified",)])
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-pass%'")
        self.assertIn("ACCEPT and SUITE passed", detail)
        self.assertNotIn("test(s) passed", detail)
        ran = self.commands()
        self.assertEqual([b["command"][-1] for b in ran], [self.accept, self.suite])
        trial = os.path.join(self.state_dir, "trial", "L1")
        for b in ran:
            self.assertIn("--unshare-net", [o[0] for o in b["options"]])
            self.assertIn(["--ro-bind", trial, trial], b["options"])
        self.assertFalse(os.path.exists(trial))

    def test_failing_accept_and_suite_block_the_round(self):
        self.accept, self.suite = "grep -q 'x = 2' src/x.py", "echo suite-broke; exit 3"
        self.started()
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", self.accept)
        self.sql("UPDATE jobs SET suite=? WHERE id='j'", self.suite)
        self.take_suite()
        self.scenario("green", [harness.green(1), {"hang": True}])
        self.drive(7)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase, verified_head FROM loops"), [(1, "green", None)])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        [r] = self.rounds()
        self.assertIn(f"- ACCEPT failed (exit 1):\n$ {self.accept}\n", r)
        self.assertIn(f"- SUITE failed (exit 3):\n$ {self.suite}\nsuite-broke", r)
        self.assertIn("SUITE failed (exit 3)", self.prompts("green")[1])
        self.assertEqual(len(self.commands()), 2)

    def test_only_what_is_set_runs_and_is_named(self):
        self.accept, self.suite = "", "test -f src/x.py"
        self.started()
        self.sql("UPDATE tasks SET accept='' WHERE job='j' AND n=1")
        self.sql("UPDATE jobs SET suite=? WHERE id='j'", self.suite)
        self.take_suite()
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-pass%'")
        self.assertIn("; SUITE passed", detail)
        self.assertNotIn("ACCEPT", detail)
        self.assertEqual([b["command"][-1] for b in self.commands()], [self.suite])


SETUP255 = "mkdir -p .venv && echo ok > .venv/ready"
CASE255 = "<testsuite><testcase classname=\"t\" name=\"a\"%s</testsuite>"
SUITE255 = ("test -f .venv/ready || exit 1; if grep -qs 'x = 1' src/x.py; then printf '%s' > {junit}; "
            "else printf '%s' > {junit}; fi" % (CASE255 % "><failure/></testcase>", CASE255 % "/>"))


class Issue255BaselineSetup(harness.Flow):
    """#255: the start step runs SETUP in its baseline trial; a SETUP failure there fails the step."""

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as f:
            f.write(".venv/\n")
        self.ork("plan-set", "j", "--setup", SETUP255)

    def test_baseline_runs_setup_and_verify_fails_a_new_failure(self):
        self.started("loop.tdd=off", f"loop.suite_junit_cmd={SUITE255}")
        self.assertEqual(self.sql("SELECT test_ids, failing, count FROM baseline"), [('["t.a"]', "[]", 1)])
        setup = [b for b in self.calls("bwrap") if b["command"][-1] == SETUP255][0]
        self.assertEqual(setup["chdir"], os.path.join(self.state_dir, "trial", "L1"))
        self.assertTrue(os.path.isdir(os.path.join(self.udir(1, 1), "c1")))
        self.assertTrue(os.path.isdir(os.path.join(self.udir(1, 1), "c2")))
        self.scenario("green", [harness.green(1), {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-%'")
        self.assertIn("verify-fail", detail)
        self.assertNotIn("verify-pass", detail)
        self.assertIn("1 test(s) not passed: t.a failed", self.rounds()[0])
        self.assertEqual(self.sql("SELECT verified_head FROM loops"), [(None,)])

    def test_setup_failing_on_the_base_fails_the_start_step(self):
        self.preflight()
        self.sql("UPDATE jobs SET setup=? WHERE id='j'", "exit 7")
        self.ork("plan-set", "j", "--loop", "loop.tdd=off")
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd={SUITE255}")
        self.start(1, "start")
        self.tick()
        self.step(1, 1)
        self.step(1, 2)
        self.assertEqual(self.units(), [(1, "step", "start", "failed"), (2, "step", "start", "failed")])
        self.assertEqual(self.loop_row()[:3], ("start", "parked", "failed-twice"))
        errors = self.sql("SELECT error FROM loop_units WHERE role='start' ORDER BY seq")
        self.assertEqual(len(errors), 2)
        for (error,) in errors:
            self.assertIn("SETUP failed in the trial worktree (exit 7) before the baseline", error)
        self.assertEqual(self.sql("SELECT count(*) FROM baseline"), [(0,)])
        self.assertFalse(os.path.exists(os.path.join(self.udir(1, 1), "c2")))
        self.assertEqual(os.listdir(os.path.join(self.state_dir, "trial")), [])


CASE321 = "<testcase classname=\"t\" name=\"%s\"%s"
PASS321, FAIL321, SKIP321 = "/>", "><failure/></testcase>", "><skipped/></testcase>"


class Issue321NoBaseline(harness.Flow):
    """#321: without a baseline row, verify fails on failed or errored visible tests."""

    def run_verify(self, **after):
        cases = "".join(CASE321 % (name, end) for name, end in after.items())
        suite = (f"if grep -qs 'x = 1' src/x.py; then printf '<testsuite>{cases}</testsuite>' > {{junit}}; "
                 "else exit 4; fi")
        self.started("loop.tdd=off", f"loop.suite_junit_cmd={suite}")
        self.assertEqual(self.sql("SELECT count(*) FROM baseline"), [(0,)])
        self.scenario("green", [harness.green(1), {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-%'")
        return detail

    def test_failed_and_errored_tests_fail_verify(self):
        detail = self.run_verify(a=PASS321, b=FAIL321, c="><error/></testcase>", s=SKIP321)
        text = "2 test(s) not passed (no baseline, so none is excused): t.b failed, t.c error"
        self.assertIn("verify-fail", detail)
        self.assertIn(text, detail)
        self.assertNotIn("t.s", detail)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase, verified_head FROM loops"), [(1, "green", None)])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        self.assertIn(text, self.rounds()[0])
        self.assertIn(text, self.prompts("green")[1])

    def test_passed_and_skipped_tests_pass_verify(self):
        detail = self.run_verify(a=PASS321, s=SKIP321)
        self.assertIn("verify-pass", detail)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "review"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("verified",)])
        self.assertEqual(self.rounds(), [])

    def test_red_tests_must_be_present_and_pass(self):
        visible = {"t.a": "passed", "t.s": "skipped", "t.n": "skipped"}
        self.assertEqual(verify_mod.visible_problems(visible, None), [])
        self.assertEqual(verify_mod.visible_problems(visible, None, ["t.a"]), [])
        want = ["1 expected test id(s) missing from the report: t.gone",
                "1 test(s) not passed (no baseline, so none is excused): t.n skipped"]
        self.assertEqual(verify_mod.visible_problems(visible, None, ["t.n", "t.gone"]), want)
        self.assertEqual(verify_mod.no_baseline_problems(visible, ["t.n", "t.gone"]), want)


class Issue361LoopVerify(harness.Flow):
    def test_a_failed_verify_step_makes_the_attempt_live_until_it_passes_again(self):
        aid, wt = self.started("loop.tdd=off")[:2]
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", "! grep -q 'x = 2' src/x.py")
        self.scenario("green", [harness.green(i) for i in range(1, 4)])
        self.scenario("review", [harness.review("pass")] * 2)
        k1, k2 = harness.FLOW_MET["per_criterion"]
        notmet = dict(harness.FLOW_MET, per_criterion=[dict(k1, result="not met"), k2], request_met="not met",
                      evidence="no")
        self.scenario("acceptance", [{"out": harness.result(notmet)}, {"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive(15)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        failed = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        passed = harness.run("git", "-C", wt, "rev-parse", "HEAD^")
        self.assertEqual(self.sql("SELECT state, head, note FROM attempts"),
                         [("live", failed, f"verify failed at {failed[:12]}")])
        self.assertEqual(self.sql("SELECT verified_head FROM loops"), [(passed,)])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        [(head,)] = self.sql("SELECT verified_head FROM loops")
        self.assertNotIn(head, (passed, failed))
        self.assertEqual(self.sql("SELECT state, head FROM attempts WHERE id=?", aid), [("merged", head)])
        self.assertEqual(harness.run("git", "-C", self.repo, "rev-parse", "main^2"), head)

    def test_unverify_moves_only_a_passed_attempt(self):
        aid = self.started()[0]
        events = "SELECT COUNT(*) FROM events WHERE ref=?"
        for state in create.FLOW:
            with self.subTest(state=state):
                self.sql("UPDATE attempts SET state=? WHERE id=?", state, aid)
                [(before,)] = self.sql(events, aid)
                with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
                    c.row_factory = sqlite3.Row
                    self.assertIsNone(states.unverify(c, aid, "0" * 40))
                    c.commit()
                taken_back = state in ("verified", "approved", "pr_open")
                self.assertEqual(self.sql("SELECT state FROM attempts"), [("live" if taken_back else state,)])
                self.assertEqual(self.sql(events, aid) == [(before,)], not taken_back)

    def test_flow_allows_the_way_back_to_live(self):
        for state in ("approved", "review_block", "kept", "failed", "superseded", "discarded", "verified", "live"):
            self.assertIn(state, create.FLOW["verified"])
        for state in ("approved", "pr_open"):
            self.assertIn("live", create.FLOW[state])


class Issue526SameFindings(harness.Flow):
    """#526: a green round that got the findings of a verify and changed nothing is not followed by another one."""

    def begin(self, words, *settings):
        """L1 with an ACCEPT whose k-th run prints the k-th of words as an error and its run number, and passes for ok;
        green rounds that all write the same."""
        runs, plan = os.path.join(self.d, "runs"), os.path.join(self.d, "words")
        with open(plan, "w") as f:
            f.write("".join(f"{word}\n" for word in words))
        self.accept = (f'echo run >> {runs}; n=$(wc -l < {runs}); w=$(sed -n "$n"p {plan}); '
                       'echo "error: $w in $n s"; test $w = ok')
        self.started(*settings)
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", self.accept)
        self.scenario("green", [harness.green(1)] * 6)
        self.scenario("review", [{"hang": True}])

    def test_the_loop_verifies_again_and_parks_with_the_finding(self):
        self.begin(["a", "a", "a", "a", "ok"], "loop.escalate_model=sonnet")
        self.drive()
        self.assertEqual(self.roles()[3:], ["green", "commit", "verify"] * 2 + ["verify"])
        self.assertEqual(self.loop_row()[:3], ("verify", "parked", "max-rounds"))
        [note] = self.notifies()
        self.assertIn("parked in verify: max-rounds: ACCEPT failed (exit 1)", note["text"])
        self.ork("loop", "resume", "L1", "--phase", "verify", "--add-rounds", "2")
        self.drive(13)
        self.assertEqual(self.roles()[10:], ["verify", "green", "commit"])
        self.drive(15)
        self.assertEqual(self.roles()[13:], ["verify", "review"])

    def test_a_note_another_failure_a_new_head_a_changed_task_or_setting_gets_a_green_round(self):
        self.begin(["a", "a", "b", "b", "b", "b", "b", "ok"], "loop.max_rounds=9", "loop.max_total_rounds=30")
        self.scenario("green", [harness.green(1)] * 3 + [harness.green(2)] * 4)
        self.drive(8)
        self.ork("loop", "say", "L1", "look at src/x.py")
        self.drive(17)
        self.assertEqual(self.roles()[3:], ["green", "commit", "verify"] * 4 + ["green", "commit"])
        self.assertIn("look at src/x.py", self.prompts("green")[2])
        self.ork("task-add", "j", "1", "--title", "changed", "--accept", self.accept)
        self.drive(20)
        self.assertEqual(self.roles()[17:], ["verify", "green", "commit"])
        self.ork("loop", "resume", "L1", "--set", "loop.step_timeout_min=50")
        self.drive(24)
        self.assertEqual(self.roles()[20:], ["verify", "green", "commit", "verify"])
        self.drive(26)
        self.assertEqual(self.roles()[24:], ["verify", "review"])
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(7,)])

    def test_a_ruling_of_the_judge_gets_a_green_round(self):
        self.begin(["ok", "a", "a"], "loop.max_rounds=5")
        disputed = harness.green(2, disputes=[{"finding_id": "F1", "evidence": "it is fine"}])
        self.scenario("green", [harness.green(1), harness.green(2), disputed, {"hang": True}])
        self.scenario("review", [harness.review("block", harness.finding("F1"))])
        self.scenario("judge", [{"out": harness.result({"status": "done", "rulings": [
            {"finding_id": "F1", "ruling": "overruled", "reason": "fine"}]})}])
        self.drive(18)
        roles = self.roles()
        self.assertEqual(roles[roles.index("judge") - 3:],
                         ["verify", "green", "commit", "judge", "collect", "verify", "green"])


class Issue536StrongerModel(harness.Flow):
    """#536: the repeated verify of #526 does not take the place of the green round on loop.escalate_model."""
    begin = Issue526SameFindings.begin

    def models(self):
        """The model of each green round and "verify" for each verify step, in order."""
        return [model if role == "green" else role for role, model in self.sql(
            "SELECT role, model FROM loop_units WHERE role IN ('green', 'verify') ORDER BY seq")]

    def test_the_last_round_of_the_default_limits_is_the_stronger_one(self):
        self.begin(["a"] * 9)
        self.drive()
        self.assertEqual(self.models(), ["sonnet", "verify"] * 2 + ["opus", "verify"])
        self.assertEqual(self.loop_row()[:3], ("verify", "parked", "max-rounds"))

    def test_verify_is_repeated_before_and_after_the_stronger_round(self):
        self.begin(["a"] * 9, "loop.max_rounds=5", "loop.escalate_after=3")
        self.drive()
        self.assertEqual(self.models(), ["sonnet", "verify"] * 2 + ["verify", "opus", "verify", "verify"])
        self.assertEqual(self.loop_row()[:3], ("verify", "parked", "max-rounds"))

    def test_the_model_of_a_green_round(self):
        for after, stronger, want in ((2, "opus", "ssoo"), (0, "opus", "oooo"), (2, "sonnet", "ssss"), (2, "", "ssss"),
                                      (2, "unset", "ssss")):
            cfg = {"loop.green.model": "sonnet", "loop.escalate_after": str(after), "loop.escalate_model": stronger}
            with self.subTest(after=after, stronger=stronger):
                self.assertEqual("".join(launch.green_model(cfg, n)[0] for n in range(4)), want)


if __name__ == "__main__":
    unittest.main()
