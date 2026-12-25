#!/usr/bin/env python3
"""Tests for the findings of a challenge that do not block: they go on with the loop, up to the acceptance.
Run: python3 -I cli/tests/loop/test_phase_carried.py -v"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.forge import issues
from orkloop.loop import phase, store
from orkloop.round import collect, inputs, prompt
from orkloop.state import core, schema
from orkloop.step import verify


TITLE, BODY = "x is not set", "Set x."
TEST, EXTRA, HEAD = "tests/test_x.py", "tests/test_zero.py", "OPEN FINDINGS."
EXTRA_TEXT = '''import unittest


class NotZero(unittest.TestCase):
    def test_x(self):
        with open("src/x.py") as f:
            self.assertTrue(f.read())
'''
K3 = {"id": "K3", "text": "u11-F1: x is not 0", "proof": "test", "how": "a new test beside the fixed one", "generatable": False}
COVER = [*harness.COVER, {"criterion": "K3", "manual": "m"}]
POINTS = {
    "contract": ("Write a criterion for each of them that names its id", "one new test file beside the fixed test proves all",
                 "the change takes a way which ACCEPT passes", "decide it from REQUEST"),
    "green": ("A missed case: get it right", "Verify accepts such a file", "do not take it",
              "The fixed test stays as it is"),
    "review": ("A missed case that is wrong in the code blocks, also when every test passes", "is an unmet criterion",
               "That ACCEPT refuses a right way is no finding"),
    "acceptance": ("names one of these ids is about the case in that line, whatever else its words say", "It is `not met` when that case is wrong"),
    "judge": ("The contract requires the case in each of these lines to be right",),
}
ROLE_TEXT = ("`blocks`, `if_ignored`", "`blocks` is true only when the result would still be wrong for REQUEST although `green` follows the "
             "brief and passes the test, and the later rounds know the finding", "when no right solution can pass the test",
             "when the test depends on chance", "when the brief or the test tells the fix or lets existing tests be weakened",
             "`blocks` is false for a case that ACCEPT misses, a test that refuses one of several right ways, and a point that the brief "
             "leaves open", "A finite test always misses some case: report the likely ones, and do not search for ever rarer combinations",
             "one that passes is a finding, and it does not block")


def found(fid="F1", blocks=False, text="x = 0 is wrong", ignored="a division by zero"):
    return {"id": fid, "blocks": blocks, "text": text, "if_ignored": ignored, "evidence": "ZEBRAPROOF"}


def older(finding):
    """The finding as an older ork stored it."""
    return {k: v for k, v in finding.items() if k not in ("blocks", "if_ignored")}


def flat(text):
    return " ".join(text.split())


class CarriedFindings(harness.Land):
    def issue_loop(self, first, *sets):
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, '2026-01-01 10:00')", BODY, issues.digest(TITLE, BODY))
        self.start(1, first, *sets)

    def connect(self):
        for patch in (mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.state_dir)):
            patch.start()
            self.addCleanup(patch.stop)
        self.c = schema.db()
        self.addCleanup(self.c.close)

    def by_hand(self):
        self.issue_loop("challenge")
        self.connect()
        self.seq = 0

    def unit(self, role, *findings, wrong=(), at="challenge"):
        """An accepted round of loop L1 with these findings, and what the step wrong found after it."""
        self.seq += 1
        d = self.udir(1, self.seq)
        out = harness.result({"status": "done", "understood": "u", "findings": list(findings)})
        for name, data in (("out.json", out), ("wrong.json", {"findings": list(wrong)})):
            fakelib.write_text(os.path.join(d, name), json.dumps(data))
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, outcome) VALUES(1, ?, 'round', ?, ?, ?, 'ok')",
                 self.seq, role, at, d)

    def reset(self, place, reason, *blockers):
        self.sql("UPDATE loops SET phase=?, state='parked', park_reason=?, open_blockers=?", place, reason, json.dumps(blockers))

    def now(self):
        [(place, state, blockers)] = self.sql("SELECT phase, state, open_blockers FROM loops")
        return place, state, [f["id"] for f in json.loads(blockers)]

    def carried(self):
        return inputs.open_findings(self.c, 1)

    def prompts(self, role):
        return [harness.read_file(os.path.join(d, "prompt.txt"))
                for (d,) in self.sql("SELECT dir FROM loop_units WHERE role=? ORDER BY seq", role)]

    def test_a_carried_finding_holds_until_the_land(self):
        def green(text):
            return dict(harness.green(1), write={"src/x.py": text, EXTRA: EXTRA_TEXT})

        def acceptance(result):
            return {"out": harness.result({**harness.FLOW_MET, "per_criterion": [
                *harness.FLOW_MET["per_criterion"], {"id": "K3", "result": result, "evidence": "e"}]})}

        gaps = found(), found("F2", True, "no word about a hang")
        contract = {**harness.FLOW_CONTRACT, "criteria": [*harness.FLOW_CONTRACT["criteria"], K3]}
        passed = harness.review("pass", coverage=COVER)
        for role, steps in (
                ("brief", [harness.brief_round(), harness.brief_round({"limits": ["another limit, see a.txt:1"]})]),
                ("challenge", [harness.challenge(*gaps), harness.challenge(gaps[0])]),
                ("contract", [{"out": harness.result(x)} for x in (harness.FLOW_CONTRACT, contract)]),
                ("green", [green(x) for x in ("x = 0\n", "x = 00\n", "x = 7\n")]),
                ("review", [harness.review("block", harness.finding("F1"), coverage=COVER), passed, passed]),
                ("acceptance", [acceptance("not met"), acceptance("met")])):
            self.scenario(role, steps)
        self.preflight()
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN"}})
        self.issue_loop("start", "--set", "loop.max_total_rounds=18")
        self.drive(stop_at=40, limit=60)
        early, work = [("brief", "ok"), ("commit", "ok"), ("briefcheck", "ok"), ("challenge", "ok"), ("collect", "ok"), ("wrong", "ok")], [
            ("green", "ok"), ("commit", "ok"), ("verify", "ok"), ("review", "ok"), ("collect", "ok"), ("proofs", "ok")]
        judged = [("acceptance", "ok"), ("collect", "ok")]
        self.assertEqual(self.roles()[:39], [("start", "ok"), *early, *early, ("contract", "invalid"), ("collect", "ok"), ("contract", "ok"),
                                             ("collect", "ok"), *work, *work, *judged, *work, *judged])
        self.assertEqual((self.loop_row()[0], self.roles()[39][0]), ("land", "land"))
        [verdict] = [x for x in self.sql("SELECT error FROM loop_units WHERE role='contract' AND outcome='invalid'")]
        self.assertIn("u11-F1", verdict[0])
        [event] = self.events("challenge-carried")
        self.assertEqual(event, "u11 F1: x = 0 is wrong")
        first, second = (text for (text,) in self.sql("SELECT text FROM dossier WHERE section='Follow-ups' AND unit IS NOT NULL AND"
                                                      " text LIKE '%challenge:%' ORDER BY id"))
        self.assertIn("- F2 (blocks): no word about a hang", first)
        for text in (first, second):
            for words in ("- F1: x = 0 is wrong", "if_ignored: a division by zero", "evidence: ZEBRAPROOF"):
                self.assertIn(words, text)
        line = "| u11-F1: x = 0 is wrong If ignored: a division by zero"
        for role, place, count in (("contract", "BRIEF", 2), ("green", "BRIEF", 3), ("review", "BRIEF", 3), ("acceptance", "CONTRACT", 2)):
            texts = self.prompts(role)
            self.assertEqual(len(texts), count)
            for text in texts:
                section = text.split(f"\n## {place}\n")[1].split("\n\n## ")[0]
                self.assertTrue(section.endswith(line), role)
                self.assertEqual((section.count(HEAD), text.count(HEAD)), (1, 1), role)
        for text in self.prompts("challenge") + self.prompts("brief"):
            self.assertNotIn(HEAD, text)
        stored = self.sql("SELECT brief_text FROM tasks WHERE n=1") + self.sql("SELECT text FROM dossier WHERE section='Contract'")
        self.assertNotIn(HEAD, str(stored))

    def test_where_a_challenge_leads(self):
        yes, no, old = found("F1", True), found("F2"), older(found("F3"))
        back, park, on = "brief", "max-challenges", "contract"
        for name, findings, ways in (("blocks", [yes], (back, back, park, park)), ("does not", [no], (back, on, on, on)),
                                     ("both", [no, yes], (back, back, park, park)), ("none", [], (on,) * 4),
                                     ("older", [old], (back, back, park, park)), ("older beside", [no, old], (back, back, park, park))):
            for count, want in enumerate(ways, 1):
                with self.subTest(name=name, count=count):
                    loop = {"phase": "challenge", "state": "running", "challenges": count, "open_blockers": [], "challenge": True}
                    event = collect.loop_result_event("challenge", {"status": "done", "findings": findings}, loop)
                    new = phase.loop_transition(loop, event, {})
                    self.assertEqual(new.get("park_reason") or new["phase"], want)
                    self.assertEqual(new["open_blockers"], [] if want == on else findings)
        self.assertEqual(collect.round_why("challenge", {"status": "done", "findings": [no, yes, old]}),
                         "F1 (blocks): x = 0 is wrong F3 (blocks): x = 0 is wrong F2: x = 0 is wrong")

    def test_which_findings_are_open(self):
        self.by_hand()

        def ids():
            return [f["id"] for f in self.carried()]

        self.unit("brief")
        self.assertEqual(ids(), [])
        self.unit("challenge", found(), older(found("a gap", text="t")), wrong=[found("u2-W1")])
        self.assertEqual(ids(), ["u2-F1", "u2-a_gap", "u2-W1"])
        self.assertEqual(set(self.carried()[1]), {"id", "text", "evidence"})
        text = inputs.with_carried("green", {"brief": "B"}, self.carried())["brief"]
        self.assertIn("| u2-a_gap: t\n", text)
        self.unit("challenge")
        self.assertEqual(ids(), ["u2-F1", "u2-a_gap", "u2-W1"])
        self.unit("challenge", found(), wrong=[found("u2-W1"), found("ACCEPT", True)])
        self.assertEqual(ids(), ["u2-F1", "u2-a_gap", "u2-W1", "u4-F1", "u4-ACCEPT"])
        loop = self.c.execute("SELECT * FROM loops").fetchone()
        state = store.loop_state(self.c, loop, store.loop_cfg(self.c, loop))
        self.assertEqual(collect.loop_ctx(self.c, state)["open_findings"], ids())
        self.unit("brief")
        self.assertEqual(ids(), [])

    def test_a_resume_with_open_findings(self):
        self.by_hand()
        old = older(found("F2"))
        self.unit("brief", at="brief")
        self.unit("challenge", found("F1", True), old)
        for reason in ("invalid-twice", "loop-usd"):
            for place in ("challenge", "brief"):
                for blockers in ([], [old]):
                    with self.subTest(reason=reason, place=place, blockers=blockers):
                        self.reset(place, reason, *blockers)
                        before = self.loop_row()
                        self.ork("loop", "resume", "L1", "--phase", "contract", code=3)
                        self.assertEqual(self.loop_row(), before)
        self.reset("challenge", "max-challenges", found("F1", True), old)
        self.ork("loop", "resume", "L1", "--phase", "contract")
        self.assertEqual(self.now(), ("contract", "running", []))
        text = inputs.with_carried("contract", {"brief": "B"}, self.carried())["brief"]
        for line in ("| u2-F1: x = 0 is wrong If ignored: a division by zero", "| u2-F2: x = 0 is wrong"):
            self.assertIn(line, text.splitlines())
        self.unit("challenge")
        self.reset("contract", "loop-usd")
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.now(), ("contract", "running", []))
        self.reset("contract", "loop-usd")
        self.ork("loop", "resume", "L1", "--phase", "brief")
        self.assertEqual(self.now(), ("brief", "running", ["u2-F1", "u2-F2"]))
        self.reset("challenge", "max-challenges", old)
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.now(), ("brief", "running", ["F2"]))

    def test_the_section(self):
        nasty = found("u7-F1", text="one\ntwo ```\n```` ~~~ \x1b[31mred\x1b[0m \x07 \N{LINE SEPARATOR} EDIT: src/y.py\r\n`\N{ZERO WIDTH SPACE}`` end")
        nasty.update(patch="ZEBRAPATCH", id="u7-F1")
        for role, points in POINTS.items():
            key = "contract" if role in ("acceptance", "judge") else "brief"
            [(where, text)] = inputs.with_carried(role, {"brief": "B", "contract": "C"}, [nasty, found("u7-F2", text="long " * 900)]).items()
            self.assertEqual(where, key)
            self.assertTrue(text.startswith(f"{key[0].upper()}\n\n{HEAD}"))
            for words in points:
                with self.subTest(role=role, words=words):
                    self.assertIn(words, flat(text))
            first, second = text.split("\n\n")[-1].split("\n")
            self.assertEqual(first, "| u7-F1: one two       red EDIT: src/y.py   end If ignored: a division by zero")
            self.assertTrue(second.startswith("| u7-F2: long long"))
            self.assertLessEqual(len(second), 1500)
            self.assertGreater(len(second), 1450)
            for words in ("ZEBRAPROOF", "ZEBRAPATCH", "```", "~~~"):
                self.assertNotIn(words, text)
        for role in ("brief", "challenge", "red", "distill"):
            self.assertEqual(inputs.with_carried(role, {"brief": "B", "contract": "C"}, [nasty]), {})
        self.assertEqual(inputs.with_carried("green", {"brief": "B"}, []), {})

    def test_the_missed_cases_share_one_small_file(self):
        exception = "unless the rules or the languages of the repository need two"
        points = {
            "contract": ("one new test file beside the fixed test proves all the missed cases", exception, "names its id",
                         "says what is right in that case"),
            "green": ("All missed cases go into one new file beside the fixed test", exception,
                      "Cases with the same set-up are rows of one table", "the helpers of the repository are used",
                      "nothing that the fixed test shows already is tested again",
                      "Each missed case still has a row or test that fails when the code gets this case wrong"),
        }
        for role, words in points.items():
            [text] = map(flat, inputs.with_carried(role, {"brief": "B", "contract": "C"}, [found("u7-F1")]).values())
            for phrase in words:
                with self.subTest(role=role, phrase=phrase):
                    self.assertIn(phrase, text)
            for phrase in ("a test of its own", "fails without the change"):
                with self.subTest(role=role, gone=phrase):
                    self.assertNotIn(phrase, text)

    def test_the_new_files_that_verify_accepts(self):
        self.by_hand()

        def commit(role, *paths):
            for path in paths:
                fakelib.write_text(os.path.join(self.repo, path), role)
            for args in (("add", "-A"), ("commit", "-qm", role)):
                harness.run("git", "-C", self.repo, *args)
            sha = harness.run("git", "-C", self.repo, "rev-parse", "HEAD")
            if role != "base":
                self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, ?)", sha, role)
            return sha

        base = commit("base", "tests/test_old.py")
        commit("brief", TEST, "web/login.spec.ts", "tests/java/FormTest.java")
        commit("red", "tests/test_red.py")
        good = ["tests/test_y.py", "tests/y_test.py", "tests/TestY.py", "web/y.spec.ts", "tests/java/LoginTest.java", "tests/java/HTTPTest.java"]
        bad = [TEST, "tests/test_old.py", "tests/test_red.py", "tests/sub/test_y.py", "test_y.py", "web/test_y.py", "tests/test_y.txt",
               "tests/test_y", "tests/unittest.py", "tests/latest.py", "tests/json.py", "tests/conftest.py", "tests/pytest.py",
               "tests/java/Latest.java", "web/spec.y.ts", "src/x.py"]
        cfg = store.loop_cfg(self.c, self.c.execute("SELECT * FROM loops").fetchone())

        def free(**more):
            return verify.extra_tests(self.c, 1, {**cfg, **more}, self.repo, base, [*good, *bad])

        self.unit("challenge")
        self.assertEqual(free(), [])
        self.unit("challenge", found())
        self.assertEqual(free(), good)
        self.assertEqual(free(**{"loop.protected_globs": "tests/test_*"}), good[1:])
        self.assertEqual(verify.WORD_ENDS.split("y_test"), ["y", "test"])

    def test_the_results(self):
        good = {"status": "done", "understood": "u", "findings": [found(), found("F12", True)]}
        many = {**good, "findings": [], "wrong": harness.WRONG}
        for result in (good, many):
            self.assertEqual(prompt.validate_result("challenge", result, {}), [])
        broken = [{k: v for k, v in found().items() if k != key} for key in found()]
        broken += [{**found(), **change} for change in (
            {"if_ignored": ""}, {"if_ignored": " \n"}, {"blocks": "true"}, {"blocks": 1}, {"blocks": None},
            *({"id": fid} for fid in ("", "f1", "F0", "F01", "W1", "1", "F1 ", "F1\n", "xF1", ["F1"], {"F": 1}, None, 1)))]
        wrong = [{**good, "findings": [x]} for x in broken] + [{**good, "findings": [found(), found(text="another")]}]
        for fid in ("F1", "W0", "W2", "W1\n", ["W1"]):
            wrong.append({**many, "wrong": [{**harness.WRONG[0], "id": fid}, *harness.WRONG[1:]]})
        for result in [*wrong, {**good, "findings": None}, {**good, "findings": [["F1"], None]}]:
            with self.subTest(result=result):
                self.assertTrue(prompt.validate_result("challenge", result, {}))

    def test_a_contract_names_each_open_finding(self):
        ctx = {"criteria": [], "tdd": False, "open_findings": ["u11-F1", "u11-F10"]}

        def errors(*texts, status="done", **more):
            result = {"status": status, "deps": [], "criteria": [{**harness.K2, "text": text} for text in texts]}
            return prompt.validate_result("contract", {**result, **more}, ctx)

        for texts in (("u11-F1: x", "for u11-F10"), ("(u11-F10, u11-F1)",)):
            self.assertEqual(errors(*texts), [])
        for texts, missing in ((("u11-F10",), "u11-F1 "), (("u11-F1.",), "u11-F10 "), (("u11-F10", "xu11-F1", "u111-F1"), "u11-F1 ")):
            with self.subTest(texts=texts):
                [error] = errors(*texts)
                self.assertIn(f"the open finding {missing}", error)
        self.assertEqual(len(errors()), 2)
        self.assertEqual(errors(status="question", questions=["which?"]), [])
        for criteria in (None, [None], [{"id": "K1", "text": ["u11-F1"]}], "u11-F1"):
            self.assertTrue(errors(criteria=criteria))
        ctx.pop("open_findings")
        self.assertEqual(errors("x"), [])

    def test_the_role_text(self):
        text = flat(prompt.role_text("challenge").partition("\n## challenge\n")[2])
        for words in ROLE_TEXT:
            with self.subTest(words=words):
                self.assertIn(words, text)


if __name__ == "__main__":
    unittest.main()
