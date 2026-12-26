#!/usr/bin/env python3
"""Test that the brief role learns that the answers it gives are public.
Run: python3 -I cli/tests/loop/test_snapshot_choices_public.py -v"""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import prompt


class PublicAnswers(unittest.TestCase):
    def test_the_brief_role_names_the_answers_among_what_is_public(self):
        brief = " ".join(prompt.role_text("brief").partition("\n## brief\n")[2].split())
        found = re.search(r"ork shows (.*?) in public,.*?put no (.*?) in any of them, nor in (.*?) repository\.", brief)
        self.assertTrue(found, brief)
        shown, private, answers = found.groups()
        for name in ("questions[]", "reason", "evidence", "accept"):
            self.assertIn(f"`{name}`", shown)
        self.assertIn("`choices[]`, which is public", answers)
        for value in ("absolute path", "user name", "host name", "mail address", "token"):
            self.assertIn(value, private)


if __name__ == "__main__":
    unittest.main()
