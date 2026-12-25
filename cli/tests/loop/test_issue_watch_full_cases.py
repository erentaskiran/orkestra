#!/usr/bin/env python3
"""More cases for what ork issue watch tells about full places: three runs that hold them, and an issue that was refused.
Run: python3 -I cli/tests/loop/test_issue_watch_full_cases.py -v"""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_issue_watch_full as full
from orkloop.loop import issue_watch


class MorePlaces(full.FullPlaces):
    test_told_once_while_an_issue_waits_for_a_person = None

    def on(self):
        with contextlib.redirect_stdout(io.StringIO()):
            issue_watch.cmd("j", "on")

    def looks(self):
        for _ in range(3):
            self.look()
        return [t for t in self.told() if "all places" in t]

    def waits_for_a_person(self, lid, pr):
        self.pull(lid, pr)
        self.ready(lid)

    def test_a_third_run_that_joins_or_ends_frees_no_place(self):
        self.on()
        self.issue(3)
        self.issue(4)
        self.look()
        self.loop(1, "parked", "green", "question")
        self.issue(5)
        self.look()
        self.assertEqual(self.sql("SELECT number FROM issue_runs ORDER BY rowid"), [(3,), (4,), (5,)])
        self.issue(6)
        self.waits_for_a_person(2, 8102)
        self.waits_for_a_person(3, 8103)
        self.assertEqual(len(self.looks()), 1)
        self.loop(1, "running", "green")
        self.look()
        self.waits_for_a_person(1, 8101)
        self.assertEqual(len(self.looks()), 1, "told again after the answered run came back")
        self.loop(2, "cancelled")
        self.assertEqual(len(self.looks()), 1, "told again although two runs still fill the places")

    def test_a_refused_issue_does_not_wait(self):
        self.on()
        self.issue(2)
        self.issues["2"]["edits"] = ["you"]
        self.issue(3)
        self.issue(4)
        self.look()
        self.assertEqual(self.sql("SELECT number FROM issue_runs ORDER BY rowid"), [(3,), (4,)])
        self.waits_for_a_person(1, 8101)
        self.waits_for_a_person(2, 8102)
        self.assertEqual(self.looks(), [])
        self.issue(5)
        self.assertEqual(len(self.looks()), 1)


if __name__ == "__main__":
    unittest.main()
