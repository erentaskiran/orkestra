#!/usr/bin/env python3
"""Tests for the phase challenge: a fresh read-only round between the brief of an issue and its contract.
Run: python3 -I cli/tests/loop/test_phase_challenge.py -v"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues
from orkloop.loop import issue, phase, store
from orkloop.round import inputs, launch, prompt
from orkloop.state import config, core, schema
from orkloop.step import briefing


TITLE, BODY = "x is not set", "Set x."
HANG = [{"hang": True}]
CHECKED = ["brief", "commit", "briefcheck"]
SECRETS = ("ZEBRATEXT", "ZEBRAPROOF", "ZEBRADECISION", "ZEBRALESSON", "ZEBRAPATTERN")
ROLE_TEXT = {
    "K25": ("from BRIEF alone", "what must change, and how one sees it", "Where you had to guess, that is a finding",
            "Compare BRIEF with REQUEST", "something asked for that no requirement holds", "a limit that excuses it",
            "a requirement that nobody asked for", "What USER NOTES or ORCHESTRATOR NOTES decide is settled"),
    "K26": ("does the test fail for the reason in the brief?", "tells the fix, or prescribes a way without need",
            "refuse a right solution, because it checks the way, a private name or a text that nobody promised",
            "Can it pass at all?", "a quick right solution in a copy of the repository below $TMPDIR",
            "without network and home", "the checks of the repository for test files, or its oldest language version",
            "because `green` cannot repair it", "sleep, or hang on time, chance or order",
            "Try the present code and the test in cases that the author did not name, in a copy below $TMPDIR"),
    "runs": ("run ACCEPT eight times, four at a time", "a new copy in which no test has run yet",
             "`chmod -R a-w` made read-only",
             "When one run fails, also when all eight fail, that is a finding that blocks, with the output of that run"),
    "K27": ("leaves out a file that must change, such as a test that pins the old behaviour",
            "lets the work change existing tests, for example a whole folder, without a reason in the brief",
            "a command with its output, or `path:line`", "It must change what gets built or accepted",
            "Never write your solution into a finding", "Style and wishes are no findings", "No finding is a normal result"),
    "wrong": ("Only without a finding: write three to six wrong solutions", "a fixed value, the error swallowed",
              "must change code that the test runs, and no test or protected file", "`git diff --no-index --no-prefix a b`",
              "name the requirement and the case that it breaks"),
}


def found(fid, text="the port is a guess", evidence="a.txt:1"):
    return {"id": fid, "blocks": True, "text": text, "if_ignored": "another port is set", "evidence": evidence}


def limited(n):
    """A brief round whose text differs from that of every other n."""
    return harness.brief_round({"limits": [f"limit number {n}, see a.txt:1"]})


class ChallengeRound(harness.Land):
    def from_issue(self, briefs, challenges):
        """Loop L1 of task 1, which was made from the open issue #7, before its start step."""
        self.scenario("challenge", challenges)
        self.scenario("brief", briefs)
        self.scenario("contract", HANG)
        self.preflight()
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN"}})
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, '2026-01-01 10:00')", BODY, issues.digest(TITLE, BODY))
        self.start(1, "start")

    def connect(self):
        for patch in (mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.state_dir)):
            patch.start()
            self.addCleanup(patch.stop)
        c = schema.db()
        self.addCleanup(c.close)
        return c

    def names(self):
        return [u[2] for u in self.units()]

    def blockers(self):
        return json.loads(self.sql("SELECT open_blockers FROM loops")[0][0])

    def prompts(self, role):
        return [harness.read_file(os.path.join(d, "prompt.txt"))
                for (d,) in self.sql("SELECT dir FROM loop_units WHERE role=? ORDER BY seq", role)]

    def refuses(self, *phases):
        before = self.loop_row()
        for name in phases:
            self.ork("loop", "resume", "L1", "--phase", name, code=3)
        self.assertEqual(self.loop_row(), before)

    def test_findings_go_back_to_the_brief_and_a_clean_challenge_leads_to_contract(self):
        first, second = found("F1", SECRETS[0], SECRETS[1]), found("F2", "no word about a hang", "$ true\nnothing")
        self.from_issue([harness.brief_round(), harness.brief_round(), limited(1)],
                        [harness.challenge(first, second), harness.challenge()])
        self.ork("loop", "say", "L1", "Port 80 is right.", "--by", "user")
        self.sql("INSERT INTO dossier(loop, section, author, text, external, ts) VALUES(1, 'Decisions', 'x', ?, 0, '')", SECRETS[2])
        for file, word in (("lessons", SECRETS[3]), ("reviewer", SECRETS[4])):
            self.sql("INSERT INTO memory_entries(project, file, loop, text, state) VALUES(?, ?, 1, ?, 'accepted')",
                     os.path.basename(self.repo), file, word)
        self.drive(stop_at=8)
        self.assertEqual(self.names(), ["start", *CHECKED, "challenge", "collect", "wrong", "brief"])
        self.assertEqual((self.loop_row()[0], [f["id"] for f in self.blockers()]), ("brief", ["F1", "F2"]))
        told = self.prompts("brief")[1].split("\n## FINDINGS TO ADDRESS\n")[1]
        for finding in (first, second):
            self.assertIn(json.dumps(finding), told)
        self.drive(stop_at=14)
        self.assertEqual((self.loop_row()[0], self.blockers()), ("challenge", []))
        self.assertEqual(self.units()[9][2:], ("briefcheck", "failed"))
        [(error,)] = self.sql("SELECT error FROM loop_units WHERE role='brief' AND outcome='invalid'")
        for words in ("the same as before the findings", "a limit or a hard case with its source"):
            self.assertIn(words, error)
        self.drive(stop_at=17)
        self.assertEqual(self.names()[7:], [*CHECKED, *CHECKED, "challenge", "collect", "wrong", "contract"])
        self.assertEqual((self.loop_row()[:2], self.blockers()), (("contract", "running"), []))
        c = self.connect()
        [(brief,)] = self.sql("SELECT brief_text FROM tasks WHERE n=1")
        text = self.prompts("challenge")[1]
        heads = [line[3:] for line in text.splitlines() if line.startswith("## ") and line[3:].isupper()]
        self.assertEqual(heads, ["USER NOTES", "ORCHESTRATOR NOTES", "REQUEST", "BRIEF", "ACCEPT ON THE BASE"])
        printed = briefing.report(c, 1)["output"]
        self.assertIn("x is not set", printed)
        for words in ("- Port 80 is right.", f"| {BODY}", brief.strip(), "\n".join(f"| {line}" for line in printed.splitlines())):
            self.assertIn(words, text)
        for word in SECRETS:
            self.assertNotIn(word, text)
        shown = inputs.on_base({"output": "one\n\ntwo\n", "warnings": ["odd\n## BRIEF", "even"]}).partition("Output:\n")[2]
        self.assertEqual(shown, "| one\n| \n| two\n\nWarnings:\n| odd\n| ## BRIEF\n| even")
        loop = c.execute("SELECT * FROM loops").fetchone()
        self.assertEqual(store.loop_state(c, loop, store.loop_cfg(c, loop))["reached"], ["contract"])

    def test_the_third_challenge_with_a_finding_parks_and_a_resume_gives_one_more(self):
        long = found("F1", "gap " * 200 + "text-end", "proof " * 200 + "proof-end")
        broken = {"out": harness.result({"status": "done", "findings": []})}
        again = harness.challenge(long, found("F2"))
        self.from_issue([limited(n) for n in range(4)], [again, broken, again, again, again])
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("challenge", "parked", "max-challenges"))
        rounds = self.sql("SELECT outcome FROM loop_units WHERE role='challenge' ORDER BY seq")
        self.assertEqual([outcome for (outcome,) in rounds], ["ok", "invalid", "ok", "ok"])
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(0,)])
        [(payload,)] = self.sql("SELECT payload FROM outbox WHERE kind='notify'")
        self.assertIn("max-challenges: F1 (blocks): gap gap", payload)
        self.assertIn("F1, F2", payload)
        kept = self.sql("SELECT section, text FROM dossier WHERE unit IS NOT NULL")
        self.assertEqual([section for section, _ in kept], ["Follow-ups"] * 3)
        for _, text in kept:
            for finding in (long, found("F2")):
                for part in (f"- {finding['id']} (blocks): {finding['text']}", finding["if_ignored"], finding["evidence"]):
                    self.assertIn(part, text)
        self.assertNotIn("Follow-ups", prompt.LOOP_DOSSIER_SECTIONS)
        self.refuses("challenge")
        self.ork("loop", "resume", "L1")
        self.assertEqual((self.loop_row()[:2], len(self.blockers())), (("brief", "running"), 2))
        self.assertRegex(self.events("resumed")[-1], r"\Ain brief(;|\Z)")
        self.drive()
        self.assertIn(json.dumps(long), self.prompts("brief")[3].split("\n## FINDINGS TO ADDRESS\n")[1])
        self.assertEqual(self.names().count("challenge"), 5)
        self.assertEqual(self.loop_row()[:3], ("challenge", "parked", "max-challenges"))
        self.assertNotIn("contract", self.names())

    def test_no_resume_passes_the_challenge_and_an_older_loop_has_none(self):
        broken = {"out": harness.result({"status": "done", "understood": " ", "findings": []})}
        bad = harness.brief_round({"accept": f"{harness.BRIEF['accept']} && true"})
        self.from_issue([harness.brief_round(), bad, bad, harness.brief_round()], [broken, broken])
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("challenge", "parked", "invalid-twice"))
        listed = json.loads(self.ork("loops", "--json"))
        self.assertEqual(listed["loops"][0]["phase"], "challenge")
        self.assertEqual(prompt.schema_errors(harness.schema("cli-loops.json"), listed), [])
        self.assertEqual(prompt.schema_errors(harness.schema("cli-loop-show.json"), self.show()), [])
        self.refuses("contract")
        self.ork("loop", "resume", "L1", "--phase", "brief")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("brief", "parked", "invalid-twice"))
        self.assertEqual(self.blockers(), [])
        self.refuses("challenge", "contract")
        frozen = json.loads(self.sql("SELECT config FROM loops")[0][0])
        self.sql("UPDATE loops SET config=?", json.dumps({k: v for k, v in frozen.items() if not k.startswith("loop.challenge.")}))
        self.ork("loop", "resume", "L1")
        self.drive(stop_at=18)
        self.assertEqual(self.names()[-4:], [*CHECKED, "contract"])
        self.assertEqual(self.names().count("challenge"), 2)

    def test_the_result(self):
        good = {"status": "done", "understood": "x is set", "findings": [found("F1")]}
        for result in (good, {**good, "findings": [], "wrong": harness.WRONG}):
            self.assertEqual(prompt.validate_result("challenge", result, {}), [])
        wrong = [{**good, "status": status} for status in ("question", "blocked", "no")]
        wrong += [{k: v for k, v in good.items() if k != key} for key in good]
        wrong += [{**good, "understood": blank} for blank in ("", " \n\t")]
        for key in found("F1"):
            wrong += [{**good, "findings": [{**found("F1"), key: blank}]} for blank in ("", " \n\t")]
            wrong.append({**good, "findings": [{k: v for k, v in found("F1").items() if k != key}]})
        for result in wrong:
            with self.subTest(result=result):
                self.assertTrue(prompt.validate_result("challenge", result, {}))

    def test_the_settings_and_the_place_of_the_round(self):
        c, key = self.connect(), "loop.max_total_rounds"

        def effective():
            c.execute("UPDATE tasks SET loop_config=? WHERE n=1", (json.dumps(issue.settings(c, "j")),))
            return config.loop_config(c, "j", 1)[key][0]

        self.assertEqual(effective(), "18")
        for value, want in (("9", "18"), ("30", "30"), ("100", "100")):
            with self.subTest(value=value):
                c.execute("UPDATE jobs SET loop_config=?", (json.dumps({key: value}),))
                self.assertEqual(effective(), want)
                c.execute("UPDATE jobs SET loop_config='{}'")
                c.execute("INSERT INTO config VALUES(?, ?, 'sim')", (key, value))
                self.assertEqual(effective(), want)
                c.execute("DELETE FROM config WHERE key=?", (key,))
        c.execute("INSERT INTO config VALUES('loop.reviewer.model', 'one', 'sim')")
        self.assertEqual(config.loop_config(c, "j", 1)["loop.challenge.model"][0], "one")
        c.execute("INSERT INTO config VALUES('loop.challenge.model', 'two', 'sim')")
        self.assertEqual(config.loop_config(c, "j", 1)["loop.challenge.model"][0], "two")
        c.rollback()
        self.assertNotIn("challenge", launch.LOOP_WRITE_ROLES)
        done = {"role": "challenge", "outcome": "ok"}
        self.assertEqual(launch.round_steps({"attempt": "a", "phase": "challenge"}, done), ("collect", "wrong"))
        self.assertEqual(phase.MOST_CHALLENGES, 3)

    def test_the_role_text(self):
        text = " ".join(prompt.role_text("challenge").partition("\n## challenge\n")[2].split())
        for criterion, points in ROLE_TEXT.items():
            for words in points:
                with self.subTest(criterion=criterion, words=words):
                    self.assertIn(words, text)


if __name__ == "__main__":
    unittest.main()
