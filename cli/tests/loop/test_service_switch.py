#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/service_switch.py.
Run: python3 -I cli/tests/loop/test_service_switch.py -v"""
import contextlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop import cli
from orkloop.loop import service, service_switch, systemd
from orkloop.sandbox import check
from orkloop.state import config, core


RUNNER = "ork-loop-runner.service"
NOTIFY = "ork-notify@.service"
REAL_RUN = subprocess.run


class Switch(harness.Rounds):
    """The doubles of the harness and, first on PATH, real names of the programs that note their call and fail."""

    def setUp(self):
        super().setUp()
        guard = os.path.join(self.d, "guard")
        self.called = os.path.join(self.d, "called")
        os.makedirs(guard)
        for name in ("systemctl", "loginctl", "systemd-run"):
            path = os.path.join(guard, name)
            with open(path, "w") as f:
                f.write(f"#!/bin/sh\necho \"$0 $*\" >> {shlex.quote(self.called)}\nexit 97\n")
            os.chmod(path, 0o755)
        self.env["PATH"] = guard + os.pathsep + self.env["PATH"]
        self.addCleanup(lambda: self.assertFalse(os.path.exists(self.called), "a real program was called"))
        self.units = os.path.join(self.home, ".config", "systemd", "user")

    @contextlib.contextmanager
    def environment(self):
        try:
            with mock.patch.dict(os.environ, self.env, clear=True):
                core.load_env(core.ORK_SCRIPT)
                yield
        finally:
            core.load_env(core.ORK_SCRIPT)

    def texts(self):
        with self.environment():
            return service.unit_texts()

    def inproc(self, switch="on", checked=(True, []), stdout=None):
        """(exit code, output, the mocked check) of `ork service <switch>` in this process."""
        out = stdout or io.StringIO()
        err = io.StringIO()
        with self.environment(), mock.patch.object(check, "check") as run_check, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if callable(checked):
                run_check.side_effect = checked
            else:
                run_check.return_value = checked
            code = cli.main(["service", switch])
        return code, ("" if stdout else out.getvalue()) + err.getvalue(), run_check

    def install(self, text, name=RUNNER):
        fakelib.write_text(os.path.join(self.units, name), text)

    def unit_files(self):
        if not os.path.isdir(self.units):
            return {}
        return {name: harness.read_file(os.path.join(self.units, name)) for name in sorted(os.listdir(self.units))}

    def calls(self, name="systemctl"):
        return [e["argv"] for e in fakelib.read_records(os.path.join(self.fake, "log", f"{name}.jsonl"))]

    def changing(self):
        """The systemctl calls that are not `show`, without --user."""
        return [a[1:] for a in self.calls() if a[1] != "show"]

    def unit(self, name=RUNNER):
        return self.state("units.json").get(name, {})

    def put(self, name, value):
        fakelib.write_text(os.path.join(self.fake, name), value)


class ServiceOn(Switch):
    def test_writes_reloads_enables_and_restarts(self):
        self.seed_check()
        out = self.ork("service", "on")
        self.assertEqual(self.unit_files(), self.texts())
        self.assertEqual(self.changing(), [["daemon-reload"], ["enable", RUNNER], ["restart", RUNNER]])
        self.assertEqual((self.unit()["ActiveState"], self.unit()["Enabled"]), ("active", True))
        self.assertEqual(self.unit()["Text"], self.texts()[RUNNER])
        self.assertIn(f"the runner is on: {RUNNER}", out)

    def test_an_active_unit_is_left_alone(self):
        self.install("[Service]\nExecStart=" + shlex.quote(harness.ORK) + " loop runner\n")
        self.put("units.json", json.dumps({RUNNER: {"ActiveState": "active"}}))
        before = self.unit_files()
        out = self.ork("service", "on")
        self.assertIn("on already", out)
        self.assertEqual(self.changing(), [])
        self.assertEqual(self.calls("loginctl"), [])
        self.assertEqual(self.unit_files(), before)

    def test_a_runner_in_a_terminal_is_refused(self):
        self.set_clock(1000000)
        self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('2026-01-01 00:00', NULL, 'runner',"
                 " 'runner-start', ?)", f"build x; pid {os.getpid()}")
        fakelib.write_text(os.path.join(self.env["ORK_STATE"], "loops", "runner-tick"), "1000000")
        self.assertIn("terminal", self.ork("service", "on", code=3))
        self.assertEqual((self.changing(), self.calls("loginctl"), self.unit_files()), ([], [], {}))

    def test_the_old_name_is_refused(self):
        self.env["ORK_UNIT_TAG"] = "abc"
        old = f"[Service]\nEnvironment=ORK_STATE={self.env['ORK_STATE']}\nExecStart=x\n"
        self.install(old)
        self.assertIn("ork loop runner --units", self.ork("service", "on", code=3))
        self.assertEqual((self.changing(), self.calls("loginctl"), self.unit_files()), ([], [], {RUNNER: old}))

    def test_lingering_is_turned_on_before_the_check(self):
        self.put("linger", "no")
        seen = []

        def checked():
            seen.extend(self.calls("loginctl"))
            return True, []

        code, out, _ = self.inproc(checked=checked)
        self.assertEqual(code, 0, out)
        self.assertEqual([a[0] for a in seen], ["show-user", "--no-ask-password", "show-user"])
        self.assertEqual(seen[1][1], "enable-linger")

    def test_lingering_that_is_on_is_not_enabled(self):
        code, out, _ = self.inproc()
        self.assertEqual(code, 0, out)
        self.assertEqual([a[0] for a in self.calls("loginctl")], ["show-user"])

    def test_refused_lingering(self):
        self.put("linger", "no")
        self.put("linger-refused", "")
        code, out, run_check = self.inproc()
        self.assertEqual(code, 1, out)
        self.assertIn("sudo loginctl enable-linger ", out)
        run_check.assert_not_called()
        self.assertEqual((self.changing(), self.unit_files()), ([], {}))

    def test_missing_programs(self):
        for name, switch in (("ORK_LOGINCTL", "on"), ("ORK_SYSTEMCTL", "on"), ("ORK_SYSTEMCTL", "off")):
            with self.subTest(name=name, switch=switch), mock.patch.dict(self.env, {name: "/no/such/program"}):
                out = self.ork("service", switch, code=1)
                self.assertNotIn("Traceback", out)
                self.assertEqual(len(out.strip().splitlines()), 1, out)

    def test_programs_without_an_answer(self):
        for name, switch in (("fake_loginctl", "on"), ("fake_systemctl", "on"), ("fake_systemctl", "off")):
            def run(cmd, **kwargs):
                if name in cmd[0]:
                    raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
                return REAL_RUN(cmd, **kwargs)

            with self.subTest(name=name, switch=switch), mock.patch.object(subprocess, "run", run):
                code, out, _ = self.inproc(switch)
                self.assertEqual(code, 1, out)
                self.assertIn("gave no answer", out)
                self.assertEqual(len(out.strip().splitlines()), 1, out)

    def test_time_limits(self):
        limits = {}

        def run(cmd, **kwargs):
            limits[cmd[2]] = kwargs["timeout"]
            return REAL_RUN(cmd, **kwargs)

        with mock.patch.object(subprocess, "run", run):
            self.assertEqual(self.inproc()[0], 0)
        self.assertGreater(limits["restart"], 90)
        with mock.patch.object(subprocess, "run") as mocked:
            mocked.return_value = subprocess.CompletedProcess([], 0, "", "")
            systemd.loop_systemctl("show")
        self.assertEqual(mocked.call_args.kwargs["timeout"], 10)

    def test_a_passed_check_is_not_run_again(self):
        self.seed_check()
        code, out, run_check = self.inproc()
        self.assertEqual(code, 0, out)
        run_check.assert_not_called()

    def test_the_check_runs_once_without_a_passed_one_for_this_cli(self):
        path = os.path.join(self.env["ORK_STATE"], "runner-check.json")
        for name, record in (("none", None), ("failed", {"ok": False}), ("other cli", {"cli": {"claude": "x"}})):
            with self.subTest(name=name):
                if record is not None:
                    self.seed_check()
                    fakelib.write_text(path, json.dumps({**json.loads(harness.read_file(path)), **record}))
                self.put("units.json", "{}")
                code, out, run_check = self.inproc()
                self.assertEqual(code, 0, out)
                self.assertEqual(run_check.call_count, 1)

    def test_a_failed_check(self):
        code, out, run_check = self.inproc(checked=(False, ["socat", "round red"]))
        self.assertEqual(code, 1, out)
        self.assertIn("socat, round red", out)
        self.assertEqual(run_check.call_count, 1)
        self.assertEqual((self.changing(), self.unit_files()), ([], {}))

    def test_a_reader_has_the_earlier_lines_when_the_check_begins(self):
        path, seen = os.path.join(self.d, "out"), []

        def checked():
            seen.append(harness.read_file(path))
            return True, []

        with open(path, "w") as stream:
            self.assertEqual(self.inproc(checked=checked, stdout=stream)[0], 0)
        self.assertIn("lingering is on", seen[0])
        self.assertIn("running the sandbox check", seen[0])

    def test_a_start_that_fails_is_disabled(self):
        self.seed_check()
        self.put("fail-start", "")
        out = self.ork("service", "on", code=1)
        self.assertEqual(self.changing()[-2:], [["restart", RUNNER], ["disable", "--now", RUNNER]])
        self.assertEqual((self.unit()["ActiveState"], self.unit()["Enabled"]), ("inactive", False))
        self.assertIn(f"journalctl --user -u {RUNNER}", out)

    def test_a_start_without_an_answer_is_disabled(self):
        def run(cmd, **kwargs):
            if "restart" in cmd:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            return REAL_RUN(cmd, **kwargs)

        with mock.patch.object(subprocess, "run", run):
            code, out, _ = self.inproc()
        self.assertEqual(code, 1, out)
        self.assertEqual(self.changing()[-1], ["disable", "--now", RUNNER])
        self.assertFalse(self.unit()["Enabled"])
        self.assertIn(f"journalctl --user -u {RUNNER}", out)

    def test_the_path_of_the_installed_unit_stays(self):
        self.seed_check()
        text = re.sub(r"(?m)^Environment=PATH=.*$", "Environment=PATH=/own/bin:/usr/bin", self.texts()[RUNNER])
        self.install(text)
        self.ork("service", "on")
        self.assertEqual(self.unit_files()[RUNNER], text)
        self.assertEqual(sorted(self.unit_files()), [RUNNER, NOTIFY])

    def test_an_edited_unit_is_kept(self):
        self.seed_check()
        text = self.texts()[RUNNER].replace("[Service]\n", "[Service]\nMemoryMax=1G\n")
        self.install(text)
        out = self.ork("service", "on")
        self.assertEqual(self.unit_files()[RUNNER + ".old"], text)
        self.assertIn(RUNNER + ".old", out)
        self.assertEqual(self.unit_files()[RUNNER], self.texts()[RUNNER])

    def test_other_environment_and_start_lines_are_not_kept(self):
        self.seed_check()
        text = self.texts()[RUNNER].replace("[Service]\n", "[Service]\nEnvironment=A=1\n")
        self.install(text.replace("ExecStart=", "ExecStart=-"))
        self.ork("service", "on")
        self.assertEqual(sorted(self.unit_files()), [RUNNER, NOTIFY])

    def test_a_second_on_finishes_a_stopped_one(self):
        self.seed_check()
        with self.environment(), contextlib.redirect_stdout(io.StringIO()):
            service_switch.write(service.unit_texts())
        before = self.unit_files()
        self.ork("service", "on")
        self.assertEqual((self.unit()["ActiveState"], self.unit()["Enabled"]), ("active", True))
        self.assertEqual(self.unit_files(), before)

    def test_a_unit_file_is_renamed_into_place(self):
        self.install("Environment=A=old\n")
        seen = []

        def replace(src, dst):
            seen.append((os.path.dirname(src), os.path.dirname(dst), harness.read_file(dst)))
            raise OSError(28, "No space left on device")

        with self.environment(), mock.patch.object(os, "replace", replace), self.assertRaises(core.Failed):
            service_switch.write({RUNNER: "Environment=A=new\n"})
        self.assertEqual(seen, [(self.units, self.units, "Environment=A=old\n")])
        self.assertEqual(self.unit_files(), {RUNNER: "Environment=A=old\n"})

    def test_units_print_as_before(self):
        self.env["XDG_RUNTIME_DIR"] = "/run/user/7"
        env = "".join(f"Environment={k}={shlex.quote(self.env[k])}\n"
                      for k in ("ORK_STATE", "ORK_WORKTREES", "ORK_BRIEFS", "ORK_SESSIONS", "ORK_HIDDEN",
                                "ORK_AGENT_CACHE", "ORK_UNIT_TAG") if k in self.env)
        path = shlex.quote(self.env["PATH"])
        me = f"{shlex.quote(sys.executable)} {shlex.quote(harness.ORK)}"
        runner = ("[Unit]\nDescription=ork loop runner\nOnFailure=ork-notify@%n.service\n\n[Service]\nType=notify\n"
                  f"NotifyAccess=main\nExecStart={me} loop runner\nWatchdogSec=300\nRestart=on-failure\n"
                  f"RestartSec=30\nRestartPreventExitStatus={core.DAMAGED_EXIT}\nEnvironment=PATH={path}\n"
                  f"Environment=XDG_RUNTIME_DIR=/run/user/7\n{env}\n[Install]\nWantedBy=default.target\n")
        notify = ("[Unit]\nDescription=ork notify: %i failed\n\n[Service]\nType=oneshot\n"
                  f"Environment=PATH={path}\nEnvironment=XDG_RUNTIME_DIR=/run/user/7\n"
                  f"Environment=\"ORK_NOTIFY_REASON=runner failure: %i\"\n{env}"
                  "ExecStart=/bin/sh -c 'echo \"ork: $$ORK_NOTIFY_REASON (notify.cmd is unset)\" >&2'\n")
        self.assertEqual(self.ork("loop", "runner", "--units"),
                         f"# ~/.config/systemd/user/{RUNNER}\n{runner}\n# ~/.config/systemd/user/{NOTIFY}\n{notify}\n"
                         f"# then: systemctl --user daemon-reload && systemctl --user enable --now {RUNNER}\n")
        self.assertEqual(self.texts(), {RUNNER: runner, NOTIFY: notify})

    def test_the_number_of_check_rounds_in_the_setup_page(self):
        page = harness.read_file(os.path.join(harness.ROOT, "docs", "setup.md"))
        self.assertEqual([int(n) for n in re.findall(r"(\d+) real rounds", page)], [len(config.LOOP_ROLES)])


class ServiceOff(Switch):
    def test_disables_the_runner_and_nothing_else(self):
        self.seed_check()
        self.ork("service", "on")
        scope = "ork-L1-u1.scope"
        self.put("units.json", json.dumps({**self.state("units.json"), scope: {"ActiveState": "active"}}))
        token = os.path.join(self.home, ".config", "orkestra", "token")
        fakelib.write_text(token, "t\n")
        files, seen, linger = self.unit_files(), len(self.changing()), self.calls("loginctl")
        out = self.ork("service", "off")
        self.assertEqual(self.changing()[seen:], [["disable", "--now", RUNNER]])
        self.assertEqual((self.unit()["ActiveState"], self.unit()["Enabled"]), ("inactive", False))
        self.assertEqual(self.unit(scope)["ActiveState"], "active")
        self.assertEqual((self.unit_files(), harness.read_file(token)), (files, "t\n"))
        self.assertEqual(self.calls("loginctl"), linger)
        self.assertIn("go on to their end and are picked up when the runner is on again", out)

    def test_nothing_installed(self):
        self.assertIn("no runner service is installed", self.ork("service", "off"))
        self.assertEqual((self.changing(), self.unit_files()), ([], {}))


class ServiceForeign(Switch):
    def refused(self, switch):
        before = self.unit_files()
        out = self.ork("service", switch, code=3)
        self.assertEqual({a[1] for a in self.calls()}, {"show"})
        self.assertEqual(self.calls("loginctl"), [])
        self.assertEqual(self.unit_files(), before)
        return out

    def test_a_unit_that_systemd_has_from_another_file(self):
        self.put("fragment", "/another/home/.config/systemd/user/" + RUNNER)
        for switch in ("on", "off"):
            with self.subTest(switch=switch):
                self.assertIn("/another/home", self.refused(switch))

    def test_the_same_file_through_a_link_is_accepted(self):
        self.install(self.texts()[RUNNER])
        link = os.path.join(self.d, "link")
        os.symlink(self.units, link)
        self.put("fragment", os.path.join(link, RUNNER))
        self.ork("service", "off")

    def test_another_ork_or_none(self):
        other = "/another/checkout/cli/ork.py"
        for text, word in ((f"[Service]\nExecStart=/usr/bin/python3 {other} loop runner\n", other),
                           ("[Service]\nType=notify\n", "no ExecStart"),
                           ("[Service]\nExecStart=/usr/bin/true\n", "no ExecStart")):
            self.install(text)
            for switch in ("on", "off"):
                with self.subTest(text=text, switch=switch):
                    self.assertIn(word, self.refused(switch))

    def test_both_scripts_of_this_checkout_are_the_same_ork(self):
        for folder in ("scripts", "cli"):
            with self.subTest(folder=folder):
                script = os.path.join(harness.ROOT, folder, "ork.py")
                self.install(f"[Service]\nExecStart=/usr/bin/python3 {script} loop runner\n")
                self.ork("service", "off")


if __name__ == "__main__":
    unittest.main()
