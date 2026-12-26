#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/versions.py.
Run: python3 -I cli/tests/loop/test_versions.py -v"""
import json
import os
import shlex
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib

COLD_STARTS = 1, "the ork.py of a copied ork has to run on as its own process while versions change under it"


RUNNER = "ork-loop-runner.service"
NOTIFY = "ork-notify@.service"
SCOPE = "ork-L1-u1.scope"
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
CTL = """#!{python}
import os, subprocess, sys
args = [a for a in sys.argv[1:] if a != "--user"]
home = os.environ["HOME"]
current = os.path.join(home, ".local/share/orkestra-cli/current")
fail = os.path.join(home, ".fake/fail-start")
with open(os.path.join(home, ".fake/ctl.log"), "a") as f:
    f.write(args[0] + " " + os.path.basename(os.path.realpath(current)) + "\\n")
made = False
try:
    with open(os.path.join(home, ".fake/fail-unit")) as f:
        bad = f.read()
    with open(os.path.join(home, ".config/systemd/user/{runner}")) as f:
        made = args[0] == "restart" and bad in f.read()
except FileNotFoundError:
    pass
if made:
    open(fail, "w").close()
if args[0] == "daemon-reload" and os.path.exists(os.path.join(home, ".fake/fail-reload")):
    sys.exit(1)
rc = subprocess.run([sys.executable, {fake!r}, *sys.argv[1:]]).returncode
if made:
    os.unlink(fail)
sys.exit(rc)
"""


class Install(harness.Sim):
    """A scratch HOME with the default folders of ork, packages built from this checkout, the doubles of systemctl and
    loginctl, and first on PATH real names of the programs that note their call and fail."""

    def setUp(self):
        super().setUp()
        for name in ("ORK_STATE", "ORK_WORKTREES", "ORK_BRIEFS", "ORK_SESSIONS", "ORK_HIDDEN", "ORK_AGENT_CACHE",
                     "ORK_PROC_ROOT", "ORK_ROUND", "ORK_ROUND_STATE"):
            self.env.pop(name, None)
        guard = os.path.join(self.d, "guard")
        self.called = os.path.join(self.d, "called")
        os.makedirs(guard)
        for name in ("systemctl", "loginctl", "systemd-run"):
            self.script(os.path.join(guard, name),
                        f"#!/bin/sh\necho \"$0 $*\" >> {shlex.quote(self.called)}\nexit 97\n")
        self.env["PATH"] = guard + os.pathsep + self.env["PATH"]
        ctl = os.path.join(self.d, "ctl")
        self.script(ctl, CTL.format(python=sys.executable, runner=RUNNER, fake=self.env["ORK_SYSTEMCTL"]))
        self.env["ORK_SYSTEMCTL"] = ctl
        self.r = os.path.join(self.home, ".local", "share", "orkestra-cli")
        self.units = os.path.join(self.home, ".config", "systemd", "user")
        self.wrapper = os.path.join(self.home, ".local", "bin", "ork")

    def tearDown(self):
        called = os.path.exists(self.called)
        super().tearDown()
        self.assertFalse(called, "a real program was called")

    def script(self, path, text):
        fakelib.write_text(path, text)
        os.chmod(path, 0o755)

    def package(self, version):
        """A folder as a desktop package brings it."""
        top = os.path.join(self.d, f"package-{version}")
        if os.path.isdir(top):
            return top
        for name in ("cli", "skills", "docs"):
            shutil.copytree(os.path.join(REPO, name), os.path.join(top, name), symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__", "tests", "bin"))
        os.makedirs(os.path.join(top, "scripts"))
        for name in ("LICENSE", "README.md", "install.sh", "scripts/ork.py"):
            shutil.copy2(os.path.join(REPO, name), os.path.join(top, name))
        fakelib.write_text(os.path.join(top, "VERSION"), version + "\n")
        fakelib.write_text(os.path.join(top, "cli", "tests", "test_x.py"), "")
        fakelib.write_text(os.path.join(top, "cli", "__pycache__", "x.pyc"), "")
        return top

    def start(self, folder, *args):
        """A real start of the ork.py of a copied ork, as a process that runs on."""
        return subprocess.Popen([sys.executable, os.path.join(folder, "cli", "ork.py"), *args], env=self.env,
                                cwd=self.d, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def ended(self, p, code):
        out = p.communicate(timeout=120)[0]
        self.assertEqual(p.returncode, code, out)
        self.assertNotIn("Traceback", out)
        return out

    def install(self, version, *args, code=0):
        return self.run_in(self.package(version), "install", *args, code=code)

    def run_in(self, folder, *args, code=0):
        return self.ended(self.start(folder, *args), code)

    def version(self, name):
        return os.path.join(self.r, name)

    def script_of(self, name):
        return os.path.join(self.version(name), "cli", "ork.py")

    def linked(self, name):
        return os.path.basename(os.path.realpath(self.version(name)))

    def folders(self):
        return sorted(n for n in os.listdir(self.r) if not os.path.islink(self.version(n)))

    def unit_files(self):
        if not os.path.isdir(self.units):
            return {}
        return {n: harness.read_file(os.path.join(self.units, n)) for n in sorted(os.listdir(self.units))}

    def calls(self):
        log = os.path.join(self.fake, "log", "systemctl.jsonl")
        return [e["argv"][1:] for e in fakelib.read_records(log)]

    def changing(self):
        return [a for a in self.calls() if a[0] != "show"]

    def forget_calls(self):
        for name in (os.path.join("log", "systemctl.jsonl"), "ctl.log"):
            if os.path.exists(os.path.join(self.fake, name)):
                os.unlink(os.path.join(self.fake, name))

    def unit(self, name=RUNNER):
        return self.state("units.json").get(name, {})


class InstallNew(Install):
    def test_copies_the_package_into_one_folder(self):
        self.install("0.9.0")
        top = self.version("0.9.0")
        self.assertEqual(sorted(os.listdir(top)), ["LICENSE", "README.md", "VERSION", "cli", "docs", "install.sh", "scripts",
                                                  "skills"])
        self.assertNotIn("tests", os.listdir(os.path.join(top, "cli")))
        self.assertEqual([d for _, dirs, _ in os.walk(top) for d in dirs if d == "__pycache__"], [])
        self.assertTrue(os.path.islink(self.version("current")))
        self.assertEqual(self.linked("current"), "0.9.0")
        self.assertFalse(os.path.exists(os.path.join(self.home, ".local", "share", "orkestra")))
        self.assertEqual(self.unit_files(), {})
        self.assertEqual(self.changing(), [])
        self.assertIn("0.9.0", self.run_in(top, "setup"))

    def test_a_copy_that_fails_leaves_nothing(self):
        os.mkfifo(os.path.join(self.package("0.9.0"), "docs", "pipe"))
        out = self.install("0.9.0", code=1)
        self.assertEqual(len(out.strip().splitlines()), 1, out)
        self.assertEqual(os.listdir(self.r), [])

    def test_a_second_call_completes_a_killed_one(self):
        self.install("0.9.0")
        marker = os.path.join(self.version("0.9.0"), "marker")
        fakelib.write_text(marker, "x")
        os.makedirs(self.version(".new-x"))
        os.unlink(self.version("current"))
        self.install("0.9.0")
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(self.folders(), ["0.9.0"])
        self.assertEqual(self.linked("current"), "0.9.0")

    def test_two_at_once(self):
        folder = self.package("0.9.0")
        for p in [self.start(folder, "install") for _ in range(2)]:
            self.ended(p, 0)
        self.assertEqual(self.folders(), ["0.9.0"])
        self.assertEqual(self.linked("current"), "0.9.0")

    def test_the_wrapper_starts_the_real_path(self):
        self.install("0.9.0")
        self.assertEqual(len(harness.read_file(self.wrapper).splitlines()), 2)
        done = subprocess.run([self.wrapper, "loop", "runner", "--units"], env=self.env, capture_output=True,
                              text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(os.path.realpath(self.script_of("0.9.0")) + " loop runner",
                      done.stdout)

    def test_a_name_that_is_taken_stays(self):
        os.makedirs(os.path.dirname(self.wrapper))
        fakelib.write_text(self.wrapper, "mine")
        self.install("0.9.0")
        self.assertEqual(harness.read_file(self.wrapper), "mine")
        os.unlink(self.wrapper)
        os.symlink("/nowhere", self.wrapper)
        self.install("0.9.0")
        self.assertEqual(os.readlink(self.wrapper), "/nowhere")
        self.assertEqual(os.listdir(os.path.dirname(self.wrapper)), ["ork"])

    def test_lasting_files_name_current(self):
        self.install("0.9.0")
        current = self.script_of("current")
        self.assertIn(f"{current} watchdog", self.run_in(self.version("0.9.0"), "watchdog", "--units"))
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import ork\n"
                "from orkloop.forge import gitea\n"
                "gitea.gitea_env = lambda: {'GITEA_URL': 'https://git.example'}\n"
                "gitea.origin_parts = lambda repo: ('git.example', 'o', 'r')\n"
                "gitea.install_credential_helper(sys.argv[2])\n")
        cli = os.path.realpath(os.path.join(self.version("0.9.0"), "cli"))
        subprocess.run([sys.executable, "-I", "-B", "-c", code, cli, self.repo], env=self.env, check=True)
        self.assertIn(f"{current} git-credential", harness.read_file(os.path.join(self.repo, ".git", "config")))

    def test_every_version_is_the_same_ork(self):
        self.install("0.9.0")
        self.install("0.9.1")
        path = os.path.join(self.units, RUNNER)
        for script, other in ((self.script_of("0.9.0"), None),
                              ("/elsewhere/cli/ork.py", "/elsewhere/cli/ork.py")):
            fakelib.write_text(path, f"[Service]\nExecStart=/usr/bin/python3 {script} loop runner\n")
            out = self.run_in(self.version("0.9.1"), "setup")
            self.assertEqual(json.loads(out)["runner"]["other"], other)
            self.run_in(self.version("0.9.1"), "service", "off", code=3 if other else 0)
        os.unlink(path)
        os.makedirs(path)
        self.assertIsNone(json.loads(self.run_in(self.version("0.9.1"), "setup"))["runner"]["other"])


class InstallReader(Install):
    """cli/bin/ork-read of the package and of the installed version; its content here is a word."""
    FILES = {"ork-read": "reader", "ork-read.rules.json": "rules", "ork-read.licences.txt": "licences"}

    def with_reader(self, version):
        for name, text in self.FILES.items():
            self.script(os.path.join(self.package(version), "cli", "bin", name), text)
            os.chmod(os.path.join(self.package(version), "cli", "bin", name), 0o755 if name == "ork-read" else 0o644)

    def reader(self, version):
        """{file: (rights, text)} in cli/bin of the installed version."""
        folder = os.path.join(self.version(version), "cli", "bin")
        return {n: (os.stat(os.path.join(folder, n)).st_mode & 0o777, harness.read_file(os.path.join(folder, n)))
                for n in (os.listdir(folder) if os.path.isdir(folder) else ())}

    def whole(self):
        return {name: (0o755 if name == "ork-read" else 0o644, text) for name, text in self.FILES.items()}

    def test_a_missing_or_broken_reader_of_the_same_version_is_repaired(self):
        self.assertNotIn("reader", self.install("0.9.0"))
        self.assertEqual(self.reader("0.9.0"), {})
        self.with_reader("0.9.0")
        self.assertIn("reader of agent sessions in ork 0.9.0 is repaired", self.install("0.9.0"))
        self.assertEqual(self.reader("0.9.0"), self.whole())
        folder = os.path.join(self.version("0.9.0"), "cli", "bin")
        marker = os.path.join(self.version("0.9.0"), "marker")
        fakelib.write_text(marker, "x")
        with open(os.path.join(folder, "ork-read"), encoding="utf-8") as running:
            for break_it in (lambda path: fakelib.write_text(path, "half"), os.unlink, lambda path: os.chmod(path, 0o644)):
                for name in ("ork-read", "ork-read.rules.json"):
                    if name in self.reader("0.9.0"):
                        os.chmod(os.path.join(folder, name), 0o755)
                        break_it(os.path.join(folder, name))
                self.assertIn("is repaired", self.install("0.9.0"))
                self.assertEqual(self.reader("0.9.0"), self.whole())
            running.read()
        os.unlink(os.path.join(folder, "ork-read"))
        os.symlink("/nowhere", os.path.join(folder, "ork-read"))
        self.install("0.9.0")
        self.assertEqual(self.reader("0.9.0"), self.whole())
        self.assertNotIn("reader", self.install("0.9.0"))
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(self.folders(), ["0.9.0"])

    def test_an_update_brings_the_reader(self):
        self.install("0.9.0")
        self.with_reader("0.9.1")
        self.assertNotIn("reader", self.install("0.9.1"))
        self.assertEqual((self.reader("0.9.1"), self.reader("0.9.0")), (self.whole(), {}))

    def test_a_package_without_a_reader_leaves_that_of_the_version(self):
        self.with_reader("0.9.0")
        self.install("0.9.0")
        shutil.rmtree(os.path.join(self.package("0.9.0"), "cli", "bin"))
        self.assertNotIn("reader", self.install("0.9.0"))
        self.assertEqual(self.reader("0.9.0"), self.whole())

    def test_a_repair_that_fails_leaves_nothing_beside(self):
        self.install("0.9.0")
        self.with_reader("0.9.0")
        fakelib.write_text(os.path.join(self.version("0.9.0"), "cli", "bin"), "in the way")
        out = self.install("0.9.0", code=1)
        self.assertEqual(len(out.strip().splitlines()), 1, out)
        self.assertIn("could not be repaired", out)
        self.assertEqual([n for n in os.listdir(self.r) if n.startswith(".new-")], [])


class InstallUpdate(Install):
    def installed(self, active="active"):
        """0.9.0 in R, its units installed by it, the runner in this state and a scope that runs."""
        self.install("0.9.0")
        out = self.run_in(self.version("0.9.0"), "loop", "runner", "--units")
        for part in out.split("# then:")[0].split("# ~/.config/systemd/user/")[1:]:
            name, text = part.split("\n", 1)
            fakelib.write_text(os.path.join(self.units, name), text[:-1])
        self.put("units.json", {RUNNER: {"ActiveState": active}, SCOPE: {"ActiveState": "active"}})
        self.forget_calls()
        return self.unit_files()

    def starts(self, version):
        real = os.path.realpath(self.script_of(version))
        self.assertIn(f"{real} loop runner", self.unit_files()[RUNNER])

    def test_restarts_once_and_then_moves_current(self):
        for state in ("active", "activating"):
            with self.subTest(state=state):
                self.installed(state)
                self.install("0.9.1")
                self.assertEqual(self.changing(), [["daemon-reload"], ["restart", RUNNER]])
                self.assertIn("restart 0.9.0\n", harness.read_file(os.path.join(self.fake, "ctl.log")))
                self.starts("0.9.1")
                self.assertEqual((self.linked("current"), self.linked("previous")), ("0.9.1", "0.9.0"))
                self.assertEqual(self.unit(SCOPE), {"ActiveState": "active"})
                self.install("0.9.1")
                self.assertEqual(self.linked("previous"), "0.9.0")
                shutil.rmtree(self.r)
                shutil.rmtree(self.units)
                shutil.rmtree(os.path.join(self.home, ".local", "state"))

    def test_a_runner_that_is_off_stays_off(self):
        self.installed("inactive")
        self.install("0.9.1")
        self.assertEqual(self.changing(), [["daemon-reload"]])
        self.assertEqual(self.unit()["ActiveState"], "inactive")
        self.starts("0.9.1")
        self.assertEqual(self.linked("current"), "0.9.1")

    def test_the_new_version_prints_its_units_and_the_path_line_stays(self):
        self.installed()
        path = os.path.join(self.units, RUNNER)
        lines = harness.read_file(path).splitlines()
        lines = ['Environment=PATH=/mine' if x.startswith("Environment=PATH=") else x for x in lines]
        fakelib.write_text(path, "\n".join(lines) + "\n")
        source = os.path.join(self.package("0.9.1"), "cli", "orkloop", "loop", "service.py")
        fakelib.write_text(source, harness.read_file(source).replace("WatchdogSec=300", "WatchdogSec=301"))
        self.install("0.9.1")
        self.assertIn("WatchdogSec=301", self.unit_files()[RUNNER])
        self.assertIn("Environment=PATH=/mine\n", self.unit_files()[RUNNER])
        self.run_in(self.version("0.9.1"), "install", "--back")
        self.assertIn("WatchdogSec=300", self.unit_files()[RUNNER])

    def test_a_start_that_fails_goes_back(self):
        before = self.installed()
        self.put("fail-unit", "/0.9.1/cli/")
        out = self.install("0.9.1", code=1)
        self.assertIn(f"journalctl --user -u {RUNNER}", out)
        self.assertIn("the old version runs again", out)
        self.assertEqual(self.changing(), [["daemon-reload"], ["restart", RUNNER]] * 2)
        self.assertEqual(self.unit_files(), before)
        self.assertEqual((self.unit()["ActiveState"], self.unit()["Text"]), ("active", before[RUNNER]))
        self.assertEqual(self.linked("current"), "0.9.0")
        self.assertFalse(os.path.lexists(self.version("previous")))
        self.assertEqual(self.unit(SCOPE), {"ActiveState": "active"})

    def test_an_old_version_that_fails_too(self):
        before = self.installed()
        self.put("fail-unit", "loop runner")
        self.assertIn("does not run either", self.install("0.9.1", code=1))
        self.assertEqual(self.changing(), [["daemon-reload"], ["restart", RUNNER]] * 2)
        self.assertEqual(self.unit_files(), before)
        self.assertEqual(self.linked("current"), "0.9.0")

    def test_a_reload_that_fails_goes_back(self):
        before = self.installed()
        self.put("fail-reload", "")
        self.install("0.9.1", code=1)
        self.assertEqual(self.unit_files(), before)
        self.assertEqual(self.linked("current"), "0.9.0")

    def test_after_a_killed_call_the_present_version_runs(self):
        self.installed()
        path = os.path.join(self.units, RUNNER)
        lines = harness.read_file(path).replace("/0.9.0/cli/", "/0.9.1/cli/").splitlines()
        lines = ['Environment=PATH=/mine' if x.startswith("Environment=PATH=") else x for x in lines]
        fakelib.write_text(path, "\n".join(lines) + "\n")
        self.put("units.json", {RUNNER: {"ActiveState": "activating"}})
        self.put("fail-unit", "/0.9.1/cli/")
        self.install("0.9.1", code=1)
        self.starts("0.9.0")
        self.assertIn("Environment=PATH=/mine\n", self.unit_files()[RUNNER])
        self.assertEqual(self.unit()["ActiveState"], "active")
        self.assertEqual(self.linked("current"), "0.9.0")

    def test_back_and_back_again(self):
        self.installed()
        self.run_in(self.version("0.9.0"), "install", "--back", code=2)
        os.symlink("gone", self.version("previous"))
        self.run_in(self.version("0.9.0"), "install", "--back", code=2)
        self.assertEqual(self.changing(), [])
        self.install("0.9.1")
        self.forget_calls()
        self.run_in(self.version("0.9.1"), "install", "--back")
        self.assertEqual(self.changing(), [["daemon-reload"], ["restart", RUNNER]])
        self.starts("0.9.0")
        self.assertEqual((self.linked("current"), self.linked("previous")), ("0.9.0", "0.9.1"))
        before = self.unit_files()
        self.put("fail-unit", "/0.9.1/cli/")
        self.run_in(self.version("0.9.0"), "install", "--back", code=1)
        self.assertEqual(self.unit_files(), before)
        self.assertEqual((self.linked("current"), self.linked("previous")), ("0.9.0", "0.9.1"))
        os.unlink(os.path.join(self.fake, "fail-unit"))
        self.run_in(self.version("0.9.0"), "install", "--back")
        self.assertEqual((self.linked("current"), self.linked("previous")), ("0.9.1", "0.9.0"))

    def test_old_versions_go_unless_a_process_names_them(self):
        real = os.path.join(self.d, "disk")
        os.makedirs(real)
        os.makedirs(os.path.dirname(self.r))
        os.symlink(real, self.r)
        self.install("0.9.0")
        self.install("0.9.1")
        for root in (self.r, real):
            with self.subTest(root=root):
                p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)",
                                      os.path.join(root, "0.9.0", "cli", "orkloop")])
                try:
                    self.install("0.9.2")
                    self.assertEqual(self.folders(), ["0.9.0", "0.9.1", "0.9.2"])
                finally:
                    p.kill()
                    p.wait()
        self.install("0.9.2")
        self.assertEqual(self.folders(), ["0.9.1", "0.9.2"])


class InstallRefused(Install):
    def refused(self, folder, code, *args):
        before = self.unit_files()
        out = self.run_in(folder, "install", *args, code=code)
        self.assertEqual(self.unit_files(), before)
        self.assertEqual(self.changing(), [])
        return out

    def foreign(self):
        text = "[Service]\nExecStart=/usr/bin/python3 /elsewhere/cli/ork.py loop runner\n"
        fakelib.write_text(os.path.join(self.units, RUNNER), text)
        self.put("units.json", {RUNNER: {"ActiveState": "active", "Text": text}})

    def database(self):
        fakelib.write_text(os.path.join(self.home, ".local", "state", "orkestra", "ork.db"), "")

    def test_a_checkout_an_older_version_and_no_version(self):
        checkout = self.package("0.9.5")
        os.makedirs(os.path.join(checkout, ".git"))
        self.refused(checkout, 3)
        self.refused(self.package("none"), 1)
        self.assertFalse(os.path.exists(self.r))
        self.install("0.10.0")
        self.forget_calls()
        self.refused(self.package("0.9.0"), 3)
        self.assertEqual(self.folders(), ["0.10.0"])

    def test_a_newer_number_is_newer(self):
        self.install("0.9.0")
        self.install("0.10.0")
        self.assertEqual(self.linked("current"), "0.10.0")

    def test_another_ork(self):
        self.foreign()
        out = self.refused(self.package("0.9.0"), 3)
        self.assertIn("/elsewhere/cli/ork.py", out)
        self.assertIn("~/.local/bin/ork", out)
        self.assertFalse(os.path.exists(self.r))
        self.refused(self.package("0.9.0"), 0, "--anyway")
        self.assertEqual(self.linked("current"), "0.9.0")
        self.assertEqual(self.unit()["ActiveState"], "active")

    def test_a_database_of_another_ork(self):
        self.database()
        out = self.refused(self.package("0.9.0"), 3)
        self.assertIn("ork.db", out)
        self.assertIn("~/.local/bin/ork", out)
        self.assertFalse(os.path.exists(self.r))
        os.makedirs(self.r)
        os.symlink("gone", self.version("current"))
        self.install("0.9.0")
        self.assertEqual(self.linked("current"), "0.9.0")

    def test_a_unit_that_systemd_has_from_elsewhere(self):
        self.install("0.9.0")
        script = self.script_of("0.9.0")
        fakelib.write_text(os.path.join(self.units, RUNNER), f"[Service]\nExecStart=/usr/bin/python3 {script}\n")
        self.put("fragment", "/elsewhere/" + RUNNER)
        self.forget_calls()
        self.refused(self.package("0.9.1"), 3)
        self.assertEqual(self.linked("current"), "0.9.0")


if __name__ == "__main__":
    unittest.main()
