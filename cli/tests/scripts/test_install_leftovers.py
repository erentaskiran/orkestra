#!/usr/bin/env python3
"""Tests for the list of `install.sh --uninstall`: what `ork install` and the desktop window made.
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


VERSIONS, WRAPPER, DESKTOP = ".local/share/orkestra-cli", ".local/bin/ork", ".local/state/orkestra-desktop"
UNITS = ".config/systemd/user"
COPIES = [f"{UNITS}/ork-{name}.service.old" for name in ("loop-runner", "notify@", "1a2b3c-loop-runner", "1a2b3c-notify@")]
FOREIGN = f"{UNITS}/backup.service.old"
CASES = (
    ("an installed version lists all that is there", "my home", True, False, [VERSIONS, WRAPPER, DESKTOP, *COPIES]),
    ("a checkout lists them too, not a wrapper that the user changed", "home", False, True, [VERSIONS, DESKTOP, *COPIES]),
    ("a checkout lists the wrapper that outlived its versions", "home", False, False, [WRAPPER]),
)


class Issue728Leftovers(unittest.TestCase):
    """An own HOME with the wrapper that `ork install` writes, and of its other leftovers those that the case lists."""

    def bash(self, home, *args):
        p = subprocess.run(["bash", *args], cwd=home, env={"HOME": home, "PATH": os.environ["PATH"]}, capture_output=True, text=True,
                           errors="replace", timeout=60)
        self.assertEqual(p.returncode, 0, f"{args}\n{p.stdout}{p.stderr}")
        return p.stdout

    def made(self, home):
        return sorted(os.path.relpath(os.path.join(d, n), home) for d, folders, names in os.walk(home) for n in names + folders)

    def prepare(self, home, installed, changed, there):
        """Fill home; the install.sh to run."""
        os.makedirs(os.path.join(home, UNITS))
        with mock.patch.dict(os.environ, HOME=home):
            versions.write_wrapper()
        if changed:
            wrapper = os.path.join(home, WRAPPER)
            text = harness.read_file(wrapper)
            with open(wrapper, "w", encoding="utf-8") as f:
                f.write(text.replace("exec ", "export ORK_STATE=/data/ork\nexec ", 1))
        for path in (FOREIGN, *(p for p in there if p in COPIES)):
            shutil.copyfile(os.path.join(harness.ROOT, "VERSION"), os.path.join(home, path))
        if DESKTOP in there:
            os.makedirs(os.path.join(home, DESKTOP, "folder"))
        for version, link in (("0.9.1", "current"), ("0.9.0", "previous")) if VERSIONS in there else ():
            os.makedirs(os.path.join(home, VERSIONS, version))
            shutil.copyfile(os.path.join(harness.ROOT, "install.sh"), os.path.join(home, VERSIONS, version, "install.sh"))
            os.symlink(version, os.path.join(home, VERSIONS, link))
        return os.path.join(home, VERSIONS, "current", "install.sh") if installed else os.path.join(harness.ROOT, "install.sh")

    def test_the_list_names_what_ork_install_made_and_how_to_remove_it(self):
        for case, name, installed, changed, want in CASES:
            with self.subTest(case), tempfile.TemporaryDirectory(prefix="install-test-") as d:
                home = os.path.join(os.path.realpath(d), name)
                script = self.prepare(home, installed, changed, want)
                before = self.made(home)
                out = self.bash(home, script, "--uninstall")
                self.assertEqual(self.made(home), before, "the list itself removed or made something")
                lines = out.splitlines()
                commands = {path: lines[i + 1] for path in (VERSIONS, WRAPPER, DESKTOP, *COPIES, FOREIGN)
                            for i, line in enumerate(lines[:-1]) if line.startswith(f"left  {home}/{path} (")}
                self.assertEqual(list(commands), want, out)
                for path, command in commands.items():
                    self.bash(home, "-c", command)
                    self.assertFalse(os.path.lexists(os.path.join(home, path)), f"still there after {command}")


if __name__ == "__main__":
    unittest.main()
