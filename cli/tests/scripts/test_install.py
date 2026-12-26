#!/usr/bin/env python3
"""Tests for install.sh.
Run: python3 -I cli/tests/scripts/test_install.py -v"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib


class Issue434Requirements(unittest.TestCase):
    """--check outside a repository, with doubles for git and gh."""

    def check(self, version):
        with tempfile.TemporaryDirectory(prefix="install-test-") as d:
            git = f'[ "$1" = --version ] && echo "git version {version}"'
            for name, body in (("git", git), ("gh", "exit 1")):
                with open(os.path.join(d, name), "w") as f:
                    f.write(f"#!/bin/sh\n{body}\n")
                os.chmod(os.path.join(d, name), 0o755)
            p = subprocess.run(["bash", os.path.join(harness.ROOT, "install.sh"), "--check"], cwd=d, capture_output=True,
                               text=True, env=dict(os.environ, HOME=d, PATH=d + os.pathsep + os.environ["PATH"]))
        return p.returncode, p.stdout

    def test_git_is_judged_by_its_version(self):
        for version, code, mark in (("2.56.0", 0, "ok  "), ("2.31.0", 0, "ok  "), ("3.0.1", 0, "ok  "),
                                    ("2.39.3 (Apple Git-145)", 0, "ok  "), ("2.30.9", 1, "MISS"), ("1.99.0", 1, "MISS")):
            with self.subTest(version=version):
                got, out = self.check(version)
                self.assertIn(f"{mark}  git >= 2.31", out)
                self.assertEqual(got, code, out)


class FirstUser(unittest.TestCase):
    """The installer on a machine that has only the named programs, in an own HOME."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="install-test-")
        self.addCleanup(shutil.rmtree, self.d)
        self.bin, self.home = os.path.join(self.d, "bin"), os.path.join(self.d, "my home")
        for folder in (self.bin, self.home):
            os.mkdir(folder)
        for name in ("bash", "dirname", "python3", "git", "readlink", "ln", "mkdir", "rm"):
            os.symlink(shutil.which(name), os.path.join(self.bin, name))

    def install(self, *args, top=harness.ROOT):
        p = subprocess.run(["bash", os.path.join(top, "install.sh"), *args], cwd=self.d, capture_output=True, text=True,
                           env={"HOME": self.home, "PATH": self.bin})
        self.assertEqual((p.returncode, p.stderr), (0, ""), p.stdout)
        return p.stdout

    def made(self):
        return sorted(os.path.relpath(os.path.join(d, n), self.home) for d, folders, names in os.walk(self.home) for n in names + folders)

    def test_what_ork_loop_needs_is_looked_for(self):
        tools = ("claude", "bwrap", "socat", "systemctl", "loginctl")
        out = self.install("--check")
        for tool in tools:
            self.assertRegex(out, rf"(?m)^warn  {tool} \(optional: .*; ork loop needs it, the chat skill does not\)$")
        os.makedirs(os.path.join(self.home, ".local", "bin"))
        for tool in tools:
            folder = os.path.join(self.home, ".local", "bin") if tool == "claude" else self.bin
            os.symlink(shutil.which("true"), os.path.join(folder, tool))
        out = self.install("--check")
        for tool in tools:
            self.assertRegex(out, rf"(?m)^ok    {tool}$")

    def test_the_last_lines_name_both_ways_on(self):
        out = self.install().splitlines()
        self.assertIn("ork loop", out[-2])
        self.assertIn(f"{harness.ROOT}/README.md", out[-2])
        self.assertIn("/orkestra-setup", out[-1])

    def test_links_from_before_the_move_are_renewed_and_removed(self):
        skills = os.path.join(self.home, ".claude", "skills")
        old = {"orkestra": harness.ROOT, "orkestra-setup": os.path.join(harness.ROOT, "orkestra-setup")}
        for args, want in (((), {name: os.path.join(harness.ROOT, "skills", name) for name in old}), (("--uninstall",), {})):
            os.makedirs(skills, exist_ok=True)
            for name, place in old.items():
                if os.path.lexists(os.path.join(skills, name)):
                    os.remove(os.path.join(skills, name))
                os.symlink(place, os.path.join(skills, name))
            self.install(*args)
            self.assertEqual({name: os.readlink(os.path.join(skills, name)) for name in os.listdir(skills)}, want)

    def test_the_built_reader_is_linked_into_the_checkout(self):
        top = os.path.join(self.d, "checkout")
        shutil.copytree(os.path.join(harness.ROOT, "skills"), os.path.join(top, "skills"), symlinks=True)
        shutil.copy2(os.path.join(harness.ROOT, "install.sh"), top)
        os.symlink(shutil.which("rmdir"), os.path.join(self.bin, "rmdir"))
        folder, built = os.path.join(top, "cli", "bin"), os.path.join(top, "blood", "out")
        self.assertNotIn("ork-read", self.install(top=top))
        self.assertFalse(os.path.exists(folder))
        os.makedirs(built)
        for name in ("ork-read", "rules.json"):
            fakelib.write_text(os.path.join(built, name), name)
        self.install("--check", top=top)
        self.assertFalse(os.path.exists(folder))
        for _ in range(2):
            self.install(top=top)
            self.assertEqual({n: harness.read_file(os.path.join(folder, n)) for n in os.listdir(folder)},
                             {"ork-read": "ork-read", "ork-read.rules.json": "rules.json"})
        self.install("--uninstall", top=top)
        self.assertEqual(os.listdir(folder), [])
        for name in ("ork-read", "ork-read.rules.json"):
            fakelib.write_text(os.path.join(folder, name), "of a package")
        for args in ((), ("--uninstall",)):
            self.assertNotIn("ork-read", self.install(*args, top=top))
        self.assertEqual({harness.read_file(os.path.join(folder, n)) for n in os.listdir(folder)}, {"of a package"})

    def test_uninstall_names_what_stays_and_removes_only_the_links(self):
        self.install()
        stays = (".config/systemd/user/ork-loop-runner.service", ".config/systemd/user/ork-notify@.service",
                 ".config/systemd/user/ork-1a2b3c-loop-runner.service", ".config/systemd/user/ork-1a2b3c-notify@.service", ".config/orkestra",
                 ".local/state/orkestra", ".local/share/orkestra", ".local/share/orkestra-sessions", ".local/share/orkestra-hidden",
                 ".cache/orkestra")
        for path in stays:
            os.makedirs(os.path.join(self.home, path))
        with open(os.path.join(self.home, ".config", "orkestra", "claude.token"), "w") as f:
            f.write("sentinel-token\n")
        before = self.made()
        out = self.install("--uninstall")
        links = [".claude/skills/orkestra", ".claude/skills/orkestra-setup"]
        self.assertEqual(self.made(), [x for x in before if x not in links])
        self.assertNotIn("sentinel", out)
        for unit in ("ork-loop-runner.service", "ork-1a2b3c-loop-runner.service"):
            self.assertIn(f"systemctl --user disable --now {unit}; rm ", out)
        for path in stays:
            self.assertIn(f"left  {self.home}/{path} (", out)
            self.assertIn(" " + f"{self.home}/{path}".replace(" ", "\\ ") + "\n", out)
        shutil.rmtree(self.home)
        os.makedirs(os.path.join(self.home, ".codex", "skills"))
        os.makedirs(os.path.join(self.home, ".agents", "skills"))
        others = [os.path.join(self.home, ".agents", "skills", name) for name in ("orkestra", "orkestra-setup")]
        for other in others:
            os.symlink("/another/checkout", other)
        subprocess.run(["bash", os.path.join(harness.ROOT, "install.sh"), "--all"], env={"HOME": self.home, "PATH": self.bin},
                       capture_output=True, check=True)
        self.assertIn(f"left  {self.home}/.codex/skills/orkestra (a link", self.install("--uninstall"))
        self.assertNotIn("(a link", self.install("--all", "--uninstall"))
        self.assertEqual([os.readlink(other) for other in others], ["/another/checkout"] * 2)
        self.assertEqual([x for x in self.install("--uninstall").splitlines() if x.startswith("left")],
                         [f"left  {harness.ROOT} (this checkout)"])


if __name__ == "__main__":
    unittest.main()
