#!/usr/bin/env python3
"""Tests for cli/orkloop/forge/gh_login.py.
Run: python3 -I cli/tests/forge/test_gh_login.py -v"""
import contextlib
import io
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.forge import gh_login
from orkloop.state import core

LINE = {"code": "ABCD-1234", "url": "https://github.com/login/device"}
LOGIN = "auth login --web --hostname github.com --git-protocol https --scopes workflow"
SETUP = "auth setup-git --hostname github.com"
SAY = 'echo "! First copy your one-time code: ABCD-1234" >&2\necho "Open this URL: https://github.com/login/device" >&2\n'


class Out(io.StringIO):
    """A stdout that shows its text to the fake gh only when it is flushed."""

    def __init__(self, seen):
        super().__init__()
        self.seen = seen

    def flush(self):
        if "ABCD-1234" in self.getvalue():
            open(self.seen, "w").close()


class Broken(io.StringIO):
    def write(self, text):
        raise OSError("stdout is gone")


def alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rpartition(")")[2].split()[0] != "Z"
    except FileNotFoundError:
        return False


class GhLogin(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="ork-test-")
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.seen = os.path.join(self.d, "seen")
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ORK_ROUND", None)
        self.patch(core, "GH", os.path.join(self.d, "gh"))

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def path(self, name):
        return os.path.join(self.d, name)

    def fake(self, login, setup="exit 0\n"):
        d = shlex.quote(self.d)
        with open(self.path("gh"), "w") as f:
            f.write(f'#!/bin/sh\ncd {d}\necho "$*" >> calls\necho $$ > pid\nenv > "env.$2"\n'
                    f'if [ "$2" = setup-git ]; then\necho MARK-setup; echo MARK-setup >&2\n{setup}fi\n{login}')
        os.chmod(self.path("gh"), 0o755)

    def waits(self):
        return (f"n=0\nwhile [ ! -e {shlex.quote(self.seen)} ]; do\nn=$((n+1)); [ $n -gt 100 ] && exit 9\n"
                "sleep 0.05\ndone\n")

    def run_login(self, out=None):
        out, err = out or Out(self.seen), io.StringIO()
        start = time.monotonic()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["gh-login"])
        self.assertLess(time.monotonic() - start, 15)
        return code, out.getvalue(), err.getvalue()

    def calls(self):
        with open(self.path("calls")) as f:
            return f.read().splitlines()

    def pid(self):
        with open(self.path("pid")) as f:
            return int(f.read())

    def assert_line(self, out):
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertEqual(json.loads(out), LINE)

    def test_the_line_comes_while_gh_runs_and_git_is_set_up(self):
        self.fake("x=$(cat); [ -z \"$x\" ] || exit 8\necho MARK\n" + SAY + self.waits())
        code, out, err = self.run_login()
        self.assertEqual((code, err), (0, ""))
        self.assert_line(out)
        self.assertEqual(self.calls(), [LOGIN, SETUP])

    def test_a_coloured_code_is_found(self):
        self.fake("printf 'code \\033[1mABCD-1234\\033[0m now\\n' >&2\n"
                  "printf 'at \\033[4mhttps://github.com/login/device\\033[0m\\n' >&2\n" + self.waits())
        code, out, _ = self.run_login()
        self.assertEqual(code, 0)
        self.assert_line(out)

    def test_another_address_is_not_passed_on(self):
        self.patch(gh_login, "CODE_LIMIT_S", 0.5)
        for address in ("https://example.com/login/device", "https://github.com.example.com/login/device"):
            with self.subTest(address=address):
                self.fake(f'echo "code ABCD-1234 at {address}" >&2\nexec sleep 30\n')
                code, out, err = self.run_login()
                self.assertEqual((code, out), (1, ""))
                self.assertIn(f"code ABCD-1234 at {address}", err)
                self.assertFalse(alive(self.pid()))

    def test_a_silent_gh_is_ended(self):
        self.assertEqual((gh_login.CODE_LIMIT_S, gh_login.LOGIN_LIMIT_S), (60, 1200))
        self.patch(gh_login, "CODE_LIMIT_S", 0.5)
        self.fake("exec sleep 30\n")
        code, out, err = self.run_login()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("gh said nothing", err)
        self.assertEqual(self.calls(), [LOGIN])
        self.assertFalse(alive(self.pid()))

    def test_after_the_line_the_longer_limit_holds(self):
        self.patch(gh_login, "CODE_LIMIT_S", 0.5)
        self.fake(SAY + "sleep 1\n")
        self.assertEqual(self.run_login()[0], 0)
        self.patch(gh_login, "LOGIN_LIMIT_S", 0.5)
        os.remove(self.path("calls"))
        self.fake(SAY + "exec sleep 30\n")
        code, out, err = self.run_login()
        self.assertEqual(code, 1)
        self.assert_line(out)
        self.assertIn("was not finished", err)
        self.assertEqual(self.calls(), [LOGIN])
        self.assertFalse(alive(self.pid()))

    def test_a_failed_login_shows_the_last_lines_and_sets_nothing_up(self):
        for before, end, lines in (("", "exit 1", 0), (SAY, "exit 1", 1), ("", "exit 0", 0)):
            with self.subTest(before=before, end=end):
                self.fake(f"echo MARK\n{before}echo first >&2\necho last-words >&2\n{end}\n")
                code, out, err = self.run_login()
                self.assertEqual(code, 1)
                self.assertEqual(len(out.splitlines()), lines)
                self.assertNotIn("MARK", out)
                self.assertIn("last-words", err)
                self.assertNotIn(SETUP, self.calls())

    def test_a_missing_gh(self):
        code, out, err = self.run_login()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("cannot run gh", err)

    def test_a_failed_or_silent_setup_git(self):
        self.patch(gh_login, "SETUP_LIMIT_S", 0.5)
        for setup in ("exit 1\n", "exec sleep 30\n"):
            with self.subTest(setup=setup):
                self.fake(SAY, setup)
                code, out, err = self.run_login()
                self.assertEqual(code, 1)
                self.assert_line(out)
                self.assertIn("logged in", err)
                self.assertIn(SETUP, err)
                self.assertFalse(alive(self.pid()))

    def test_gh_gets_no_debug_variables(self):
        os.environ.update(GH_DEBUG="api", DEBUG="1", ORK_TEST_MARKER="here")
        self.fake(SAY)
        self.assertEqual(self.run_login()[0], 0)
        for name in ("env.login", "env.setup-git"):
            with open(self.path(name)) as f:
                names = {line.partition("=")[0] for line in f}
            self.assertEqual(names & {"GH_DEBUG", "DEBUG", "ORK_TEST_MARKER"}, {"ORK_TEST_MARKER"}, name)

    def test_an_error_in_ork_leaves_no_gh(self):
        self.fake(SAY + "exec sleep 30\n")
        with self.assertRaisesRegex(OSError, "stdout is gone"):
            self.run_login(Broken())
        self.assertFalse(alive(self.pid()))

    def ork(self):
        program = (f"import sys\nsys.path.insert(0, {harness.CLI!r})\nfrom orkloop import cli\n"
                   "sys.exit(cli.main(['gh-login']))")
        return [sys.executable, "-I", "-c", program], dict(os.environ, ORK_GH=self.path("gh"))

    def test_the_stdout_of_the_process_holds_the_line_alone(self):
        line = json.dumps(LINE, separators=(",", ":")) + "\n"
        for login, setup, code, out in ((SAY, "exit 0\n", 0, line), (SAY + "exit 1\n", "exit 0\n", 1, line),
                                        (SAY, "exit 1\n", 1, line), ("exit 1\n", "exit 0\n", 1, "")):
            with self.subTest(login=login, setup=setup):
                self.fake("echo MARK-login; echo MARK-login >&2\n" + login, setup)
                argv, env = self.ork()
                p = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual((p.returncode, p.stdout), (code, out), p.stderr)

    def test_ctrl_c_leaves_no_gh_which_shares_the_group(self):
        self.fake("cut -d' ' -f5 /proc/$$/stat > group\n" + SAY + "exec sleep 30\n")
        argv, env = self.ork()
        p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertEqual(json.loads(p.stdout.readline()), LINE)
        with open(self.path("group")) as f:
            self.assertEqual(int(f.read()), os.getpgid(p.pid))
        p.send_signal(signal.SIGINT)
        self.assertNotEqual(p.wait(timeout=15), 0)
        self.assertFalse(alive(self.pid()))


if __name__ == "__main__":
    unittest.main()
