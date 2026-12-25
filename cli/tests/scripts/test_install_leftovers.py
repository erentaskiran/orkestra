#!/usr/bin/env python3
"""Tests for the list of `install.sh --uninstall`: what `ork install` made, cli/orkloop/loop/versions.py and install.sh together.
Run: python3 -I cli/tests/scripts/test_install_leftovers.py -v"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import versions


VERSIONS, WRAPPER = ".local/share/orkestra-cli", ".local/bin/ork"
CASES = (
    ("an installed version lists all versions and the wrapper", "my home", True, False, [WRAPPER, VERSIONS]),
    ("a checkout lists the wrapper that outlived its versions", "home", False, False, [WRAPPER]),
    ("a wrapper that the user changed is not listed", "home", True, True, [VERSIONS]),
)


class Issue728Leftovers(unittest.TestCase):
    """An own HOME with the wrapper that `ork install` writes and a folder of two versions."""

    def bash(self, home, *args):
        p = subprocess.run(["bash", *args], cwd=home, env={"HOME": home, "PATH": os.environ["PATH"]}, capture_output=True, text=True,
                           errors="replace", timeout=60)
        self.assertEqual(p.returncode, 0, f"{args}\n{p.stdout}{p.stderr}")
        return p.stdout

    def made(self, home):
        return sorted(os.path.relpath(os.path.join(d, n), home) for d, folders, names in os.walk(home) for n in names + folders)

    def prepare(self, home, installed, changed):
        """Fill home; the install.sh to run."""
        os.mkdir(home)
        with mock.patch.dict(os.environ, HOME=home):
            versions.write_wrapper()
        if changed:
            wrapper = os.path.join(home, WRAPPER)
            text = harness.read_file(wrapper)
            with open(wrapper, "w", encoding="utf-8") as f:
                f.write(text.replace("exec ", "export ORK_STATE=/data/ork\nexec ", 1))
        if not installed:
            return os.path.join(harness.ROOT, "install.sh")
        for version, link in (("0.9.1", "current"), ("0.9.0", "previous")):
            os.makedirs(os.path.join(home, VERSIONS, version))
            shutil.copy(os.path.join(harness.ROOT, "install.sh"), os.path.join(home, VERSIONS, version))
            os.symlink(version, os.path.join(home, VERSIONS, link))
        return os.path.join(home, VERSIONS, "current", "install.sh")

    def test_the_list_names_what_ork_install_made_and_how_to_remove_it(self):
        for case, name, installed, changed, want in CASES:
            with self.subTest(case), tempfile.TemporaryDirectory(prefix="install-test-") as d:
                home = os.path.join(os.path.realpath(d), name)
                script = self.prepare(home, installed, changed)
                before = self.made(home)
                out = self.bash(home, script, "--uninstall")
                self.assertEqual(self.made(home), before, "the list itself removed or made something")
                lines = out.splitlines()
                commands = {path: lines[i + 1] for path in (WRAPPER, VERSIONS) for i, line in enumerate(lines[:-1])
                            if line.startswith(f"left  {home}/{path} (")}
                self.assertEqual(sorted(commands), want, out)
                for path, command in commands.items():
                    self.bash(home, "-c", command)
                    self.assertFalse(os.path.lexists(os.path.join(home, path)), f"still there after {command}")


if __name__ == "__main__":
    unittest.main()
