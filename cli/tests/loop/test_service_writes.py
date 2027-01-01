#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/service.py: a runner that has nothing to do leaves the disk alone.
Run: python3 -I cli/tests/loop/test_service_writes.py -v"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

TICK_S = 10
TICKS = 20
IDLE = """import json, os, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import service
from orkloop.state import core
clock, tick_s, ticks, seen = sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), []
def files():
    found = {}
    for folder, _, names in os.walk(core.STATE):
        for name in names:
            path = os.path.join(folder, name)
            st = os.stat(path)
            found[os.path.relpath(path, core.STATE)] = [st.st_ino, st.st_mtime_ns, st.st_size]
    return found
def sleep(_):
    seen.append(files())
    if len(seen) == ticks:
        print(json.dumps(seen))
        sys.stdout.flush()
        os._exit(0)
    with open(clock) as f:
        now = float(f.read())
    with open(clock, "w") as f:
        f.write(str(now + tick_s))
service.time = type("Time", (), {"sleep": staticmethod(sleep)})
service.run_ticks(False)
"""


class IdleRunner(harness.Admit):
    def test_only_the_mark_changes_once_a_minute(self):
        self.seed_check()
        self.set_clock(1_000_000)
        p = subprocess.run([sys.executable, "-I", "-c", IDLE, harness.CLI, os.path.join(self.fake, "clock"),
                            str(TICK_S), str(TICKS)], env=self.env, cwd=self.d, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        seen = json.loads(p.stdout.splitlines()[-1])
        self.assertEqual(len(seen), TICKS)
        self.assertIn("ork.db-wal", seen[0])
        changed = [(n, name) for n in range(3, TICKS) for name in sorted({*seen[n - 1], *seen[n]})
                   if seen[n - 1].get(name) != seen[n].get(name)]
        mark = os.path.join("loops", "runner-tick")
        self.assertEqual(changed, [(6, mark), (12, mark), (18, mark)])


if __name__ == "__main__":
    unittest.main()
