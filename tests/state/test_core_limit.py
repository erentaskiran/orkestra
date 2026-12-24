#!/usr/bin/env python3
"""Tests for the time limits of scripts/orkloop/state/core.py and of the calls that use them.
Run: python3 -I tests/state/test_core_limit.py -v"""
import ast
import contextlib
import glob
import io
import json
import os
import pty
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import clean, gate, landing, mergeproof, preflight, tree
from orkloop.forge import pull
from orkloop.plan import jobs, watch
from orkloop.state import core, schema
from orkloop.step import pullrequest, trial

SOURCES = os.path.join(harness.SCRIPTS, "orkloop")
VERBS = {"fetch", "push", "ls-remote"}


def alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rpartition(")")[2].split()[0] != "Z"
    except FileNotFoundError:
        return False


def unlimited(source, path):
    """The findings in the module source at path: a git call to the remote without a limit, and core.GH outside pull.py
    unless the innermost call around it has a timeout= or limit= of its own."""
    found, limited, timed = [], set(), {}
    tree_ = ast.parse(source)
    for node in ast.walk(tree_):
        if not isinstance(node, ast.Call):
            continue
        if any(k.arg == "limit" for k in node.keywords):
            limited.add(node)
            limited.update(a for a in node.args if isinstance(a, ast.List))
        own = any(k.arg in ("timeout", "limit") and getattr(k.value, "value", k) is not None for k in node.keywords)
        timed.update((inner, own) for inner in ast.walk(node))
    for node in ast.walk(tree_):
        words, name = [], ""
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", "") or getattr(node.func, "id", "")
            words = [getattr(a, "value", None) for a in node.args] if name.endswith("git") else []
        elif isinstance(node, ast.List) and node.elts and getattr(node.elts[0], "value", None) == "git":
            words = [getattr(a, "value", None) for a in node.elts]
        if node not in limited and any(isinstance(w, str) and w in VERBS for w in words):
            found.append(f"{path}:{node.lineno}: a git call to the remote without a limit: use core.sh or core.git with "
                         "limit=core.REMOTE_LIMIT_S, for a push limit=core.PUSH_LIMIT_S")
        gh = isinstance(node, ast.Attribute) and node.attr == "GH" and getattr(node.value, "id", "") == "core" \
            or isinstance(node, ast.ImportFrom) and any(x.name == "GH" for x in node.names)
        if gh and not timed.get(node) and path != os.path.join("forge", "pull.py"):
            found.append(f"{path}:{node.lineno}: core.GH without a timeout= or limit= of its own: use pull.gh, which "
                         "has a time limit")
    return found


class TimeLimit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = temp.name

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def script(self, name, body):
        path = os.path.join(self.d, name)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)
        return path

    def pids(self):
        with open(os.path.join(self.d, "pids")) as f:
            return [int(x) for x in f.read().split()]

    def cut(self, shell, **kwargs):
        start = time.monotonic()
        code, out = core.sh(["sh", "-c", shell], cwd=self.d, check=False, limit=0.5, **kwargs)
        self.assertLess(time.monotonic() - start, 8)
        self.assertEqual((code, out), (core.NO_ANSWER, "sh gave no answer in 0.5 s"))
        self.assertEqual(pullrequest._network(out), out)

    def test_a_silent_command_and_its_helper_are_ended(self):
        self.cut("sleep 15 & echo $$ $! > pids; wait")
        self.assertEqual([alive(p) for p in self.pids()], [False, False])

    def test_a_helper_of_an_ended_command_is_ended(self):
        self.cut("sleep 15 & echo $$ $! > pids")
        self.assertEqual([alive(p) for p in self.pids()], [False, False])

    def test_a_helper_with_an_empty_environment_that_holds_the_output_is_ended(self):
        self.cut("env -i sleep 15 & echo $! > pids")
        self.assertEqual([alive(p) for p in self.pids()], [False])

    def test_a_command_that_closed_its_output_is_ended(self):
        self.cut("exec >/dev/null 2>&1; sleep 15 & echo $$ $! > pids; wait")
        self.assertEqual([alive(p) for p in self.pids()], [False, False])

    def test_sigterm_comes_first_and_sigkill_later(self):
        self.assertEqual(core.KILL_AFTER_S, 10)
        self.patch(core, "KILL_AFTER_S", 1)
        open(os.path.join(self.d, "lock"), "w").close()
        self.cut("trap 'rm lock; exit' TERM; sleep 15 & wait")
        self.assertFalse(os.path.exists(os.path.join(self.d, "lock")))
        self.cut("trap '' TERM; sleep 15 & echo $$ $! > pids; wait")
        self.assertEqual([alive(p) for p in self.pids()], [False, False])

    def test_a_command_in_time_gives_its_code_and_output(self):
        self.assertEqual(core.sh("echo a; echo b >&2; exit 3", check=False, limit=10), (3, "a\nb\n"))
        with self.assertRaisesRegex(core.Failed, r"command failed \(3\): exit 3"):
            core.sh("exit 3", limit=10)

    def test_the_text_names_only_the_program_and_subcommand(self):
        fake = self.script("fake", "sleep 15\n")
        self.patch(core, "GH", fake)
        self.patch(pull, "GH_LIMIT_S", 0.5)
        with self.assertRaises(core.Failed) as caught:
            pull.gh("pr", "create", "--title", "secret", "--body", "secret")
        self.assertEqual(str(caught.exception), "gh pr create gave no answer in 0.5 s")
        self.assertEqual(core._named(["git", "-C", "/secret", "fetch", "-q", "origin"]), "git fetch")
        self.assertEqual(core._named([fake, "pr", "merge", "7", "--merge"]), "gh pr merge")

    def test_the_log_has_its_own_limit(self):
        self.patch(core, "GH", self.script("gh", "exec sleep 1\n"))
        self.assertEqual(pull.LOG_LIMIT_S, 600)
        self.patch(pull, "GH_LIMIT_S", 0.2)
        self.assertEqual(pull.failed_log(self.d, "1"), ("", ""))
        self.patch(pull, "LOG_LIMIT_S", 0.2)
        log, error = pull.failed_log(self.d, "1")
        self.assertEqual((log, error), ("", "gh run view gave no answer in 0.2 s"))
        self.assertEqual(pullrequest._network(error), error)

    def recorded(self, call):
        seen = []

        def sh(cmd, cwd=None, check=True, env=None, limit=None):
            seen.append((cmd, limit))
            return 0, "abc\n"

        with mock.patch.object(core, "sh", sh), mock.patch.object(pull, "sh", sh), mock.patch.object(clean, "sh", sh), \
                mock.patch.object(mergeproof, "sh", sh), mock.patch.object(preflight, "sh", sh), \
                mock.patch.object(watch, "sh", sh):
            call()
        return seen

    def test_each_kind_of_call_gets_its_limit(self):
        self.assertEqual([x[1] for x in self.recorded(lambda: pull.gh("repo", "view"))], [60])
        job = {"repo": self.d, "landing": "pr", "base": "main"}
        self.assertIn(1200, [limit for cmd, limit in self.recorded(lambda: tree.fresh_base(job)) if "fetch" in cmd])
        at = {"id": "j/T1.1", "job": "j", "n": 1, "state": "merged", "wt": None, "branch": "b", "head": "abc",
              "pr": None, "role": "implement"}
        with mock.patch.object(clean, "get_job", return_value=job), mock.patch.object(clean.states, "move"), \
                mock.patch.object(clean, "removable", return_value=(True, "merged")):
            seen = self.recorded(lambda: clean.clean_one(None, at, False))
        self.assertEqual({cmd[3]: limit for cmd, limit in seen if cmd[3] in VERBS}, {"ls-remote": 1200, "push": 3000})
        self.assertEqual((core.REMOTE_LIMIT_S, core.PUSH_LIMIT_S, watch.WAKE_LIMIT_S), (1200, 3000, 21600))

    def watchdog(self):
        conn = mock.MagicMock()
        wake = f"echo $$ > {shlex.quote(os.path.join(self.d, 'pids'))}; exec sleep 15"
        conn.execute.return_value.fetchone.side_effect = [{"value": wake}, [None]]
        out = io.StringIO()
        with mock.patch.object(watch.schema, "db", return_value=conn), \
                mock.patch.object(core, "locked", contextlib.nullcontext), \
                mock.patch.object(watch, "stall_report", return_value=(["STALLED: x"], True)), \
                mock.patch.object(core, "event"), contextlib.redirect_stdout(out):
            with self.assertRaisesRegex(core.Failed, "orkestra run stalled"):
                watch.cmd_watchdog(mock.Mock(units=False, stale=15))
        return out.getvalue()

    def test_the_wake_command_is_ended(self):
        self.patch(watch, "WAKE_LIMIT_S", 0.5)
        out = self.watchdog()
        self.assertIn("STALLED: x", out)
        self.assertIn(f"wake command exit {core.NO_ANSWER}: the shell command gave no answer in 0.5 s", out)
        self.assertEqual([alive(p) for p in self.pids()], [False])

    def test_a_command_at_a_terminal_can_ask_for_a_password(self):
        ask = "read x < /dev/tty; echo got $x"
        program = textwrap.dedent(f"""
            import sys
            sys.path.insert(0, {harness.SCRIPTS!r})
            from orkloop.state import core
            print("RESULT", core.sh(["sh", "-c", "printf 'pass: ' > /dev/tty; sh -c '{ask}'"], check=False, limit=10))
        """)
        pid, fd = pty.fork()
        if pid == 0:
            os.execv(sys.executable, [sys.executable, "-I", "-c", program])
        seen, typed, end = b"", False, time.monotonic() + 15
        while time.monotonic() < end:
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    data = os.read(fd, 1000)
                except OSError:
                    break
                if not data:
                    break
                seen += data
            if not typed and b"pass: " in seen:
                os.write(fd, b"word\n")
                typed = True
        else:
            os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        os.close(fd)
        self.assertIn(b"RESULT (0, 'got word\\n')", seen)

    def merge(self, merge, view):
        calls = []

        def gh(*args, repo=None, check=True):
            calls.append(args[:2])
            return merge if args[:2] == ("pr", "merge") else view

        with tempfile.TemporaryDirectory(dir=self.d) as state, mock.patch.object(core, "STATE", state), \
                contextlib.closing(schema.db()) as c, mock.patch.object(pull, "gh", gh), \
                mock.patch.object(pull, "pr_checks", return_value=([], [])):
            c.execute("INSERT INTO jobs(id, repo, landing, base) VALUES('j', ?, 'pr', 'main')", (self.d,))
            c.execute("INSERT INTO attempts(id, job, n, pr, head, state) VALUES('j/T1.1', 'j', 1, 1, ?, 'pr_open')", ("a" * 40,))
            c.commit()
            at = core.get_attempt(c, "j/T1.1")
            try:
                result = pull.pr_merge(c, core.get_job(c, "j"), at, "--merge", before_merge=lambda: None, still=lambda: None)
            except core.Failed as e:
                result = str(e)
            events = [tuple(r) for r in c.execute("SELECT kind, detail FROM events WHERE kind LIKE 'merge-%' ORDER BY rowid")]
            now = core.get_attempt(c, "j/T1.1")["state"]
        self.assertEqual(calls, [("pr", "merge"), ("pr", "view")])
        return result, now, events

    def view(self, state):
        return 0, json.dumps({"state": state, "headRefOid": "a" * 40, "baseRefName": "main",
                              "mergeCommit": {"oid": "b" * 40}})

    def test_a_cut_or_refused_merge_that_github_did_is_a_merge(self):
        for merge in ((core.NO_ANSWER, "gh pr merge gave no answer in 60 s"), (1, "refused")):
            with self.subTest(merge=merge):
                result, state, events = self.merge(merge, self.view("MERGED"))
                self.assertEqual((result, state), (("merged", []), "merged"))
                self.assertNotIn("merge-refused", [kind for kind, _ in events])

    def test_a_cut_merge_of_an_open_or_unread_pr_is_not_known(self):
        text = "gh pr merge gave no answer in 60 s"
        for view in (self.view("OPEN"), (core.NO_ANSWER, "gh pr view gave no answer in 60 s"), (1, "oops")):
            with self.subTest(view=view):
                result, state, events = self.merge((core.NO_ANSWER, text), view)
                self.assertEqual(state, "pr_open")
                self.assertIn("it is not known whether PR #1 was merged", result)
                self.assertEqual(pullrequest._network(result), text)
                self.assertEqual([kind for kind, _ in events], ["merge-called", "merge-waiting"])
                self.assertNotIn("not merged", result + events[0][1])

    def test_a_refused_merge_of_an_open_pr_keeps_its_text(self):
        result, state, events = self.merge((1, "no\nadd the `--auto` flag"), self.view("OPEN"))
        self.assertEqual((result, state), ("PR #1 not merged; ork reconcile asks again:\nno", "pr_open"))
        self.assertEqual(events, [("merge-called", f"PR #1 at {'a' * 40}"), ("merge-refused", "no")])

    def test_detect_landing_does_not_guess_after_a_cut(self):
        self.patch(jobs, "git", mock.Mock(return_value="git@github.com:o/r.git"))
        self.patch(core, "GH", self.script("gh", "exec sleep 15\n"))
        self.patch(pull, "GH_LIMIT_S", 0.5)
        with self.assertRaisesRegex(core.Failed, "--landing"):
            jobs.detect_landing(self.d)
        for code, landing_ in ((1, "local"), (0, "pr")):
            self.patch(core, "GH", self.script(f"gh{code}", f"echo not logged in; exit {code}\n"))
            self.patch(pull, "GH_LIMIT_S", 10)
            self.assertEqual(jobs.detect_landing(self.d), landing_)

    def test_a_cut_ls_remote_is_no_answer(self):
        job = {"repo": self.d, "landing": "pr", "base": "main"}
        at = {"id": "j/T1.1", "job": "j", "state": "approved", "wt": None, "branch": "b", "head": "abc", "pr": 1}
        cut = (core.NO_ANSWER, "git ls-remote gave no answer in 1200 s")
        conn = mock.Mock()
        with mock.patch.object(clean, "get_job", return_value=job), mock.patch.object(clean, "git", return_value=""), \
                mock.patch.object(clean, "removable", return_value=(True, "x")), \
                mock.patch.object(clean, "sh", return_value=cut) as sh:
            self.assertEqual(clean.clean_one(conn, at, False), f"keep   j/T1.1 ({cut[1]})")
        self.assertEqual(sh.call_count, 1)
        self.assertEqual(conn.mock_calls, [])
        self.patch(core, "REMOTE_LIMIT_S", 0.5)
        self.patch(trial, "git_safe_args", lambda: [])
        self.patch(trial, "expected_checks", lambda cfg: ["CI"])
        self.patch(trial.steps, "step_git", lambda *args, **kwargs: "")
        self.script("git", "exec sleep 15\n")
        with mock.patch.dict(os.environ, PATH=self.d + os.pathsep + os.environ["PATH"]), \
                self.assertRaisesRegex(core.Failed, "git ls-remote gave no answer in 0.5 s"):
            trial._ci_can_prove({"cfg": {"loop.trial_suite": "ci"}}, job, at, "base")

    def test_the_sources_have_no_call_without_a_limit(self):
        found = []
        for path in glob.glob(os.path.join(SOURCES, "**", "*.py"), recursive=True):
            with open(path, encoding="utf-8") as f:
                found += unlimited(f.read(), os.path.relpath(path, SOURCES))
        self.assertEqual(found, [], "\n".join(found))
        for sample in ('git(repo, "fetch", "-q")', 'sh(["git", "-C", r, "push"], cwd=r)', "sh([core.GH, 'pr'])",
                       "subprocess.run([core.GH, *args], timeout=None)", "f(sh([core.GH, 'pr']), timeout=60)",
                       "from ..state.core import GH"):
            self.assertEqual(len(unlimited(sample, "plan/x.py")), 1, sample)
        for sample in ("subprocess.run([core.GH, *args], cwd=repo, timeout=SECONDS)", "sh([core.GH, 'pr'], limit=60)"):
            self.assertEqual(unlimited(sample, "plan/x.py"), [], sample)


if __name__ == "__main__":
    unittest.main()
