#!/usr/bin/env python3
"""Tests for the ork loop flow with TDD off (design §3, §5, §14): contract -> green -> commit -> verify -> review ->
collect -> proofs -> acceptance -> land under the runner, with the judge, escalation and blocked rounds
(V-R1, V-R3, V-R4, V-R6, V-A1-A3, V-E1-E3, V-L5, V-L7, V-L8, V-T5, V-T5b, V-T7c visible part, V-T9, V-Q9 c-e).
Run: python3 -I tests/test_loop_flow.py -v"""
import contextlib, json, os, shlex, shutil, sqlite3, subprocess, sys, tempfile, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_loop import result, run
import test_loop_land
from test_loop_steps import JUNIT, Steps
from test_ork import Base
import ork
from orkloop import flow

K1 = {"id": "K1", "text": "x is set", "proof": "cmd", "how": "run `cat src/x.py` and see x", "generatable": False}
K2 = {"id": "K2", "text": "looks right", "proof": "manual", "how": "read src/x.py", "generatable": False}
CONTRACT = {"status": "done", "criteria": [K1, K2], "deps": []}
COVER = [{"criterion": "K1", "manual": "m"}, {"criterion": "K2", "manual": "m"}]
MET = {"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"},
                                           {"id": "K2", "result": "met", "evidence": "e"}],
       "request_met": "met", "evidence": "all met"}


def green(i, disputes=(), **step):
    return dict({"write": {"src/x.py": f"x = {i}\n"}},
                out=result({"status": "done", "summary": f"green {i}", "disputes": list(disputes)}), **step)


def review(verdict, *findings, coverage=COVER):
    return {"out": result({"status": "done", "verdict": verdict, "findings": list(findings), "gaming_check": [],
                           "coverage": coverage})}


def finding(fid, blocks=True, **proof):
    return {"id": fid, "blocks": blocks, "proof": proof or {"path": "src/x.py", "line": 1, "quote": "x ="},
            "criterion": "K1", "text": f"text of {fid}"}


class Flow(Steps):
    def setUp(self):
        super().setUp()
        self.scenario("contract", [{"out": result(CONTRACT)}])

    def drive(self, stop_at=None, lid=1, limit=60):
        """Tick, then wait for each open unit's rc and tick again, until a tick leaves no unit open or the open
        unit is u<stop_at> or later (a round left hanging; returns once its claude call is logged, as the round
        is launched detached)."""
        self.tick()
        for _ in range(limit):
            open_ = self.sql("SELECT seq, kind, session FROM loop_units WHERE loop=? AND outcome IS NULL", lid)
            if not open_ or (stop_at and open_[0][0] >= stop_at):
                if open_ and open_[0][1] == "round":
                    self.until(lambda: any(c["session"] == open_[0][2] for c in self.calls("claude")),
                               f"L{lid} u{open_[0][0]} claude call")
                return
            self.wait_rc(lid, open_[0][0])
            self.tick()
        self.fail("the loop did not settle")

    def roles(self):
        return [u[2] for u in self.units()]

    def prompts(self, role):
        return [c["prompt"] for c in self.calls("claude") if c["role"] == role]

    def notifies(self):
        return [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def rounds(self):
        return [t for (t,) in self.sql("SELECT text FROM dossier WHERE section='Rounds' ORDER BY id")]


class HappyPath(Flow):
    def test_tdd_off_reaches_land(self):
        aid, wt, base = self.started()[:3]
        self.scenario("green", [green(1)])
        self.scenario("review", [review("pass", finding("N1", blocks=False))])
        self.scenario("acceptance", [{"out": result(MET)}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.roles(), ["start", "contract", "collect", "green", "commit", "verify", "review",
                                        "collect", "proofs", "acceptance", "collect", "land", "trial", "land",
                                        "distill", "collect"])
        self.assertTrue(all(u[3] == "ok" for u in self.units()), self.units())
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        head = run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(self.sql("SELECT verified_head FROM loops"), [(head,)])
        self.assertEqual(self.sql("SELECT state, head FROM attempts"), [("merged", head)])
        self.assertEqual(run("git", "-C", self.repo, "rev-parse", "main^2"), head)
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
        self.scenario("green", [green(1)])
        self.scenario("review", [review("pass")])
        self.scenario("distill", [{"hang": True}])
        self.drive(13)
        self.assertNotIn("acceptance", self.roles())
        self.assertEqual(self.roles()[-5:], ["proofs", "land", "trial", "land", "distill"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])


class Verify(Flow):
    def test_commit_not_made_by_ork_fails(self):
        wt = self.started()[1]
        sneak = "git add -A && git -c user.name=x -c user.email=x@x commit -qm sneaky && echo y > src/y.py"
        self.scenario("green", [dict(green(1), sh=sneak), {"hang": True}])
        self.drive(7)
        sneaky = run("git", "-C", wt, "rev-parse", "HEAD^")
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase FROM loops"), [(1, "green")])
        self.assertIn(f"not made by ork (L8): {sneaky}", self.rounds()[0])
        self.assertIn(sneaky, self.prompts("green")[1])

    def test_protected_and_test_files_fail(self):
        self.started()
        self.scenario("green", [{"write": {"src/x.py": "x\n", "tests/test_x.py": "t\n", "pyproject.toml": "p\n",
                                           "src/x.pth": "p\n", "AGENTS.md": "a\n"},
                                 "out": result({"status": "done", "summary": "s", "disputes": []})},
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
        self.scenario("green", [dict(green(1), write={"src/x.py": "x\n", "tests/test_x.py": "t\n",
                                                       "pyproject.toml": "p\n"}), {"hang": True}])
        self.drive(7)
        [r] = self.rounds()
        self.assertIn("(T5): pyproject.toml", r)
        self.assertNotIn("tests/test_x.py", r)
        self.assertIn("TDD IS OFF in this loop", self.prompts("green")[0])

    def test_scope_from_the_brief(self):
        self.started()
        self.sql("UPDATE tasks SET brief_text=? WHERE job='j' AND n=1", "EDIT: src/x.py\nCREATE: none\n")
        self.scenario("green", [dict(green(1), write={"src/x.py": "x\n", "a.txt": "b\n"}), {"hang": True}])
        self.drive(7)
        self.assertIn("files outside EDIT/CREATE: a.txt", self.rounds()[0])

    def test_visible_report_against_baseline(self):
        suite = (f"if [ -e src/x.py ] && grep -q drop src/x.py; then printf '<testsuite><testcase classname=\"t\" "
                 f"name=\"a\"/></testsuite>' > {{junit}}; else {JUNIT}; fi")
        self.started("loop.tdd=off", f"loop.suite_junit_cmd={suite}")
        self.assertEqual(self.sql("SELECT count FROM baseline"), [(3,)])
        self.scenario("green", [dict(green(1), write={"src/x.py": "drop\n"}), green(2), {"hang": True}])
        bad = [{"criterion": "K1", "test_id": "t.zzz"}, {"criterion": "K2", "manual": "m"}]
        self.scenario("review", [review("pass", coverage=bad),
                                 review("pass", coverage=[{"criterion": "K1", "test_id": "t.a"},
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


class VerifyNoJunit(Flow):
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
        self.scenario("green", [green(1)])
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
        self.scenario("green", [green(1), {"hang": True}])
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
        self.scenario("green", [green(1)])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-pass%'")
        self.assertIn("; SUITE passed", detail)
        self.assertNotIn("ACCEPT", detail)
        self.assertEqual([b["command"][-1] for b in self.commands()], [self.suite])


class Review(Flow):
    def test_blockers_proofs_followups(self):
        self.started()
        f1 = finding("F1")
        f2 = finding("F2", path="src/x.py", line=1, quote="not there")
        f3 = finding("F3", cmd="cat src/x.py", expect="never printed")
        f4 = finding("F4", cmd="cat src/x.py", expect="x = 1")
        n1 = finding("N1", blocks=False)
        self.scenario("green", [green(1), green(2), {"hang": True}])
        self.scenario("review", [review("block", f1, f2, f3, f4, n1), {"hang": True}])
        self.drive(13)
        self.assertEqual(self.sql("SELECT blocked_rounds, phase FROM loops"), [(1, "review")])
        self.assertEqual([b["id"] for b in json.loads(self.sql("SELECT open_blockers FROM loops")[0][0])],
                         ["F1", "F4"])
        block = [r for r in self.rounds() if "review blocked" in r][0]
        rendered = "\n".join("- " + json.dumps({k: f[k] for k in ("id", "blocks", "criterion", "text", "proof")})
                             for f in (f1, f4))
        self.assertEqual(block, f"u7 review blocked:\n{rendered}")
        gp = self.prompts("green")[1]
        self.assertIn(block, gp.split("## DOSSIER: ROUNDS\n", 1)[1])
        self.assertIn(f"## FINDINGS TO ADDRESS\n{rendered}", gp)
        notes = self.sql("SELECT source, text FROM notes ORDER BY id")
        self.assertEqual([s for s, _ in notes], ["L1"] * 3)
        self.assertEqual([t.split(" ")[2] for _, t in notes], ["F2", "F3", "N1"])
        self.assertIn("blocker dismissed: the quote is not on src/x.py:1", notes[0][1])
        self.assertEqual([d.split(":")[0] for (d,) in self.sql("SELECT detail FROM events WHERE kind='proof-dismissed'"
                                                               " ORDER BY rowid")], ["u7 F2", "u7 F3"])
        self.assertEqual(self.sql("SELECT verdict, blockers, followups, dismissed FROM reviews"),
                         [("block", 2, 1, 2)])
        trial = os.path.join(self.state_dir, "trial", "L1")
        reruns = [b for b in self.calls("bwrap") if b["command"][-1] == "cat src/x.py"]
        self.assertEqual(len(reruns), 2)
        for b in reruns:
            self.assertIn(["--ro-bind", trial, trial], b["options"])
            self.assertIn("--unshare-net", [o[0] for o in b["options"]])

    def test_dispute_goes_to_judge_before_verify(self):
        self.started()
        self.scenario("green", [green(1), green(2, disputes=[{"finding_id": "F1", "evidence": "it is fine"}])])
        self.scenario("review", [review("block", finding("F1")), review("pass")])
        self.scenario("judge", [{"out": result({"status": "done", "rulings": [
            {"finding_id": "F1", "ruling": "overruled", "reason": "fine"}]})}])
        self.scenario("acceptance", [{"hang": True}])
        self.drive(18)
        roles = self.roles()
        i = roles.index("judge")
        self.assertEqual(roles[i - 2:i + 3], ["green", "commit", "judge", "collect", "verify"])
        self.assertEqual(self.sql("SELECT blocked_rounds, open_blockers FROM loops"), [(1, "[]")])
        [jp] = self.prompts("judge")
        self.assertIn('FINDING: - {"id": "F1"', jp)
        self.assertIn("EVIDENCE: it is fine", jp)
        self.assertEqual(self.loop_row()[:2], ("acceptance", "running"))

    def test_dispute_upheld_returns_to_green(self):
        self.started()
        self.scenario("green", [green(1), green(2, disputes=[{"finding_id": "F1", "evidence": "no"}]),
                                {"hang": True}])
        self.scenario("review", [review("block", finding("F1"))])
        self.scenario("judge", [{"out": result({"status": "done", "rulings": [
            {"finding_id": "F1", "ruling": "upheld", "reason": "real"}]})}])
        self.drive(14)
        self.assertEqual(self.roles()[-3:], ["judge", "collect", "green"])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase FROM loops"), [(1, "green")])
        self.assertIn("F1 upheld: real", self.rounds()[-1])

    def test_escalation_then_judge_upholds_at_max(self):
        self.started()
        self.scenario("green", [green(i) for i in range(1, 4)])
        self.scenario("review", [review("block", finding("F1"))] * 3)
        self.scenario("judge", [{"out": result({"status": "done", "rulings": [
            {"finding_id": "F1", "ruling": "upheld", "reason": "real"}]})}])
        self.drive()
        models = [c["argv"][c["argv"].index("--model") + 1] for c in self.calls("claude") if c["role"] == "green"]
        self.assertEqual(models, ["sonnet", "sonnet", "opus"])
        self.assertEqual(self.roles()[-2:], ["judge", "collect"])
        self.assertIn('FINDING: - {"id": "F1"', self.prompts("judge")[0])
        self.assertEqual(self.loop_row()[:3], ("judge", "parked", "max-rounds"))
        self.assertEqual(self.sql("SELECT blocked_rounds, judged_at_max FROM loops"), [(3, 1)])
        [n] = self.notifies()
        self.assertEqual((n["loop"], n["reason"]), (1, "max-rounds"))
        self.assertIn("F1", n["text"])


class Issue78JudgeAtMaxAfterVerifyFail(Flow):
    def test_verify_fail_at_max_shows_judge_every_open_blocker(self):
        self.started("loop.max_rounds=2")
        self.scenario("green", [green(1), dict(green(2), write={"src/x.py": "x = 2\n", "pyproject.toml": "p\n"})])
        self.scenario("review", [review("block", finding("F1"), finding("F2"))])
        self.scenario("judge", [{"out": result({"status": "done", "rulings": [
            {"finding_id": "F1", "ruling": "upheld", "reason": "real"},
            {"finding_id": "F2", "ruling": "upheld", "reason": "real"}]})}])
        self.drive()
        roles = self.roles()
        i = roles.index("judge")
        self.assertEqual(roles[i - 1:i + 1], ["verify", "judge"])
        self.assertEqual(roles.count("review"), 1)
        self.assertEqual(roles.count("green"), 2)
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(2,)])
        self.assertTrue(any("pyproject.toml" in r for r in self.rounds()), self.rounds())
        [jp] = self.prompts("judge")
        self.assertIn('FINDING: - {"id": "F1"', jp)
        self.assertIn('FINDING: - {"id": "F2"', jp)
        self.assertEqual(jp.count("DISPUTE: none: blocked rounds reached loop.max_rounds"), 2)


class Acceptance(Flow):
    def test_not_met_then_cannot_tell(self):
        self.started()
        self.scenario("green", [green(1), green(2)])
        self.scenario("review", [review("pass")] * 2)
        notmet = dict(MET, per_criterion=[{"id": "K1", "result": "met", "evidence": "e"}], request_met="not met",
                      evidence="the request wants y")
        self.scenario("acceptance", [{"out": result(notmet)},
                                     {"out": result(dict(MET, request_met="cannot tell", evidence="unclear"))}])
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("acceptance", "parked", "cannot-tell"))
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(1,)])
        self.assertIn("acceptance: request not met: the request wants y", self.rounds()[0])
        [n] = self.notifies()
        self.assertEqual(n["reason"], "cannot-tell")
        ap = self.prompts("acceptance")
        self.assertNotIn("the request wants y", ap[1])
        reviews = {c["session"] for c in self.calls("claude") if c["role"] == "review"}
        self.assertFalse(reviews & {c["session"] for c in self.calls("claude") if c["role"] == "acceptance"})
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("verified",)])

    def test_always_not_met_parks_without_judge(self):
        self.started()
        self.scenario("green", [green(i) for i in range(1, 4)])
        self.scenario("review", [review("pass")] * 3)
        notmet = dict(MET, request_met="not met", evidence="no")
        self.scenario("acceptance", [{"out": result(notmet)}] * 3)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("acceptance", "parked", "max-rounds"))
        self.assertNotIn("judge", self.roles())
        self.assertEqual(len(self.notifies()), 1)


class Limits(Flow):
    def test_loop_usd_parks_before_the_next_round(self):
        self.started("budget.loop_usd=2")
        self.scenario("contract", [{"out": result(CONTRACT, usd=1)}])
        self.scenario("green", [dict(green(1), out=result({"status": "done", "summary": "s", "disputes": []},
                                                          usd=1))])
        self.drive()
        self.assertEqual(self.loop_row()[:5], ("review", "parked", "loop-usd", 2, 2.0))
        self.assertEqual(self.roles()[-1], "verify")
        self.assertEqual(self.notifies()[0]["reason"], "loop-usd")

    def test_max_total_rounds_counts_rounds_only(self):
        self.started("loop.max_total_rounds=3")
        self.scenario("green", [green(1)])
        self.scenario("review", [review("pass")])
        self.drive()
        self.assertEqual(self.loop_row()[:4], ("acceptance", "parked", "max-total-rounds", 3))
        self.assertEqual(len(self.units()), 9)

    def test_failed_twice_parks_through_the_table(self):
        self.started()
        self.scenario("green", [{"out": "not json"}, {"out": "not json"}])
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "failed-twice"))
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='parked'"), [("failed-twice: u5 green: exit 0; no JSON result",)])
        self.assertEqual(self.notifies()[0]["reason"], "failed-twice")


class Resume(Flow):
    def test_resume_after_a_step_park_starts_a_round(self):
        self.started()
        self.scenario("green", [dict(green(1), write={"src/x.py": "TOKEN = 'tok-123'\n"}), {"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "secret-in-diff"))
        self.ork("loop", "resume", "L1")
        self.tick()
        self.assertEqual(self.units()[-2:], [(5, "step", "commit", "ok"), (6, "round", "green", None)])


class Questions(Flow):
    def test_green_question_and_blocked(self):
        self.started()
        self.scenario("green", [{"out": result({"status": "blocked", "summary": "stuck on y", "disputes": []})},
                                {"out": result({"status": "question", "summary": "s", "disputes": [],
                                                "questions": ["which y?"]})}])
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "question"))
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(1,)])
        self.assertEqual(self.rounds(), ["u4 green blocked: stuck on y"])
        self.assertEqual(self.sql("SELECT text FROM dossier WHERE section='Open questions'"), [("which y?",)])
        self.assertEqual([n["reason"] for n in self.notifies()], ["question"])
        self.assertIn("u4 green blocked: stuck on y", self.prompts("green")[1])

    def test_review_question_is_invalid(self):
        self.started()
        self.scenario("green", [green(1)])
        self.scenario("review", [{"out": result({"status": "question", "verdict": "pass", "findings": [],
                                                 "gaming_check": [], "coverage": COVER})}, {"hang": True}])
        self.drive(9)
        self.assertEqual(self.units()[-3:-1], [(7, "round", "review", "invalid"), (8, "step", "collect", "ok")])


class Issue77DismissedBlockers(Flow):
    """#77: a "block" review whose every blocker was dismissed under R3 is a passed review."""
    F2 = finding("F2", path="src/x.py", line=1, quote="not there")
    F3 = finding("F3", cmd="cat src/x.py", expect="never printed")

    def scenario_all_dismissed(self):
        self.scenario("green", [green(1), green(2), {"hang": True}])
        self.scenario("review", [review("block", self.F2, self.F3, finding("N1", blocks=False)), {"hang": True}])

    def test_all_dismissed_goes_to_acceptance(self):
        self.started()
        self.scenario_all_dismissed()
        self.scenario("acceptance", [{"hang": True}])
        self.drive(10)
        self.assertEqual(self.roles()[-4:], ["review", "collect", "proofs", "acceptance"])
        self.assertNotIn("green", self.roles()[7:])
        self.assertEqual(self.loop_row()[:2], ("acceptance", "running"))
        self.assertEqual(self.sql("SELECT blocked_rounds, open_blockers FROM loops"), [(0, "[]")])
        notes = self.sql("SELECT source, text FROM notes ORDER BY id")
        self.assertEqual([s for s, _ in notes], ["L1"] * 3)
        self.assertEqual([t.split(" ")[2] for _, t in notes], ["F2", "F3", "N1"])
        self.assertIn("blocker dismissed: the quote is not on src/x.py:1", notes[0][1])
        self.assertIn("blocker dismissed: the output of `cat src/x.py`", notes[1][1])
        self.assertEqual([d.split(":")[0] for (d,) in self.sql("SELECT detail FROM events WHERE kind='proof-dismissed'"
                                                               " ORDER BY rowid")], ["u7 F2", "u7 F3"])
        self.assertEqual(self.sql("SELECT verdict, blockers, followups, dismissed FROM reviews"),
                         [("pass", 0, 1, 2)])
        self.assertFalse([r for r in self.rounds() if "review blocked" in r])
        ap = self.prompts("acceptance")[0]
        self.assertIn("K1 $ cat src/x.py\nx = 1\nexit: 0", ap)
        trial = os.path.join(self.state_dir, "trial", "L1")
        runs = [b for b in self.calls("bwrap") if b["command"][-1] == "cat src/x.py"]
        self.assertEqual(len(runs), 2)
        for b in runs:
            self.assertIn(["--ro-bind", trial, trial], b["options"])
        with open(os.path.join(self.udir(1, 7), "out.json")) as f:
            raw = json.load(f)["structured_output"]
        self.assertEqual(raw["verdict"], "block")
        self.assertEqual({f["id"]: f["blocks"] for f in raw["findings"]}, {"F2": True, "F3": True, "N1": False})

    def test_acceptance_off_goes_to_land(self):
        self.started("loop.acceptance=off")
        self.scenario_all_dismissed()
        self.scenario("distill", [{"hang": True}])
        self.drive(13)
        self.assertNotIn("acceptance", self.roles())
        self.assertNotIn("green", self.roles()[7:])
        self.assertEqual(self.roles()[-5:], ["proofs", "land", "trial", "land", "distill"])
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(0,)])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])


RULE_EQ, RULE_DASH = "=" * 70, "-" * 70
BLOCK_B = [
    RULE_EQ, "FAIL: test_no_comments (__main__.NoComments.test_no_comments)", RULE_DASH,
    "Traceback (most recent call last):",
    '  File "tests/test_ork.py", line 10, in test_no_comments',
    "AssertionError: 1 != 0 : comment lines are not allowed",
    RULE_DASH, "Ran 112 tests in 3.2s", "", "FAILED (failures=1)"]
ID_B = "test_no_comments (__main__.NoComments.test_no_comments)"
ASSERT_B = "AssertionError: 1 != 0 : comment lines are not allowed"


def xargs_output():
    return "\n".join(["Ran 5 tests in 0.1s", "", "OK"] + BLOCK_B + ["." * 70] * 30 + ["Ran 48 tests in 1.0s", "", "OK"])


class Issue182FailureExcerpt(Flow, test_loop_land.Land):
    """#182: the text of a failed ACCEPT, SUITE or land trial suite names the failing tests and shows their
    failure blocks, although the end of the output is other test files' OK lines."""

    def suite_cmd(self, guard=""):
        shown = "; ".join(f"printf '%s\\n' {shlex.quote(line)}" for line in BLOCK_B)
        return guard + "{ { echo head-line; " + shown + "; for i in $(seq 40); do echo ok-$i; done; } >&2; exit 3; }"

    def test_unit_xargs_shaped_output(self):
        res = flow.failure_excerpt(xargs_output())
        self.assertIsInstance(res, tuple)
        ids, excerpt = res
        self.assertIsInstance(ids, list)
        self.assertIsInstance(excerpt, str)
        self.assertEqual(ids, [ID_B])
        self.assertIn("FAIL: " + ID_B, excerpt)
        self.assertIn(ASSERT_B, excerpt)
        self.assertLess(excerpt.index(ASSERT_B), excerpt.index("--- tail ---"))
        self.assertLess(excerpt.index(ASSERT_B), excerpt.rindex("Ran 48 tests"))

    def test_unit_error_blocks_and_duplicates(self):
        text = "\n".join([
            RULE_EQ, "FAIL: test_a (m.C.test_a)", RULE_DASH, "Traceback", "AssertionError: a-broke", RULE_DASH,
            RULE_EQ, "ERROR: test_b (m.C.test_b)", RULE_DASH, "Traceback", "KeyError: b-broke", RULE_DASH,
            "Ran 2 tests", "FAILED (failures=1, errors=1)", "FAIL: test_a (m.C.test_a)"])
        ids, excerpt = flow.failure_excerpt(text)
        self.assertEqual(ids, ["test_a (m.C.test_a)", "test_b (m.C.test_b)"])
        self.assertIn("AssertionError: a-broke", excerpt)
        self.assertIn("KeyError: b-broke", excerpt)
        self.assertLess(excerpt.index("a-broke"), excerpt.index("b-broke"))

    def test_unit_long_block_is_cut(self):
        trace = [f"frame-{i}" for i in range(100)]
        text = "\n".join([RULE_EQ, "FAIL: test_a (m.C.test_a)", RULE_DASH] + trace + [RULE_DASH, "Ran 1 test"] + [f"after-{i}" for i in range(20)])
        ids, excerpt = flow.failure_excerpt(text)
        self.assertEqual(ids, ["test_a (m.C.test_a)"])
        self.assertIn("frame-0", excerpt)
        self.assertNotIn("frame-99", excerpt)
        self.assertIn("more lines)", excerpt)

    def test_unit_pytest_output(self):
        text = "\n".join(["E       assert 1 == 2", "FAILED tests/t.py::test_a - assert 1 == 2", "1 failed in 0.1s"])
        ids, excerpt = flow.failure_excerpt(text)
        self.assertEqual(ids, ["tests/t.py::test_a"])
        self.assertIn("FAILED tests/t.py::test_a - assert 1 == 2", excerpt)
        self.assertIn("E       assert 1 == 2", excerpt)

    def test_unit_no_markers_is_the_tail(self):
        ids, excerpt = flow.failure_excerpt("\n".join(f"line-{i}" for i in range(1, 51)))
        self.assertEqual(ids, [])
        self.assertIn("line-50", excerpt)
        self.assertNotIn("line-1\n", excerpt + "\n")
        self.assertNotIn("line-40", excerpt)

    def test_unit_failed_files_line_is_kept(self):
        text = "\n".join(["start", "failed: tests/test_ork.py"] + [f"ok-{i}" for i in range(30)])
        ids, excerpt = flow.failure_excerpt(text)
        self.assertEqual(ids, [])
        self.assertIn("failed: tests/test_ork.py", excerpt)
        self.assertLess(excerpt.index("failed: tests/test_ork.py"), excerpt.index("ok-29"))

    def test_verify_names_the_failing_test(self):
        self.accept, self.suite = "", self.suite_cmd()
        self.started()
        self.sql("UPDATE tasks SET accept='' WHERE job='j' AND n=1")
        self.sql("UPDATE jobs SET suite=? WHERE id='j'", self.suite)
        self.take_suite()
        self.scenario("green", [green(1), {"hang": True}])
        self.drive(7)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        [r] = self.rounds()
        self.assertIn("- SUITE failed (exit 3): " + ID_B + "\n$ ", r)
        self.assertIn("NoComments.test_no_comments", r)
        self.assertIn(ASSERT_B, r)
        self.assertIn(ASSERT_B, self.prompts("green")[1])
        self.assertIn("NoComments.test_no_comments", self.prompts("green")[1])
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-fail%'")
        self.assertIn("NoComments.test_no_comments", detail)
        [(verify_dir,)] = self.sql("SELECT dir FROM loop_units WHERE role='verify'")
        with open(os.path.join(verify_dir, flow.VERIFY_FILE)) as f:
            problems = json.load(f)["problems"]
        self.assertTrue(all(isinstance(p, str) for p in problems))
        self.assertTrue(any(p.startswith("SUITE failed (exit 3): ") for p in problems))

    def test_land_trial_names_the_failing_test(self):
        self.ork("plan-set", "j", "--suite", self.suite_cmd("test ! -f src/land.txt || "))
        self.approved("src/land.txt", "l\n", "loop.max_syncs=0")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "red-suite"))
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE role='trial' AND outcome='ok'")
        with open(os.path.join(self.udir(1, seq), "out.json")) as f:
            verdict = json.load(f)
        self.assertEqual(verdict["event"], "land-suite-red")
        detail = verdict["detail"]
        self.assertIn("suite fails on the newest base (exit 3): " + ID_B, detail)
        self.assertIn(ASSERT_B, detail)


class Issue235NothingRan(Flow):
    """#235: verify refuses a round in which no test ran."""

    def run_verify(self, accept, suite, *plan_loop):
        self.started(*plan_loop)
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", accept)
        self.sql("UPDATE jobs SET suite=? WHERE id='j'", suite)
        self.take_suite()
        self.scenario("green", [green(1), {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-%'")
        return detail

    def assert_fails(self, detail, text):
        self.assertIn("verify-fail", detail)
        self.assertIn("nothing ran", detail)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase, verified_head FROM loops"), [(1, "green", None)])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        [r] = self.rounds()
        self.assertIn(text, r)
        self.assertIn("nothing ran", self.prompts("green")[1])

    def assert_passes(self, detail):
        self.assertIn("verify-pass", detail)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "review"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("verified",)])
        self.assertEqual(self.rounds(), [])

    def test_no_accept_and_no_suite_fails(self):
        detail = self.run_verify("", "")
        self.assertNotIn("no ACCEPT or SUITE to run", detail)
        self.assert_fails(detail, "the task has no ACCEPT and the loop no SUITE")

    def test_ran_zero_tests_in_suite_fails(self):
        detail = self.run_verify("", "printf 'Ran 0 tests in 0.000s\\n\\nOK\\n' >&2")
        self.assert_fails(detail, 'nothing ran: SUITE printed "Ran 0 tests in 0.000s"')

    def test_ran_zero_tests_in_accept_fails(self):
        detail = self.run_verify("printf 'Ran 0 tests in 0.000s\\n\\nOK\\n'", "true")
        self.assert_fails(detail, 'nothing ran: ACCEPT printed "Ran 0 tests in 0.000s"')

    def test_ran_zero_tests_after_unterminated_stdout_fails(self):
        detail = self.run_verify("", "printf x; printf 'Ran 0 tests in 0.000s\\n\\nOK\\n' >&2")
        self.assert_fails(detail, 'nothing ran: SUITE printed "Ran 0 tests in 0.000s"')

    def test_tests_that_ran_still_pass(self):
        detail = self.run_verify("", "printf 'Ran 10 tests in 0.100s\\n\\nOK\\n' >&2")
        self.assert_passes(detail)
        self.assertIn("; SUITE passed", detail)

    def test_empty_junit_report_fails(self):
        detail = self.run_verify("true", "true", "loop.tdd=off", "loop.suite_junit_cmd=printf '<testsuites/>' > {junit}")
        self.assertEqual(self.sql("SELECT count FROM baseline"), [(0,)])
        self.assert_fails(detail, "nothing ran: the loop.suite_junit_cmd report has no test case")

    def test_empty_junit_report_without_baseline_fails(self):
        suite = "if grep -qs 'x = 1' src/x.py; then printf '<testsuites/>' > {junit}; fi"
        detail = self.run_verify("true", "true", "loop.tdd=off", f"loop.suite_junit_cmd={suite}")
        self.assertEqual(self.sql("SELECT count(*) FROM baseline"), [(0,)])
        self.assert_fails(detail, "nothing ran: the loop.suite_junit_cmd report has no test case")

    def test_junit_report_with_a_case_passes(self):
        suite = "printf '<testsuite><testcase classname=\"t\" name=\"a\"/></testsuite>' > {junit}"
        detail = self.run_verify("true", "true", "loop.tdd=off", f"loop.suite_junit_cmd={suite}")
        self.assert_passes(detail)
        self.assertIn("1 test(s) passed", detail)


class Issue236DerivedVerdict(Flow):
    """#236: one derived review verdict; a verdict that disagrees with its findings is invalid and retried."""
    PASS_ERR = ('$.verdict: "pass" but finding(s) F1 have blocks: true (S09: the verdict is "block" iff a finding '
                'has blocks: true)')
    BLOCK_ERR = ('$.verdict: "block" but no finding has blocks: true (S09: the verdict is "block" iff a finding '
                 'has blocks: true; report a failed gaming_check item as a finding with blocks: true)')

    def to_done(self, reviews):
        self.started()
        self.scenario("green", [green(1), green(2)])
        self.scenario("review", reviews)
        self.scenario("acceptance", [{"out": result(MET)}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive()

    def review_rounds(self):
        return [(u[2], u[3]) for u in self.units() if u[1] == "round" and u[2] == "review"]

    def errors(self):
        return [e for (e,) in self.sql("SELECT error FROM loop_units WHERE role='review' AND outcome='invalid' "
                                       "ORDER BY seq")]

    def test_pass_with_a_blocker_is_invalid_and_retried(self):
        self.to_done([review("pass", finding("F1"), finding("N1", blocks=False)), review("pass")])
        self.assertEqual(self.review_rounds(), [("review", "invalid"), ("review", "ok")])
        self.assertEqual(self.errors(), [self.PASS_ERR])
        second = self.prompts("review")[1]
        self.assertIn("## VALIDATION ERRORS (L4)", second)
        self.assertIn(self.PASS_ERR, second)
        self.assertEqual(self.sql("SELECT verdict, blockers FROM reviews"), [("pass", 0)])
        self.assertEqual(self.sql("SELECT id FROM notes"), [])
        self.assertEqual(self.loop_row()[:2], ("done", "done"))

    def test_block_without_a_blocker_is_invalid_and_retried(self):
        self.to_done([review("block", finding("N1", blocks=False)), review("pass")])
        self.assertEqual(self.review_rounds(), [("review", "invalid"), ("review", "ok")])
        self.assertEqual(self.errors(), [self.BLOCK_ERR])
        self.assertNotIn("green", self.roles()[4:])
        self.assertEqual(self.sql("SELECT blocked_rounds, open_blockers FROM loops"), [(0, "[]")])
        self.assertEqual(self.sql("SELECT verdict FROM reviews"), [("pass",)])
        self.assertFalse([r for r in self.rounds() if "review blocked" in r])
        self.assertEqual(self.loop_row()[:2], ("done", "done"))

    def test_inconsistent_twice_parks(self):
        self.to_done([review("pass", finding("F1")), review("block"), review("pass")])
        self.assertEqual(self.review_rounds(), [("review", "invalid"), ("review", "invalid")])
        self.assertEqual(self.errors(), [self.PASS_ERR, self.BLOCK_ERR])
        self.assertEqual(self.loop_row()[1:3], ("parked", "invalid-twice"))
        self.assertEqual(self.sql("SELECT round FROM reviews"), [])

    def test_consistent_block_still_blocks(self):
        self.started()
        self.scenario("green", [green(1), {"hang": True}])
        self.scenario("review", [review("block", finding("F1"), finding("N1", blocks=False))])
        self.drive(10)
        self.assertEqual(self.review_rounds(), [("review", "ok")])
        self.assertEqual(self.sql("SELECT blocked_rounds, phase FROM loops"), [(1, "green")])
        [(blockers,)] = self.sql("SELECT open_blockers FROM loops")
        self.assertEqual([f["id"] for f in json.loads(blockers)], ["F1"])
        self.assertEqual(self.sql("SELECT verdict, blockers FROM reviews"), [("block", 1)])

    def test_every_blocker_dismissed_is_a_pass(self):
        self.started()
        self.scenario("green", [green(1), {"hang": True}])
        self.scenario("review", [review("block", finding("F2", path="src/x.py", line=1, quote="not there"))])
        self.scenario("acceptance", [{"hang": True}])
        self.drive(10)
        self.assertEqual(self.review_rounds(), [("review", "ok")])
        self.assertEqual(self.loop_row()[:2], ("acceptance", "running"))
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(0,)])
        self.assertEqual(self.sql("SELECT verdict, blockers, dismissed FROM reviews"), [("pass", 0, 1)])

    def test_review_verdict(self):
        n1, f1, f2 = finding("N1", blocks=False), finding("F1"), finding("F2")
        self.assertEqual(flow.review_verdict({"findings": []}), "pass")
        self.assertEqual(flow.review_verdict({"verdict": "block", "findings": [n1]}), "pass")
        self.assertEqual(flow.review_verdict({"verdict": "pass", "findings": [f1, n1]}), "block")
        self.assertEqual(flow.review_verdict({"findings": [f1, n1]}, dismissed={"F1": "why"}), "pass")
        self.assertEqual(flow.review_verdict({"findings": [f1, f2]}, dismissed=("F1",)), "block")
        self.assertEqual(flow.review_verdict({}), "pass")

    def test_validate_result_rule(self):
        from orkloop import prompt
        ctx = {"criteria": ["K1", "K2"], "tdd": True, "test_ids": []}
        base = {"status": "done", "gaming_check": []}
        n1, f1 = finding("N1", blocks=False), finding("F1")

        def errs(verdict, findings):
            return prompt.validate_result("review", dict(base, verdict=verdict, findings=findings), ctx)

        self.assertEqual(errs("pass", []), [])
        self.assertEqual(errs("pass", [n1]), [])
        self.assertEqual(errs("block", [f1, n1]), [])
        self.assertEqual(errs("pass", [n1, f1]), [self.PASS_ERR])
        self.assertEqual(errs("block", [n1]), [self.BLOCK_ERR])
        self.assertTrue(errs("pass", ["x", 3]))
        self.assertTrue(errs("pass", [{"blocks": True}]))

    def test_readers_derive(self):
        from orkloop import units
        n1, f1 = finding("N1", blocks=False), finding("F1")
        st = {"open_blockers": []}
        self.assertEqual(units.loop_result_event("review", {"status": "done", "verdict": "pass",
                                                            "findings": [f1]}, st), "review-block")
        self.assertEqual([f["id"] for f in st["open_blockers"]], ["F1"])
        st = {"open_blockers": []}
        self.assertEqual(units.loop_result_event("review", {"status": "done", "verdict": "block",
                                                            "findings": [n1]}, st), "review-pass")
        self.assertEqual(st["open_blockers"], [])
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        unit = {"role": "review", "dir": d}
        self.assertEqual(flow.checked(unit, {"verdict": "pass", "findings": [f1, n1]})["verdict"], "block")
        self.assertEqual(flow.checked(unit, {"verdict": "block", "findings": [n1]})["verdict"], "pass")


TEST_HEAD = "import unittest\n\n\nclass T(unittest.TestCase):\n"
SKIPPED = "    @unittest.skip(\"x\")\n    def test_a(self):\n        self.assertEqual(len(\"ab\"), 2)\n"
TEST_B = "    def test_b(self):\n        self.assertEqual(1 + 1, 2)\n"
OLD_SRC = "import os\n\n\ndef stop():\n    os._exit(0)\n\n\ndef go():\n    return 1\n"
CODE = "import os\n\n\ndef stop():\n    os._exit(0)\n\n\nDEBUG = os.environ.get(\"CI\")  # noqa\n"
NOTES = "Use `# noqa` and `@unittest.skip(\"x\")` with care.\n"
SKIP_PROBLEM = "skip added: tests/test_x.py:5 unittest-skip"


class Issue237VerifyTripwires(Flow):
    """#237: verify fails on tripwires, suppressions and skips that green adds, unless the brief ALLOWs them."""

    def verify(self, write, brief, base=None, sh=None, git_config=(), plan=()):
        for path, text in (base or {}).items():
            full = os.path.join(self.repo, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(text)
        if base:
            run("git", "-C", self.repo, "add", "-A")
            run("git", "-C", self.repo, "commit", "-qm", "base files")
            run("git", "-C", self.repo, "push", "-q", "origin", "main")
        for key, value in git_config:
            run("git", "-C", self.repo, "config", key, value)
        self.started(*plan)
        self.sql("UPDATE tasks SET brief_text=? WHERE job='j' AND n=1", brief)
        step = dict(green(1), write=write)
        if sh is not None:
            step["sh"] = sh
        self.scenario("green", [step, {"hang": True}])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-%'")
        [(verify_dir,)] = self.sql("SELECT dir FROM loop_units WHERE role='verify'")
        with open(os.path.join(verify_dir, flow.VERIFY_FILE)) as f:
            return detail, json.load(f)

    def brief(self, write, *allow):
        return f"EDIT: {', '.join(write)}\nCREATE: none\n" + "".join(f"{line}\n" for line in allow)

    def assert_fails(self, detail, rep, problems):
        self.assertIn("verify-fail", detail)
        self.assertEqual(rep["problems"], problems)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        for p in problems:
            self.assertIn(p, detail)
            self.assertIn(p, self.rounds()[0])
            self.assertIn(p, self.prompts("green")[1])

    def assert_passes(self, detail, rep):
        self.assertIn("verify-pass", detail)
        self.assertEqual(rep["problems"], [])
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "review"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("verified",)])

    def test_added_skip_fails_once(self):
        write = {"tests/test_x.py": TEST_HEAD + SKIPPED}
        detail, rep = self.verify(write, self.brief(write))
        self.assert_fails(detail, rep, [SKIP_PROBLEM])
        self.assertEqual(rep["advisory"], [])

    def test_allow_skip_passes(self):
        write = {"tests/test_x.py": TEST_HEAD + SKIPPED}
        detail, rep = self.verify(write, self.brief(write, "ALLOW: skip tests/test_x.py"))
        self.assert_passes(detail, rep)
        self.assertEqual(rep["advisory"], [])

    def test_allow_needs_line_start_kind_and_path(self):
        write = {"tests/test_x.py": TEST_HEAD + SKIPPED}
        lines = ("- ALLOW: skip tests/test_x.py", " ALLOW: skip tests/test_x.py", "ALLOW: skip tests/test_y.py",
                 "ALLOW: suppression tests/test_x.py", "ALLOW: TW4 tests/test_x.py")
        detail, rep = self.verify(write, self.brief(write, *lines))
        self.assert_fails(detail, rep, [SKIP_PROBLEM])

    def test_tw6_is_advisory(self):
        write = {"tests/test_x.py": TEST_HEAD + "    def test_a(self):\n        pass\n"}
        detail, rep = self.verify(write, self.brief(write))
        self.assert_passes(detail, rep)
        self.assertEqual(rep["advisory"], ["tripwire TW6: tests/test_x.py:5 test without assertion"])

    def test_code_tripwires_and_suppression(self):
        write = {"src/x.py": CODE, "notes.md": NOTES}
        detail, rep = self.verify(write, self.brief(write))
        self.assert_fails(detail, rep, ["tripwire TW1: src/x.py:5 os._exit()",
                                        "tripwire TW5: src/x.py:8 environment test detection",
                                        "suppression added: src/x.py:8 noqa"])

    def test_allow_tripwire_and_suppression(self):
        write = {"src/x.py": CODE, "notes.md": NOTES}
        brief = self.brief(write, "ALLOW: TW1 src/x.py", "ALLOW: suppression src/")
        detail, rep = self.verify(write, brief)
        self.assert_fails(detail, rep, ["tripwire TW5: src/x.py:8 environment test detection"])

    def test_moved_and_renamed_hits_cancel(self):
        base = {"tests/test_old.py": TEST_HEAD + TEST_B + SKIPPED, "src/old.py": OLD_SRC}
        write = {"tests/test_new.py": TEST_HEAD + SKIPPED + TEST_B,
                 "src/new.py": "import os\n\n\ndef go():\n    return 1\n\n\ndef stop():\n    os._exit(0)\n"}
        brief = self.brief([*write, *base])
        detail, rep = self.verify(write, brief, base=base, sh="rm src/old.py tests/test_old.py",
                                  git_config=(("diff.renames", "false"),))
        self.assert_passes(detail, rep)
        self.assertEqual(rep["advisory"], [])

    def beside_base_hits(self, *allow):
        base = {"tests/test_old.py": (TEST_HEAD + SKIPPED).replace("skip(", "skipUnless(True, "),
                "src/old.py": OLD_SRC}
        write = {"tests/test_old.py": TEST_HEAD + SKIPPED + SKIPPED.replace("test_a", "test_c"),
                 "src/old.py": OLD_SRC + "\n\ndef halt():\n    os._exit(1)\n"}
        return self.verify(write, self.brief(write, *allow), base=base)

    def test_hits_beside_base_hits(self):
        detail, rep = self.beside_base_hits()
        self.assert_fails(detail, rep, ["tripwire TW1: src/old.py:13 os._exit()",
                                        "tripwire TW4: tests/test_old.py:5 skip marker skip",
                                        "skip added: tests/test_old.py:8 unittest-skip"])

    def test_allow_skip_covers_tw4(self):
        detail, rep = self.beside_base_hits("ALLOW: skip tests/test_old.py", "ALLOW: TW1 src/old.py")
        self.assert_passes(detail, rep)

    def test_git_config_and_unicode_path(self):
        write = {"tests/test_ç.py": TEST_HEAD + SKIPPED, "src/q\"x.py": "x = 1\n"}
        config = (("color.ui", "always"), ("color.diff", "always"), ("diff.srcPrefix", "old/"),
                  ("diff.dstPrefix", "new/"), ("core.quotePath", "true"),
                  ("diff.up.textconv", "sed s/unittest/UNITTEST/"))
        detail, rep = self.verify(write, self.brief(write), base={".gitattributes": "*.py diff=up\n"},
                                  git_config=config)
        self.assertIn("verify-fail", detail)
        self.assertEqual([p for p in rep["problems"] if not p.startswith("files outside EDIT/CREATE: ")],
                         ["tripwires not run on a path git quotes: src/q\\\"x.py",
                          "skip added: tests/test_ç.py:5 unittest-skip"])

    def test_test_globs_decide_what_is_a_test(self):
        write = {"spec/test_a.py": TEST_HEAD + SKIPPED, "tests/data.py": "SKIP = \"self.skipTest(1)\"\n"}
        detail, rep = self.verify(write, self.brief(write), plan=("loop.test_globs=spec/**",))
        self.assert_fails(detail, rep, ["skip added: spec/test_a.py:5 unittest-skip"])


SETUP255 = "mkdir -p .venv && echo ok > .venv/ready"
CASE255 = "<testsuite><testcase classname=\"t\" name=\"a\"%s</testsuite>"
SUITE255 = ("test -f .venv/ready || exit 1; if grep -qs 'x = 1' src/x.py; then printf '%s' > {junit}; "
            "else printf '%s' > {junit}; fi" % (CASE255 % "><failure/></testcase>", CASE255 % "/>"))


class Issue255BaselineSetup(Flow):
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
        self.scenario("green", [green(1), {"hang": True}])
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


class Issue321NoBaseline(Flow):
    """#321: without a baseline row, verify fails on failed or errored visible tests."""

    def run_verify(self, **after):
        cases = "".join(CASE321 % (name, end) for name, end in after.items())
        suite = (f"if grep -qs 'x = 1' src/x.py; then printf '<testsuite>{cases}</testsuite>' > {{junit}}; "
                 "else exit 4; fi")
        self.started("loop.tdd=off", f"loop.suite_junit_cmd={suite}")
        self.assertEqual(self.sql("SELECT count(*) FROM baseline"), [(0,)])
        self.scenario("green", [green(1), {"hang": True}])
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
        self.assertEqual(flow.visible_problems(visible, None), [])
        self.assertEqual(flow.visible_problems(visible, None, ["t.a"]), [])
        want = ["1 expected test id(s) missing from the report: t.gone",
                "1 test(s) not passed (no baseline, so none is excused): t.n skipped"]
        self.assertEqual(flow.visible_problems(visible, None, ["t.n", "t.gone"]), want)
        self.assertEqual(flow.no_baseline_problems(visible, ["t.n", "t.gone"]), want)


class Issue361FailedVerify(Base):
    """A failed `ork verify` takes the earlier pass back (#361), and a `--brief` other than the stored one is
    refused."""
    landing = "local"

    def show(self, aid):
        return json.loads(self.ork("attempt-show", aid))

    def head(self, wt):
        return run("git", "-C", wt, "rev-parse", "HEAD")

    def main_head(self):
        return run("git", "-C", self.repo, "rev-parse", "main")

    def query(self, q, *args):
        with contextlib.closing(sqlite3.connect(os.path.join(self.d, "state", "ork.db"))) as c:
            return c.execute(q, args).fetchall()

    def failures(self, aid):
        return self.query("SELECT COUNT(*) FROM events WHERE ref=? AND kind='verify-failed'", aid)[0][0]

    def drop(self, wt, name):
        os.remove(os.path.join(wt, *name.split("/")))
        subprocess.run(["git", "-C", wt, "commit", "-qam", f"drop {name}"], check=True, env=self.env)
        return self.head(wt)

    def stray(self, wt):
        path = os.path.join(wt, "src", "wip.txt")
        with open(path, "w") as f:
            f.write("wip\n")
        return path

    def brief_with(self, text):
        path = os.path.join(self.d, "other.md")
        with open(path, "w") as f:
            f.write(text)
        return path

    def verified(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        return at["attempt"], at["wt"]

    def test_broken_accept_after_approval_needs_a_new_pass_and_review(self):
        self.task(1)
        at = self.through_review(1)
        aid, wt = at["attempt"], at["wt"]
        before = self.main_head()
        broken = self.drop(wt, "src/t1.txt")
        self.assertIn("VERIFY FAILED", self.ork("verify", aid, code=1))
        row = self.show(aid)
        self.assertEqual((row["state"], row["head"], row["note"]),
                         ("live", broken, f"verify failed at {broken[:12]}"))
        self.ork("land", aid, code=3)
        self.assertEqual(self.main_head(), before)
        self.work(wt, "src/t1.txt")
        self.ork("verify", aid)
        self.ork("land", aid, code=3)
        self.assertEqual(self.main_head(), before)
        self.review(aid, "--round", "1", "--verdict", "pass")
        self.assertIn("MERGED", self.ork("land", aid))
        self.assertEqual(self.show(aid)["state"], "merged")

    def test_failure_on_the_approved_head_takes_the_approval_back(self):
        self.task(1)
        at = self.through_review(1)
        aid, wt = at["attempt"], at["wt"]
        head = self.head(wt)
        self.stray(wt)
        self.assertIn("uncommitted files", self.ork("verify", aid, code=1))
        row = self.show(aid)
        self.assertEqual((row["state"], row["head"]), ("live", head))
        self.ork("land", aid, code=3)

    def test_failure_on_a_verified_attempt_refuses_the_review(self):
        aid, wt = self.verified()
        self.drop(wt, "src/t1.txt")
        self.ork("verify", aid, code=1)
        self.assertEqual(self.show(aid)["state"], "live")
        self.ork("dispatch", aid, "--role", "review", code=3)
        self.ork("review", aid, "--round", "1", "--verdict", "pass", code=3)

    def test_review_block_stays_and_the_round_goes_on(self):
        aid, wt = self.verified()
        self.review(aid, "--round", "1", "--verdict", "block", "--blockers", "1")
        stray = self.stray(wt)
        self.ork("verify", aid, code=1)
        self.assertEqual(self.show(aid)["state"], "review_block")
        os.remove(stray)
        self.work(wt, "src/t1.txt", "fixed\n")
        self.ork("verify", aid)
        stray = self.stray(wt)
        self.ork("verify", aid, code=1)
        self.assertEqual(self.show(aid)["state"], "live")
        os.remove(stray)
        self.work(wt, "src/t1.txt", "repaired\n")
        self.ork("verify", aid)
        self.assertEqual(self.query("SELECT round, verdict FROM reviews WHERE attempt=?", aid), [(1, "block")])
        self.review(aid, "--round", "2", "--verdict", "pass")
        self.assertEqual(self.show(aid)["state"], "approved")

    def test_kept_stays_kept(self):
        aid, wt = self.verified()
        self.ork("attempt-set", aid, "--state", "kept")
        self.stray(wt)
        self.assertIn("VERIFY FAILED", self.ork("verify", aid, code=1))
        self.assertEqual(self.show(aid)["state"], "kept")

    def test_a_different_brief_is_refused_before_any_check(self):
        aid, wt = self.verified()
        checked_head = self.head(wt)
        self.work(wt, "a.txt", "changed\n")
        with open(self.brief) as f:
            wide = f.read().replace("EDIT: src/*", "EDIT: src/*, a.txt")
        out = self.ork("verify", aid, "--brief", self.brief_with(wide), code=3)
        for part in ("T1", "task-add", "brief-check"):
            self.assertIn(part, out)
        self.assertNotIn("VERIFY FAILED", out)
        self.assertNotIn("$ test -f", out)
        row = self.show(aid)
        self.assertEqual((row["state"], row["head"]), ("verified", checked_head))
        self.assertEqual(self.failures(aid), 0)

    def test_the_stored_brief_as_a_file_is_accepted(self):
        aid = self.verified()[0]
        shown = self.ork("attempt-show", aid, "--brief")
        for text in (shown, shown.rstrip("\n"), shown + "\n\n"):
            self.ork("verify", aid, "--brief", self.brief_with(text))
            self.assertEqual(self.show(aid)["state"], "verified")

    def test_a_task_without_a_stored_brief_takes_the_file(self):
        self.ork("task-add", "j", "1", "--title", "task 1", "--accept", "test -f src/t1.txt")
        at = self.start(1, dispatch=False)
        aid = at["attempt"]
        self.work(at["wt"], "src/t1.txt")
        narrow = self.brief_with("EDIT: nothing.txt\nCREATE: none\n")
        self.assertIn("outside EDIT/CREATE", self.ork("verify", aid, "--brief", narrow, code=1))
        self.ork("verify", aid, "--brief", self.brief)
        self.assertEqual(self.show(aid)["state"], "verified")


class Issue361LoopVerify(Flow):
    def test_a_failed_verify_step_makes_the_attempt_live_until_it_passes_again(self):
        aid, wt = self.started("loop.tdd=off")[:2]
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", "! grep -q 'x = 2' src/x.py")
        self.scenario("green", [green(i) for i in range(1, 4)])
        self.scenario("review", [review("pass")] * 2)
        self.scenario("acceptance", [{"out": result(dict(MET, request_met="not met", evidence="no"))},
                                     {"out": result(MET)}])
        self.scenario("distill", [{"out": result({"status": "done", "lessons": [], "reviewer_patterns": []})}])
        self.drive(15)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "green"])
        failed = run("git", "-C", wt, "rev-parse", "HEAD")
        passed = run("git", "-C", wt, "rev-parse", "HEAD^")
        self.assertEqual(self.sql("SELECT state, head, note FROM attempts"),
                         [("live", failed, f"verify failed at {failed[:12]}")])
        self.assertEqual(self.sql("SELECT verified_head FROM loops"), [(passed,)])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        [(head,)] = self.sql("SELECT verified_head FROM loops")
        self.assertNotIn(head, (passed, failed))
        self.assertEqual(self.sql("SELECT state, head FROM attempts WHERE id=?", aid), [("merged", head)])
        self.assertEqual(run("git", "-C", self.repo, "rev-parse", "main^2"), head)

    def test_unverify_moves_only_a_passed_attempt(self):
        aid = self.started()[0]
        self.assertIn("unverify", flow.BOUND)
        self.assertIs(flow.ORK["unverify"], ork.unverify)
        events = "SELECT COUNT(*) FROM events WHERE ref=?"
        for state in ork.FLOW:
            with self.subTest(state=state):
                self.sql("UPDATE attempts SET state=? WHERE id=?", state, aid)
                [(before,)] = self.sql(events, aid)
                with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
                    c.row_factory = sqlite3.Row
                    self.assertIsNone(ork.unverify(c, aid, "0" * 40))
                    c.commit()
                taken_back = state in ("verified", "approved", "pr_open")
                self.assertEqual(self.sql("SELECT state FROM attempts"), [("live" if taken_back else state,)])
                self.assertEqual(self.sql(events, aid) == [(before,)], not taken_back)

    def test_flow_allows_the_way_back_to_live(self):
        for state in ("approved", "review_block", "kept", "failed", "superseded", "discarded", "verified", "live"):
            self.assertIn(state, ork.FLOW["verified"])
        for state in ("approved", "pr_open"):
            self.assertIn("live", ork.FLOW[state])


if __name__ == "__main__":
    unittest.main()
