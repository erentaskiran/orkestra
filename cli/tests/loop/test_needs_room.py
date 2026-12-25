#!/usr/bin/env python3
"""Tests for the rows `curl`, `memory` and `disk` of `ork setup` (#736).
Run: python3 -I cli/tests/loop/test_needs_room.py -v"""
import contextlib
import errno
import io
import json
import os
import re
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.loop import needs
from orkloop.state import core
from orkloop.state.config import LOOP_KEYS


NEW = ["curl", "memory", "disk"]
MEM, DISK = "admission.min_mem_gb", "admission.min_disk_gb"
STATVFS = os.statvfs


class Room(harness.Sim):
    """PATH and loop.step_path are two folders without git, curl and claude. A folder in `free` is a disk of its own.
    A text in place of a number of GB is a measurement that fails."""

    def setUp(self):
        super().setUp()
        self.on_path, self.on_step = (os.path.join(self.d, x) for x in ("on-path", "on-step"))
        for folder in (self.on_path, self.on_step):
            os.makedirs(folder)
        os.symlink(sys.executable, os.path.join(self.on_path, "python3"))
        self.env.update(PATH=self.on_path, ORK_GH=os.path.join(self.on_path, "gh"))
        for name in ("ORK_DISK_FREE_GB", "ORK_ROUND", "ORK_ROUND_STATE"):
            self.env.pop(name, None)
        release = os.path.join(self.d, "os-release")
        with open(release, "w") as f:
            f.write("ID=fedora\n")
        os.remove(os.path.join(self.env["ORK_PROC_ROOT"], "pressure", "memory"))
        self.free = {"/": 500}
        key = "loop.step_path"
        for patch in (mock.patch.object(needs, "OS_RELEASE", release), mock.patch.object(os, "statvfs", self.statvfs),
                      mock.patch.dict(LOOP_KEYS, {key: (self.on_step, *LOOP_KEYS[key][1:])})):
            patch.start()
            self.addCleanup(patch.stop)

    def statvfs(self, path):
        STATVFS(path)
        real = os.path.realpath(path)
        free = self.free[max((x for x in self.free if os.path.commonpath([x, real]) == x), key=len)]
        if isinstance(free, str):
            raise PermissionError(errno.EACCES, free, path)
        return types.SimpleNamespace(f_bsize=4096, f_frsize=4096, f_blocks=2 ** 40, f_bfree=2 ** 39,
                                     f_bavail=int(free * 2 ** 18))

    def memory(self, gib):
        path = os.path.join(self.env["ORK_PROC_ROOT"], "meminfo")
        if gib == "no file":
            return os.remove(path)
        with open(path, "w") as f:
            f.write("MemTotal: 32000000 kB\nMemFree: 1024 kB\n")
            f.write("" if gib == "no line" else f"MemAvailable: {int(gib * 2 ** 20)} kB\n")

    def ork(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        try:
            with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                core.load_env(core.ORK_SCRIPT)
                code = cli.main(list(argv))
        finally:
            core.load_env(core.ORK_SCRIPT)
        self.assertFalse(code, f"ork {' '.join(argv)}: exit {code}: {err.getvalue()}")
        return out.getvalue()

    def rows(self):
        rows = json.loads(self.ork("setup"))["needs"]
        self.assertEqual([x["id"] for x in rows][-4:], ["identity", *NEW])
        return {x["id"]: x for x in rows}

    def full(self, row, key, free, limit):
        self.assertEqual((row["ok"], row["fix"]), (False, None), row)
        self.assertIn(key, row["text"])
        numbers = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", row["text"])]
        self.assertTrue(any(abs(x - free) <= 0.1 and x < limit for x in numbers),
                        f"nothing near {free} and below {limit} in {row['text']!r}")
        self.assertIn(limit, numbers, row["text"])

    def test_a_clean_machine(self):
        self.env["ORK_STATE"] = os.path.join(self.d, "new", "deep", "state")
        self.free[os.path.realpath(self.d)] = 19.96875
        self.memory(5.96875)
        rows = self.rows()
        self.full(rows["memory"], MEM, 5.96875, 6)
        self.full(rows["disk"], DISK, 19.96875, 20)
        self.assertFalse(os.path.exists(os.path.join(self.d, "new")), "ork setup made the folder of the state")

    def test_the_limit_that_counts_now(self):
        for limits, free, want in ((("unset", "unset"), (5.875, 19.875), (6, 20)), (("3", "7.5"), (2.5, 7.25), (3, 7.5)),
                                   (("3", "7.5"), (3, 7.5), None), (("0", "0"), (0, 0), None),
                                   (("3", "7.5"), ("no file", 7.25), (3, 7.5)),
                                   (("3", "7.5"), ("no line", "no answer"), (3, 7.5))):
            with self.subTest(limits=limits, free=free):
                for key, value in zip((MEM, DISK), limits):
                    self.ork("config-set", key, value)
                self.memory(free[0])
                self.free[os.path.realpath(self.env["ORK_STATE"])] = free[1]
                rows = self.rows()
                for name, key, is_free, limit in zip(NEW[1:], (MEM, DISK), free, want or (None, None)):
                    row = rows[name]
                    self.assertTrue(row["text"], row)
                    if want and not isinstance(is_free, str):
                        self.full(row, key, is_free, limit)
                    else:
                        self.assertEqual((row["ok"], row["fix"]), (not want, None), row)
                    if isinstance(is_free, str):
                        self.assertNotRegex(row["text"], r"\b0(\.0+)? ?Gi?B", "a failed measurement is not 0 GB")

    def test_curl(self):
        for there, ok in (((), False), (("on-path/curl",), True), (("on-step/curl",), False), (("on-step/claude",), True),
                          (("on-path/claude",), False)):
            with self.subTest(there=there):
                paths = [os.path.join(self.d, name) for name in there]
                for path in paths:
                    with open(path, "w") as f:
                        f.write('#!/bin/sh\n: > "$0.ran"\n')
                    os.chmod(path, 0o755)
                rows = self.rows()
                for path in paths:
                    os.remove(path)
                self.assertEqual([x for x in paths if os.path.exists(x + ".ran")], [], "ork setup started it")
                self.assertIn("dnf install", rows["git"]["fix"])
                self.assertEqual((rows["curl"]["ok"], rows["curl"]["fix"]), (ok, None if ok else rows["git"]["fix"]),
                                 rows["curl"])
                self.assertTrue(rows["curl"]["text"])

    def test_the_docs_name_the_rows(self):
        with open(os.path.join(core.CHECKOUT, "docs", "cli.md"), encoding="utf-8") as f:
            part = f.read().partition("\n### Setup\n")[2].partition("\n### ")[0]
        self.assertEqual([x for x in dict.fromkeys(re.findall(r"`(\w+)`", part)) if x in NEW], NEW)


if __name__ == "__main__":
    unittest.main()
