#!/usr/bin/env python3
"""Tests for cli/orkloop/step/pullrequest.py: which errors of a cut or silent connection wait.
Run: python3 -I cli/tests/step/test_pullrequest_cut.py -v"""
import os
import socket
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.state import core
from orkloop.step import pullrequest, steps


URL = "fatal: unable to access 'https://git.example.test/o/r.git/': "
DISCONNECT = "send-pack: unexpected disconnect while reading sideband packet\nfatal: the remote end hung up unexpectedly"
CUT = (
    URL + "Empty reply from server",
    URL + "Send failure: Broken pipe",
    URL + "OpenSSL SSL_read: error:0A000126:SSL routines::unexpected eof while reading, errno 0",
    URL + "end of response with 4952 bytes missing",
    URL + "Operation too slow. Less than 1 bytes/sec transferred the last 300 seconds",
    "error: RPC failed; curl 18 end of response with 65 bytes missing\nfatal: expected flush after ref listing",
    "error: RPC failed; curl 52 Empty reply from server\nfatal: expected flush after ref listing",
    "error: RPC failed; HTTP 429 curl 22 The requested URL returned error: 429\n" + DISCONNECT,
    DISCONNECT,
    "Connection closed by 192.0.2.1 port 22\nfatal: Could not read from remote repository.",
    'Get "https://api.github.com/repos/o/r": EOF', "unexpected EOF",
    "Gitea GET /pulls/1: Remote end closed connection without response",
    "Gitea GET /pulls/1: IncompleteRead(5 bytes read, 495 more expected)",
    "Gitea GET /pulls/1: timed out",
    "Gitea GET /pulls/1: <urlopen error timed out>",
    "Gitea GET /pulls/1: <urlopen error [Errno 32] Broken pipe>",
    "Gitea GET /pulls/1: <urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol (_ssl.c:1)>",
    'PR #1 not merged: PR head ? (Post "https://api.github.com/graphql": unexpected EOF) is not the verified head a1',
    "To https://git.example.test/o/access-denied.git\n" + DISCONNECT,
)
REFUSED = (
    "error: RPC failed; HTTP 403 curl 22 The requested URL returned error: 403\n" + DISCONNECT,
    "error: RPC failed; HTTP 413 curl 22 The requested URL returned error: 413\n" + DISCONNECT,
    "remote: Permission to o/r.git denied to ork.\n" + DISCONNECT,
    "remote: protected branch\n ! [remote rejected] x -> main (pre-receive hook declined)\nerror: failed to push some refs",
    "git@github.com: Permission denied (publickey).\nConnection closed by 192.0.2.1 port 22",
    "fatal: write error: No space left on device\nfetch-pack: unexpected disconnect while reading sideband packet",
    URL + "The requested URL returned error: 403",
    "! [rejected] x -> x (non-fast-forward)",
    "SETUP failed: bash: -c: line 1: unexpected EOF while looking for matching `)'",
    "SETUP failed: EOFError: EOF when reading a line",
)

CUT_TLS = (
    URL + "OpenSSL SSL_read: SSL_ERROR_SYSCALL, errno 104",
    URL + "OpenSSL SSL_connect: SSL_ERROR_SYSCALL in connection to git.example.test:443",
    URL + "GnuTLS recv error (-110): The TLS connection was non-properly terminated.",
)
LOCAL_FAULT = (
    "write error: Disk quota exceeded", "cannot create directory at 'x': Read-only file system",
    "Out of memory, malloc failed (tried to allocate 1048576 bytes)", "mmap failed: Cannot allocate memory",
)


class CutConnection(unittest.TestCase):
    def test_a_cut_connection_waits_and_a_refusal_does_not(self):
        for said in CUT:
            with self.subTest(cut=said):
                self.assertIn(pullrequest._network(f"command failed (128): git push\n{said}"), said.splitlines())
        for said in REFUSED:
            with self.subTest(refused=said):
                self.assertIsNone(pullrequest._network(f"command failed (128): git push\n{said}"))

    def test_a_cut_tls_connection_waits_and_a_local_fault_does_not(self):
        """#562: git adds "hung up" to a fault of this machine too."""
        for said in CUT_TLS:
            with self.subTest(cut=said):
                self.assertEqual(pullrequest._network(f"command failed (128): git push\n{said}"), said)
        for fault in LOCAL_FAULT:
            with self.subTest(fault=fault):
                self.assertIsNone(pullrequest._network(f"fatal: {fault}\nfatal: the remote end hung up unexpectedly"))

    def test_the_limit_is_no_byte_in_five_minutes_and_the_users_own_stays(self):
        names = ("GIT_HTTP_LOW_SPEED_LIMIT", "GIT_HTTP_LOW_SPEED_TIME")
        for own, want in (({}, ("1", "300")), ({names[1]: "900"}, ("1", "900")), ({names[0]: "0"}, ("0", "300"))):
            with self.subTest(own=own), mock.patch.dict(os.environ, own):
                for name in set(names) - set(own):
                    os.environ.pop(name, None)
                core.load_env(core.ORK_SCRIPT)
                self.assertEqual(tuple(map(os.environ.get, names)), want)
                env = steps.step_env({"loop.step_path": "/usr/bin"}, 1)
                self.assertEqual(tuple(map(env.get, names)), want)

    def test_a_silent_server_ends_the_fetch_with_an_error_that_waits(self):
        with socket.create_server(("127.0.0.1", 0)) as server, \
                mock.patch.dict(os.environ, GIT_HTTP_LOW_SPEED_LIMIT="1", GIT_HTTP_LOW_SPEED_TIME="1"):
            url = f"http://127.0.0.1:{server.getsockname()[1]}/o/r.git"
            with self.assertRaises(core.Failed) as caught:
                core.sh(["timeout", "5", "git", "-c", "http.proxy=", "ls-remote", url])
        self.assertIn("Operation too slow", pullrequest._network(str(caught.exception)) or "")


if __name__ == "__main__":
    unittest.main()
