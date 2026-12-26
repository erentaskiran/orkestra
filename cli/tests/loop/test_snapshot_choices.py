#!/usr/bin/env python3
"""Tests for the answers that a round gives with its questions: what ork snapshot, the issue comment and the next round show.
Run: python3 -I cli/tests/loop/test_snapshot_choices.py -v"""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues
from orkloop.round import prompt

TITLE, BODY = "x is not set", "Set x."
SECRET = "0123456789abcdef" * 2
MOST = "ş" * 200


def choice(*texts, advised=None, why=None, cost=None):
    return {"answers": [{"text": text, "cost": cost} for text in texts], "advised": advised, "why": why}


FULL = choice("mk-keep the port.", "mk-take a new port.", advised=1, why="mk-nothing listens there.", cost="mk-one restart.")
GOOD = {"all fields": (FULL, FULL),
        "only texts": ({"answers": [{"text": "mk-yes."}]}, choice("mk-yes.")),
        "at each limit": (choice(*[MOST] * 4, advised=3, why=MOST, cost=MOST),) * 2,
        "a secret": (choice("mk-a.", cost=f"mk-lose {SECRET}"), choice("mk-a.", cost="mk-lose [redacted]"))}
TOO_BIG = {"five answers": choice(*"abcde"), "a long text": choice("a", MOST + "ş"), "a long cost": choice("a", cost=MOST + "ş"),
           "a long why": choice("a", advised=0, why="x" * 701)}
BROKEN = {**TOO_BIG, "a blank text": choice("a", " "), "a line break": choice("a\n2. b"), "advised past the end": choice("a", advised=1),
          "advised below 0": choice("a", advised=-1), "advised is true": choice("a", "b", advised=True),
          "a number as text": choice("a", 5), "answers are a text": {"answers": "a"}, "no answers": choice(), "a text": "a", "null": None}
ASKS = {"brief": {"status": "question"}, "contract": {"status": "question", "criteria": [], "deps": []},
        "green": {"status": "question", "summary": "s", "disputes": []}}


def asks(role, questions, choices):
    return {**ASKS[role], "questions": questions, "choices": choices}


class Choices(harness.Land):
    def assert_asked(self, role):
        self.assertEqual(self.sql("SELECT role, outcome, error FROM loop_units WHERE outcome<>'ok'"), [])
        self.assertEqual(self.loop_row()[:3], (role, "parked", "question"))

    def assert_listed(self, text, question, given):
        """text holds question and below it each answer with its number, from 1, and then its cost."""
        self.assertIn(question, text)
        at = text.index(question) + len(question)
        for n, answer in enumerate(given["answers"], 1):
            found = re.compile(rf"(?<!\d){n}\W{{1,5}}{re.escape(answer['text'])}").search(text, at)
            self.assertTrue(found, f"no answer {n} {answer['text']!r} in {text[at:at + 3000]!r}")
            at = found.end()
            if answer["cost"]:
                self.assertIn(answer["cost"], text[at:], f"no cost of answer {n}")
                at = text.index(answer["cost"], at) + len(answer["cost"])
        return at

    def test_the_snapshot_and_the_next_round_show_them(self):
        rows = [*GOOD.items(), *((name, (given, None)) for name, given in BROKEN.items())]
        names = [f"mk {name}?" for name, _ in rows]
        two = ["mk-one?", "mk-two?"]
        rounds = [(names, [given for _, (given, _) in rows], [want for _, (_, want) in rows]),
                  (two, [FULL], [None, None]), (two, {"0": FULL}, [None, None])]
        self.scenario("contract", [{"out": harness.result(asks("contract", asked, given))} for asked, given, _ in rounds])
        self.started()
        for n, (asked, given, want) in enumerate(rounds):
            if n:
                self.ork("loop", "resume", "L1")
            self.drive()
            self.assert_asked("contract")
            for shown in (json.loads(self.ork("snapshot"))["loops"][0], json.loads(self.ork("snapshot", "L1"))):
                stop = shown["stop"]
                self.assertEqual(stop["questions"], asked)
                self.assertIn("choices", stop)
                self.assertEqual(len(stop["choices"]), len(asked), stop["choices"])
                for question, got, expected in zip(asked, stop["choices"], want):
                    with self.subTest(question):
                        self.assertEqual(got, expected)
        told = [c["prompt"] for c in self.calls("claude") if c["role"] == "contract"][1]
        self.assert_listed(told, "mk all fields?", FULL)
        self.assert_listed(told, "mk only texts?", choice("mk-yes."))
        for part in told.split("mk "):
            if part.startswith("only texts?"):
                self.assertNotRegex(part, r"\bNone\b|\bnull\b", "what the next round reads of an answer without a cost")

    def test_the_comment_lists_them_with_numbers(self):
        long = [choice(*(f"mk-{q}{a} ".ljust(200, "y") for a in "abcd"), advised=3, why=f"mk-why-{q} ".ljust(200, "x"),
                       cost=f"mk-cost-{q} ".ljust(200, "z")) for q in "pqr"]
        asked = [f"mk-{q}? ".ljust(700, "w") for q in "pqr"]
        free = {"answers": [{"text": "mk-stay."}, {"text": "mk-go.", "cost": None}]}
        self.scenario("brief", [{"out": harness.result(asks("brief", questions, given))} for questions, given in (
            (asked, long), (["mk-free?", "mk-broken?"], [free, choice(*"abcde", cost="mk-left-out")]),
            (["mk-last?"], [choice("Read /home/somebody/notes.")]))])
        self.preflight()
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN", "comments": []}})
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, 'now')", BODY, issues.digest(TITLE, BODY))
        self.start(1, "start")
        for written, held_back in ((1, 0), (2, 0), (2, 1)):
            self.drive()
            self.posts()
            self.assert_asked("brief")
            bodies = json.loads(harness.read_file(self.gh_state))["issues"]["7"]["comments"]
            self.assertEqual((len(bodies), self.notifies().count("comment-private")), (written, held_back), bodies)
            self.sql("DELETE FROM outbox WHERE kind='comment'")
            self.ork("loop", "resume", "L1")
        at = 0
        for question, given in zip(asked, long):
            self.assertIn(question, bodies[0][at:])
            at = self.assert_listed(bodies[0], question, given)
        self.assert_listed(bodies[1], "mk-free?", choice("mk-stay.", "mk-go."))
        self.assertNotRegex(bodies[1], r"mk-left-out|\bNone\b|\bnull\b")

    def test_each_role_that_asks_can_give_them_and_the_reference_names_them(self):
        for role in ASKS:
            for name, given in [*((name, given) for name, (given, _) in GOOD.items()), *BROKEN.items()]:
                with self.subTest(role=role, name=name):
                    result = asks(role, ["q?"], [given])
                    self.assertEqual(prompt.validate_result(role, result, {"tdd": False, "open_blockers": []}), [])
                    if name in GOOD or name in TOO_BIG:
                        self.assertEqual(prompt.schema_errors(prompt.load_schema(role), result), [], "the schema that the agent gets")
            rules = "\n".join(x for x in re.split(r"\n\d+\. ", prompt.role_text(role)) if "`choices" in x)
            schema = json.dumps(prompt.load_schema(role)["properties"].get("choices"))
            names, told = " ".join([*re.findall("`[^`]*`", rules), schema]), " ".join(f"{rules} {schema}".split())
            missing = [x for x in ("answers", "text", "cost", "advised", "why") if not re.search(rf"\b{x}\b", names)]
            missing += [x for x in ("200", "4|four", "0|zero", "one line") if not re.search(rf"\b({x})\b", told)]
            with self.subTest(role=role):
                self.assertIn("`choices", rules)
                self.assertEqual(missing, [], f"not said in the rules about `choices` or in its schema: {told}")
        docs = harness.read_file(os.path.join(harness.ROOT, "docs", "cli.md")).partition("\n## For programs\n")[2].partition("\n## ")[0]
        for word in ("choices", "advised"):
            self.assertRegex(docs, rf"\b{word}\b", "docs/cli.md, For programs")


if __name__ == "__main__":
    unittest.main()
