#!/usr/bin/env python3
"""Tests for an ORK_ variable of an installed unit that has a systemd specifier or stands on a continued line.
Run: python3 -I cli/tests/loop/test_service_switch_specifier.py -v"""
import contextlib
import io
import os
import shutil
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


class Issue727Specifiers(harness.Sim):
    """0.9.0 is the installed version, which runs `ork service on` and `ork install --back` to 0.8.0; `ork install` runs from
    a package of 0.9.1."""

    def setUp(self):
        super().setUp()
        self.env.pop("ORK_BRIEFS")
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

    def begin(self, texts):
        shutil.rmtree(self.units, ignore_errors=True)
        for name, version in (("current", "0.9.0"), ("previous", "0.8.0")):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(os.path.join(self.r, name))
            os.symlink(version, os.path.join(self.r, name))
        for name, text in texts.items():
            fakelib.write_text(os.path.join(self.units, name), text)
        self.put("units.json", {name: {"ActiveState": "inactive"} for name in texts})

    def unit_files_and_links(self):
        units = {name: harness.read_file(os.path.join(self.units, name)) for name in sorted(os.listdir(self.units))}
        return units, {name: os.path.realpath(os.path.join(self.r, name)) for name in os.listdir(self.r)}

    def run_ork(self, command, shell):
        folder = self.package if command == ("install",) else self.old
        out = io.StringIO()
        with self.ork_of(folder, shell), mock.patch.object(check, "check", return_value=(True, [])), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(list(command))
        return code, out.getvalue()

    def test_a_continued_line_is_read_as_one(self):
        with self.ork_of(self.old, {}):
            base = service.unit_texts()
        for case, lines, shell, wanted in (
                ("not in the shell", 'Environment="A=1" \\\n  "ORK_BRIEFS=/kept/b"\n', {}, 3),
                ("past a comment line", 'Environment="A=1" \\\n# note\n  "ORK_BRIEFS=/kept/b"\n', {}, 3),
                ("after a PATH line, the same in the shell", 'Environment="PATH=/kept/p" \\\n  "ORK_BRIEFS=/kept/b"\n',
                 {"ORK_BRIEFS": "/kept/b"}, 0)):
            texts = {name: text.replace("[Service]\n", "[Service]\n" + lines) for name, text in base.items()}
            for command in (("service", "on"), ("install",), ("install", "--back")):
                with self.subTest(case=case, command=command):
                    self.begin(texts)
                    before = self.unit_files_and_links()
                    code, out = self.run_ork(command, shell)
                    self.assertEqual(code, wanted, out)
                    self.assertNotIn("/kept/", out)
                    after = self.unit_files_and_links()
                    if code:
                        self.assertEqual(after, before, "a refused command changed something")
                        self.assertIn("ORK_BRIEFS", out)
                    else:
                        runner = after[0]["ork-loop-runner.service"]
                        self.assertIn('Environment="PATH=/kept/p"    "ORK_BRIEFS=/kept/b"\n', runner)

    def test_a_specifier_counts_with_what_systemd_reads(self):
        with self.ork_of(self.old, {}):
            base = service.unit_texts()
        expanded = self.home + "/b"
        home = (expanded, "%h/b")
        for case, written, shell, same, spellings in (
                ("home, expanded in the shell", "%h/b", expanded, True, home),
                ("home, not in the shell", "%h/b", None, False, home),
                ("home, another value", "%h/b", "/other", False, home),
                ("a percent sign, the same", "%%h/b", "%h/b", True, ("%%h/b",)),
                ("a percent sign, the home path", "%%h/b", expanded, False, ("%%h/b",)),
                ("one that ork cannot expand", "%t/b", None, False, ("%t/b",)),
                ("one that ork cannot expand, spelled in the shell", "%t/b", "%t/b", False, ("%t/b",))):
            line = f"Environment=ORK_BRIEFS={written}\n"
            texts = {name: text.replace("[Service]\n", "[Service]\n" + line) for name, text in base.items()}
            codes = set()
            for command in (("service", "on"), ("install",), ("install", "--back")):
                with self.subTest(case=case, command=command):
                    self.begin(texts)
                    before = self.unit_files_and_links()
                    code, out = self.run_ork(command, {} if shell is None else {"ORK_BRIEFS": shell})
                    codes.add(code)
                    if same:
                        self.assertEqual(code, 0, out)
                    if code:
                        self.assertEqual(code, 3, out)
                        self.assertEqual(self.unit_files_and_links(), before, "a refused command changed something")
                        self.assertIn("ORK_BRIEFS", out)
                        continue
                    for name, text in self.unit_files_and_links()[0].items():
                        values = [x.split("ORK_BRIEFS=", 1)[1] for x in text.splitlines() if "ORK_BRIEFS=" in x]
                        if name.endswith(".service"):
                            self.assertTrue(values, f"{name} lost the variable: {out}")
                            self.assertIn(values[-1], spellings, out)
            self.assertEqual(len(codes), 1, f"{case}: one command refuses and another does not")


if __name__ == "__main__":
    unittest.main()
