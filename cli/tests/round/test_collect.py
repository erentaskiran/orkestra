#!/usr/bin/env python3
"""Tests for cli/orkloop/round/collect.py.
Run: python3 -I cli/tests/round/test_collect.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import collect


class UnitCollect(harness.Rounds):
    """V-Q3b, V-L2 (rounds), V-L4: collect a finished unit, advance the loop, retry an invalid result once."""

    def test_runner_killed_unit_finishes(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"sleep": 30, "out": harness.result({"status": "done", "summary": "s", "disputes": []},
                                                            usd=0.5)}])
        self.tick()
        self.active("ork-L1-u1")
        self.until(lambda: self.calls("claude"), "green started")
        self.assertFalse(os.path.exists(os.path.join(self.udir(1, 1), "rc")))
        self.advance(30)
        self.round(1, 1)
        [u] = self.show()["units"]
        self.assertEqual((u["outcome"], u["usd"], u["tokens"]), ("ok", 0.5, 120))
        self.assertEqual(self.loop_row(), ("verify", "running", None, 1, 0.5, 120))
        self.assertEqual(len(self.calls("claude")), 1)
        self.assertTrue(os.path.exists(os.path.join(self.udir(1, 1), "out.json")))
        self.assertEqual(harness.run("git", "-C", self.repo, "status", "--porcelain"), "")
        self.tick()
        self.assertEqual(len(self.calls("systemd_run")), 1)

    def test_every_round_a_new_session(self):
        self.start(1, None, "--set", "loop.tdd=off")
        self.scenario("contract", [{"out": harness.result({"status": "done", "criteria": [
            {"id": "K1", "text": "t", "proof": "test", "how": "h", "generatable": False}], "deps": []})}])
        self.scenario("green", [{"out": harness.result({"status": "blocked", "summary": "stuck", "disputes": []})},
                                {"out": harness.result({"status": "done", "summary": "s", "disputes": []})}])
        self.tick()
        self.round(1, 1)
        self.round(1, 2)
        self.round(1, 3)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(1,)])
        calls, units = self.calls("claude"), self.show()["units"]
        self.assertEqual([c["role"] for c in calls], ["contract", "green", "green"])
        self.assertEqual([u["session"] for u in units], [c["session"] for c in calls])
        self.assertEqual(len({c["session"] for c in calls}), 3)
        self.assertEqual([u["config_dir"] for u in units], [c["env"]["CLAUDE_CONFIG_DIR"] for c in calls])
        self.assertEqual(len({u["config_dir"] for u in units}), 3)
        for c, u in zip(calls, units):
            self.assertEqual(c["violations"], [])
            self.assertTrue(os.path.isfile(os.path.join(u["config_dir"], "settings.json")))
        self.assertIn("K1 [test] t (how: h)", calls[1]["prompt"])

    def review(self, steps):
        self.start(1, "review", "--set", "loop.tdd=on")
        self.scenario("review", steps)
        self.tick()

    def test_invalid_then_valid(self):
        self.review([{"out": harness.result({"status": "done", "findings": [], "gaming_check": []})},
                     {"out": harness.result({"status": "done", "verdict": "pass", "findings": [], "gaming_check": []})}])
        self.round(1, 1)
        u1, u2 = self.show()["units"]
        self.assertEqual((u1["outcome"], u2["outcome"]), ("invalid", None))
        self.assertEqual(self.sql("SELECT retry_of FROM loop_units WHERE seq=2"), [(1,)])
        self.round(1, 2)
        self.until(lambda: len(self.calls("claude")) == 3, "acceptance started")
        p1, p2 = [c["prompt"] for c in self.calls("claude") if c["role"] == "review"]
        self.assertNotIn("VALIDATION ERRORS", p1)
        self.assertIn("## VALIDATION ERRORS (L4)", p2)
        self.assertIn("$: missing required field 'verdict'", p2)
        self.assertEqual(self.show()["units"][1]["outcome"], "ok")
        self.assertEqual(self.loop_row()[:2], ("acceptance", "running"))

    def test_invalid_twice_parks(self):
        bad = {"out": harness.result({"status": "blocked"})}
        self.review([bad, bad])
        self.round(1, 1)
        self.round(1, 2)
        self.assertEqual(self.loop_row()[:3], ("review", "parked", "invalid-twice"))
        self.tick()
        self.assertEqual(len(self.show()["units"]), 2)

    def test_budget_hit_is_not_a_validation_retry(self):
        hit = {"out": {"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "total_cost_usd": 5}}
        self.review([hit, hit])
        self.round(1, 1)
        self.assertEqual(self.show()["units"][0]["outcome"], "budget-hit")
        self.round(1, 2)
        self.assertNotIn("VALIDATION ERRORS", self.calls("claude")[1]["prompt"])
        self.assertEqual(self.loop_row()[:3], ("review", "parked", "budget-hit-twice"))


class Classify(harness.Rounds):
    """Design §4's table (unit) and V-S3: policy and no-sandbox park without a retry."""

    def test_table(self):
        ork = harness.load_ork()
        ok = json.dumps(harness.result({"status": "done"}))
        rows = [
            (ok, "", 0, "ok"),
            ("noise\n" + ok + "\n", "", 0, "ok"),
            (json.dumps({"subtype": "error_max_budget_usd", "is_error": True}), "", 1, "budget-hit"),
            (json.dumps({"is_error": True, "api_error_status": 429}), "", 1, "provider-limit"),
            (json.dumps({"is_error": True, "api_error_status": 529}), "", 1, "provider-limit"),
            (json.dumps({"is_error": True, "terminal_reason": "usage limit reached"}), "", 1, "provider-limit"),
            (json.dumps({"is_error": True, "safety_stops": ["cyber"]}), "", 1, "policy"),
            (json.dumps({"is_error": True, "stop_reason": "refusal"}), "", 1, "policy"),
            (json.dumps({"is_error": True, "terminal_reason": "usage policy violation"}), "", 1, "policy"),
            (json.dumps({"is_error": True, "terminal_reason": "usage limit reached"}), "", 1, "provider-limit"),
            (json.dumps({"is_error": True, "terminal_reason": "blocked by content policy"}), "", 1, "policy"),
            ("garbage " + json.dumps({"is_error": True, "safety_stops": ["x"]}) + " trailing", "", 1, "policy"),
            ("", "Error: sandbox required but unavailable: bwrap not found\n", 1, "no-sandbox"),
            (json.dumps({"is_error": True, "result": "Error: sandbox required but unavailable: bwrap not found"}), "",
             1, "no-sandbox"),
            (json.dumps({"is_error": True, "result": "boom"}), "", 1, "failed"),
            (json.dumps({"subtype": "success"}), "", 0, "failed"),
            ("not json", "", 0, "failed"),
            ("", "", 124, "timeout"),
            (ok, "", 137, "timeout"),
        ]
        for out, err, rc, want in rows:
            with self.subTest(out=out, err=err, rc=rc):
                self.assertEqual(collect.classify_round(out, err, rc)[0], want)

    def test_policy_and_no_sandbox_park(self):
        cases = [
            ("policy", {"out": {"type": "result", "is_error": True, "safety_stops": ["cyber"]}}),
            ("policy", {"out": {"type": "result", "is_error": True, "stop_reason": "refusal"}}),
            ("policy", {"out": {"type": "result", "is_error": True, "terminal_reason": "refused by content policy"}}),
            ("policy", {"out": "partial line\n" + json.dumps({"is_error": True, "safety_stops": ["x"]}) + "\nEOF"}),
            ("no-sandbox", {"sh": "echo 'bwrap: setting up uid map: Permission denied'", "out": "", "rc": 1}),
            ("no-sandbox", {"out": "error}\n" + json.dumps({
                "is_error": True, "result": "Error: sandbox required but unavailable: bwrap not found"}) + "\n}",
                            "rc": 1}),
        ]
        self.scenario("contract", [step for _, step in cases])
        for n, (reason, _) in enumerate(cases, 1):
            with self.subTest(n=n, reason=reason):
                if n > 1:
                    self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
                lid = self.start(n)
                self.tick()
                self.round(lid, 1)
                self.assertEqual(self.loop_row(lid)[:3], ("contract", "parked", reason))
                self.assertEqual([u["outcome"] for u in self.show(lid)["units"]], [reason])
                self.tick()
                self.assertEqual(len(self.show(lid)["units"]), 1)
        self.assertEqual(len(self.calls("claude")), len(cases))
        self.assertNotIn("VALIDATION ERRORS", json.dumps(self.calls("claude")))


class Issue73NoSandboxWording(harness.Rounds):
    """#73: no-sandbox only for the CLI's fatal sandbox-unavailable wording and ork's outer bwrap failing to start
    (a stderr line starting "bwrap: "); a round that merely mentions sandbox next to failed is failed and retried."""

    FATAL = [
        "Error: sandbox required but unavailable: bwrap not found",
        "sandbox unavailable detail: no bwrap",
        "The sandbox cannot run on this machine yet: missing bwrap",
        "ERROR: Sandbox Required But Unavailable: x",
    ]
    STDERR_ONLY = ["Sandbox needs bwrap. Set sandbox.failIfUnavailable=false to allow unsandboxed execution."]

    @staticmethod
    def err_result(text):
        return json.dumps({"is_error": True, "result": text})

    def test_fatal_wording_is_no_sandbox(self):
        ork = harness.load_ork()
        rows = [("", "Error: sandbox required but unavailable: bwrap not found\n"),
                (self.err_result("Error: sandbox required but unavailable: bwrap not found"), ""),
                ("", "bwrap: setting up uid map: Permission denied\n"),
                ("", "noise\nbwrap: setting up uid map: Permission denied\n")]
        for text in self.FATAL:
            rows += [("", text + "\n"), (self.err_result(text), "")]
        rows += [("", text + "\n") for text in self.STDERR_ONLY]
        for out, err in rows:
            with self.subTest(out=out, err=err):
                got = collect.classify_round(out, err, 1)
                self.assertEqual(len(got), 3)
                self.assertEqual(got[0], "no-sandbox")
                self.assertIsInstance(got[2], str)
                self.assertTrue(got[2])

    def test_mentions_are_failed(self):
        ork = harness.load_ork()
        rows = [(self.err_result("tests/test_sandbox.py::test_x FAILED"), ""),
                (self.err_result("the sandbox test failed"), ""),
                ("", "[Sandbox] cannot look into /x, so sandboxed commands cannot write there\n"),
                (self.err_result("boom"), "[Sandbox] cannot look into /x, so sandboxed commands cannot write there\n"),
                ("", "[Sandbox] cannot resolve the deny rule for /y\n"),
                (self.err_result("boom"), "[Sandbox] cannot resolve the deny rule for /y\n"),
                ("", "test_sandbox ... unable to connect\n"),
                (self.err_result("boom"), "test_sandbox ... unable to connect\n"),
                ("", "the sandbox failed to start: bwrap: setting up uid map\n"),
                (self.err_result("bwrap: setting up uid map: Permission denied"), "")]
        for out, err in rows:
            with self.subTest(out=out, err=err):
                self.assertEqual(collect.classify_round(out, err, 1)[0], "failed")

    def test_sandbox_test_failure_is_retried(self):
        lid = self.start()
        self.scenario("contract", [
            {"out": {"type": "result", "is_error": True, "result": "tests/test_sandbox.py::test_x FAILED"}, "rc": 1},
            {"out": harness.result({"status": "done", "criteria": [], "deps": []})}])
        self.tick()
        self.round(lid, 1)
        self.assertEqual(self.show(lid)["units"][0]["outcome"], "failed")
        self.assertNotEqual(self.loop_row(lid)[2], "no-sandbox")
        self.round(lid, 2)
        self.assertEqual(len([c for c in self.calls("claude") if c.get("role") == "contract"]), 2)
        self.assertNotEqual(self.loop_row(lid)[2], "no-sandbox")


class Issue300NoSandboxQuote(harness.Rounds):
    """#300: the fatal sandbox wording counts anywhere in stderr and terminal_reason, but in the result text only at
    the start of a line, so a round that quotes it inside a sentence is failed and retried, not parked."""

    QUOTED = [
        'I traced it: the CLI prints "sandbox required but unavailable" when bwrap is missing; tests fail',
        "Fixed the regex. The CLI prints `Error: sandbox required but unavailable: bwrap not found` on stderr.",
        "Note: sandbox.failIfUnavailable=false to allow unsandboxed execution is only a hint",
        "Summary\n- the round quoted 'The sandbox cannot run on this machine yet: x' from the docs\n- tests fail",
        "two failures:\n  1. test_x: sandbox unavailable detail: is not parsed\nexit 1",
        "Errors: sandbox required but unavailable was quoted here",
        "Sandbox needs bwrap. Set sandbox.failIfUnavailable=false to allow unsandboxed execution.",
        "Seen:\n- Error: sandbox required but unavailable: bwrap not found",
        "Seen:\n> Error: sandbox required but unavailable: bwrap not found",
    ]

    @staticmethod
    def err_result(text, **over):
        return json.dumps(dict({"is_error": True, "result": text}, **over))

    def test_quoted_phrase_in_result_is_failed(self):
        ork = harness.load_ork()
        for text in self.QUOTED:
            for err in ("", "warning: noise\n"):
                with self.subTest(text=text, err=err):
                    self.assertEqual(collect.classify_round(self.err_result(text), err, 1)[0], "failed")

    def test_phrase_at_line_start_in_result_is_no_sandbox(self):
        ork = harness.load_ork()
        for text in ["Error: sandbox required but unavailable: bwrap not found",
                     "noise\nError: sandbox required but unavailable: bwrap not found\nmore",
                     "  sandbox required but unavailable: bwrap not found",
                     "ERROR: Sandbox Required But Unavailable: x",
                     "error:sandbox unavailable detail: no bwrap",
                     "first line\nThe sandbox cannot run on this machine yet: missing bwrap"]:
            with self.subTest(text=text):
                got = collect.classify_round(self.err_result(text), "", 1)
                self.assertEqual(got[0], "no-sandbox")
                self.assertIsInstance(got[2], str)
                self.assertTrue(got[2].strip())

    def test_stderr_and_terminal_reason_match_anywhere(self):
        ork = harness.load_ork()
        rows = [(self.err_result(self.QUOTED[0]), "warning: x\nError: sandbox required but unavailable: no socat\n"),
                ("", "warning: x\nsandbox: the sandbox cannot run on this machine yet: missing bwrap\n"),
                ("", "Sandbox needs bwrap. Set sandbox.failIfUnavailable=false to allow unsandboxed execution.\n"),
                (self.err_result("boom", terminal_reason="startup: sandbox required but unavailable"), "")]
        for out, err in rows:
            with self.subTest(out=out, err=err):
                self.assertEqual(collect.classify_round(out, err, 1)[0], "no-sandbox")

    def test_quoting_round_is_retried(self):
        lid = self.start()
        self.scenario("contract", [
            {"out": {"type": "result", "is_error": True, "result": self.QUOTED[0]}, "rc": 1},
            {"out": harness.result({"status": "done", "criteria": [], "deps": []})}])
        self.tick()
        self.round(lid, 1)
        self.assertEqual(self.show(lid)["units"][0]["outcome"], "failed")
        self.assertNotEqual(self.loop_row(lid)[1], "parked")
        self.round(lid, 2)
        self.assertEqual(len([c for c in self.calls("claude") if c.get("role") == "contract"]), 2)
        self.assertEqual([u["outcome"] for u in self.show(lid)["units"]][:2], ["failed", "ok"])
        self.assertNotEqual(self.loop_row(lid)[2], "no-sandbox")


class PermissionDenials(harness.Rounds):
    """#89: a round whose CLI result lists permission_denials did not see what it needed: it fails (not ok),
    its reason names the denied tool and paths, and the dossier's Rounds carry it to the next round (D9)."""

    def denial(self, path):
        return {"tool_name": "Read", "tool_use_id": "toolu_1", "tool_input": {"file_path": path}}

    def test_green_round_with_denials_fails_and_the_retry_sees_why(self):
        path = os.path.join(self.repo, "src", "mathx.py")
        lid = self.start(1, "green")
        self.scenario("green", [{"out": harness.result({"status": "done", "summary": "s"},
                                                permission_denials=[self.denial(path)])}])
        self.tick()
        self.round(lid, 1)
        [(outcome, err)] = self.sql("SELECT outcome, error FROM loop_units WHERE loop=? AND seq=1", lid)
        self.assertEqual(outcome, "failed")
        self.assertEqual(err, f"permission_denials: Read {path}")
        [(author, text)] = self.sql("SELECT author, text FROM dossier WHERE loop=? AND section='Rounds'", lid)
        self.assertEqual((author, text), ("ork", f"u1 green failed: permission_denials: Read {path}"))
        self.wait_rc(lid, 2)
        retry = self.calls("claude")[1]
        self.assertEqual(retry["role"], "green")
        self.assertIn(f"u1 green failed: permission_denials: Read {path}", retry["prompt"])

    def test_bash_denial_is_an_event_not_a_failure(self):
        """D19: a Bash deny-rule hit (git commit, ork.py, ...) is an expected guard hit: the round stays ok and
        a permission-denied event records the command."""
        lid = self.start(1, "green")
        bash = {"tool_name": "Bash", "tool_use_id": "toolu_2", "tool_input": {"command": "git commit -m x"}}
        self.scenario("green", [{"out": harness.result({"status": "done", "summary": "s", "disputes": []},
                                                permission_denials=[bash])}])
        self.tick()
        self.round(lid, 1)
        [(outcome, err)] = self.sql("SELECT outcome, error FROM loop_units WHERE loop=? AND seq=1", lid)
        self.assertEqual((outcome, err), ("ok", None))
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='permission-denied'"),
                         [("u1 green Bash git commit -m x",)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM dossier WHERE loop=? AND section='Rounds'", lid), [(0,)])

    def test_classification(self):
        harness.load_ork()
        ok = harness.result({"status": "done"})
        self.assertEqual(collect.classify_round(json.dumps(dict(ok, permission_denials=[])), "", 0)[0], "ok")
        self.assertEqual(collect.classify_round(json.dumps(ok), "", 0)[0], "ok")
        bash = {"tool_name": "Bash", "tool_input": {"command": "cat /x"}}
        self.assertEqual(collect.classify_round(json.dumps(dict(ok, permission_denials=[bash, "odd"])), "", 0)[0],
                         "ok")
        denied = dict(ok, permission_denials=[bash, {"tool_name": "Grep", "tool_input": {"pattern": "p"}},
                                              {"tool_name": "Edit", "tool_input": {"file_path": "/a"}}])
        outcome, r, err = collect.classify_round(json.dumps(denied), "", 0)
        self.assertEqual((outcome, r["total_cost_usd"]), ("failed", 0.25))
        self.assertEqual(err, 'permission_denials: Grep {"pattern": "p"}; Edit /a')
        self.assertEqual(collect.loop_denials(denied), (['Grep {"pattern": "p"}', "Edit /a"], ["Bash cat /x"]))


class Issue468OwnOutput(unittest.TestCase):
    """#468: the CLI tells the model to read the stored output of a long command; that refused Read of the round's
    own session is recorded and fails no round. Every other refused file is still a failure."""

    ROOT = "/h/sessions/L1/u2/projects/-h-wt-T1-1"
    OWN = f"{ROOT}/s-1/tool-results/b1.txt"

    def collected(self, *calls, **over):
        harness.load_ork()
        denials = [{"tool_name": tool, "tool_input": {"file_path": path}} for tool, path in calls]
        out = harness.result({"status": "done"}, **{"session_id": "s-1", "permission_denials": denials, **over})
        return collect.classify_round(json.dumps(out), "", 0)

    def test_own_stored_output_is_no_failure_and_is_recorded(self):
        outcome, r, err = self.collected(("Read", self.OWN), ("Read", self.OWN))
        self.assertEqual((outcome, err), ("ok", ""))
        self.assertEqual(collect.loop_denials(r), ([], [f"Read {self.OWN}"] * 2))

    def test_any_other_refused_file_fails(self):
        for tool, path in (("Read", f"{self.ROOT}/s-2/tool-results/b1.txt"), ("Read", f"{self.ROOT}/s-1.jsonl"),
                           ("Read", f"{self.ROOT}/s-2.jsonl"),
                           ("Read", f"{self.ROOT}/s-1/tool-results"), ("Read", f"{self.ROOT}/s-1/subagents/a.jsonl"),
                           ("Read", f"{self.ROOT}/s-1/tool-results/../../s-2.jsonl"),
                           ("Read", f"{self.ROOT}/s-1/tool-results/.."), ("Read", "/h/.claude/.credentials.json"),
                           ("Read", "/h/sessions/L1/u2/.claude.json"), ("Edit", self.OWN), ("Write", self.OWN),
                           ("Grep", self.OWN)):
            with self.subTest(tool=tool, path=path):
                outcome, _r, err = self.collected(("Read", self.OWN), (tool, path))
                self.assertEqual((outcome, err), ("failed", f"permission_denials: {tool} {path}"))

    def test_a_result_without_a_session_owns_nothing(self):
        for session in (None, ""):
            with self.subTest(session=session):
                self.assertEqual(self.collected(("Read", self.OWN), session_id=session)[0], "failed")


class Issue258LoneSurrogate(harness.Claims):
    """#258: a surrogate without its pair in a round's result is replaced where the result is read, so storing it
    cannot raise and park the loop with loop-error."""

    def test_only_a_surrogate_without_its_pair_is_replaced(self):
        for escaped, want in ((r"a\ud800b", "a?b"), (r"\uDC00", "?"), (r"\ud83d\ude00", "\U0001f600"),
                              (r"\ud83d\ud83d\ude00", "?\U0001f600"), (r"\\ud800 \u00fc", r"\ud800 ü")):
            with self.subTest(escaped=escaped):
                self.assertEqual(collect.loop_json(f'{{"k\\ud800": ["{escaped}", 1, null, 0.5]}}'),
                                 {"k?": [want, 1, None, 0.5]})
        self.assertEqual(collect.loop_json(r'noise {"a": "\ud800"} noise'), {"a": "?"})

    def test_a_claim_with_one_is_stored_and_the_loop_goes_on(self):
        self.start()
        self.proposed(harness.claim(title="a\ud800", body="b\udc00", evidence="src/m.txt:1 \ud800"))
        self.assertEqual(self.sql("SELECT title, body, evidence, state FROM claims"),
                         [("a?", "b?", "src/m.txt:1 ?", "proposed")])
        self.assertEqual(self.loop_row()[1:3], ("paused", None))
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE loop=1"), [("ok",)])
        self.assertEqual(self.events("loop-error"), [])


if __name__ == "__main__":
    unittest.main()
