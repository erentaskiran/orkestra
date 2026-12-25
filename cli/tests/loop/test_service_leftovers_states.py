#!/usr/bin/env python3
"""Tests for the start of the runner (#676) when nothing is removed, when the state of STATE/trial or of a leftover cannot be
determined, and after a sweep that ended half way. Run: python3 -I cli/tests/loop/test_service_leftovers_states.py -v"""
import contextlib
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.loop import service, tick
from orkloop.state import core, schema


class Stop(BaseException):
    pass


class LeftoverStates(unittest.TestCase):
    @contextlib.contextmanager
    def case(self, **what):
        with self.subTest(**what), tempfile.TemporaryDirectory(prefix="ork-test-") as d:
            self.root = os.path.join(d, "state", "trial")
            os.makedirs(os.path.dirname(self.root))
            try:
                with mock.patch.object(core, "STATE", os.path.dirname(self.root)):
                    yield
            finally:
                subprocess.run(["chmod", "-R", "u+rwx", d], check=False, capture_output=True)

    def put(self, name, folder="src", bits=0o700):
        fakelib.write_text(os.path.join(self.root, name, folder, "left.txt"), "left")
        os.chmod(os.path.join(self.root, name, folder), bits)

    def start(self):
        with mock.patch.object(tick, "loop_tick", side_effect=Stop), self.assertRaises(Stop):
            service.run_ticks(False)
        with contextlib.closing(schema.db()) as c:
            text = c.execute("SELECT detail FROM events WHERE kind='runner-start' ORDER BY rowid DESC").fetchone()[0]
        self.assertIn(f"pid {os.getpid()}", text)
        return text

    def named(self, text):
        found = re.search(r"trial leftovers removed: ([^;]*)", text)
        return found.group(1).split(", ") if found else []

    def test_nothing_to_remove_says_nothing(self):
        with self.case(what="no STATE/trial"):
            self.assertNotIn("trial leftovers removed", self.start())
        with self.case(what="an empty STATE/trial"):
            os.makedirs(self.root)
            self.assertNotIn("trial leftovers removed", self.start())
        with self.case(what="all stay"):
            self.put("L7")
            os.chmod(self.root, 0o500)
            os.chmod(os.path.join(self.root, "L7", "src"), 0o700)
            text = self.start()
            os.chmod(self.root, 0o700)
            self.assertEqual(os.listdir(self.root), ["L7"])
            self.assertNotIn("trial leftovers removed", text)

    def test_a_trial_folder_without_access_does_not_stop_the_start(self):
        for bits in (0o000, 0o300, 0o400):
            with self.case(mode=oct(bits)):
                self.put("L7")
                self.put("L8h", "locked", 0)
                for _ in range(2):
                    os.chmod(self.root, 0o700)
                    before = sorted(os.listdir(self.root))
                    os.chmod(self.root, bits)
                    said = self.named(self.start())
                    os.chmod(self.root, 0o700)
                    self.assertEqual(said, [name for name in before if name not in os.listdir(self.root)])

    def test_a_leftover_removed_in_part_is_removed_at_the_next_start(self):
        with self.case():
            os.makedirs(os.path.join(self.root, "L7", "empty"))
            self.put("L7", "open")
            self.put("L7", "locked", 0)
            self.assertEqual(self.named(self.start()), ["L7"])
            self.assertEqual(os.listdir(self.root), [])


if __name__ == "__main__":
    unittest.main()
