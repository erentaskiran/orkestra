#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/issue_watch.py: a job that takes new issues into the loop queue by itself.
Run: python3 -I cli/tests/loop/test_issue_watch.py -v"""
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.forge import issue_claim, issues
from orkloop.loop import backup, issue, issue_watch, listing, post, store
from orkloop.state import core, schema


T = 1_800_000_000
STEP, DAY = 601, 86400
URL = "https://github.com/o/r.git"
LIST = ["issue", "list"]


class Killed(BaseException):
    pass


class IssueWatch(harness.Land):
    def setUp(self):
        super().setUp()
        self.set_clock(T)
        self.origin_is(URL)
        self.sql("INSERT INTO config VALUES('budget.daily_usd', '50', 'x')")
        open(os.path.join(self.d, "gh-calls"), "w").close()
        env = self.env
        for patch in (mock.patch.dict(os.environ, env, clear=True),
                      mock.patch.multiple(core, STATE=env["ORK_STATE"], GH=env["ORK_GH"], WT_ROOT=env["ORK_WORKTREES"],
                                          BRIEFS=env["ORK_BRIEFS"])):
            patch.start()
            self.addCleanup(patch.stop)
        self.c = schema.db()
        self.addCleanup(self.c.close)
        self.issues = {}

    def origin_is(self, url):
        harness.run("git", "-C", self.repo, "config", "remote.origin.url", url)
        harness.run("git", "-C", self.repo, "config", "--add", f"url.{self.origin}.insteadOf", url)

    def issue(self, number, at=60, **more):
        """An open issue of the own login that was created at seconds after T."""
        old = self.issues.get(str(number), {"title": f"t{number}", "body": "b", "state": "OPEN", "created": store.loop_ts(T + at)})
        self.issues[str(number)] = {**old, **more}
        self.gh(issues=self.issues)

    def run_ork(self, *argv):
        out, err, connect, opened = io.StringIO(), io.StringIO(), schema.db, []

        def db():
            opened.append(connect())
            return opened[-1]

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(schema, "db", db):
            try:
                code = cli.main(list(argv))
            except SystemExit as e:
                code = e.code
        for c in opened:
            c.close()
        return code, out.getvalue(), err.getvalue()

    def watch(self, *argv, code=0):
        got, out, err = self.run_ork("issue", "watch", *argv)
        self.assertEqual(got, code, err)
        return out if code == 0 else err

    def on(self):
        out = self.watch("j", "on")
        self.gh_calls()
        return out

    def job(self, name, origin=URL):
        repo = os.path.join(self.d, name)
        harness.run("git", "init", "-q", repo)
        harness.run("git", "-C", repo, "remote", "add", "origin", origin)
        harness.run("git", "-C", repo, "config", f"url.{self.origin}.insteadOf", origin)
        self.sql("INSERT INTO jobs(id, title, state, repo, base, landing, suite) VALUES(?,?,'next',?,'main','pr','true')", name, name, repo)

    def look(self, wait=STEP, times=1):
        """Post steps for what is due, each wait seconds after the one before; what they print on stdout."""
        out, d = io.StringIO(), os.path.join(self.d, "post")
        os.makedirs(d, exist_ok=True)
        for _ in range(times):
            self.advance(wait)
            ids = [r["id"] for r in self.c.execute(
                "SELECT id FROM outbox WHERE state='pending' AND kind='issue-watch' AND next_at<=?", (post.clock(),))]
            with open(os.path.join(d, "rows.json"), "w") as f:
                json.dump(ids, f)
            post.claim(self.c, ids)
            self.c.commit()
            with contextlib.redirect_stdout(out):
                post.step_post(self.c, {"unit": {"dir": d}, "cfg": {**post.profile_cfg(self.c), "memory.sync_cmd": "unset"}})
        return out.getvalue()

    def gh_calls(self):
        """The first two words of each gh call since the last time."""
        path = os.path.join(self.d, "gh-calls")
        found = [json.loads(line)[:2] for line in harness.read_file(path).splitlines()]
        open(path, "w").close()
        return found

    def asked(self):
        """How often an issue was read since the last calls()."""
        return self.gh_calls().count(["issue", "view"])

    def taken(self):
        return [n for (n,) in self.sql("SELECT number FROM issue_runs ORDER BY rowid")]

    def told(self):
        found = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return [p.get("text") or p["reason"] for p in found]

    def rows(self):
        """(state, attempts, seconds until it is due) of each issue-watch row."""
        return [(state, attempts, store.loop_epoch(at) - store.loop_clock()) for state, attempts, at in
                self.sql("SELECT state, attempts, next_at FROM outbox WHERE kind='issue-watch' ORDER BY id")]

    def watched(self):
        return [said["job"] for _, said in issue_watch._watching(self.c)]

    def loops(self, state, reason=None, where="1"):
        self.sql(f"UPDATE loops SET state=?, park_reason=? WHERE {where}", state, reason)

    def broken(self, call, on=True):
        path = os.path.join(self.d, f"broken-{call}")
        if on:
            open(path, "w").close()
        else:
            os.remove(path)

    def test_the_command_turns_it_on_and_off(self):
        self.assertEqual(self.watch(), "no job is watched\n")
        self.broken("issue-list")
        self.assertIn("GitHub did not answer", self.watch("j", "on", code=1))
        self.assertEqual((self.watched(), self.rows()), ([], []))
        self.broken("issue-list", on=False)
        for n, labels in ((3, ["ork"]), (4, ["ork", "ork-found"]), (5, []), (6, ["ork"])):
            self.issue(n, at=-50, labels=labels, author="you" if n == 6 else "me")
        self.gh_calls()
        out = self.watch("j", "on")
        self.assertEqual(self.gh_calls(), [LIST])
        self.assertIn("issues that an agent opens with this login are taken too", out)
        self.assertIn("label ork, which are taken too: 2\n", out)
        self.advance(5000)
        self.watch("j", "on")
        [(_, said)] = issue_watch._watching(self.c)
        self.assertEqual((said["since"], len(self.rows())), (store.loop_ts(T), 1))
        self.watch("j", "off")
        self.assertEqual((self.watched(), self.watch("j", "off")), ([], "j is not watched\n"))
        for argv in (("j",), ("j", "maybe"), ("j", "on", "x"), ("gone", "on"), ("gone", "off"), ("--job", "j"), ("j", "on", "--job", "j")):
            with self.subTest(argv=argv):
                self.watch(*argv, code=2)
        for argv in (("7", "on"), ("7", "x", "on"), ("show", "7", "on"), ("take", "7", "off")):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_ork("issue", *argv)[0], 2)
        self.assertEqual(self.watched(), [])

    def test_when_on_is_refused(self):
        row = self.sql("SELECT state, landing, suite, loop_config FROM jobs")[0]
        for change, word in (("state='draft'", "is draft"), ("state='done'", "is done"), ("landing='local'", "lands with local"),
                             ("suite=''", "no SUITE"), ("""loop_config='{"loop.suite_junit_cmd": "x {junit}"}'""", "loop.suite_junit_cmd")):
            with self.subTest(change=change):
                self.sql(f"UPDATE jobs SET {change}")
                self.assertIn(word, self.watch("j", "on", code=3))
                self.sql("UPDATE jobs SET state=?, landing=?, suite=?, loop_config=?", *row)
        self.origin_is("https://example.org/o/r.git")
        self.assertIn("not on github.com", self.watch("j", "on", code=3))
        self.origin_is(URL)
        self.sql("UPDATE config SET value='unset' WHERE key='budget.daily_usd'")
        self.assertIn("budget.daily_usd", self.watch("j", "on", code=3))
        self.sql("UPDATE config SET value='50' WHERE key='budget.daily_usd'")
        with mock.patch.dict(os.environ, ORK_ROUND="x", ORK_ROUND_STATE=self.state_dir):
            self.assertIn("agent round", self.watch("j", "on", code=3))
        self.assertEqual(self.watched(), [])
        self.job("k")
        self.watch("k", "on")
        self.assertIn("job k watches o/r already", self.watch("j", "on", code=3))
        self.issue(1, url="https://github.com/o/new/issues/1")
        self.job("m", origin="https://github.com/o/new.git")
        self.look()
        self.assertIn("job k watches o/new already", self.watch("m", "on", code=3))
        self.assertEqual(self.watched(), ["k"])

    def test_a_restored_copy_is_not_watched(self):
        self.on()
        self.sql("PRAGMA user_version=1")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            backup.hold_restored()
        self.assertIn("off now for j: ", err.getvalue())
        self.assertIn("take the label ork off issues whose work began after the copy", err.getvalue())
        self.assertEqual((self.watched(), self.rows()[0][0]), ([], "done"))
        self.assertIn("restored copy", self.watch("j", "on", code=3))
        os.remove(os.path.join(self.state_dir, "loops", "drain"))
        self.on()
        self.assertEqual(self.watched(), ["j"])

    def test_one_row_is_the_switch_and_the_clock(self):
        self.look(times=2)
        self.assertEqual((self.gh_calls(), self.rows()), ([], []))
        self.on()
        self.assertIn("last look: none yet", self.watch())
        self.issue(5, at=1500)
        self.issue(6, at=1501, edits=["you"])
        self.look(times=3)
        self.assertEqual((self.rows(), self.taken()), ([("pending", 0, 600)], [5]))
        self.gh_calls()
        out = self.watch()
        self.assertRegex(out, r"\Aj watches o/r since \d{4}-\d\d-\d\d \d\d:\d\d\n  last look: \d{4}-\d\d-\d\d \d\d:\d\d, took no issue\n")
        self.assertIn("not taken: #6: issue #6 was edited by you", out)
        self.look(wait=300)
        self.watch("j", "off")
        self.look(times=2)
        self.assertEqual((self.gh_calls(), self.rows()[0][0], self.watch()), ([], "done", "no job is watched\n"))
        self.on()
        self.assertEqual([state for state, _, _ in self.rows()], ["done", "pending"])

    def test_off_holds_against_a_look_that_runs(self):
        self.on()
        self.issue(4)
        self.look()
        self.issue(5)
        self.issue(6, at=61)
        real, asked = issues.closers, []

        def off_meanwhile(*args):
            asked.append(args[2])
            self.watch("j", "off")
            return real(*args)

        with mock.patch.object(issues, "closers", off_meanwhile):
            self.look()
        self.assertEqual((asked, self.taken(), self.watched(), self.rows()[0][0]), ([5], [4], [], "done"))
        self.assertEqual(issue_claim.holder(self.repo, 5), "")
        self.assertEqual(self.sql("SELECT state FROM loops"), [("queued",)])
        self.on()

        def fails(*args):
            if self.rows()[-1][1] == 5:
                self.watch("j", "off")
            raise core.Failed("no answer")

        with mock.patch.object(issues, "mine", fails):
            for wait in (601, 60, 120, 240, 480, 3600):
                self.look(wait)
        self.assertEqual((self.watched(), [state for state, _, _ in self.rows()], self.told()), ([], ["done", "done"], []))
        self.assertEqual(self.sql("SELECT state FROM loops"), [("queued",)])

    def test_what_keeps_a_look_from_github(self):
        self.on()
        self.issue(5)
        flag = os.path.join(self.state_dir, "loops", "drain")

        def drain(on):
            os.makedirs(os.path.dirname(flag), exist_ok=True)
            open(flag, "w").close() if on else os.remove(flag)

        def budget(value):
            self.sql("UPDATE config SET value=? WHERE key='budget.daily_usd'", value)

        def spent(on):
            self.sql("DELETE FROM spend")
            self.sql("INSERT INTO spend VALUES(?, ?, 0)", listing.spend_day(store.loop_clock()), 51 if on else 1)

        cases = ((drain, True, False, 0, "drained"), (spent, True, False, 0, "budget of the day"),
                 (budget, "unset", "50", 1, "budget.daily_usd is not set"),
                 (lambda x: self.sql("UPDATE jobs SET landing=?", x), "local", "pr", 1, "lands with local"))
        for change, bad, good, tells, word in cases:
            with self.subTest(word=word):
                before = len(self.told())
                change(bad)
                self.look(times=4)
                self.assertEqual((self.gh_calls(), self.taken(), self.watched()), ([], [], ["j"]))
                self.assertEqual(len(self.told()) - before, tells)
                self.assertIn(word, self.watch())
                change(good)
        self.look()
        self.assertEqual(self.taken(), [5])
        self.gh_calls()
        self.sql("UPDATE jobs SET state='done'")
        self.look(times=3)
        self.assertEqual((self.gh_calls(), self.watched(), len(self.told())), ([], [], 3))
        self.assertIn("watching has ended, because the job is done", self.told()[-1])

    def test_which_issues_are_taken_and_in_which_order(self):
        for n, at, labels, author in ((1, -9, [], "me"), (2, -8, ["ork-found"], "me"), (3, -7, ["ork", "ork-found"], "me"), (4, -6, ["ork"], "you"),
                                      (5, 40, ["ork"], "me"), (6, 20, ["bug"], "me"), (7, 30, ["ork-found"], "me"),
                                      (8, 10, ["ork-found", "ork"], "me"), (9, 15, [], "you"), (10, -20, ["ork"], "me")):
            self.issue(n, at=at, labels=labels, author=author)
        self.on()
        for want in ([10, 3], [10, 3, 8, 6], [10, 3, 8, 6, 5], [10, 3, 8, 6, 5]):
            self.look()
            self.assertEqual(self.taken(), want)
            self.loops("cancelled")
        self.assertEqual(self.told(), [])

    def test_the_list_is_whole(self):
        self.on()
        for n in range(1, 41):
            self.issues[str(n)] = {"title": "t", "body": "b", "state": "OPEN", "created": store.loop_ts(T + n), "labels": ["ork-found"] * (n != 1)}
        self.issue(1)
        self.look()
        self.assertEqual(self.taken(), [1])
        self.issues["40"]["labels"] = []
        self.issue(40)
        with mock.patch.object(issues, "MOST", 40):
            self.look()
        self.assertEqual((self.taken(), self.rows()), ([1], [("pending", 1, 60)]))
        self.assertIn("the oldest may be missing", self.watch())
        self.look()
        self.assertEqual(self.taken(), [1, 40])

    def test_no_issue_is_taken_twice(self):
        self.on()
        self.issue(5)
        self.look()
        self.assertEqual(self.run_ork("loop", "cancel", "L1")[0], 0)
        self.look()
        self.issue(5, body="other", updated=store.loop_ts(T + 5000))
        self.look()
        self.origin_is("https://github.com/o/new.git")
        self.look()
        self.watch("j", "off")
        self.issue(5, labels=["ork"])
        self.on()
        self.look()
        self.assertEqual(self.taken(), [5])

    def test_a_rename_that_only_github_knows(self):
        self.job("k")
        self.job("m", origin="https://github.com/o/new.git")
        self.job("x", origin="https://github.com/o/other.git")
        for job, repo, n in (("k", "o/before", 5), ("m", "o/before", 6), ("x", "o/new", 7), ("x", "o/r", 8), ("x", "o/other", 9)):
            self.sql("INSERT INTO issue_runs VALUES(?, ?, ?, ?, 'x', 'x', 'now')", job, n, repo, n)
            self.sql("INSERT INTO loops(job, n, phase, state, config) VALUES(?, ?, 'green', 'cancelled', '{}')", job, n)
        self.on()
        for n in range(5, 10):
            self.issue(n, url=f"https://github.com/o/new/issues/{n}")
        self.look(times=2)
        self.assertEqual([r for r in self.sql("SELECT number FROM issue_runs WHERE job='j'")], [(9,)])
        self.sql("UPDATE loops SET state='running' WHERE n=6")
        self.issue(10)
        self.gh_calls()
        self.look()
        self.assertEqual(self.gh_calls(), [])

    def test_a_start_prints_nothing_on_stdout(self):
        self.on()
        self.issue(5, comments=[{"author": "you", "body": "x"}])
        self.assertEqual(self.look(), "")
        self.assertEqual(self.sql("SELECT job, n, title, state FROM tasks WHERE n=2"), [("j", 2, "#5: t5", "queued")])
        self.assertEqual(self.sql("SELECT job, n, repo, number FROM issue_runs"), [("j", 2, "o/r", 5)])
        self.assertEqual((self.sql("SELECT id, state FROM loops"), self.sql("SELECT job, n FROM loop_queue")), ([(1, "queued")], [("j", 2)]))
        self.assertEqual(issue_claim.holder(self.repo, 5), issue_claim.own(self.repo))

    def test_two_places(self):
        self.on()
        self.issue(2, at=-60)
        self.assertEqual(self.run_ork("issue", "2", "--job", "j")[0], 0)
        for n in (3, 4, 5, 6, 7):
            self.issue(n, at=n)
        self.look(times=2)
        self.assertEqual(self.taken(), [2, 3])
        self.gh_calls()
        for states in (("running", "waiting:merge"), ("parked", "running"), ("paused", "queued")):
            self.loops(states[0], "lost-twice", "id=1")
            self.loops(states[1], None, "id=2")
            self.look(times=8)
        self.assertEqual((self.gh_calls(), self.taken(), self.told()), ([], [2, 3], []))
        self.loops("done", None, "id=2")
        self.look()
        self.assertEqual(self.taken(), [2, 3, 4])
        self.loops("parked", "question", "id=1")
        self.loops("parked", "not-for-a-loop", "id=3")
        self.look()
        self.assertEqual(self.taken(), [2, 3, 4, 5, 6])
        self.gh_calls()
        self.loops("done", None, "id>3")
        for state in ("running", "paused"):
            self.loops(state, "question", "id IN (1, 3)")
            self.look()
        self.assertEqual((self.gh_calls(), len(self.taken())), ([], 5))

    def test_parked_runs_that_fill_the_places(self):
        self.on()
        for n in (3, 4, 5):
            self.issue(n, at=n)
        self.look()
        self.loops("parked", "failed-twice", "id=1")
        self.look(times=8)
        self.assertEqual(self.told(), [])
        self.loops("parked", "max-rounds", "id=2")
        self.gh_calls()
        self.look(times=6)
        self.assertEqual(self.told(), [])
        self.look(times=15)
        [text] = self.told()
        for part in ("L1", "failed-twice", "L2", "max-rounds", "ork loop resume", "ork loop cancel"):
            self.assertIn(part, text)
        self.loops("paused", None, "id=2")
        self.look(times=15)
        self.assertEqual((len(self.told()), self.gh_calls()), (1, [["issue", "list"]]))
        self.loops("cancelled", None, "id=2")
        self.look()
        self.assertEqual(self.taken(), [3, 4, 5])

    def test_twenty_unclear_issues_in_one_day(self):
        self.on()
        for n in range(1, 21):
            self.issue(n, at=n)

        def day(usd):
            for _ in range(11):
                self.look()
                new = self.sql("SELECT COUNT(*) FROM loops WHERE state='queued'")[0][0]
                self.loops("parked", "question")
                self.sql("INSERT INTO spend VALUES(?, ?, 0) ON CONFLICT(day) DO UPDATE SET usd=usd+excluded.usd",
                         listing.spend_day(store.loop_clock()), usd * new)
        self.sql("UPDATE config SET value='20.5' WHERE key='budget.daily_usd'")
        self.set_clock(T + 1000)
        today = listing.spend_day(store.loop_clock())
        day(7)
        self.assertEqual(self.taken(), [1, 2, 3, 4])
        self.gh_calls()
        while listing.spend_day(store.loop_clock() + 3600) == today:
            self.look(wait=3600)
        self.assertEqual((self.gh_calls(), len(self.taken())), ([], 4))
        self.look(wait=3600)
        self.assertEqual(self.taken(), [1, 2, 3, 4, 5, 6])
        day(1)
        self.assertEqual((self.taken(), self.told()), (list(range(1, 21)), []))

    def test_refused_issues(self):
        self.on()
        self.sql("INSERT INTO tasks(job, n, title, role, model, after, accept, state, uses) VALUES('j',2,'#4: x','implement','sonnet','','true','queued','')")
        self.issue(3, at=1, edits=["you"])
        self.issue(4, at=2)
        self.issue(5, at=3)
        self.look()
        self.assertEqual(self.taken(), [5])
        [text] = self.told()
        self.assertIn("#3: issue #3 was edited by you", text)
        self.assertIn("#4: issue #4 is taken by j T2", text)
        self.gh_calls()
        self.look(times=15)
        self.assertEqual((self.gh_calls(), len(self.told())), ([LIST] * 15, 1))
        self.issue(3, edits=[], updated=store.loop_ts(T + 9999))
        self.look()
        self.assertEqual(self.taken(), [5, 3])
        self.loops("done")
        self.look(wait=DAY)
        self.assertEqual((self.taken(), len(self.told())), ([5, 3], 1))
        self.sql("UPDATE tasks SET state='cancelled' WHERE n=2")
        self.look(times=3)
        self.assertEqual(self.taken(), [5, 3])
        self.look(wait=DAY)
        self.assertEqual(self.taken(), [5, 3, 4])

    def test_a_look_tries_five_issues(self):
        self.on()
        for n in range(1, 8):
            self.issue(n, at=n, edits=["you"])
        self.gh_calls()
        self.look()
        self.assertEqual((self.asked(), len(self.told())), (5, 1))
        self.look()
        self.assertEqual((self.asked(), len(self.told())), (2, 2))
        self.look()
        self.assertEqual(self.asked(), 0)

    def test_an_issue_that_cannot_be_read(self):
        self.on()
        self.issue(3, at=1, comments=["x"] * 5, comments_total=200)
        self.issue(4, at=2)
        self.look()
        self.assertEqual((self.taken(), self.told()), ([4], []))
        self.loops("done")
        self.issue(5, at=3)
        order, real = [], issues.read
        with mock.patch.object(issues, "read", lambda *a: order.append(a[2]) or real(*a)):
            self.look()
        self.assertEqual((order, self.taken()), ([5, 3], [4, 5]))
        self.gh_calls()
        self.look(times=3)
        self.assertEqual((self.asked(), self.told()), (3, []))
        self.look()
        self.assertEqual(self.asked(), 1)
        [text] = self.told()
        self.assertIn("#3: ", text)
        self.assertIn("comments is too long", text)
        self.look(times=8)
        self.assertEqual((self.gh_calls(), len(self.told())), ([LIST] * 8, 1))
        self.look(wait=DAY)
        self.assertEqual((self.asked(), len(self.told())), (1, 1))
        self.issue(3, comments_total=5, updated=store.loop_ts(T + 9999))
        self.look()
        self.assertEqual(self.taken(), [4, 5, 3])

    def test_the_claim_of_another_ork(self):
        head = harness.run("git", "-C", self.repo, "rev-parse", "HEAD").strip()
        ref = ("git", "--git-dir", self.origin, "update-ref")
        harness.run(*ref, "refs/ork/issues/3", head)
        self.on()
        self.issue(3, at=1, labels=["ork"])
        self.issue(4, at=2)
        self.look()
        self.assertEqual((self.taken(), self.told()), ([4], []))
        self.assertIn("not taken: #3: issue #3 is taken by another ork", self.watch())
        harness.run(*ref, "-d", "refs/ork/issues/3")
        self.look()
        self.issue(3, body="new", updated=store.loop_ts(T + 9999))
        self.look()
        self.look(wait=DAY + 1)
        self.watch("j", "off")
        self.on()
        self.look()
        self.assertEqual((self.taken(), self.told()), ([4], []))

    def test_a_refusal_of_the_job_ends_the_look(self):
        self.on()
        self.issue(2, at=1, edits=["you"])
        for n in (3, 4, 5):
            self.issue(n, at=n)
        self.sql("UPDATE jobs SET suite=''")
        self.gh_calls()
        self.look()
        self.assertEqual((self.asked(), self.taken()), (2, []))
        self.look(times=3)
        self.assertEqual(self.asked(), 3)
        told = self.told()
        self.assertEqual(sorted(("#2: issue #2 was edited" in t, "the job no SUITE" in t) for t in told), [(False, True), (True, False)])
        self.issue(3, state="CLOSED")
        self.look(times=2)
        self.assertEqual(self.told(), told)
        self.sql("UPDATE jobs SET suite='true'")
        self.look()
        self.assertEqual((self.taken(), self.told()), ([4, 5], told))

    def test_a_week_without_github(self):
        self.on()
        self.broken("issue-list")
        waits = []
        for _ in range(5):
            [(_, _, wait)] = self.rows()
            waits.append(wait)
            self.look(wait=max(0, wait))
        self.assertEqual(waits, [0, 60, 120, 240, 480])
        self.look(wait=3600, times=22)
        self.assertEqual(self.told(), [])
        self.assertIn("failed: Failed: the open issues of o/r: GitHub did not answer: oops", self.watch())
        self.look(wait=3600, times=6 * 24)
        self.assertLess(len(self.gh_calls()), 200)
        self.assertEqual((len(self.told()), self.rows()), (1, [("pending", 4, 3600)]))
        self.assertIn("ork tries again every hour", self.told()[0])
        self.broken("issue-list", on=False)
        self.issue(5)
        self.look(wait=3600)
        self.assertEqual(self.taken(), [5])
        for _ in range(12):
            self.look()
            self.assertEqual(self.rows(), [("pending", 0, 600)])
        self.broken("issue-list")
        self.look(wait=3600, times=20)
        self.assertEqual(len(self.told()), 1)
        self.look(wait=3600, times=10)
        self.assertEqual(len(self.told()), 2)

    def test_a_kill_between_the_claim_and_the_task(self):
        self.on()
        self.issue(5)
        with mock.patch.object(issue, "_write_rows", side_effect=Killed), mock.patch.object(issue, "_give_back"), \
                self.assertRaises(Killed):
            self.look()
        self.assertEqual((issue_claim.holder(self.repo, 5), self.taken()), (issue_claim.own(self.repo), []))
        self.look()
        self.assertEqual((self.taken(), self.told()), ([5], []))

    def test_one_real_tick(self):
        self.on()
        self.issue(5)
        self.posts_of_one_tick()
        self.assertEqual((self.taken(), self.rows()[0][:2]), ([5], ("pending", 0)))

    def posts_of_one_tick(self):
        self.tick()
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE loop IS NULL")
        self.wait_rc(0, seq)


if __name__ == "__main__":
    unittest.main()
