#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/snapshot.py: the answer says why no loop starts, and the limits behind it.
Run: python3 -I cli/tests/loop/test_snapshot_held.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


LOW_MEMORY = "memory: 4.00 GB available - 0.00 GB reserved = 4.00 GB < min 6 GB"


class SnapshotHeld(harness.Admit):
    def snap(self, *args):
        out = json.loads(self.ork("snapshot", *args))
        self.assertEqual(out["format"], 1)
        self.assertIn("held", out, f"ork snapshot {' '.join(args)} has only the keys {sorted(out)}")
        return out

    def held(self):
        every, one = self.snap(), self.snap("L1")
        self.assertEqual(every["held"], one["held"], "all loops and one loop differ")
        self.assertEqual([x["id"] for x in every["loops"] if "held" in x], [], "held stands in a loop")
        return every["held"]

    def flag(self, raw):
        path = os.path.join(self.env["ORK_STATE"], "loops", "admission-refused")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)
        return path

    def test_held_while_the_last_tick_refused_a_start(self):
        self.assertEqual(self.enqueue(2), 1)
        self.assertIsNone(self.held())
        self.mem(4)
        self.tick()
        self.advance(60)
        self.assertEqual(self.held(), {"since": harness.T0, "why": LOW_MEMORY})
        self.assertEqual(self.flags(1)[-2:], ["waiting:admission", f"({LOW_MEMORY})"])
        self.mem(24)
        self.tick()
        self.assertIsNone(self.held())

    def test_held_with_no_queued_loop(self):
        self.mem(4)
        self.start(1)
        self.tick()
        want = {"since": harness.T0, "why": LOW_MEMORY}
        self.assertEqual((self.loop_row(1)[1], self.held()), ("waiting:admission", want))
        self.ork("loop", "pause", "L1")
        self.assertEqual((self.loop_row(1)[1], self.held()), ("paused", want))

    def test_a_flag_that_is_no_flag_is_no_error(self):
        self.enqueue(2)
        for raw in (b"", b"\xff\xfe memory: low", b"9" * 5000):
            with self.subTest(raw=raw[:20]):
                self.flag(raw)
                held = self.held()
                if held is not None:
                    self.assertEqual(set(held), {"since", "why"}, held)
                    self.assertIsNone(held["since"], held)
                    self.assertIsInstance(held["why"], str, held)
        path = self.flag(b"")
        os.remove(path)
        os.mkdir(path)
        self.assertIsNone(self.held())

    def test_why_holds_no_secret(self):
        self.enqueue(2)
        self.flag(b"1000000 measurement failed: ghp_" + b"A1" * 15 + b"\n")
        self.assertEqual(self.held(), {"since": 1000000, "why": "measurement failed: [redacted]"})


class SnapshotLimits(harness.Admit):
    def test_limits_as_admission_counts_them(self):
        for mem, disk, want in ((None, None, (6, 20)), ("unset", "unset", (6, 20)), ("2.5", "0", (2.5, 0)),
                                ("none", "none", (None, None))):
            with self.subTest(mem=mem, disk=disk):
                self.sql("DELETE FROM config WHERE key IN ('admission.min_mem_gb', 'admission.min_disk_gb')")
                if mem is not None:
                    self.prof(admission_min_mem_gb=mem, admission_min_disk_gb=disk)
                limits = json.loads(self.ork("snapshot"))["limits"]
                self.assertEqual({k: limits.get(k, "missing") for k in ("min_mem_gb", "min_disk_gb")},
                                 dict(zip(("min_mem_gb", "min_disk_gb"), want)))

    def test_the_docs_name_the_keys(self):
        text = harness.read_file(os.path.join(harness.ROOT, "docs", "cli.md"))
        part = text.partition("\n## For programs\n")[2].partition("\n### Setup\n")[0]
        for key in ("held", "min_mem_gb", "min_disk_gb"):
            self.assertRegex(part, rf"\b{key}\b", "docs/cli.md does not name the key where it describes ork snapshot")


if __name__ == "__main__":
    unittest.main()
