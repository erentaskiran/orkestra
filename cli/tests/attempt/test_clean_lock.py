#!/usr/bin/env python3
"""Tests of attempt/clean.py and the commands that clean: ork clean, cleanup, discard, close, plan-set and the cleaning
of ork reconcile ask gh and the remote, and close runs its proof, without the state lock.
Run: python3 -I cli/tests/attempt/test_clean_lock.py -v"""
import contextlib
import io
import itertools
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.attempt import prepare
from orkloop.plan import close
from orkloop.state import core


WATCHER = """#!{python}
import fcntl, os, sqlite3, sys, time
d, state, name, real = {d!r}, {state!r}, {name!r}, {real!r}
what = name or " ".join(sys.argv[1:3])
end = time.monotonic() + 3
with open(os.path.join(state, "ork.lock"), "a") as f:
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            found = "free"
            break
        except BlockingIOError:
            found = "held"
            if time.monotonic() >= end:
                break
            time.sleep(0.02)
if found == "free":
    c = sqlite3.connect(os.path.join(state, "ork.db"), timeout=0)
    try:
        c.execute("BEGIN IMMEDIATE")
        c.rollback()
    except sqlite3.OperationalError:
        found = "writing"
    c.close()
with open(os.path.join(d, "asked.log"), "a") as f:
    f.write(found + " " + what + chr(10))
os.execvp(real[0], real + sys.argv[1:])
"""
REFUSE = """#!/bin/sh
[ "$1" != "refs/heads/{branch}" ] || {{ echo refused by the test; exit 1; }}
"""
ASKED = {"upload-pack", "receive-pack", "pr close"}


class CleanedWithoutTheLock(harness.Base):
    def sql(self, query, *args):
        import sqlite3
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        try:
            rows = c.execute(query, args).fetchall()
            c.commit()
            return rows
        finally:
            c.close()

    def script(self, path, text):
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o755)
        return path

    def watch(self):
        real = os.path.join(self.d, "gh-real")
        os.symlink(os.path.join(harness.HERE, "fake_gh.py"), real)
        os.remove(os.path.join(self.d, "gh"))
        fill = dict(python=sys.executable, d=self.d, state=self.env["ORK_STATE"])
        self.script(os.path.join(self.d, "gh"), WATCHER.format(name="", real=[sys.executable, real], **fill))
        for verb in ("upload-pack", "receive-pack"):
            path = self.script(os.path.join(self.d, verb), WATCHER.format(name=verb, real=["git", verb], **fill))
            harness.run("git", "-C", self.repo, "config", f"remote.origin.{verb.replace('-', '')}", path)

    def asked(self):
        path = os.path.join(self.d, "asked.log")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            rows = [tuple(line.split(" ", 1)) for line in f.read().splitlines()]
        os.remove(path)
        return rows

    def thrown_away(self, n):
        """An attempt of task n that is discarded, with a worktree, a pushed branch and an open PR."""
        self.task(n)
        at = self.start(n, dispatch=False)
        head = self.work(at["wt"], f"src/t{n}.txt")
        [(branch,)] = self.sql("SELECT branch FROM attempts WHERE id=?", at["attempt"])
        harness.run("git", "-C", self.repo, "push", "-q", "origin", branch)
        self.sql("UPDATE attempts SET state='discarded', head=?, pr=? WHERE id=?", head, n, at["attempt"])
        path = self.env["FAKE_GH_STATE"]
        state = {"n": 0, "prs": {}}
        if os.path.exists(path):
            with open(path) as f:
                state = json.load(f)
        state["prs"][str(n)] = {"base": "main", "head": branch, "state": "OPEN"}
        with open(path, "w") as f:
            json.dump(state, f)
        return at["attempt"], at["wt"], branch

    def state_of(self, aid):
        return self.sql("SELECT state FROM attempts WHERE id=?", aid)[0][0]

    def job_state(self):
        return self.sql("SELECT state FROM jobs WHERE id='j'")[0][0]

    def refuse(self, branch):
        return self.script(os.path.join(self.origin, "hooks", "update"), REFUSE.format(branch=branch))

    def assert_asked(self, expected, command, code=0):
        out = self.ork(*command, code=code)
        rows = self.asked()
        self.assertEqual([row for row in rows if row[0] != "free"], [], command)
        self.assertLessEqual(expected, {what for _, what in rows}, command)
        return out

    def test_every_cleaning_asks_without_the_lock(self):
        self.watch()
        cases = ((lambda aid: ("clean", aid), ASKED), (lambda aid: ("clean", "--job", "j"), ASKED),
                 (lambda aid: ("clean",), ASKED), (lambda aid: ("cleanup",), ASKED),
                 (lambda aid: ("reconcile", "j"), ASKED), (lambda aid: ("close", "j"), ASKED),
                 (lambda aid: ("discard", "j", "--yes"), ASKED))
        for n, (command, expected) in enumerate(cases, 1):
            self.sql("UPDATE jobs SET state='open'")
            aid, wt, branch = self.thrown_away(n)
            words = command(aid)
            with self.subTest(words):
                self.sql("UPDATE tasks SET state='cancelled'")
                self.asked()
                if words[0] in ("clean", "cleanup"):
                    self.assertIn(f"remove {aid}", self.assert_asked({"upload-pack"}, (*words, "--dry-run")))
                    self.assertEqual(self.state_of(aid), "discarded")
                    self.assertTrue(os.path.isdir(wt))
                done = "Cleaned: 1 attempts" if words[0] == "close" else f"remove {aid}"
                self.assertIn(done, self.assert_asked(expected, words))
                self.assertEqual(self.state_of(aid), "cleaned")
                self.assertFalse(os.path.exists(wt))
                self.assertNotIn(branch.split("/")[-1], self.remote_branches())

    def test_plan_set_asks_for_the_landing_without_the_lock(self):
        url = os.path.join(self.d, "github.com")
        os.symlink(self.origin, url)
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", url)
        self.watch()
        for landing in ((), ("--landing", "auto")):
            self.sql("UPDATE jobs SET landing='local'")
            self.assert_asked({"auth status"}, ("plan-set", "j", "--repo", self.repo, *landing))
            self.assertEqual(self.sql("SELECT landing FROM jobs WHERE id='j'"), [("pr",)])
        self.ork("plan-set", "j", "--repo", self.repo, "--landing", "local")
        self.assertEqual(self.asked(), [])
        plain = os.path.join(self.d, "plain")
        os.mkdir(plain)
        self.env["GIT_CEILING_DIRECTORIES"] = self.d
        self.assertIn("not a git repository", self.ork("plan-set", "j", "--repo", plain, code=1))

    def meanwhile(self, *words):
        """Another ork command; it fails here when it has to wait for the state lock."""
        p = harness.orkfork.run(words, self.env, timeout=10)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def close(self, during):
        """ork close j in this process, with during(command) right before each command of its proof: (exit code,
        output, the commands)."""
        ran, out = [], io.StringIO()

        def proving(real):
            def sh(cmd, **kw):
                ran.append(cmd)
                during(cmd)
                return real(cmd, **kw)
            return sh
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.multiple(core, STATE=self.env["ORK_STATE"], GH=self.env["ORK_GH"],
                                    WT_ROOT=self.env["ORK_WORKTREES"]), \
                mock.patch.object(close, "sh", proving(close.sh)), \
                mock.patch.object(prepare, "sh", proving(prepare.sh)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(["close", "j"])
        return code, out.getvalue(), ran

    def assert_refused(self, text, change):
        once = []
        code, out, _ = self.close(lambda cmd: once or once.append(change()))
        self.assertEqual(code, 3, out)
        self.assertIn(text, out)
        self.assertNotIn("Closed:", out)
        self.assertNotEqual(self.job_state(), "done")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='job-closed'"), [(0,)])

    def test_close_looks_again_after_the_proof(self):
        self.sql("UPDATE jobs SET setup='true' WHERE id='j'")
        self.assert_refused("SUITE of j changed", lambda: self.meanwhile("plan-set", "j", "--suite", "true"))
        for column, name in (("repo", "repo"), ("base", "base"), ("landing", "landing"), ("setup", "SETUP"),
                             ("done_cmd", "done check")):
            with self.subTest(name):
                [(before,)] = self.sql(f"SELECT {column} FROM jobs WHERE id='j'")
                self.assert_refused(f"{name} of j changed",
                                    lambda: self.sql(f"UPDATE jobs SET {column}='other' WHERE id='j'"))
                self.sql(f"UPDATE jobs SET {column}=? WHERE id='j'", before)
        self.assert_refused("1 open follow-ups; triage each before closing",
                            lambda: self.meanwhile("note", "j", "followup", "one more thing"))
        self.sql("UPDATE notes SET state='closed'")
        self.assert_refused("not final: T9",
                            lambda: self.meanwhile("task-add", "j", "9", "--title", "late", "--accept", "true"))
        self.sql("DELETE FROM tasks")
        others = itertools.count()
        code, out, ran = self.close(lambda cmd: self.meanwhile("plan-new", "Other job", "--id", f"other{next(others)}"))
        self.assertEqual(code, 0, out)
        self.assertEqual(ran, ["true", "true", "test -f a.txt"])
        self.assertIn("Closed: j · done", out)
        self.assertIn("suite and done check passed", out)
        self.assertEqual(self.job_state(), "done")

    def test_each_attempt_is_recorded_for_itself(self):
        first, second = self.thrown_away(1), self.thrown_away(2)
        hook = self.refuse(second[2])
        self.assertIn("refused by the test", self.ork("clean", "--job", "j", code=1))
        self.assertEqual([self.state_of(first[0]), self.state_of(second[0])], ["cleaned", "discarded"])
        os.remove(hook)
        self.ork("clean", "--job", "j")
        self.assertEqual(self.state_of(second[0]), "cleaned")

    def test_discard_is_recorded_before_the_remote_is_asked(self):
        first, second = self.thrown_away(1), self.thrown_away(2)
        self.sql("UPDATE attempts SET state='live'")
        hook = self.refuse(second[2])
        before = [self.state_of(first[0]), self.state_of(second[0]), self.job_state()]
        self.assertIn("Nothing done.", self.ork("discard", "j", code=3))
        self.assertEqual([self.state_of(first[0]), self.state_of(second[0]), self.job_state()], before)
        self.assertTrue(os.path.isdir(first[1]) and os.path.isdir(second[1]))
        self.assertIn("refused by the test", self.ork("discard", "j", "--yes", code=1))
        self.assertEqual([self.state_of(first[0]), self.state_of(second[0]), self.job_state()],
                         ["cleaned", "discarded", "discarded"])
        os.remove(hook)
        self.ork("clean")
        self.assertEqual(self.state_of(second[0]), "cleaned")
        self.assertFalse(os.path.exists(second[1]))
        self.assertEqual(self.remote_branches(), "")


if __name__ == "__main__":
    unittest.main()
