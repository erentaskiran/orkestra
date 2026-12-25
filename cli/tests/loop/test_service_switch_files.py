#!/usr/bin/env python3
"""Tests for the installed unit files that `ork service on` and `ork install` write anew: their mode and their ORK_ variables.
Run: python3 -I cli/tests/loop/test_service_switch_files.py -v"""
import contextlib
import io
import os
import shlex
import shutil
import stat
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop import cli
from orkloop.loop import service
from orkloop.sandbox import check
from orkloop.state import core


RUNNER, NOTIFY = "ork-loop-runner.service", "ork-notify@.service"
BOTH = (RUNNER, NOTIFY)
ON, INSTALL, BACK = ("service", "on"), ("install",), ("install", "--back")
watchers = []


def watch(event, args):
    if watchers:
        look = watchers.pop()
        look()
        watchers.append(look)


sys.addaudithook(watch)


def variables(text):
    """What systemd reads from the Environment= lines of a unit."""
    lines = [line.split("=", 1)[1] for line in text.splitlines() if line.startswith("Environment=")]
    return dict(word.replace("%%", "%").split("=", 1) for word in shlex.split(" ".join(lines)))


class Issue727UnitFiles(harness.Sim):
    """0.9.0 is the installed version, which runs `ork service on` and `ork install --back` to 0.8.0; `ork install` runs from
    a package of 0.9.1. A process names 0.8.0 and 0.9.1, so neither is removed between two cases."""
    maxDiff = None

    def setUp(self):
        super().setUp()
        for name in ("ORK_WORKTREES", "ORK_BRIEFS"):
            self.env.pop(name)
        self.units = os.path.join(self.home, ".config", "systemd", "user")
        self.r = os.path.join(self.home, ".local", "share", "orkestra-cli")
        self.old, self.package = os.path.join(self.r, "0.9.0"), os.path.join(self.d, "package")
        root = os.path.dirname(os.path.dirname(harness.ORK))
        for version in ("0.8.0", "0.9.0"):
            shutil.copytree(os.path.join(root, "cli"), os.path.join(self.r, version, "cli"),
                            ignore=shutil.ignore_patterns("tests", "__pycache__"))
        fakelib.write_text(os.path.join(self.env["ORK_PROC_ROOT"], "1", "cmdline"),
                           "\0".join(os.path.join(self.r, version, "cli", "ork.py") for version in ("0.8.0", "0.9.1")))
        fakelib.write_text(os.path.join(self.package, "VERSION"), "0.9.1\n")
        for name in ("LICENSE", "README.md", "install.sh", "scripts", "cli", "skills", "docs"):
            os.symlink(os.path.join(root, name), os.path.join(self.package, name))

    @contextlib.contextmanager
    def ork_of(self, folder, shell):
        script = core.ORK_SCRIPT
        try:
            with mock.patch.dict(os.environ, {**self.env, **shell}, clear=True), mock.patch.object(core, "CHECKOUT", folder):
                core.load_env(os.path.join(folder, "cli", "ork.py"))
                yield
        finally:
            core.load_env(script)

    def texts(self, folder, shell=()):
        with self.ork_of(folder, dict(shell)):
            return service.unit_texts()

    def begin(self, texts, modes, state="inactive"):
        """0.9.0 is current and 0.8.0 the one before, the unit files have these texts and modes, and lingering is off."""
        for path in (self.units, os.path.join(self.fake, "log")):
            shutil.rmtree(path, ignore_errors=True)
        for name in ("current", "previous"):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(os.path.join(self.r, name))
        os.symlink("0.9.0", os.path.join(self.r, "current"))
        os.symlink("0.8.0", os.path.join(self.r, "previous"))
        for name, mode in modes.items():
            fakelib.write_text(os.path.join(self.units, name), texts[name.removesuffix(".old")])
            os.chmod(os.path.join(self.units, name), mode)
        self.put("units.json", {RUNNER: {"ActiveState": state}})
        self.put("linger", "no")

    def modes(self):
        return {name: stat.S_IMODE(os.lstat(os.path.join(self.units, name)).st_mode) for name in sorted(os.listdir(self.units))}

    def files(self):
        return {name: (oct(mode), harness.read_file(os.path.join(self.units, name))) for name, mode in self.modes().items()}

    def everything(self):
        links = {name: os.path.realpath(os.path.join(self.r, name)) for name in os.listdir(self.r)}
        log = fakelib.read_records(os.path.join(self.fake, "log", "systemctl.jsonl"))
        return self.files(), links, harness.read_file(os.path.join(self.fake, "linger")), [
            e["argv"] for e in log if "show" not in e["argv"]]

    def run_ork(self, command, shell=(), umask=0o022):
        """(exit code, output) of the command. No unit file may be open to more users at any moment than one of the files
        before it was, or than its owner when there was none."""
        allowed, seen, out = 0o600, set(), io.StringIO()
        for mode in self.modes().values():
            allowed |= mode

        def look():
            seen.update((name, oct(mode)) for name, mode in self.modes().items() if mode & ~allowed)

        before = os.umask(umask)
        try:
            with self.ork_of(self.package if command[0] == "install" and command != BACK else self.old, dict(shell)), \
                    mock.patch.object(check, "check", return_value=(True, [])), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                watchers.append(look)
                try:
                    code = cli.main(list(command))
                finally:
                    watchers.clear()
        finally:
            os.umask(before)
        self.assertEqual(seen, set(), f"files that more users could read while {command} ran, with their mode")
        return code, out.getvalue()

    def test_no_file_is_open_to_more_users_than_before(self):
        edited = {name: text.replace("[Service]\n", "[Service]\nMemoryMax=1G\n") for name, text in self.texts(self.old).items()}
        for modes, umask in (({RUNNER: 0o600, NOTIFY: 0o600}, 0), ({RUNNER: 0o640, RUNNER + ".old": 0o644, NOTIFY: 0o644}, 0o077),
                             ({RUNNER: 0o644}, 0)):
            for command in (ON, INSTALL):
                with self.subTest(modes=modes, command=command):
                    self.begin(edited, modes)
                    code, out = self.run_ork(command, umask=umask)
                    self.assertEqual(code, 0, out)
                    after = self.modes()
                    self.assertEqual(set(after), {*BOTH, *(name.removesuffix(".old") + ".old" for name in modes)})
                    wider = {name: oct(mode) for name, mode in after.items() if mode & ~modes.get(name.removesuffix(".old"), 0o600)}
                    self.assertEqual(wider, {}, "open to more users than the file before")
                    ordinary = {name: oct(after[name]) for name in BOTH if modes.get(name) == 0o644}
                    self.assertEqual(set(ordinary.values()) - {"0o644"}, set(), "an ordinary file has another mode")

    def test_no_variable_is_lost_without_a_word(self):
        base = self.texts(self.old)
        for case, lines, shell in (
                ("not in the shell", dict.fromkeys(BOTH, '"ORK_WORKTREES=/kept/a b%%" ORK_BRIEFS=/kept/b'), {}),
                ("another value in the shell", dict.fromkeys(BOTH, "ORK_BRIEFS=/kept/b"), {"ORK_BRIEFS": "/shell/b"}),
                ("one that ork does not write", {NOTIFY: "ORK_GITEA_ENV=/kept/g"}, {"ORK_GITEA_ENV": "/kept/g"}),
                ("another one in each unit", {RUNNER: "ORK_WORKTREES=/kept/w", NOTIFY: "ORK_BRIEFS=/kept/b"}, {})):
            texts = {name: text.replace("[Service]\n", f"[Service]\nEnvironment={lines[name]}\n") if name in lines else text
                     for name, text in base.items()}
            wanted = {name: variables(f"Environment={line}") for name, line in lines.items()}
            codes = set()
            for command in (ON, INSTALL, BACK):
                with self.subTest(case=case, command=command):
                    self.begin(texts, dict.fromkeys(BOTH, 0o644))
                    before = self.everything()
                    code, out = self.run_ork(command, shell)
                    codes.add(code)
                    self.assertNotIn("/kept/", out, "the output shows a value")
                    if code:
                        self.assertEqual(code, 3, out)
                        self.assertEqual(self.everything(), before, "a refused command changed something")
                        for name, kept in wanted.items():
                            for word in (*kept, f"systemd/user/{name}"):
                                self.assertIn(word, out)
                    else:
                        got = {name: variables(self.files()[name][1]) for name in wanted}
                        self.assertEqual({name: {k: got[name].get(k) for k in kept} for name, kept in wanted.items()}, wanted, out)
            self.assertEqual(len(codes), 1, f"{case}: one command refuses and another does not")

    def test_the_same_value_is_no_difference(self):
        shell = {"ORK_WORKTREES": "/shell/a b%", "ORK_BRIEFS": "/shell/b"}
        texts = {name: text.replace("[Service]\n", '[Service]\nEnvironment="ORK_WORKTREES=/shell/a b%%"\n')
                 for name, text in self.texts(self.old).items()}
        wanted = {name: variables(text) for name, text in self.texts(self.old, shell).items()}
        for command in (ON, INSTALL):
            with self.subTest(command=command):
                self.begin(texts, dict.fromkeys(BOTH, 0o644))
                code, out = self.run_ork(command, shell)
                self.assertEqual(code, 0, out)
                self.assertEqual({name: variables(text) for name, (_, text) in self.files().items()}, wanted)

    def test_a_command_that_writes_no_unit_goes_on(self):
        text = self.texts(self.old)[RUNNER].replace("[Service]\n", "[Service]\nEnvironment=ORK_BRIEFS=/kept/b\n")
        for command, state, script in ((("service", "off"), "active", self.old), (ON, "active", self.old),
                                       (("install", "--anyway"), "active", "/elsewhere")):
            with self.subTest(command=command):
                self.begin({RUNNER: text.replace(self.old, script)}, {RUNNER: 0o600}, state)
                before = self.files()
                code, out = self.run_ork(command)
                self.assertEqual((code, self.files()), (0, before), out)

    def test_the_way_back_gives_the_old_files_with_their_mode(self):
        self.put("fail-start", "")
        for case, notify, umask, line, on_disk in (
                ("an ordinary file beside a private one", 0o644, 0o077, "Environment=A=1\n", "0.9.0"),
                ("after a killed call", 0o644, 0, "", "0.9.1"),
                ("a variable after a killed call", 0o600, 0, "Environment=ORK_BRIEFS=/kept/b\n", "0.9.1")):
            with self.subTest(case=case):
                old, there = ({name: text.replace("[Service]\n", "[Service]\n" + line) for name, text in self.texts(folder).items()}
                              for folder in (self.old, os.path.join(self.r, on_disk)))
                modes = {RUNNER: 0o600, NOTIFY: notify}
                self.begin(there, modes, "active")
                before = self.everything()
                code, out = self.run_ork(INSTALL, umask=umask)
                if "ORK_" in line and code == 3:
                    self.assertEqual(self.everything(), before, "a refused command changed something")
                    continue
                self.assertEqual(code, 1, out)
                got = self.files()
                self.assertEqual({name: got[name][0] for name in BOTH}, {name: oct(mode) for name, mode in modes.items()})
                self.assertEqual({name: variables(got[name][1]) for name in BOTH}, {name: variables(old[name]) for name in BOTH})
                self.assertIn(self.old + os.sep, got[RUNNER][1])


if __name__ == "__main__":
    unittest.main()
