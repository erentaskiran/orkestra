#!/usr/bin/env python3
"""Tests for tools/archive.sh, which packs a release. Run: python3 -I cli/tests/scripts/test_archive.py -v"""
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib


SCRIPTS = ("tools/archive.sh", "blood/package.sh")
TEXTS = ("blood.txt", "blood-third-party.md", "musl.txt", "unicode.txt")


class Archive(unittest.TestCase):
    """A made-up repository with the two scripts, and made-up results of blood/build.sh."""

    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp(prefix="ork-archive-"))
        self.addCleanup(shutil.rmtree, self.d)
        self.top, self.file = os.path.join(self.d, "repository"), os.path.join(self.d, "x.tar.gz")
        for name in SCRIPTS:
            os.makedirs(os.path.dirname(os.path.join(self.top, name)))
            shutil.copy2(os.path.join(harness.ROOT, name), os.path.join(self.top, name))
        fakelib.write_text(os.path.join(self.top, "blood", "rules.json"), "{}")
        fakelib.write_text(os.path.join(self.top, ".gitignore"), "/blood/out/\n/cli/bin/\n")
        for args in (("init", "-q"), ("add", "-A"), ("-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-q", "-m", "a")):
            subprocess.run(["git", *args], cwd=self.top, check=True, capture_output=True)

    def pack(self):
        return subprocess.run([os.path.join(self.top, "tools", "archive.sh"), "v1.2.3", self.file], cwd=self.d, capture_output=True, text=True)

    def test_the_reader_stands_beside_the_files_of_the_commit(self):
        self.assertIn("run blood/build.sh first", self.pack().stderr)
        self.assertFalse(os.path.exists(self.file))
        out = os.path.join(self.top, "blood", "out")
        for name, text in (("ork-read", "reader"), ("rules.json", "{}"), *(("licences/" + t, t) for t in TEXTS)):
            fakelib.write_text(os.path.join(out, name), text)
        fakelib.write_text(os.path.join(out, "SHA256SUMS"), "".join(f"{hashlib.sha256(text).hexdigest()}  {name}\n"
                                                                     for name, text in (("ork-read", b"reader"), ("rules.json", b"{}"))))
        fakelib.write_text(os.path.join(self.top, "cli", "bin", "ork-read"), "old")
        p = self.pack()
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        with tarfile.open(self.file) as t:
            files = {m.name: (m.mode, t.extractfile(m).read().decode()) for m in t.getmembers() if m.isfile()}
        folder = "orkestra-v1.2.3/"
        self.assertEqual(files[folder + "cli/bin/ork-read"], (0o755, "reader"))
        self.assertEqual(files[folder + "cli/bin/ork-read.rules.json"], (0o644, "{}"))
        self.assertEqual([t for t in TEXTS if f"\n{t}" not in files[folder + "cli/bin/ork-read.licences.txt"][1]], [])
        self.assertEqual(sorted(files), sorted(folder + n for n in (".gitignore", "blood/rules.json", "cli/bin/ork-read", "cli/bin/ork-read.licences.txt",
                                                                    "cli/bin/ork-read.rules.json", *SCRIPTS)))


if __name__ == "__main__":
    unittest.main()
