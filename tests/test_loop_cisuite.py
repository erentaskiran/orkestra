#!/usr/bin/env python3
"""Tests for loop.trial_suite=ci (#344): verify leaves the suite to the PR's checks, and checks that stay red after the
one rerun lead to a sync and a verify that runs the suite. Run: python3 -I tests/test_loop_cisuite.py -v"""
import contextlib, itertools, json, os, random, shlex, sqlite3, string, subprocess, sys, unittest
from unittest import mock
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_loop_flow as loopflow
import test_loop_land as land
from test_loop import read_file, result, run

sys.path.insert(0, land.SCRIPTS)
from orkloop import config, core, flow, landing

NAME = "test (3.14)"
K1 = {"id": "K1", "text": "x is set", "proof": "manual", "how": "read src/x.py", "generatable": False}
MET = {"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"}], "request_met": "met",
       "evidence": "all met"}
RERUN_SYNC = "if they fail again, the loop runs the suite itself."
RERUN_PARK = "if they fail again, the loop parks failed-ci."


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


class Issue344SuiteInCi(land.Land):
    prompts = loopflow.Flow.prompts
    rounds = loopflow.Flow.rounds
    push_other = land.SyncBase.push_other

    def begin(self, red_on_first=False, mode="ci", checks=land.PENDING, **knobs):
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
        review = loopflow.review("pass", coverage=[{"criterion": "K1", "manual": "m"}])
        self.scenario("contract", [{"out": result({"status": "done", "criteria": [K1], "deps": []})}])
        self.scenario("green", [loopflow.green(1), loopflow.green(2)])
        self.scenario("review", [review] * 2)
        self.scenario("acceptance", [{"out": result(MET)}] * 2)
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
        return [json.loads(read_file(os.path.join(self.udir(1, seq), "out.json"))) for (seq,) in
                self.sql("SELECT seq FROM loop_units WHERE role=? AND outcome='ok' ORDER BY seq", role)]

    def trace(self):
        return (read_file(self.traced) or "").split()

    def comments(self):
        return self.prs()["1"].get("comments", [])

    def ran_roles(self, *roles):
        return [u[2] for u in self.units() if u[2] in roles]

    def waiting_on_pr(self):
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def assert_merged(self):
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(json.loads(read_file(self.gh_state))["n"], 1)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        [(head,)] = self.sql("SELECT head FROM attempts")
        self.assertEqual(self.prs()["1"]["headRefOid"], head)
        self.assertEqual(run("git", "--git-dir", self.origin, "rev-parse", "main^2"), head)
        self.assertEqual(self.events("parked"), [])

    def test_a_green_checks_and_no_suite_anywhere(self):
        self.begin()
        self.go(0)
        self.waiting_on_pr()
        self.ci(land.GREEN)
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
        self.assertEqual(json.loads(read_file(self.gh_state))["reruns"], [["77", True]])
        self.assertEqual(len(self.events("ci-rerun")), 1)
        [comment] = self.comments()
        self.assertTrue(comment.endswith(RERUN_SYNC), comment)
        self.assertNotIn("parks failed-ci", comment)
        self.go()
        [red] = [v for v in self.outs("land") if v["event"] == "land-suite-red"]
        self.assertIn("red again after one rerun", red["detail"])
        steps = [u[2] for u in self.units()]
        at = steps.index("sync")
        self.assertEqual((steps[at - 1], steps[at + 1]), ("land", "verify"))

    def test_b_red_checks_and_a_red_suite_are_repaired_on_the_same_pr(self):
        self.begin(red_on_first=True, checks=land.RED, after_rerun=land.RED_AGAIN)
        self.red_twice()
        verdicts = self.outs("verify")
        self.assertEqual([v["event"] for v in verdicts], ["verify-pass", "verify-fail", "verify-pass"])
        self.assertIn("SUITE failed", verdicts[1]["detail"])
        self.assertIn("ACCEPT and SUITE passed", verdicts[2]["detail"])
        self.assertIn("SUITE failed", self.prompts("green")[1])
        self.assertEqual((len(self.prompts("review")), len(self.prompts("acceptance"))), (2, 2))
        self.waiting_on_pr()
        self.ci(land.GREEN)
        self.go()
        self.assert_merged()
        self.assertEqual(self.trace().count("suite"), 2)

    def test_c_a_suite_that_passes_here_parks_failed_ci_after_one_more_review(self):
        self.begin(checks=land.RED, after_rerun=land.RED_AGAIN)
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
        self.ci(land.GREEN)
        self.go()
        self.assert_merged()
        self.assertEqual(self.trace().count("suite"), 1)
        self.assertEqual(run("git", "--git-dir", self.origin, "rev-parse", "main^1"), base)

    def test_e_moved_and_each_condition_of_suite_waits(self):
        self.begin(mode="moved", checks=land.RED, after_rerun=land.RED_AGAIN)
        self.go(0)
        [verify] = self.outs("verify")
        self.assertIn("ACCEPT and SUITE passed", verify["detail"])
        self.assertEqual(self.trace().count("suite"), 1)
        self.go()
        [comment] = self.comments()
        self.assertTrue(comment.endswith(RERUN_PARK), comment)
        self.go()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.ran_roles("sync"), [])
        self.each_condition()

    def each_condition(self):
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        loop = c.execute("SELECT * FROM loops").fetchone()
        full = {**landing.units.loop_cfg(c, loop), "loop.trial_suite": "ci", "loop.ci.expect": NAME,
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
                    self.assertIs(flow.suite_waits(c, loop, cfg), want)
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
        with mock.patch.object(flow, "trial", lambda *a: contextlib.nullcontext(self.d)), \
                mock.patch.object(flow.tdd, "setup_trial", lambda *a: None), \
                mock.patch.object(flow.tdd, "env_hash", lambda tree: ""), \
                mock.patch.object(flow.tdd, "step_cmd", step_cmd):
            problems = flow._suite_accept(c, {"loop": loop, "cfg": cfg, "unit": {"dir": self.d}}, self.repo, "head",
                                          accept, ran)
        return problems, ran, commands

    def test_f_red_checks_right_after_a_trial_with_the_suite(self):
        self.begin(checks=land.RED, after_rerun=land.RED_AGAIN, refuse_runs="HTTP 500")
        self.go(0)
        self.waiting_on_pr()
        self.assertEqual(self.trace().count("suite"), 1)
        self.assertEqual(self.ran_roles("land", "trial"), ["land", "trial", "land"])
        [comment] = self.comments()
        self.assertTrue(comment.endswith(RERUN_SYNC), comment)

    def test_g_the_light_trial_applies_as_with_moved(self):
        git = lambda *a: run("git", "-C", self.repo, *a)
        base = git("rev-parse", "HEAD")
        git("checkout", "-q", "-b", "work")
        git("commit", "-q", "--allow-empty", "-m", "work")
        head = git("rev-parse", "HEAD")

        def can(answer=(0, "[]"), cfg=None, job=None, at=None):
            with mock.patch.dict(landing.ORK, {"gh": lambda *a, **k: answer}):
                return landing._ci_can_prove(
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


if __name__ == "__main__":
    unittest.main()
