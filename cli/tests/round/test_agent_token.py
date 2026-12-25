#!/usr/bin/env python3
"""Tests for cli/orkloop/round/agent_token.py. loop.step_path names only a folder with a fake claude of a few lines of
sh, /usr/bin and /bin, so no test reaches the real one.
Run: python3 -I cli/tests/round/test_agent_token.py -v"""
import contextlib
import ctypes
import getpass
import io
import json
import os
import resource
import shlex
import sqlite3
import stat
import sys
import tempfile
import unittest
import warnings
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.round import agent_token, launch
from orkloop.state import core, profile


TOKEN = "sk-ant-oat01-" + "Zq7Xv3Kp9Lm2" * 6
OLD = "sk-ant-oat01-old-token\n"
ENV_NAMES = {"HOME", "PATH", "LANG", "TMPDIR", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"}
SHELL_NAMES = {"PWD", "SHLVL", "_", "OLDPWD"}
DEFAULT = "~/.config/orkestra/claude.token"
GOOD = {"type": "result", "subtype": "success", "structured_output": {"ok": True}}
ROOT_OF_TOKEN = TOKEN[:20]


class Terminal(io.StringIO):
    def isatty(self):
        return True


class Token(harness.LoopJob):
    def setUp(self):
        super().setUp()
        self.env.pop("ORK_ROUND", None)
        self.env.pop("ORK_ROUND_STATE", None)
        self.tools = os.path.join(self.d, "tools")
        self.seen = os.path.join(self.d, "seen")
        os.makedirs(self.tools)
        os.makedirs(self.seen)
        self.step_path = f"{self.tools}:/usr/bin:/bin"
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.step_path',?,'x')", self.step_path)
        self.default = os.path.join(self.home, ".config", "orkestra", "claude.token")
        self.order = []
        self.limit = mock.Mock(side_effect=lambda *a: self.order.append("limit"))
        self.libc = mock.Mock()
        self.libc.prctl.side_effect = lambda *a: self.order.append("prctl")
        for patcher in (mock.patch.object(resource, "setrlimit", self.limit),
                        mock.patch.object(ctypes, "CDLL", mock.Mock(return_value=self.libc))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.fake_claude(GOOD)

    def fake_claude(self, answer=None, rc=0, last="", text=None):
        out = json.dumps(answer) if text is None else text
        seen = shlex.quote(self.seen)
        with open(os.path.join(self.tools, "claude"), "w") as f:
            f.write("#!/bin/sh\n"
                    f"printf '%s\\0' \"$@\" >{seen}/argv\n"
                    f"cat >{seen}/stdin\n"
                    f"env >{seen}/env\n"
                    f"pwd -P >{seen}/cwd\n"
                    f"cat \"$CLAUDE_CONFIG_DIR/settings.json\" >{seen}/settings\n"
                    f"cat {shlex.quote(self.default)} >{seen}/file 2>/dev/null\n"
                    f"printf '%s' {shlex.quote(out)}\n"
                    f"{last or f'exit {rc}'}\n")
        os.chmod(os.path.join(self.tools, "claude"), 0o755)

    def called(self):
        return os.path.exists(os.path.join(self.seen, "argv"))

    def forget(self):
        for name in os.listdir(self.seen):
            os.remove(os.path.join(self.seen, name))

    def recorded(self, name):
        with open(os.path.join(self.seen, name)) as f:
            return f.read()

    def child_env(self):
        return dict(line.split("=", 1) for line in self.recorded("env").splitlines() if "=" in line)

    @contextlib.contextmanager
    def inside(self):
        try:
            with mock.patch.dict(os.environ, self.env, clear=True):
                core.load_env(core.ORK_SCRIPT)
                yield
        finally:
            core.load_env(core.ORK_SCRIPT)

    def call(self, *words, stdin=TOKEN + "\n"):
        if isinstance(stdin, str):
            stdin = stdin.encode()
        if isinstance(stdin, bytes):
            stdin = io.TextIOWrapper(io.BytesIO(stdin))
        out, err = io.StringIO(), io.StringIO()
        with self.inside(), mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err), warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)
            try:
                code = cli.main(["token", *words])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def put_file(self, path, text=OLD, mode=0o600):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def content(self, path):
        with open(path) as f:
            return f.read()

    def set_setting(self, value):
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.auth_token_file',?,'x')", value)

    def setting(self):
        return self.sql("SELECT * FROM config WHERE key='loop.auth_token_file'")

    def events(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='loop.auth_token_file'")

    def files_with(self, text):
        found = []
        for top in (self.home, self.env["ORK_STATE"], self.seen, self.tools):
            for d, _, names in os.walk(top):
                for name in names:
                    path = os.path.join(d, name)
                    with open(path, "rb") as f:
                        if text.encode() in f.read():
                            found.append(path)
        return found


class TokenKept(Token):
    def test_the_line_of_the_round_and_nothing_but_the_file_holds_the_token(self):
        broken = f"  {TOKEN[:30]}\n {TOKEN[30:]} \n"
        self.env["ANTHROPIC_API_KEY"] = "sk-ant-api-of-the-caller"
        connection = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.addCleanup(connection.close)
        connection.execute("SELECT * FROM config").fetchall()
        code, out, err = self.call(stdin=broken)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.called())
        self.assertEqual(self.content(self.default), TOKEN + "\n")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.default)).st_mode), 0o700)
        self.assertEqual([r[1] for r in self.setting()], [DEFAULT])
        self.assertEqual(self.events(), [("config", DEFAULT)])
        env = self.child_env()
        self.assertEqual(set(env) - SHELL_NAMES, ENV_NAMES)
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], TOKEN)
        self.assertEqual(env["PATH"], self.step_path)
        scratch = env["CLAUDE_CONFIG_DIR"]
        self.assertEqual(self.recorded("cwd").strip(), os.path.realpath(scratch))
        self.assertFalse(os.path.exists(scratch))
        argv = self.recorded("argv").split("\0")[:-1]
        session = argv[argv.index("--session-id") + 1]
        want = launch.round_argv({"loop.contract.cmd": "claude"}, "contract", model="haiku", effort="low",
                                 session=session, settings=os.path.join(scratch, "settings.json"),
                                 budget_usd="0.1", schema=agent_token.ANSWER)
        self.assertEqual(argv, want[1:])
        self.assertEqual([p["type"] for p in agent_token.ANSWER["properties"].values()], ["boolean"])
        self.assertEqual(json.loads(self.recorded("settings")), {})
        self.assertEqual(self.recorded("stdin"), agent_token.ASK)
        self.assertLessEqual(agent_token.LIMIT_S, 90)
        self.assertEqual(sorted(self.files_with(ROOT_OF_TOKEN)),
                         sorted([self.default, os.path.join(self.seen, "env")]))
        self.assertNotIn(ROOT_OF_TOKEN, out + err)

    def test_budget_hit_and_429_are_kept_and_written_only_after_the_answer(self):
        for answer in ({"subtype": "error_max_budget_usd"}, {"is_error": True, "api_error_status": 429}):
            with self.subTest(answer=answer):
                self.put_file(self.default)
                self.fake_claude(answer, rc=1)
                self.forget()
                code, _, err = self.call()
                self.assertEqual(code, 0, err)
                self.assertTrue(self.called())
                self.assertEqual(self.recorded("file"), OLD)
                self.assertEqual(self.content(self.default), TOKEN + "\n")

    def test_a_terminal_is_asked_without_echo_for_one_line(self):
        with mock.patch.object(getpass, "getpass", return_value=f" {TOKEN[:9]} {TOKEN[9:]} ") as asked:
            code, _, err = self.call(stdin=Terminal())
        self.assertEqual(code, 0, err)
        self.assertTrue(self.called())
        self.assertIn("one line", asked.call_args.args[0])
        self.assertEqual(self.content(self.default), TOKEN + "\n")

    def test_a_usable_setting_keeps_its_place(self):
        config = os.path.join(self.home, ".config")
        existing, missing = os.path.join(config, "a", "t"), os.path.join(config, "a", "new")
        link, target = os.path.join(config, "link"), os.path.join(config, "a", "linked")
        self.put_file(existing)
        self.put_file(target)
        os.symlink(target, link)
        for setting, file in ((existing, existing), (missing, missing), (link, target)):
            with self.subTest(setting=setting):
                self.set_setting(setting)
                before = self.setting(), self.events()
                self.forget()
                code, _, err = self.call()
                self.assertEqual(code, 0, err)
                self.assertTrue(self.called())
                self.assertEqual(self.content(file), TOKEN + "\n")
                self.assertEqual((self.setting(), self.events()), before)
        self.assertTrue(os.path.islink(link))
        self.assertFalse(os.path.exists(self.default))

    def test_an_unusable_setting_gives_the_default_place(self):
        config = os.path.join(self.home, ".config")
        os.makedirs(os.path.join(config, "folder"))
        for setting in (os.path.join(self.d, "outside"), os.path.join(config, "no", "such"),
                        os.path.join(config, "folder")):
            with self.subTest(setting=setting):
                self.set_setting(setting)
                self.forget()
                code, _, err = self.call()
                self.assertEqual(code, 0, err)
                self.assertTrue(self.called())
                self.assertEqual(self.content(self.default), TOKEN + "\n")
                self.assertEqual([r[1] for r in self.setting()], [DEFAULT])

    def test_a_new_file_of_mode_0600_is_renamed_over_the_old_one(self):
        self.put_file(self.default, mode=0o644)
        calls, real = [], {n: getattr(os, n) for n in ("open", "replace", "fsync")}

        def opened(path, flags, *a, **kw):
            fd = real["open"](path, flags, *a, **kw)
            if flags & os.O_CREAT and os.path.dirname(str(path)) == os.path.dirname(self.default):
                calls.append(("open", path, flags, stat.S_IMODE(os.fstat(fd).st_mode)))
            return fd

        def renamed(source, target):
            calls.append(("replace", source, target, stat.S_IMODE(os.stat(source).st_mode)))
            real["replace"](source, target)

        def flushed(fd):
            calls.append(("fsync", stat.S_ISDIR(os.fstat(fd).st_mode)))
            real["fsync"](fd)

        with mock.patch.object(os, "open", opened), mock.patch.object(os, "replace", renamed), \
                mock.patch.object(os, "fsync", flushed):
            code, _, err = self.call()
        self.assertEqual(code, 0, err)
        self.assertTrue(self.called())
        self.assertEqual([c[0] for c in calls], ["open", "fsync", "replace", "fsync"])
        made, first, rename, last = calls
        self.assertTrue(made[2] & os.O_EXCL)
        self.assertEqual((made[3], rename[3]), (0o600, 0o600))
        self.assertEqual((rename[1], rename[2]), (made[1], self.default))
        self.assertNotEqual(made[1], self.default)
        self.assertEqual((first[1], last[1]), (False, True))
        self.assertEqual(stat.S_IMODE(os.stat(self.default).st_mode), 0o600)
        self.assertEqual(self.content(self.default), TOKEN + "\n")


class TokenRefused(Token):
    def setUp(self):
        super().setUp()
        self.put_file(self.default)

    def unchanged(self, code, want, out, err, setting=None):
        self.assertEqual(code, want, out + err)
        self.assertEqual(self.content(self.default), OLD)
        self.assertEqual(os.listdir(os.path.dirname(self.default)), ["claude.token"])
        self.assertEqual(self.setting(), setting or [])
        self.assertNotIn(ROOT_OF_TOKEN, out + err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(err.strip().count("\n"), 0, err)

    def test_input_that_is_no_token(self):
        cases = (("sk-ant-api03-abc", "API key"), ("", "no token"), (" \n\t", "no token"), (None, "no token"),
                 ("a" * 10_001, "10000"), (b"abc\x01def", "ASCII"), ("abc\u00e9".encode(), "ASCII"))
        for stdin, word in cases:
            with self.subTest(stdin=str(stdin)[:20]):
                code, out, err = self.call(stdin=stdin)
                self.unchanged(code, 3, out, err)
                self.assertIn(word, err)
                if stdin and stdin.strip():
                    self.assertNotIn(str(stdin)[:12], out + err)
                self.assertFalse(self.called())
        with mock.patch.object(getpass, "getpass", side_effect=EOFError):
            code, out, err = self.call(stdin=Terminal())
        self.unchanged(code, 3, out, err)
        self.assertFalse(self.called())

    def test_a_word_after_token_is_never_printed_back(self):
        stdin = mock.Mock()
        for words in ([f"--token={TOKEN}"], ["--token", TOKEN], [TOKEN], [TOKEN, "-x"], ["-h", TOKEN], [TOKEN, "-h"],
                      ["--help", TOKEN], [f"--help={TOKEN}"], [f"-h{TOKEN}"], ["--", TOKEN], ["--"], ["-h", "--help"]):
            with self.subTest(words=[w[:8] for w in words]):
                code, out, err = self.call(*words, stdin=stdin)
                self.unchanged(code, 2, out, err)
                self.assertIn("make a new token", err)
        for words in (["-h"], ["--help"]):
            code, out, err = self.call(*words, stdin=stdin)
            self.assertEqual(code, 0, err)
            self.assertIn("ork token", out)
        self.assertEqual(stdin.mock_calls, [])
        self.assertFalse(self.called())

    def test_no_core_dump_before_stdin_is_read(self):
        stdin = mock.Mock()
        stdin.isatty.return_value = False
        stdin.buffer.read.side_effect = lambda n: self.order.append("read") or b""
        self.call(stdin=stdin)
        self.assertEqual(self.order, ["limit", "prctl", "read"])
        self.limit.assert_called_once_with(resource.RLIMIT_CORE, (0, 0))
        self.assertEqual(self.libc.prctl.call_args.args[:2], (4, 0))
        with mock.patch.object(ctypes, "CDLL", return_value=object()):
            code, _, err = self.call()
        self.assertEqual(code, 0, err)
        self.assertTrue(self.called())

    def test_claude_refuses_the_token(self):
        for answer in ({"api_error_status": 401, "result": f"bad {TOKEN}"},
                       {"api_error_status": 403, "api_error": "token_revoked", "result": "revoked"}):
            with self.subTest(status=answer["api_error_status"]):
                self.fake_claude({**answer, "is_error": True}, rc=1)
                self.forget()
                code, out, err = self.call()
                self.unchanged(code, 3, out, err)
                self.assertIn("Claude refuses this token", err)
                self.assertTrue(self.called())

    def test_a_trial_that_says_nothing_about_the_token(self):
        cut = agent_token.SHOWN_MAX - 25
        cases = {"529": dict(answer={"api_error_status": 529, "result": f"busy {TOKEN}"}, rc=1),
                 "cut": dict(answer={"api_error_status": 529, "result": "x" * cut + TOKEN}, rc=1),
                 "403": dict(answer={"api_error_status": 403, "result": "forbidden"}, rc=1),
                 "network": dict(answer={"api_error": "connection_failed", "result": "no network"}, rc=1),
                 "error text": dict(answer={"subtype": "success", "is_error": True, "result": "broken"}),
                 "no JSON": dict(text=f"garbage {TOKEN}")}
        for name, fake in cases.items():
            with self.subTest(name):
                self.fake_claude(**fake)
                code, out, err = self.call()
                self.unchanged(code, 1, out, err)
                self.assertNotIn(TOKEN[:8], out + err)
                self.assertIn("try again", err)
                self.assertTrue(self.called())
                self.assertFalse(os.path.exists(self.child_env()["CLAUDE_CONFIG_DIR"]))
                self.forget()

    def test_time_limit(self):
        self.fake_claude(text="", last="exec sleep 30")
        with mock.patch.object(agent_token, "LIMIT_S", 1):
            code, out, err = self.call()
        self.unchanged(code, 1, out, err)
        self.assertIn("try again", err)
        self.assertTrue(self.called())

    def test_no_claude_and_no_scratch_folder(self):
        with mock.patch.object(tempfile, "mkdtemp", side_effect=OSError(28, "full")):
            code, out, err = self.call()
        self.unchanged(code, 1, out, err)
        self.assertIn("try again", err)
        self.assertFalse(self.called())
        os.remove(os.path.join(self.tools, "claude"))
        self.sql("UPDATE config SET value=? WHERE key='loop.step_path'", self.tools)
        code, out, err = self.call()
        self.unchanged(code, 1, out, err)
        self.assertIn("try again", err)

    def test_a_default_place_that_is_no_good(self):
        other = os.path.join(self.d, "other")
        self.put_file(other)
        os.remove(self.default)
        os.symlink(other, self.default)
        code, out, err = self.call()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(self.content(other), OLD)
        os.remove(self.default)
        os.makedirs(self.default)
        code, out, err = self.call()
        self.assertEqual(code, 1, out + err)
        self.assertEqual(os.listdir(self.default), [])
        self.assertFalse(self.called())

    def test_a_write_flush_or_rename_that_fails(self):
        real = os.write

        def write(fd, data):
            if TOKEN.encode() in bytes(data):
                raise OSError(28, "full")
            return real(fd, data)

        for name, fault in (("write", write), ("fsync", OSError(5, TOKEN)), ("replace", OSError(5, TOKEN))):
            with self.subTest(name), mock.patch.object(os, name, side_effect=fault):
                self.forget()
                code, out, err = self.call()
                self.unchanged(code, 1, out, err)
                self.assertTrue(self.called())
                self.assertIn("cannot be written", err)

    def test_a_fault_after_the_rename(self):
        real = os.fsync

        def fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(5, "io")
            real(fd)

        faults = (mock.patch.object(os, "fsync", fsync),
                  mock.patch.object(profile, "cmd_config_set", side_effect=sqlite3.OperationalError("locked")))
        for fault in faults:
            self.put_file(self.default)
            self.forget()
            with fault:
                code, out, err = self.call()
            self.assertTrue(self.called())
            self.assertEqual(code, 1, out + err)
            self.assertEqual(self.content(self.default), TOKEN + "\n")
            self.assertIn("the token is in", err)
            self.assertIn("again to complete it", err)
            self.assertNotIn("nothing was changed", err)
            self.assertNotIn("Traceback", err)
            self.assertNotIn(ROOT_OF_TOKEN, out + err)
            self.forget()
            code, _, err = self.call()
            self.assertEqual(code, 0, err)
            self.assertTrue(self.called())
            self.assertEqual([r[1] for r in self.setting()], [DEFAULT])
            self.sql("DELETE FROM config WHERE key='loop.auth_token_file'")


if __name__ == "__main__":
    unittest.main()
