#!/usr/bin/env python3
"""Tests for the skills in a version that `ork install` makes: cli/orkloop/loop/versions.py and install.sh together.
Run: python3 -I cli/tests/loop/test_versions_skills.py -v"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib

COLD_STARTS = 1, "install --back has to run from the installed copy of ork, not from the one that self.ork runs"


PACKAGE = ("LICENSE", "README.md", "install.sh", "cli", "docs", "skills", "scripts/ork.py")
SKILLS = ("orkestra", "orkestra-setup")
KILLED = """import os, runpy, sys
folder, script = sys.argv[1:]
sys.path.insert(0, os.path.dirname(script))
sys.argv = [script, "install"]
sys.addaudithook(lambda *event: os.path.isdir(folder) and os._exit(9))
runpy.run_path(script, run_name="__main__")
"""


class Issue722Skills(unittest.TestCase):
    """The files that desktop/package/build.sh packs, an own HOME, and a folder of versions that is a link to another disk."""
    maxDiff = None

    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp(prefix="ork-skills-"))
        self.addCleanup(shutil.rmtree, self.d)
        self.home, self.package, disk, proc = (os.path.join(self.d, x) for x in ("home", "package", "disk", "proc"))
        self.r = os.path.join(self.home, ".local", "share", "orkestra-cli")
        for folder in (os.path.dirname(self.r), disk, proc, os.path.join(self.package, "scripts")):
            os.makedirs(folder)
        os.symlink(disk, self.r)
        for name in PACKAGE:
            source, target = os.path.join(harness.ROOT, name), os.path.join(self.package, name)
            if os.path.isdir(source):
                shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "tests", "bin"))
            else:
                shutil.copy2(source, target)
        subprocess.run(["chmod", "-R", "u+w", self.package], check=True)
        self.env = {"HOME": self.home, "PATH": os.environ["PATH"], "ORK_PROC_ROOT": proc, "PYTHONDONTWRITEBYTECODE": "1"}
        self.install("0.9.0")

    def run_any(self, *command):
        return subprocess.run(command, cwd=self.d, env=self.env, capture_output=True, text=True, errors="replace", timeout=60)

    def run_ok(self, *command):
        p = self.run_any(*command)
        self.assertEqual((p.returncode, p.stderr), (0, ""), f"{command}\n{p.stdout}")
        return p.stdout

    def installer(self, version):
        fakelib.write_text(os.path.join(self.package, "VERSION"), version + "\n")
        return os.path.join(self.package, "cli", "ork.py")

    def install(self, version):
        self.run_ok(sys.executable, self.installer(version), "install")

    def paths(self, version):
        """{path below the folder of this version: its real folder and its own name} of all that is in it."""
        top = os.path.realpath(os.path.join(self.r, version))
        return {os.path.relpath(os.path.join(f, n), top): os.path.join(f, n) for f, ds, fs in os.walk(top) for n in ds + fs}

    def sizes(self, version):
        return {(name, os.path.isdir(p) or os.lstat(p).st_size) for name, p in self.paths(version).items()}

    def link_skills(self, top, folder):
        """Run the install.sh of top for this folder of skills; the file that its hint names is there."""
        out = self.run_ok(os.path.join(top, "install.sh"), "--dir", folder)
        named = re.findall(r"[~/][^\s\"'`]*\.md\b", out)
        self.assertTrue(named, out)
        self.assertEqual([x for x in named if not os.path.isfile(x.replace("~", self.home, 1))], [], out)

    def links(self, *folders):
        """{path below the scratch folder: the real path that it leads to} of all that is in these folders."""
        return {os.path.relpath(os.path.join(f, n), self.d): os.path.realpath(os.path.join(f, n)) for f in folders for n in os.listdir(f)}

    def test_every_link_leads_into_its_own_version_and_the_skill_starts_ork(self):
        script = os.path.join(self.r, "current", "skills", "orkestra", "scripts", "ork.py")
        self.assertIn("usage: ", self.run_ok(sys.executable, script, "--help"))
        self.install("0.9.1")
        astray = {}
        for version in ("0.9.0", "0.9.1"):
            top = os.path.realpath(os.path.join(self.r, version))
            for name, path in self.paths(version).items():
                real = os.path.realpath(path)
                if os.path.islink(path) and not (os.path.exists(real) and real.startswith(top + os.sep)):
                    astray[name] = os.readlink(path)
        self.assertEqual(astray, {}, "links that lead nowhere or out of their version")

    def test_a_folder_of_a_version_is_complete_whenever_it_is_there(self):
        whole = self.sizes("0.9.0")
        for version, name in (("0.9.1", "README.md"), ("0.9.2", "scripts/ork.py"), ("0.9.3", None)):
            with self.subTest(unreadable=name, killed=not name):
                if name:
                    path = os.path.join(self.package, name)
                    os.rename(path, path + ".kept")
                    os.mkfifo(path)
                    self.run_any(sys.executable, self.installer(version), "install")
                    os.replace(path + ".kept", path)
                else:
                    p = self.run_any(sys.executable, "-c", KILLED, os.path.join(self.r, version), self.installer(version))
                    self.assertEqual(p.returncode, 9, p.stdout + p.stderr)
                there = os.path.isdir(os.path.join(self.r, version))
                self.assertEqual(sorted(whole ^ self.sizes(version)) if there else [], [], "differs from a whole copy")

    def test_linked_skills_outlive_updates_and_each_install_sh_removes_its_own(self):
        by_current, by_version, by_package = folders = [os.path.join(self.home, x) for x in ("current", "version", "package")]
        self.link_skills(os.path.join(self.r, "current"), by_current)
        self.link_skills(os.path.join(self.r, "0.9.0"), by_version)
        os.symlink(self.package, os.path.join(self.d, "way"))
        self.link_skills(os.path.join(self.d, "way"), by_package)
        packaged = {f"home/package/{name}": os.path.join(self.package, "skills", name) for name in SKILLS}
        self.assertEqual({f"home/package/{n}": os.readlink(os.path.join(by_package, n)) for n in os.listdir(by_package)}, packaged)
        self.install("0.9.1")
        self.install("0.9.2")
        self.assertFalse(os.path.exists(os.path.join(self.r, "0.9.0")), "0.9.0 is still there, so this shows nothing")
        for version, back in (("0.9.2", False), ("0.9.1", True)):
            if back:
                self.run_ok(sys.executable, os.path.join(self.r, "current", "cli", "ork.py"), "install", "--back")
            top = os.path.realpath(os.path.join(self.r, version))
            want = {f"home/{folder}/{name}": os.path.join(top, "skills", name) for folder in ("current", "version") for name in SKILLS}
            self.assertEqual(self.links(by_current, by_version), want)
        everywhere = [x for folder in folders for x in ("--dir", folder)]
        self.run_ok(os.path.join(self.package, "install.sh"), "--uninstall", *everywhere)
        self.assertEqual(self.links(*folders), want)
        self.link_skills(self.package, by_package)
        self.run_ok(os.path.join(self.r, "0.9.2", "install.sh"), "--uninstall", *everywhere)
        self.assertEqual(self.links(*folders), packaged)


if __name__ == "__main__":
    unittest.main()
