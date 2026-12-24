#!/usr/bin/env python3
"""Tests for the tests of scripts/orkloop/loop/places.py that run one tick for each state lock: each of their ticks starts
from the same database and state folder, with admission as the class set it up (#678).
Run: python3 -I tests/loop/test_places_state.py -v"""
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


TESTS = ("test_a_loop_that_becomes_due_while_the_tick_runs_needs_a_place",
         "test_a_place_taken_while_the_tick_runs_is_seen")
WATCHED_TICK = """

LOG = {log!r}
plain_tick = loop_tick


def every_row(c):
    names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {{n: sorted(repr(tuple(r)) for r in c.execute(f'SELECT * FROM "{{n}}"'))
            for n in names if not n.startswith("sqlite_")}}


def state_files():
    return sorted(os.path.relpath(os.path.join(d, n), core.STATE) for d, _, names in os.walk(core.STATE) for n in names)


def reserving(c):
    return len(start_mod.recent_units(c, loop_profile(c)))


def open_units(c):
    return c.execute("SELECT COUNT(*) FROM loop_units WHERE loop IS NOT NULL AND outcome IS NULL").fetchone()[0]


def loop_tick():
    import json
    c = schema.db()
    prof = loop_profile(c)
    seen = {{"rows": every_row(c), "files": state_files(), "memory": start_mod.measure()["mem_available_gb"],
            "settings": [float(start_mod.loop_live(prof, "admission." + k))
                         for k in ("settle_s", "reserve_gb", "min_mem_gb")]}}
    try:
        plain_tick()
    finally:
        seen["end"] = [reserving(c), open_units(c)]
        with open(LOG, "a") as f:
            f.write(json.dumps([os.environ["ORK_STATE"], seen]) + chr(10))
        c.close()
"""


class Issue678State(unittest.TestCase):
    """#678: the tests run in a copy of the tree whose tick writes down what it finds and what it leaves."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="ork-places-state-")
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.log = os.path.join(self.d, "ticks.jsonl")
        self.copy = os.path.join(self.d, "copy")
        for name in ("scripts", "tests", "references"):
            shutil.copytree(os.path.join(harness.ROOT, name), os.path.join(self.copy, name),
                            ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(os.path.join(harness.ROOT, "VERSION"), self.copy)
        for folder, _, names in os.walk(self.copy):
            for path in (folder, *(os.path.join(folder, x) for x in names)):
                os.chmod(path, os.stat(path).st_mode | 0o200)

    def test_every_round_starts_from_the_same_database_and_state_folder(self):
        with open(os.path.join(self.copy, "scripts", "orkloop", "loop", "tick.py"), "a", encoding="utf-8") as f:
            f.write(WATCHED_TICK.format(log=self.log))
        p = subprocess.run([sys.executable, "-I", os.path.join(self.copy, "tests", "loop", "test_places.py"), "-v",
                            *(f"Issue341Places.{x}" for x in TESTS)], cwd=self.d, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=240)
        out = p.stdout[-6000:]
        self.assertEqual(p.returncode, 0, out)
        self.assertRegex(p.stdout, r"(?m)^Ran 2 tests in ", out)
        ticks = {}
        for line in harness.read_file(self.log).splitlines():
            state, seen = json.loads(line)
            ticks.setdefault(state, []).append(seen)
        self.assertEqual(len(ticks), 2, out)
        for rounds in ticks.values():
            self.assertGreater(len(rounds), 1)
            for k, seen in enumerate(rounds, 1):
                for table in sorted({*rounds[0]["rows"], *seen["rows"]}):
                    self.assertEqual(seen["rows"].get(table), rounds[0]["rows"].get(table),
                                     f"round {k}: table {table} differs from round 1")
                self.assertEqual(seen["settings"], [30, 1.5, 6], f"round {k}: admission settings")
                self.assertEqual(seen["memory"], rounds[0]["memory"], f"round {k}: measured memory")
                self.assertGreater(seen["memory"], 22, f"round {k}: measured memory")
                left = [x for x in seen["files"] if re.match(r"loops/L\d+/u\d+/|heavy/(.*\.json|turn)$|loops/admission-", x)]
                self.assertEqual(left, [], f"round {k}: files of an earlier round")
                reserving, started = seen["end"]
                self.assertIn(started, (0, 1), f"round {k}: open units at the end")
                self.assertEqual(reserving, started, f"round {k}: units that reserve memory at the end")


if __name__ == "__main__":
    unittest.main()
