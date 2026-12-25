#!/usr/bin/env python3
"""Tests for the row `disk` of `ork setup` with a relative state folder that is not there yet (#736).
Run: python3 -I cli/tests/loop/test_needs_room_relative.py -v"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Relative(harness.Sim):
    def test_the_disk_of_the_current_folder(self):
        self.env.pop("ORK_DISK_FREE_GB", None)
        here = os.path.join(self.d, "here")
        os.makedirs(here)
        for state in ("state", "new/deep/state"):
            with self.subTest(state):
                self.env["ORK_STATE"] = state
                done = subprocess.run([sys.executable, harness.ORK, "setup"], cwd=here, env=self.env,
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual((done.returncode, done.stdout.count("\n")), (0, 1), done.stderr)
                row = {x["id"]: x for x in json.loads(done.stdout)["needs"]}["disk"]
                found = re.match(r"(\d+\.\d\d) GB of disk free", row["text"])
                self.assertTrue(found, row)
                self.assertAlmostEqual(float(found.group(1)), shutil.disk_usage(here).free / 1024 ** 3, delta=1)
                self.assertFalse(os.path.exists(os.path.join(here, state.split("/")[0])))


if __name__ == "__main__":
    unittest.main()
