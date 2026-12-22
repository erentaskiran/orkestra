#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/verify.py.
Run: python3 -I tests/step/test_verify.py -v"""
import contextlib
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import create, states
from orkloop.step import verify


class HappyPath(harness.Flow):
    def test_tdd_off_reaches_land(self):
        aid, wt, base = self.started()[:3]
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [harness.review("pass", harness.finding("N1", blocks=False))])
        self.scenario("acceptance", [{"out": harness.result(harness.MET)}])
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
        self.scenario("green", [{"write": {"src/x.py": "x\n", "tests/test_x.py": "t\n", "pyproject.toml": "p\n",
                                           "src/x.pth": "p\n", "AGENTS.md": "a\n"},
                                 "out": harness.result({"status": "done", "summary": "s", "disputes": []})},
                                {"hang": True}])
        self.drive(7)
        [r] = self.rounds()
        for name in ("tests/test_x.py", "pyproject.toml", "src/x.pth", "AGENTS.md"):
            self.assertIn(name, r)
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
        self.drive(7)
        self.assertIn("files outside EDIT/CREATE: a.txt", self.rounds()[0])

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
        self.assertEqual(verify.visible_problems(visible, None), [])
        self.assertEqual(verify.visible_problems(visible, None, ["t.a"]), [])
        want = ["1 expected test id(s) missing from the report: t.gone",
                "1 test(s) not passed (no baseline, so none is excused): t.n skipped"]
        self.assertEqual(verify.visible_problems(visible, None, ["t.n", "t.gone"]), want)
        self.assertEqual(verify.no_baseline_problems(visible, ["t.n", "t.gone"]), want)


class Issue361LoopVerify(harness.Flow):
    def test_a_failed_verify_step_makes_the_attempt_live_until_it_passes_again(self):
        aid, wt = self.started("loop.tdd=off")[:2]
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", "! grep -q 'x = 2' src/x.py")
        self.scenario("green", [harness.green(i) for i in range(1, 4)])
        self.scenario("review", [harness.review("pass")] * 2)
        self.scenario("acceptance", [{"out": harness.result(dict(harness.MET, request_met="not met", evidence="no"))},
                                     {"out": harness.result(harness.MET)}])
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


if __name__ == "__main__":
    unittest.main()
