#!/usr/bin/env python3
"""Tests for the names of the changed files in the report of cli/orkloop/step/verify.py.
Run: python3 -I cli/tests/step/test_verify_names.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

ADDED = (" lead.txt", "src/a\nb.txt", "src/a\tb.txt", "src/a\"b.txt", "src/x.py", "src/ü.txt")
SHELL = "rm src/m.txt && mv a.txt src/moved.txt && printf 'z\\n' > \"$(printf 'src/\\377.txt')\""


class ReportedNames(harness.Flow):
    def test_each_changed_file_is_listed_once_by_its_own_name(self):
        self.started()
        self.scenario("green", [dict(harness.green(1), write={name: f"{name}\n" for name in ADDED}, sh=SHELL)])
        self.scenario("review", [{"hang": True}])
        self.drive(7)
        self.assertEqual(self.roles()[-3:], ["commit", "verify", "review"], self.rounds())
        [(folder,)] = self.sql("SELECT dir FROM loop_units WHERE role='verify'")
        report = json.loads(harness.read_file(os.path.join(folder, "verify.json")))
        self.assertEqual(sorted(report["files"]), sorted([*ADDED, "src/m.txt", "src/moved.txt", "src/\ufffd.txt"]))


if __name__ == "__main__":
    unittest.main()
