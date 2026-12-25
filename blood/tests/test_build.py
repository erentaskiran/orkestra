#!/usr/bin/env python3
"""Tests of build.sh with a made-up compiler, so nothing is loaded. Run: python3 -I blood/tests/test_build.py -v"""
import hashlib
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMPILER = """#!/bin/sh
case $1 in --version) echo "blood 9.9.9 (made up)"; exit ;; esac
echo "$BLOOD_CPU ${BLOOD_CC:-none} $(cd "$BLOOD_MUSL_SYSROOT/usr/lib" && echo *)" >> "$SEEN"
while [ $# -gt 1 ]; do
  case $1 in -o | --emit-header) echo built > "$2" ;; esac
  shift
done
"""


def archive(path, files):
    with tarfile.open(path, "w:gz") as t:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(text), 0o755
            t.addfile(info, io.BytesIO(text.encode()))


class Build(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ork-build-")
        self.addCleanup(tmp.cleanup)
        self.top = tmp.name
        self.cache, self.source = os.path.join(self.top, "cache"), os.path.join(self.top, "blood")
        os.mkdir(self.cache)
        os.mkdir(self.source)
        shutil.copy(os.path.join(HERE, "build.sh"), self.source)
        for name, text in (("rules.json", "{}"), ("workspace.blood", 'Workspace {\n    toolchain: "9.9.9"\n}\n')):
            with open(os.path.join(self.source, name), "w", encoding="utf-8") as f:
                f.write(text)
        archive(self.cached("blood-9.tar.gz"), {"blood": COMPILER, "LICENSE": "a", "THIRD-PARTY-NOTICES.md": "b", "UNICODE-LICENSE.txt": "c"})
        archive(self.cached("musl-1.apk"), {"usr/lib/crt1.o": "good"})
        archive(self.cached("musl-dev-1.apk"), {"usr/lib/libc.a": "good"})
        self.pin("blood-9.tar.gz", "musl-1.apk", "musl-dev-1.apk")

    def cached(self, name):
        return os.path.join(self.cache, name)

    def pin(self, *names):
        with open(os.path.join(self.source, "pins"), "w", encoding="utf-8") as pins:
            for name in names:
                with open(self.cached(name), "rb") as f:
                    pins.write(f"{hashlib.sha256(f.read()).hexdigest()} https://127.0.0.1:9/{name}\n")

    def build(self, **env):
        """(exit code, stderr, what the compiler saw in each call)"""
        seen = os.path.join(self.top, "seen")
        p = subprocess.run([os.path.join(self.source, "build.sh"), os.path.join(self.top, "out"), self.cache], capture_output=True, text=True, timeout=60,
                           env={"PATH": os.environ["PATH"], "SEEN": seen, **env})
        calls = []
        if os.path.exists(seen):
            with open(seen, encoding="utf-8") as f:
                calls = sorted(set(f.read().splitlines()))
        return p.returncode, p.stderr, calls

    def test_only_the_pinned_files_are_unpacked(self):
        archive(self.cached("musl-old.apk"), {"usr/lib/crt1.o": "foreign", "usr/lib/foreign.o": "foreign"})
        archive(self.cached("blood-old.tar.gz"), {"blood": "#!/bin/sh\necho foreign\n"})
        self.assertEqual(self.build(), (0, "", ["generic none crt1.o libc.a"]))

    def test_what_an_older_build_left_is_not_used(self):
        for folder in ("musl/usr/lib", "tools", "work.old/musl/usr/lib"):
            os.makedirs(self.cached(folder))
        with open(self.cached("musl/usr/lib/foreign.o"), "w", encoding="utf-8") as f:
            f.write("foreign")
        self.assertEqual(self.build(), (0, "", ["generic none crt1.o libc.a"]))
        self.assertEqual(self.build(), (0, "", ["generic none crt1.o libc.a"]))

    def test_the_environment_does_not_steer_the_compiler(self):
        self.assertEqual(self.build(BLOOD_CC="/bin/false", BLOOD_CPU="native"), (0, "", ["generic none crt1.o libc.a"]))

    def test_a_file_with_another_checksum_stops_the_build(self):
        archive(self.cached("musl-1.apk"), {"usr/lib/crt1.o": "changed"})
        code, _, calls = self.build()
        self.assertEqual((code != 0, calls), (True, []))

    def test_a_pin_without_a_use_stops_the_build(self):
        archive(self.cached("other.zip"), {"x": "x"})
        self.pin("blood-9.tar.gz", "musl-1.apk", "musl-dev-1.apk", "other.zip")
        code, err, calls = self.build()
        self.assertEqual((code, calls), (1, []))
        self.assertIn("other.zip", err)


if __name__ == "__main__":
    unittest.main()
