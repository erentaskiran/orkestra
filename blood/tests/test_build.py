#!/usr/bin/env python3
"""Tests of build.sh and package.sh with a made-up compiler and a made-up curl, so nothing is loaded. Run: python3 -I blood/tests/test_build.py -v"""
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


CURL = """#!/bin/sh
for url; do last=$url; done
while [ "$1" != -o ]; do shift; done
echo "$last" >> "$CALLED"
cp "$PLACES/$(echo "$last" | cut -d/ -f3)/${last##*/}" "$2" 2> /dev/null || exit 22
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
        os.mkdir(os.path.join(self.source, "licences"))
        self.places, self.called, self.seen = (os.path.join(self.top, name) for name in ("places", "called", "seen"))
        os.mkdir(os.path.join(self.top, "bin"))
        self.program("curl", CURL)
        self.clang("clang", "18.1.3")
        for name in ("build.sh", "package.sh"):
            shutil.copy(os.path.join(HERE, name), self.source)
        for name, text in (("rules.json", "{}"), ("licences/musl.txt", "d"), ("workspace.blood", 'Workspace {\n    toolchain: "9.9.9"\n}\n')):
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

    def program(self, name, text):
        with open(os.path.join(self.top, "bin", name), "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(f.name, 0o755)

    def clang(self, name, version):
        self.program(name, f'#!/bin/sh\necho "Ubuntu clang version {version} (made up)"\n')

    def env(self):
        return {"PATH": os.path.join(self.top, "bin") + os.pathsep + os.environ["PATH"], "SEEN": self.seen, "CALLED": self.called, "PLACES": self.places}

    def build(self, *folders, **env):
        """(exit code, stderr, what the compiler saw in each call)"""
        folders = folders or (os.path.join(self.top, "out"), self.cache)
        p = subprocess.run([os.path.join(self.source, "build.sh"), *folders], capture_output=True, text=True, timeout=60,
                           env={**self.env(), **env})
        calls = []
        if os.path.exists(self.seen):
            with open(self.seen, encoding="utf-8") as f:
                calls = sorted(set(f.read().splitlines()))
        return p.returncode, p.stderr, calls

    def test_the_cache_lies_outside_of_the_checkout(self):
        for env, below in (({"HOME": self.top, "XDG_CACHE_HOME": ""}, ".cache/orkestra/blood"), ({"XDG_CACHE_HOME": os.path.join(self.top, "xdg")}, "xdg/orkestra/blood")):
            with self.subTest(below):
                shutil.copytree(self.cache, os.path.join(self.top, below))
                p = subprocess.run([os.path.join(self.source, "build.sh")], capture_output=True, text=True, timeout=60, env={**self.env(), **env})
                self.assertEqual((p.returncode, p.stderr), (0, ""))
                self.assertEqual(sorted(os.listdir(self.source)), ["build.sh", "licences", "out", "package.sh", "pins", "rules.json", "workspace.blood"])

    def test_an_old_clang_is_named_before_anything_is_loaded(self):
        for name in ("clang", *(f"clang-{n}" for n in range(16, 41))):
            self.clang(name, "14.0.0")
        fresh = os.path.join(self.top, "fresh")
        code, err, _ = self.build(os.path.join(self.top, "out"), fresh)
        self.assertEqual((code, err.count("\n"), os.path.exists(fresh), os.path.exists(self.called)), (1, 1, False, False))
        for word in ("Clang 16 or newer", "clang and lld", "archive of a release"):
            self.assertIn(word, err)
        self.clang("clang-16", "16.0.6")
        self.assertEqual(self.build(), (0, "", ["generic none crt1.o libc.a"]))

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

    def load(self, places, **env):
        """Build with no musl-1.apk in the cache but in these places: {host: whether it is the pinned one}. (exit code, places asked)"""
        kept = self.cached("musl-1.apk")
        for host, right in places.items():
            os.makedirs(os.path.join(self.places, host))
            path = os.path.join(self.places, host, "musl-1.apk")
            shutil.copy(kept, path)
            if not right:
                archive(path, {"usr/lib/crt1.o": "changed"})
        os.unlink(kept)
        code, _, calls = self.build(**env)
        self.assertEqual(calls, [] if code else ["generic none crt1.o libc.a"])
        with open(self.called, encoding="utf-8") as f:
            return code, [url.split("/")[2] for url in f.read().split()]

    def test_our_own_release_comes_first(self):
        self.assertEqual(self.load({"github.com": True, "127.0.0.1:9": True}), (0, ["github.com"]))

    def test_the_first_address_is_the_way_out(self):
        self.assertEqual(self.load({"127.0.0.1:9": True}), (0, ["github.com", "127.0.0.1:9"]))

    def test_a_changed_file_of_ours_is_not_taken(self):
        self.assertEqual(self.load({"github.com": False, "127.0.0.1:9": True}), (0, ["github.com", "127.0.0.1:9"]))

    def test_no_place_with_the_pinned_file(self):
        self.assertEqual(self.load({"github.com": False, "127.0.0.1:9": False}), (1, ["github.com", "127.0.0.1:9"]))

    def test_another_place_can_be_named(self):
        self.assertEqual(self.load({"mirror.example": True}, BLOOD_FILES="https://mirror.example/x"), (0, ["mirror.example"]))

    def pack(self):
        """(exit code, stderr, {file: (mode, text)}) of package.sh"""
        folder = os.path.join(self.top, "packed")
        p = subprocess.run([os.path.join(self.source, "package.sh"), folder, os.path.join(self.top, "out")], capture_output=True, text=True, timeout=60)
        files = {}
        for name in os.listdir(folder) if os.path.isdir(folder) else ():
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                files[name] = (os.stat(f.name).st_mode & 0o777, f.read())
        return p.returncode, p.stderr, files

    def test_the_reader_is_packed_with_its_rules_and_licences(self):
        self.build()
        os.chmod(os.path.join(self.top, "out", "ork-read"), 0o600)
        code, err, files = self.pack()
        self.assertEqual((code, err), (0, ""))
        licences = files.pop("ork-read.licences.txt")
        self.assertEqual(files, {"ork-read": (0o755, "built\n"), "ork-read.rules.json": (0o644, "{}")})
        self.assertEqual((licences[0], [x for x in "abcd" if f"\n\n{x}" in licences[1]]), (0o644, list("abcd")))

    def test_what_is_missing_damaged_or_old_is_not_packed(self):
        self.assertIn("run blood/build.sh first", self.pack()[1])
        for path, word in ((os.path.join(self.top, "out", "ork-read"), "damaged"), (os.path.join(self.source, "rules.json"), "other rules"),
                           (os.path.join(self.top, "out", "licences", "musl.txt"), "no licences/musl.txt")):
            with self.subTest(path):
                with open(os.path.join(self.source, "rules.json"), "w", encoding="utf-8") as f:
                    f.write("{}")
                self.assertEqual(self.build()[0], 0)
                with open(path, "w", encoding="utf-8") as f:
                    f.write("" if "musl" in path else "changed")
                code, err, files = self.pack()
                self.assertEqual((code, files), (1, {}))
                self.assertIn(word, err)

    def test_a_pin_without_a_use_stops_the_build(self):
        archive(self.cached("other.zip"), {"x": "x"})
        self.pin("blood-9.tar.gz", "musl-1.apk", "musl-dev-1.apk", "other.zip")
        code, err, calls = self.build()
        self.assertEqual((code, calls), (1, []))
        self.assertIn("other.zip", err)


if __name__ == "__main__":
    unittest.main()
