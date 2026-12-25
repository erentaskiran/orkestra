#!/usr/bin/env python3
"""A text can end anywhere, and no end of it may stop the reader: one stop ends every file of the window.
Run: ORK_READ=<program> python3 -I blood/tests/test_cut.py -v

Each text of texts.json, commands.json and rule_cases.json and each form of test_generated.py and test_passwords.py is cut at every length.
Each piece is tried as it is and with each of ENDS behind it, as a text and as a command."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_generated
import test_passwords
from test_reader import Reader, call, line, opened, read

ENDS = ("", " ", "\t", "** ", '"', "'", "`", "\n")
VALUE = "Blue-Harbor-9"


def texts():
    yield from ("".join(c["text"]) for c in json.loads(read("texts.json"))["cases"])
    commands = json.loads(read("commands.json"))
    yield from (x for x in (*commands["closed"], *commands["open"], *sum(commands["limits"].values(), [])) if len(x) < 400)
    cases = json.loads(read("rule_cases.json"))
    yield from (text for kind in ("name", "name_part", "near_name", "no_user") for text, _ in cases[kind].values())
    yield from (text for kind in ("program_flag", "numbers") for some in cases[kind].values() for text, _ in some)
    yield from (form(VALUE) for forms in (test_generated.TEXTS, test_generated.COMMANDS) for form, _ in forms.values())
    yield from (form("DB_PASSWORD", VALUE) for form in (*(f for f, _ in test_passwords.TEXTS.values()), *test_passwords.COMMANDS.values()))


class Cut(Reader):
    def setUp(self):
        super().setUp()
        pieces = {text[:n] for text in texts() for n in range(1, len(text) + 1)}
        self.pieces = sorted({piece + end for piece in pieces for end in ENDS})
        self.assertGreater(len(self.pieces), 100_000)

    def stopped(self, records):
        """The texts that end the reader. After a stop it goes on behind the text that did it, up to three of them."""
        found, at = [], 0
        while at < len(self.pieces) and len(found) < 3:
            p = self.run_reader(*records(self.pieces[at:]))
            if p.returncode == 0:
                break
            some = self.pieces[at:]
            low, high = 0, len(some)
            while high - low > 1:
                half = (low + high) // 2
                low, high = (low, half) if self.run_reader(*records(some[low:half])).returncode else (half, high)
            found.append((p.returncode, some[low]))
            at += low + 1
        return found

    def test_as_a_text(self):
        self.assertEqual(self.stopped(lambda some: [line({"do": "pass", "e": {"k": "x", "text": x}}) for x in some]), [])

    def test_as_a_command(self):
        self.assertEqual(self.stopped(lambda some: [opened(self.file(b"".join(call(i, x) for i, x in enumerate(some))))]), [])


if __name__ == "__main__":
    unittest.main()
