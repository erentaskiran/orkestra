#!/usr/bin/env python3
"""Every entry of rules.json has a case of its own in rule_cases.json that needs it: without the entry the case is no longer right.
Run: ORK_READ=<program> python3 -I blood/tests/test_rules.py -v

A new entry needs a new case, and an entry that goes takes its case with it. In rule_cases.json stands
    prefix                      how many letters have to follow the start of a token
    name, near_name, no_user    a text and what comes of it
    program_flag, numbers       several of them
    no_content_except           a command whose output shows
    the other lists             a command whose output is closed"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_reader import RULES, Reader, call, line, opened, read

CASES = json.loads(read("rule_cases.json"))
LOWER = "abcdefghijklmnopqrstuvwxyz" * 3
CLOSED = ("no_content_paths", "no_content_dirs", "no_output_words", "no_output_code")
ONE_TEXT = ("name", "name_part", "near_name", "no_user")
MORE_TEXTS = ("program_flag", "numbers")


def name_of(kind, entry):
    return {"prefix": lambda: entry[0], "program_flag": lambda: " ".join(entry[:2])}.get(kind, lambda: entry)()


def token(start, count):
    return f"see {start}{LOWER[:count]} there"


def texts():
    """(kind, name of the entry, text, what has to come of it)"""
    for start, least in CASES["prefix"].items():
        yield "prefix", start, token(start, least), "see [hidden] there"
        yield "prefix", start, token(start, least - 1), token(start, least - 1)
    for kind in ONE_TEXT:
        for name, (text, want) in CASES[kind].items():
            yield kind, name, text, want
    for kind in MORE_TEXTS:
        for name, some in CASES[kind].items():
            for text, want in some:
                yield kind, name, text, want


def commands():
    """(kind, name of the entry, command, whether it is closed)"""
    for kind in (*CLOSED, "no_content_except"):
        for name, command in CASES[kind].items():
            yield kind, name, command, kind in CLOSED


TEXTS, COMMANDS = list(texts()), list(commands())


class Rules(Reader):
    def wrong(self, rules):
        """The names of the entries whose cases are not right with these rules. If the reader refuses them, all."""
        path = os.path.join(self.top, "session")
        if not os.path.exists(path):
            self.file(b"".join(call(i, command) for i, (_, _, command, _) in enumerate(COMMANDS)))
            self.texts = b"".join(line({"do": "pass", "e": {"k": "x", "text": text}}) for _, _, text, _ in TEXTS)
        p = self.run_reader(self.texts, opened(path), head=line({"do": "rules", **rules, "exact": []}))
        if p.returncode == 1:
            return {(kind, name) for kind, name, _, _ in TEXTS + COMMANDS}
        self.assertEqual((p.returncode, p.stderr), (0, b""))
        got = [json.loads(x) for x in p.stdout.splitlines()][1:-1]
        self.assertEqual(len([e for e in got if e["k"] == "call"]), len(COMMANDS))
        out = {(kind, name) for (kind, name, _, want), e in zip(TEXTS, got[:len(TEXTS)], strict=True) if e["text"] != want}
        return out | {(kind, name) for (kind, name, _, want), e in zip(COMMANDS, [e for e in got if e["k"] == "call"], strict=True) if ("closed" in e) != want}

    def test_every_case_is_right(self):
        self.assertEqual(sorted(self.wrong(RULES)), [])

    def test_every_entry_has_a_case(self):
        for kind in set(CASES) - {"numbers"}:
            with self.subTest(kind):
                self.assertEqual(sorted(name_of(kind, x) for x in RULES[kind]), sorted(CASES[kind]))

    def test_no_entry_can_go(self):
        for kind in set(CASES) - {"numbers"}:
            for i, entry in enumerate(RULES[kind]):
                with self.subTest(kind, entry=name_of(kind, entry)):
                    rules = {**RULES, kind: RULES[kind][:i] + RULES[kind][i + 1:]}
                    self.assertIn((kind, name_of(kind, entry)), self.wrong(rules))

    def test_no_number_can_change(self):
        for name in CASES["numbers"]:
            for more in (-1, 1):
                with self.subTest(name, more=more):
                    rules = copy.deepcopy(RULES)
                    *top, last = name.split()
                    place = rules[top[0]] if top else rules
                    place[last] += more
                    self.assertIn(("numbers", name), self.wrong(rules))
        for i, (start, least) in enumerate(RULES["prefix"]):
            for more in (-1, 1):
                with self.subTest(start, more=more):
                    rules = copy.deepcopy(RULES)
                    rules["prefix"][i][1] = least + more
                    self.assertIn(("prefix", start), self.wrong(rules))

    def test_no_flag_can_be_read_in_another_way(self):
        for i, (program, flag, how) in enumerate(RULES["program_flag"]):
            for other in {"both", "apart", "attached", "last"} - {how}:
                with self.subTest(program, other=other):
                    rules = copy.deepcopy(RULES)
                    rules["program_flag"][i][2] = other
                    self.assertIn(("program_flag", f"{program} {flag}"), self.wrong(rules))


if __name__ == "__main__":
    unittest.main()
