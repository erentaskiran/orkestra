#!/usr/bin/env python3
"""Tests for the tests of scripts/orkloop/loop/places.py that run one tick for each state lock: they hold for a tick that takes
more locks, and each of their rounds starts from the same state (#678). Run: python3 -I tests/loop/test_places_rounds.py -v"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


LATE = "test_a_loop_that_becomes_due_while_the_tick_runs_needs_a_place"
TAKEN = "test_a_place_taken_while_the_tick_runs_is_seen"
EXTRA = 12
LONGER_TICK = """

EXTRA, FAULT, LOG = {extra!r}, {fault!r}, {log!r}
plain_tick = loop_tick


def running(c):
    return [r[0] for r in c.execute("SELECT id FROM loops WHERE state='running' ORDER BY id")]


def note_start(c):
    import json
    seen = {{"reserving": len(start_mod.recent_units(c, loop_profile(c))),
            "open": c.execute("SELECT COUNT(*) FROM loop_units WHERE outcome IS NULL").fetchone()[0],
            "loops": [list(r) for r in c.execute("SELECT id, state, phase, park_reason, wait_kind, wait_since, heavy_since"
                                                 " FROM loops ORDER BY id")]}}
    with open(LOG, "a") as f:
        f.write(json.dumps([core.STATE, seen]) + chr(10))


def start_without_a_place(c):
    prof = loop_profile(c)
    for lid in running(c):
        if not c.execute("SELECT 1 FROM loop_units WHERE loop=? AND outcome IS NULL", (lid,)).fetchone():
            start_mod.loop_admitted_start(c, lid, prof, start_mod.measure(), 0, {{}})


def loop_tick():
    c = schema.db()
    try:
        note_start(c)
        for k in range(EXTRA):
            with core.locked():
                if FAULT == "first" and k == 0 and places.read_entries():
                    start_without_a_place(c)
                    c.commit()
            if FAULT == "first" and k == 0 and len(running(c)) > 1:
                return
        plain_tick()
        for k in range(EXTRA):
            due = len(running(c))
            with core.locked():
                if FAULT == "last" and k == EXTRA - 1 and len(running(c)) > due:
                    start_without_a_place(c)
                    c.commit()
    finally:
        c.close()
"""


class Issue678Rounds(unittest.TestCase):
    """#678: the tests run in a copy of the tree whose tick takes EXTRA state locks before its work and EXTRA after it."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="ork-places-rounds-")
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.log = os.path.join(self.d, "starts.jsonl")
        self.copy = os.path.join(self.d, "copy")
        for name in ("scripts", "tests", "references"):
            shutil.copytree(os.path.join(harness.ROOT, name), os.path.join(self.copy, name),
                            ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(os.path.join(harness.ROOT, "VERSION"), self.copy)
        for folder, _, names in os.walk(self.copy):
            for path in (folder, *(os.path.join(folder, x) for x in names)):
                os.chmod(path, os.stat(path).st_mode | 0o200)

    def run_copy(self, *tests, fault=None):
        """(names of the failed tests, output) of these tests of test_places.py in the copy."""
        tick = os.path.join(self.copy, "scripts", "orkloop", "loop", "tick.py")
        with open(tick, "a", encoding="utf-8") as f:
            f.write(LONGER_TICK.format(extra=EXTRA, fault=fault, log=self.log))
        p = subprocess.run([sys.executable, "-I", os.path.join(self.copy, "tests", "loop", "test_places.py"), "-v",
                            *(f"Issue341Places.{x}" for x in tests)], cwd=self.d, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=240)
        out = p.stdout[-6000:]
        self.assertRegex(p.stdout, rf"(?m)^Ran {len(tests)} tests? in ", out)
        self.assertNotRegex(p.stdout, r"(?m)^ERROR: |skipped|expected failure", out)
        failed = re.findall(r"(?m)^FAIL: (\w+)", p.stdout)
        self.assertEqual(p.returncode != 0, bool(failed), out)
        return failed, out

    def starts(self):
        """{state folder: what each tick found when it began}, in the order of the ticks."""
        found = {}
        for line in harness.read_file(self.log).splitlines():
            state, seen = json.loads(line)
            found.setdefault(state, []).append(seen)
        return found

    def test_a_tick_with_more_locks_passes_and_each_round_starts_the_same(self):
        failed, out = self.run_copy(LATE, TAKEN)
        self.assertEqual(failed, [], f"with {2 * EXTRA} more state locks in a tick that keeps the limit:\n{out}")
        starts = self.starts()
        self.assertTrue(starts, f"no tick ran:\n{out}")
        for rounds in starts.values():
            for k, seen in enumerate(rounds, 1):
                self.assertEqual(seen, rounds[0], f"round {k} of {len(rounds)} starts from another state than round 1")

    def test_a_fault_at_the_first_lock_is_found(self):
        failed, out = self.run_copy(LATE, TAKEN, fault="first")
        self.assertEqual(sorted(failed), [LATE, TAKEN], f"nothing starts when the late loop is due from the first lock on, and a"
                         f" taken place is ignored there:\n{out}")

    def test_a_fault_at_the_last_lock_is_found(self):
        failed, out = self.run_copy(LATE, fault="last")
        self.assertEqual(failed, [LATE], f"a loop that becomes due at the last lock starts without a place:\n{out}")


if __name__ == "__main__":
    unittest.main()
