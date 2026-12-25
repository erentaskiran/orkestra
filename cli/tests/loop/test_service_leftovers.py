#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/service.py: the start of the runner removes trial leftovers with locked folders, and its event
names only what is gone (#676). Run: python3 -I cli/tests/loop/test_service_leftovers.py -v"""
import contextlib
import os
import re
import stat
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


NO_PROCESS = 4194305
LAND = f"p{NO_PROCESS}-x"
LOCKED = {
    "no locked folder": [("src", 0o700)],
    "a folder nobody may open": [("src/locked", 0)],
    "a locked folder in a locked folder": [("a/b/c", 0), ("a/b", 0), ("a", 0)],
    "a folder that is only readable": [("fixed/in", 0o500), ("fixed", 0o500)],
    "a folder that cannot be listed": [("blind", 0o300)],
    "two locked folders side by side": [("one", 0), ("two", 0)],
    "the leftover itself": [("src/locked", 0), (".", 0)],
}


class Stop(BaseException):
    pass


def mode(path):
    return oct(stat.S_IMODE(os.lstat(path).st_mode))


class LockedLeftovers(unittest.TestCase):
    @contextlib.contextmanager
    def case(self, **what):
        """A subtest with a state folder of its own, whose locked folders are gone after it."""
        with self.subTest(**what), tempfile.TemporaryDirectory(prefix="ork-test-") as self.d:
            self.root = os.path.join(self.d, "state", "trial")
            os.makedirs(self.root)
            try:
                with mock.patch.object(core, "STATE", os.path.dirname(self.root)):
                    yield
            finally:
                subprocess.run(["chmod", "-R", "u+rwx", self.d], check=False, capture_output=True)

    def leftover(self, name, folders):
        """Put a file into each of the folders below the trial name, then lock them in the given order, the inner ones first."""
        for folder, _ in folders:
            fakelib.write_text(os.path.join(self.root, name, folder, "left.txt"), "left")
        for folder, bits in folders:
            os.chmod(os.path.join(self.root, name, folder), bits)

    def start(self):
        """Start the runner up to its first tick. The names that its event reports as removed."""
        with mock.patch.object(tick, "loop_tick", side_effect=Stop), self.assertRaises(Stop):
            service.run_ticks(False)
        with contextlib.closing(schema.db()) as c:
            text = c.execute("SELECT detail FROM events WHERE kind='runner-start' ORDER BY rowid DESC").fetchone()[0]
        self.assertIn(f"pid {os.getpid()}", text)
        found = re.search(r"trial leftovers removed: ([^;]*)", text)
        return found.group(1).split(", ") if found else []

    def there(self):
        return sorted(os.listdir(self.root))

    def test_a_locked_leftover_is_removed_and_reported(self):
        for what, folders in LOCKED.items():
            with self.case(what=what):
                for name in ("L7", "L8h", LAND):
                    self.leftover(name, folders)
                said = self.start()
                self.assertEqual((self.there(), said), ([], ["L7", "L8h", LAND]), "(what is still there, what the event calls removed)")

    def test_what_stays_is_not_reported_until_it_is_gone(self):
        with self.case():
            for name, folders in (("L7", LOCKED["a folder nobody may open"]), ("L8", LOCKED["no locked folder"])):
                self.leftover(name, folders)
            os.chmod(self.root, 0o500)
            for _ in range(2):
                before = self.there()
                said = self.start()
                self.assertEqual(said, [name for name in before if name not in self.there()], f"still there: {self.there()}")
            os.chmod(self.root, 0o700)
            before = self.there()
            self.assertEqual({name: os.listdir(os.path.join(self.root, name)) for name in before}, {name: [] for name in before},
                             "one leftover that stays kept the content of another")
            said = self.start()
            self.assertEqual((self.there(), said), ([], before), "(what is still there, what the event calls removed)")

    def test_an_entry_that_is_no_folder_is_reported_only_when_it_is_gone(self):
        with self.case():
            outside = os.path.join(self.d, "outside")
            fakelib.write_text(os.path.join(outside, "kept.txt"), "kept")
            fakelib.write_text(os.path.join(self.root, "L3"), "a file")
            os.symlink(outside, os.path.join(self.root, "L4"))
            os.symlink(os.path.join(self.d, "nowhere"), os.path.join(self.root, "L5"))
            self.leftover("L7", LOCKED["a folder nobody may open"])
            os.chmod(outside, 0o500)
            said = self.start()
            self.assertEqual(said, [name for name in ("L3", "L4", "L5", "L7") if name not in self.there()], f"still there: {self.there()}")
            self.assertNotIn("L7", self.there())
            self.assertEqual((mode(outside), os.listdir(outside)), ("0o500", ["kept.txt"]))

    def test_nothing_else_changes(self):
        with self.case():
            outside = os.path.join(self.d, "outside")
            for name in ("in/kept.txt", "shared.txt"):
                fakelib.write_text(os.path.join(outside, name), "kept")
            self.leftover("L7", [("src/locked", 0o700)])
            for folder in ("src", "src/locked"):
                for name, target in (("link", outside), ("inner", os.path.join(outside, "in")), ("dangling", os.path.join(self.d, "nowhere"))):
                    os.symlink(target, os.path.join(self.root, "L7", folder, name))
                os.link(os.path.join(outside, "shared.txt"), os.path.join(self.root, "L7", folder, "shared.txt"))
            os.chmod(os.path.join(self.root, "L7", "src", "locked"), 0)
            for name, bits in (("shared.txt", 0o400), ("in", 0o500), (".", 0o500)):
                os.chmod(os.path.join(outside, name), bits)
            kept = ["L1", "L1h", f"p{os.getpid()}-y"]
            for name in kept:
                self.leftover(name, LOCKED["a folder nobody may open"])
            with contextlib.closing(schema.db()) as c, c:
                c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started) VALUES(1, 9, 'step', 'land',"
                          " 'land', 'ork-L1-u9', ?, '2100-01-01T00:00:00Z')", (os.path.join(self.d, "unit"),))
            said = self.start()
            self.assertEqual((self.there(), said), (sorted(kept), ["L7"]), "(what is still there, what the event calls removed)")
            self.assertEqual({name: mode(os.path.join(self.root, name, "src", "locked")) for name in kept}, dict.fromkeys(kept, "0o0"))
            self.assertEqual({name: mode(os.path.join(outside, name)) for name in (".", "in", "shared.txt")},
                             {".": "0o500", "in": "0o500", "shared.txt": "0o400"})
            self.assertEqual([harness.read_file(os.path.join(outside, name)) for name in ("in/kept.txt", "shared.txt")], ["kept", "kept"])


if __name__ == "__main__":
    unittest.main()
