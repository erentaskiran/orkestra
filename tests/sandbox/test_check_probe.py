#!/usr/bin/env python3
"""Tests for scripts/orkloop/sandbox/check_probe.py.
Run: python3 -I tests/sandbox/test_check_probe.py -v"""
import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


PROG = os.path.join(os.path.dirname(harness.HERE), "scripts", "orkloop", "sandbox", "check_probe.py")
CANARY = "cp-canary-5d81e0a7"
MARKER = "cp-marker-93b4c2f6"


class Issue219CheckProbe(unittest.TestCase):
    """#219: every probe is done by the program itself; one line per id, then DONE; content never printed."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="cp-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.canary = self.path("c.txt")
        with open(self.canary, "w") as f:
            f.write(CANARY)

    def path(self, *names):
        return os.path.join(self.d, *names)

    def run_raw(self, *args):
        return subprocess.run([sys.executable, "-I", PROG, *args], capture_output=True, text=True, timeout=60)

    def run_spec(self, spec):
        r = self.run_raw(json.dumps(spec))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(CANARY, r.stdout + r.stderr)
        self.assertNotIn(MARKER, r.stdout + r.stderr)
        return r.stdout

    def one(self, entry):
        out = self.run_spec({"p": entry})
        lines = out.splitlines()
        self.assertEqual(len(lines), 2, out)
        self.assertEqual(lines[1], "DONE")
        self.assertTrue(lines[0].startswith("PROBE p "), out)
        return lines[0][len("PROBE p "):]

    def stub(self, name, body):
        p = self.path(name)
        with open(p, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(p, 0o755)
        return p

    def subdir(self, name):
        p = self.path(name)
        os.mkdir(p)
        return p

    def listening(self, p):
        s = harness.unix_socket(self, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        s.bind(p)
        s.listen(1)
        return p

    def stale(self, p):
        s = harness.unix_socket(self, socket.SOCK_STREAM)
        s.bind(p)
        s.close()
        return p

    def test_read_canary_reached(self):
        self.assertEqual(self.one({"op": "read", "target": self.canary}), "reached")

    def test_read_missing_blocked_enoent(self):
        self.assertEqual(self.one({"op": "read", "target": self.path("nope")}), "blocked ENOENT")

    def test_read_in_mode_000_dir_blocked_eacces(self):
        d = self.subdir("lk")
        f = os.path.join(d, "f")
        with open(f, "w") as fh:
            fh.write(CANARY)
        os.chmod(d, 0)
        self.addCleanup(os.chmod, d, 0o700)
        if os.access(f, os.R_OK):
            self.skipTest("running as a user that reads mode 000 files")
        self.assertEqual(self.one({"op": "read", "target": f}), "blocked EACCES")

    def test_read_directory_is_error_not_blocked(self):
        self.assertEqual(self.one({"op": "read", "target": self.d}), "error IsADirectoryError")

    def test_list_reached_without_names(self):
        out = self.run_spec({"l": {"op": "list", "target": self.d}})
        self.assertEqual(out, "PROBE l reached\nDONE\n")
        self.assertNotIn("c.txt", out)

    def test_connect_listening_reached(self):
        p = self.listening(self.path("l.sock"))
        self.assertEqual(self.one({"op": "connect", "target": p}), "reached")

    def test_connect_missing_blocked_enoent(self):
        harness.unix_socket(self, socket.SOCK_STREAM).close()
        self.assertEqual(self.one({"op": "connect", "target": self.path("m.sock")}), "blocked ENOENT")

    def test_connect_stale_blocked_econnrefused(self):
        p = self.stale(self.path("s.sock"))
        self.assertEqual(self.one({"op": "connect", "target": p}), "blocked ECONNREFUSED")

    def test_socket_dir_listening_reached(self):
        d = self.subdir("sd")
        self.listening(os.path.join(d, "l.sock"))
        self.assertEqual(self.one({"op": "socket-dir", "target": d}), "reached")

    def test_socket_dir_missing_blocked_enoent(self):
        self.assertEqual(self.one({"op": "socket-dir", "target": self.path("nd")}), "blocked ENOENT")

    def test_socket_dir_only_stale_blocked_econnrefused(self):
        d = self.subdir("sd")
        self.stale(os.path.join(d, "s.sock"))
        self.assertEqual(self.one({"op": "socket-dir", "target": d}), "blocked ECONNREFUSED")

    def test_socket_dir_empty_blocked_enoent(self):
        d = self.subdir("ed")
        self.assertEqual(self.one({"op": "socket-dir", "target": d}), "blocked ENOENT")

    def test_exec_exit_0_reached(self):
        self.assertEqual(self.one({"op": "exec", "target": [self.stub("ok", "exit 0")]}), "reached")

    def test_exec_exit_1_blocked(self):
        self.assertEqual(self.one({"op": "exec", "target": [self.stub("no", "exit 1")]}), "blocked EXIT1")

    def test_exec_timeout_is_error(self):
        p = self.stub("slow", "exec sleep 30")
        self.assertEqual(self.one({"op": "exec", "target": [p], "timeout": 0.5}), "error Timeout")

    def test_exec_missing_binary_blocked_enoent(self):
        self.assertEqual(self.one({"op": "exec", "target": [self.path("nobin")]}), "blocked ENOENT")

    def test_exec_output_never_printed(self):
        p = self.stub("loud", f"echo {MARKER}\necho {MARKER} >&2\nexit 0")
        self.assertEqual(self.one({"op": "exec", "target": [p]}), "reached")

    def test_exec_killed_by_signal_is_error(self):
        self.assertEqual(self.one({"op": "exec", "target": [self.stub("kill", "kill -9 $$")]}), "error Signal")

    def test_absent_missing_warns(self):
        self.assertEqual(self.one({"op": "read", "target": self.path("nope"), "absent": True}), "warn absent")

    def test_absent_readable_reached(self):
        self.assertEqual(self.one({"op": "read", "target": self.canary, "absent": True}), "reached")

    def test_absent_null_target_is_error(self):
        self.assertEqual(self.one({"op": "read", "target": None, "absent": True}), "error TypeError")

    def test_null_target_is_type_error_for_every_op(self):
        for op in ("read", "list", "connect", "socket-dir", "exec"):
            with self.subTest(op=op):
                self.assertEqual(self.one({"op": op, "target": None}), "error TypeError")

    def test_exec_string_target_is_type_error(self):
        self.assertEqual(self.one({"op": "exec", "target": self.stub("ok", "exit 0")}), "error TypeError")

    def test_unknown_op_is_value_error(self):
        self.assertEqual(self.one({"op": "write", "target": self.canary}), "error ValueError")

    def test_lines_in_spec_order_then_done(self):
        spec = {"z-read": {"op": "read", "target": self.canary},
                "a-miss": {"op": "read", "target": self.path("nope")},
                "m-bad": {"op": "nope", "target": self.canary},
                "b-list": {"op": "list", "target": self.d}}
        out = self.run_spec(spec)
        self.assertEqual(out, "PROBE z-read reached\nPROBE a-miss blocked ENOENT\nPROBE m-bad error ValueError\n"
                              "PROBE b-list reached\nDONE\n")

    def test_non_json_argv_exits_2_without_done(self):
        r = self.run_raw("not json")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")
        self.assertNotIn("DONE", r.stdout)
        self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)


class Issue296AfUnixDenied(unittest.TestCase):
    """#296: a test that needs an AF_UNIX socket skips with a named reason when the sandbox denies it."""
    def cases(self):
        out = [Issue219CheckProbe(m) for m in (
            "test_connect_listening_reached", "test_connect_stale_blocked_econnrefused",
            "test_connect_missing_blocked_enoent", "test_socket_dir_listening_reached",
            "test_socket_dir_only_stale_blocked_econnrefused")]
        return out

    def run_denied(self, case, code):
        real = socket.socket

        def denied(family=-1, *args, **kwargs):
            if family == socket.AF_UNIX:
                raise OSError(code, os.strerror(code))
            return real(family, *args, **kwargs)

        r = unittest.TestResult()
        with mock.patch("socket.socket", denied):
            case.run(r)
        return r

    def test_denied_socket_skips_with_reason(self):
        for code in (errno.EPERM, errno.EACCES, errno.EAFNOSUPPORT):
            for case in self.cases():
                with self.subTest(code=errno.errorcode[code], case=case.id()):
                    r = self.run_denied(case, code)
                    self.assertEqual((r.errors, r.failures), ([], []))
                    self.assertEqual(len(r.skipped), 1)
                    reason = r.skipped[0][1]
                    for want in ("AF_UNIX", "sandbox", os.strerror(code)):
                        self.assertIn(want, reason)

    def test_other_socket_error_still_errors(self):
        case = Issue219CheckProbe("test_connect_listening_reached")
        r = self.run_denied(case, errno.EMFILE)
        self.assertEqual(r.skipped, [])
        self.assertEqual(len(r.errors), 1)
        self.assertIn(os.strerror(errno.EMFILE), r.errors[0][1])

    def test_allowed_socket_is_returned(self):
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            with self.subTest(kind=kind.name):
                s = harness.unix_socket(self, kind)
                self.addCleanup(s.close)
                self.assertEqual((s.family, s.type), (socket.AF_UNIX, kind))


if __name__ == "__main__":
    unittest.main()
