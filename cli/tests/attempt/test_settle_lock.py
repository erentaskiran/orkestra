#!/usr/bin/env python3
"""Tests for cli/orkloop/attempt/settle.py and the merge it leads to: GitHub, Gitea and the remote are asked without the
state lock, and what decided is compared again under it.
Run: python3 -I cli/tests/attempt/test_settle_lock.py -v"""
import contextlib
import fcntl
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.attempt import gate, settle, states
from orkloop.forge import gitea, issues, pull
from orkloop.loop import store
from orkloop.state import core, schema
from orkloop.step import land, trial

COLD_STARTS = 1, "ork reconcile has to run on as a process while the test sends other commands beside it"


CHECK = {"name": "CI", "state": "SUCCESS", "bucket": "pass", "link": harness._link(77, 1)}
PENDING = {**CHECK, "state": "IN_PROGRESS", "bucket": "pending"}
TITLE, BODY = "Connection refused", "Keep the last line."
MERGE, VIEW = "pr merge", "pr view"
LOOK = [VIEW, "pr checks", "issue view", "upload-pack", "upload-pack", VIEW]
WATCHER = """#!{python}
import fcntl, os, sys, time
d, name, real = {d!r}, {name!r}, {real!r}
what = name or " ".join(sys.argv[1:3])
log, block = os.path.join(d, "asked.log"), os.path.join(d, "block")
said = open(log).read().splitlines() if os.path.exists(log) else []
expected = what == "pr merge" or what == "pr view" and said[-1:] == ["held pr merge"]
end = time.monotonic() + (0 if expected else 3)
with open(os.path.join({state!r}, "ork.lock"), "a") as f:
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = "free"
            break
        except BlockingIOError:
            held = "held"
            if time.monotonic() >= end:
                break
            time.sleep(0.02)
with open(log, "a") as f:
    f.write(held + " " + what + chr(10))
while os.path.exists(block) and open(block).read() == what:
    open(os.path.join(d, "blocked"), "w").write(what)
    time.sleep(0.02)
os.execvp(real[0], real + sys.argv[1:])
"""


def is_free(state):
    with open(os.path.join(state, "ork.lock"), "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


def writable(state):
    """Whether another connection can write to ork.db at once."""
    with contextlib.closing(sqlite3.connect(os.path.join(state, "ork.db"), timeout=0)) as c:
        try:
            c.execute("BEGIN IMMEDIATE")
            c.rollback()
        except sqlite3.OperationalError:
            return False
    return True


class Watch:
    """Every gh call and every git transport to origin notes in asked.log whether the state lock is held. A call waits up
    to 3 s for it, because a runner tick that has nothing to do with the call may hold it for a moment."""

    def watch(self):
        """Watch from now on; an earlier log and an earlier watcher end."""
        real = os.path.join(self.d, "gh-real")
        if not os.path.exists(real):
            os.symlink(os.path.join(harness.HERE, "fake_gh.py"), real)
        os.remove(os.path.join(self.d, "gh"))
        self.script("gh", "", [sys.executable, real])
        for verb in ("upload-pack", "receive-pack"):
            harness.run("git", "-C", self.repo, "config", f"remote.origin.{verb.replace('-', '')}",
                        self.script(verb, verb, ["git", verb]))

    def script(self, file, name, real):
        path = os.path.join(self.d, file)
        with open(path, "w") as f:
            f.write(WATCHER.format(python=sys.executable, d=self.d, name=name, real=real, state=self.env["ORK_STATE"]))
        os.chmod(path, 0o755)
        return path

    def asked(self, clear=True):
        """[(held or free, call)] since the last time."""
        path = os.path.join(self.d, "asked.log")
        rows = [tuple(line.split(" ", 1)) for line in harness.read_file(path).splitlines()]
        if clear and rows:
            os.remove(path)
        return rows

    def assert_only_the_merge(self, rows):
        """Only gh pr merge and the one reading after it came under the lock, and the questions before keep their order."""
        at = [what for _, what in rows].index(MERGE)
        self.assertEqual(rows[at:at + 2], [("held", MERGE), ("held", VIEW)])
        self.assertEqual([what for held, what in rows[:at] if held == "held"], [])
        return [what for _, what in rows[:at]], rows[at + 2:]

    def from_issue(self, n=1):
        path = os.path.join(self.d, "gh.json")
        state = json.loads(harness.read_file(path) or '{"n": 0, "prs": {}}')
        with open(path, "w") as f:
            json.dump({**state, "issues": {"7": {"title": TITLE, "body": BODY, "state": "OPEN"}}}, f)
        self.write("INSERT INTO issue_runs VALUES('j', ?, 'o/r', 7, ?, ?, 'now')", n, BODY, issues.digest(TITLE, BODY))

    def write(self, query, *args):
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c, c:
            return c.execute(query, args).fetchall()

    def forge(self):
        return json.loads(harness.read_file(os.path.join(self.d, "gh.json")))

    def pr(self, **change):
        state = self.forge()
        state["prs"]["1"].update(change)
        with open(os.path.join(self.d, "gh.json"), "w") as f:
            json.dump(state, f)

    def move_base(self):
        git = ["git", "-C", self.origin, "-c", "user.name=o", "-c", "user.email=o@x"]
        new = harness.run(*git, "commit-tree", "main^{tree}", "-p", "main", "-m", "other")
        harness.run(*git, "update-ref", "refs/heads/main", new)


class AskedWithoutTheLock(Watch, harness.Land):
    def test_the_watcher_names_a_call_under_the_lock(self):
        self.gh(n=1, prs={"1": {"base": "main", "head": "main", "state": "OPEN"}})
        self.watch()
        with open(os.path.join(self.state_dir, "ork.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.sh(self.env["ORK_GH"], "pr", "checks", "1")
            harness.run("git", "-C", self.repo, "ls-remote", "origin")
        self.assertEqual(self.asked(), [("held", "pr checks"), ("held", "upload-pack")])
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main:refs/heads/x")
        self.assertEqual(self.asked(), [("free", "receive-pack")])

    def test_by_hand(self):
        """ork land up to a merge that GitHub refuses, then ork reconcile up to the merge; its cleaning comes after that."""
        self.gh(checks=[CHECK], refuse="no")
        aid = self.approved()[0]
        self.orks(["loop", "cancel", "L1"], ["verify", aid], ["review", aid, "--dangerously-skip-review", "--reason", "by hand"])
        self.from_issue()
        self.watch()
        self.assertIn("PR #1 not merged; ork reconcile asks again:\nno", self.ork("land", aid, code=1))
        before, after = self.assert_only_the_merge(self.asked())
        self.assertEqual((before, after), ([*["upload-pack"] * 3, "receive-pack", "pr create", VIEW, "pr checks", *LOOK], []))
        self.gh(refuse="")
        self.assertIn(f"MERGED {aid} as PR #1", self.ork("reconcile", "j"))
        self.assertEqual(self.assert_only_the_merge(self.asked())[0], [VIEW, VIEW, "pr checks", "upload-pack", "upload-pack", *LOOK])

    def settling(self, landing, answer, during=lambda: None, before=lambda: None):
        """settle_pr of PR #1, which the forge calls answer. during() comes while the forge is asked, before() right before the
        state lock is taken: (what settle_pr returned, whether the lock was free and ork.db writable while the forge was
        asked, whether the lock was held at each move)."""
        self.sql("UPDATE jobs SET landing=?", landing)
        merged, forge, moves, real, locked = answer == "MERGED", [], [], states.move, core.locked

        def ask(reply):
            forge.append((is_free(self.state_dir), writable(self.state_dir)))
            during()
            return reply

        def move(*args):
            moves.append(is_free(self.state_dir))
            return real(*args)

        def lock(key="state"):
            before()
            return locked(key)
        github = {"state": answer, "headRefOid": harness.HEAD, "baseRefName": "main", "mergeCommit": {"oid": "c0ffee"}}
        other = {"merged": merged, "state": "open" if answer == "OPEN" else "closed", "head": {"sha": harness.HEAD},
                 "base": {"ref": "main"}, "merge_commit_sha": "c0ffee"}
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c, \
                mock.patch.object(core, "STATE", self.state_dir), mock.patch.object(core, "locked", lock), \
                mock.patch.object(states, "move", move), mock.patch.object(gitea, "Gitea") as api, \
                mock.patch.object(pull, "gh", lambda *args, **kw: ask((0, json.dumps(github)))):
            api.return_value.call = lambda *args: ask((200, other))
            c.row_factory = sqlite3.Row
            got = settle.settle_pr(c, core.get_job(c, "j"), core.get_attempt(c, self.aid))
            self.assertTrue(is_free(self.state_dir) and writable(self.state_dir))
        return got, forge, moves

    def test_the_answer_counts_only_for_what_was_asked(self):
        self.aid = self.approved()[0]
        self.rows = lambda: (self.sql("SELECT state, head, pr FROM attempts"), self.sql("SELECT COUNT(*) FROM events"))
        for landing in ("pr", "gitea"):
            for answer, want in (("MERGED", "merged"), ("CLOSED", "kept"), ("OPEN", "pr_open")):
                with self.subTest(landing=landing, answer=answer):
                    self.sql("UPDATE attempts SET state='pr_open', pr=1, head=?", harness.HEAD)
                    self.assertEqual(self.settling(landing, answer),
                                     (want, [(True, True)], [] if answer == "OPEN" else [False]))
                    self.assertEqual(self.sql("SELECT state FROM attempts"), [(want,)])
            for name, change, now in (("state", "attempts SET state='verified'", "verified"),
                                      ("head", f"attempts SET head='{harness.OTHER_HEAD}'", "pr_open"),
                                      ("pr", "attempts SET pr=2", "pr_open"), ("base", "jobs SET base='dev'", "pr_open"),
                                      ("landing", "jobs SET landing='local'", "pr_open")):
                for answer in ("MERGED", "CLOSED", "OPEN"):
                    for moment in ("during", "before"):
                        with self.subTest(landing=landing, change=name, answer=answer, moment=moment):
                            self.sql("UPDATE attempts SET state='pr_open', pr=1, head=?", harness.HEAD)
                            self.sql("UPDATE jobs SET base='main'")
                            left = []

                            def moved():
                                self.sql(f"UPDATE {change}")
                                left[:] = self.rows()
                            got, _, moves = self.settling(landing, answer, **{moment: moved})
                            self.assertEqual((got, moves, list(self.rows())), (now, [], left))

    def test_a_loop_from_a_pending_check_to_landed(self):
        self.gh(checks=[PENDING])
        self.approved()
        self.from_issue()
        self.watch()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertIn("pr create", [what for _, what in self.asked(clear=False)])
        self.gh(checks=[CHECK])
        self.move_base()
        self.advance(70)
        self.drive(8)
        self.until(lambda: self.events("landed"), "the loop landed")
        self.assertEqual([u[2] for u in self.units() if u[1] == "step"][-3:], ["land", "trial", "land"])
        before, after = self.assert_only_the_merge(self.asked())
        self.assertEqual(before[-11:], [VIEW, "upload-pack", VIEW, "pr checks", "upload-pack", *LOOK])
        self.assertEqual([row for row in after if row[0] == "held"], [])

    def test_the_commands_go_through_while_gh_is_silent(self):
        self.gh(checks=[PENDING])
        self.approved()
        self.from_issue()
        self.drive()
        self.gh(checks=[CHECK])
        self.watch()
        hand = "loop", "pause", "L1"
        self.silent(VIEW)
        p = self.spawn(sys.executable, harness.ORK, "reconcile", "j")
        for question, then in ((VIEW, "pr checks"), ("pr checks", None)):
            self.quiet(question, ("loop", "say", "L1", "look"), *([hand] if then else []))
            self.silent(then)
            if not then:
                self.pr(checks=[PENDING])
        self.assertEqual(p.wait(harness.WAIT), 0)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.pr(checks=[CHECK])
        self.silent(VIEW)
        self.ork("loop", "resume", "L1")
        self.advance(70)
        self.tick(post=False)
        for question, then in ((VIEW, "pr checks"), ("pr checks", "issue view"), ("issue view", "")):
            self.quiet(question, ("loop", "say", "L1", "look"), *([] if then else [hand, ("loop", "cancel", "L1")]))
            self.silent(then)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("kept",)])
        self.assertEqual(self.forge()["prs"]["1"]["state"], "OPEN")

    def silent(self, question):
        """gh does not answer this question from now on, and answers the one before."""
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(self.d, "blocked"))
        path = os.path.join(self.d, "block")
        harness.fakelib.write_text(path, question or "")

    def quiet(self, question, *commands):
        """Each command and a runner tick end well before gh answers the question."""
        blocked = os.path.join(self.d, "blocked")
        self.until(lambda: harness.read_file(blocked) == question, f"gh is silent at {question}")
        for command in commands:
            self.ork(*command)
        said = self.tick(post=False)
        self.assertNotIn("busy", said)
        self.assertEqual(harness.read_file(os.path.join(self.d, "block")), question)


class AskedWithoutTheLockGitea(Watch, harness.GiteaBase):
    def test_the_reading_after_the_merge_and_of_reconcile(self):
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.watch()
        state, held = self.env["ORK_STATE"], []
        self.gitea.hook = lambda method, path: held.append((method, is_free(state), writable(state))) and None
        self.assertIn(f"MERGED {aid} as PR #1", self.ork("land", aid))
        self.write("UPDATE attempts SET state='pr_open'")
        self.assertIn("pr_open -> merged", self.ork("reconcile", "j"))
        self.assertEqual({row[1:] for row in held}, {(True, True)})
        self.assertIn("free receive-pack", [" ".join(row) for row in self.asked()])


class LastMoment(Watch, harness.Land):
    """The merge of a land step whose PR is open and green, in process: change() comes right before the state lock is taken
    for the merge, and after() right after it is given back. trace holds what happened, in order."""

    def setUp(self):
        super().setUp()
        self.aid, _, self.head = self.approved()
        self.row = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        self.row.row_factory = sqlite3.Row
        self.addCleanup(self.row.close)
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        base = harness.run("git", "-C", self.origin, "rev-parse", "main")
        self.sql("UPDATE loops SET merge_probe=?", trial._probe(self.head, base, self.ctx()["cfg"]))
        harness.run("git", "-C", self.repo, "push", "-q", "origin", f"{self.head}:refs/heads/{branch}")
        self.gh(n=1, prs={"1": {"base": "main", "head": branch, "state": "OPEN", "title": "t", "body": "", "checks": [CHECK]}})
        self.sql("UPDATE attempts SET pr=1, state='pr_open'")
        self.sql("INSERT INTO events(job, ref, kind, detail) VALUES('j', ?, 'merge-asked', '--merge')", self.aid)
        self.clock = [100.0]

    def ctx(self):
        loop = self.row.execute("SELECT * FROM loops").fetchone()
        return {"loop": loop, "cfg": store.loop_cfg(self.row, loop),
                "unit": self.row.execute("SELECT * FROM loop_units ORDER BY id DESC").fetchone()}

    def step(self):
        """What a land step says: its verdict as text, or the error."""
        try:
            return json.dumps(land._land(self.row, self.ctx()))
        except (core.Failed, core.Refused) as e:
            return f"{type(e).__name__}: {e}"

    def hand(self, *command):
        return f"exit {cli.main(list(command))}"

    def go(self, way, change=lambda: None, after=lambda: None, merge=None):
        """way() with change and after around the lock of the merge; merge(answer) replaces what gh pr merge answered."""
        self.trace, armed, merging = [], [], []
        look, locked, gh, popen = gate.last_look, core.locked, pull.gh, subprocess.Popen

        def last_look(*args, **kw):
            why = look(*args, **kw)
            armed[:] = [] if why else [True]
            return why

        @contextlib.contextmanager
        def spy(key="state"):
            mine = key == "state" and bool(armed)
            if mine:
                armed.clear()
                change()
            try:
                with locked(key):
                    if mine:
                        merging.append(True)
                        self.trace.append("lock")
                    yield
            finally:
                if mine:
                    merging.clear()
                    self.trace.append("free")
                    self.seen = self.sql("SELECT state FROM attempts WHERE id=?", self.aid)[0][0]
                    after()

        def ask(*args, **kw):
            what = " ".join(args[:2])
            if merging:
                self.trace.append(f"{what}, {'free' if is_free(self.env['ORK_STATE']) else 'held'}")
            got = gh(*args, **kw)
            return merge(got) if merge and what == MERGE else got

        def ran(cmd, *args, **kw):
            if merging and self.trace[-1] == "lock":
                self.trace.append(f"ran {cmd}")
            return popen(cmd, *args, **kw)
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.multiple(core, STATE=self.env["ORK_STATE"], GH=self.env["ORK_GH"],
                                    WT_ROOT=self.env["ORK_WORKTREES"], locked=spy), \
                mock.patch.object(gate, "last_look", last_look), mock.patch.object(pull, "gh", ask), \
                mock.patch.object(subprocess, "Popen", ran), \
                mock.patch.object(pull, "time", SimpleNamespace(monotonic=lambda: self.clock[0])), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            said = way()
        return f"{said} {out.getvalue()}"

    @contextlib.contextmanager
    def kept(self):
        """ork.db and the pull request are after the block what they were before."""
        saved, text = sqlite3.connect(":memory:"), harness.read_file(os.path.join(self.d, "gh.json"))
        path = os.path.join(self.env["ORK_STATE"], "ork.db")
        with contextlib.closing(sqlite3.connect(path)) as c:
            c.backup(saved)
        try:
            yield
        finally:
            with contextlib.closing(sqlite3.connect(path)) as c:
                saved.backup(c)
            saved.close()
            harness.fakelib.write_text(os.path.join(self.d, "gh.json"), text)

    def stopped(self):
        """No merge was tried, and nothing ran under the lock."""
        self.assertEqual(self.trace, ["lock", "free"])
        self.assertEqual(self.forge()["prs"]["1"]["state"], "OPEN")

    def config(self, key, value):
        self.write("UPDATE loops SET config=json_set(config, ?, json(?))", f'$."{key}"', json.dumps({"value": value, "level": "resume"}))

    def blocked(self):
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            states.unapprove(c, self.aid, 1, "review u9")
            c.commit()

    def test_a_change_right_before_the_lock_stops_the_merge(self):
        def other(query):
            return lambda: self.sql(query)
        waits, target = '"event": "merge-pending"', "now lands with"
        refused = "Refused: j/T1.1 changed before the merge: "
        for name, change, said, then in (
                ("cancel", lambda: self.ork("loop", "cancel", "L1"), refused + "kept", "Refused: j/T1.1 is kept"),
                ("review block", self.blocked, refused + "verified", "Refused: j/T1.1 is verified"),
                ("another head", other("UPDATE attempts SET head=base_sha"), refused + "pr_open", ""),
                ("landing", other("UPDATE jobs SET landing='local'"), target, ""),
                ("base", lambda: self.ork("plan-set", "j", "--base", "dev"), target, ""),
                ("names", lambda: self.config("loop.ci.expect", "OTHER"), "loop.ci.expect", "OTHER (expected, not posted)"),
                ("suite", lambda: self.orks(["plan-set", "j", "--suite", "test -d ."],
                                            ["loop", "resume", "L1", "--take-job-suite"]), "SUITE", '"event": "trial-due"'),
                ("setup", lambda: self.config("job.setup", "true"), "SETUP", '"event": "trial-due"')):
            with self.subTest(name), self.kept():
                got = self.go(self.step, change)
                self.stopped()
                self.assertIn(said, got)
                if not said.startswith("Refused"):
                    self.assertIn(waits, got)
                    self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
                if then:
                    self.assertIn(then, self.go(self.step))
                    self.assertEqual(self.forge()["prs"]["1"]["state"], "OPEN")

    def test_by_hand_the_suite_of_the_job_counts(self):
        self.sql("UPDATE loops SET state='cancelled'")
        for state, command, code in (("pr_open", ("reconcile", "j"), 0), ("approved", ("land", self.aid), 1)):
            with self.subTest(command), self.kept():
                self.sql("UPDATE attempts SET state=?", state)
                got = self.go(lambda: self.hand(*command), lambda: self.sql("UPDATE jobs SET suite='test -d .'"))
                self.stopped()
                self.assertIn(f"exit {code} ", got)
                self.assertIn("PR #1 open, not merged: loop.ci.expect, SUITE or SETUP changed", got)
                self.assertNotIn("MERGED", got)

    def test_a_long_wait_for_the_lock(self):
        """Another loop holds the lock and moves the base meanwhile: GitHub would merge a tree that no trial tested."""
        def waited(seconds, base=False):
            def change():
                self.clock[0] += seconds
                if base:
                    self.move_base()
            return change
        with self.kept():
            self.assertIn("exit 0", got := self.go(lambda: self.hand("reconcile", "j"), waited(11)))
            self.assertIn("PR #1 open, not merged: ork waited 11 s", got)
            self.stopped()
        got = self.go(self.step, waited(10.5, base=True))
        self.assertIn('"event": "merge-pending"', got)
        self.stopped()
        self.assertIn('"event": "trial-due"', self.go(self.step))
        base = harness.run("git", "-C", self.origin, "rev-parse", "main")
        self.sql("UPDATE loops SET merge_probe=?", trial._probe(self.head, base, self.ctx()["cfg"]))
        self.assertIn('"event": "merged"', self.go(self.step, waited(10)))
        self.assertEqual(self.trace, ["lock", f"{MERGE}, held", f"{VIEW}, held", "free"])
        self.assertEqual(len(self.events("landed")), 1)

    def test_a_merge_that_is_not_confirmed(self):
        """A refused merge, and one that went into a queue while ork verify by hand fails right after the lock is free."""
        whole = ["lock", f"{MERGE}, held", f"{VIEW}, held", "free"]
        with self.kept():
            self.gh(refuse="no")
            kinds = []
            self.assertIn("merge refused", self.go(self.step, after=lambda: kinds.append(self.events("merge-refused"))))
            self.assertEqual((self.trace, kinds), (whole, [["no"]]))

        def failed():
            with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c:
                c.row_factory = sqlite3.Row
                states.unverify(c, self.aid, self.head)
                c.commit()
        self.gh(merge_queue="OPEN")
        for way in (self.step, lambda: self.hand("reconcile", "j")):
            with self.subTest(way=way), self.kept():
                got = self.go(way, after=failed)
                self.assertEqual((self.trace, self.seen), (whole, "pr_open"))
                self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
                self.assertIn(pull.QUEUED, got)
                self.assertNotIn('"event": "merged"', got)
                self.assertNotIn("MERGED", got)
                self.assertEqual(self.events("landed"), [])

    def test_a_cut_merge_that_github_did(self):
        cut = core.NO_ANSWER, "gh pr merge gave no answer in 60 s"
        got = self.go(self.step, after=lambda: self.ork("loop", "cancel", "L1"), merge=lambda _answer: cut)
        self.assertEqual(self.trace, ["lock", f"{MERGE}, held", f"{VIEW}, held", "free"])
        self.assertEqual(self.seen, "merged", "the result is committed before the lock is free")
        self.assertIn('"event": "merged"', got)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])

    def test_the_real_state_of_an_attempt_that_moved_while_its_pr_was_read(self):
        gh, change = pull.gh, [self.blocked]

        def moved(*args, **kw):
            if change:
                change.pop()()
            return gh(*args, **kw)
        with self.kept(), mock.patch.object(pull, "gh", moved):
            got = self.go(self.step)
            self.assertIn("Refused: j/T1.1 is verified now", got)
            self.assertNotIn(settle.CLOSED, got)
        self.pr(state="CLOSED")
        self.assertIn("Refused: PR #1 of j/T1.1 is closed without merge", self.go(self.step))

    def test_a_resumed_loop_makes_its_own_review(self):
        """ork reconcile while the parked loop owes the review of checks that passed on its rerun. The line and the event of
        the skipped review come only with a merge, also when the lock came late."""
        self.sql("UPDATE loops SET phase='review', state='parked'")
        self.sql("INSERT INTO events(job, ref, kind, detail) VALUES('j', 'L1', 'ci-rerun', ?)", f"{self.head} CI: runs 77 jobs 1")
        without = "PR #1: merging without the review"

        def late():
            self.clock[0] += 11

        def resumed():
            self.ork("loop", "resume", "L1")

        def resumed_late():
            late()
            resumed()
        for change, said in ((resumed, "PR #1 left to L1, which is "), (resumed_late, "PR #1 left to L1, which is "),
                             (late, "PR #1 open, not merged: ork waited 11 s"),
                             (lambda: self.config("job.suite", "test -d ."), "PR #1 open, not merged: loop.ci.expect, SUITE")):
            with self.subTest(said, change=change), self.kept():
                got = self.go(lambda: self.hand("reconcile", "j"), change)
                self.stopped()
                self.assertIn(said, got)
                self.assertNotIn("merging without the review", got)
                self.assertEqual(self.sql("SELECT 1 FROM events WHERE kind='review-skipped'"), [])
        got = self.go(lambda: self.hand("reconcile", "j"))
        self.assertEqual(self.trace, ["lock", f"{MERGE}, held", f"{VIEW}, held", "free"])
        self.assertEqual((got.count(without), got.count("MERGED j/T1.1 as PR #1")), (1, 1), got)
        self.assertEqual(self.sql("SELECT ref FROM events WHERE kind='review-skipped'"), [(self.aid,)])
        self.assertEqual(self.forge()["prs"]["1"]["state"], "MERGED")


class AfterTheLastAnswer(Watch):
    """A merge on Gitea in process: change() comes directly after gate.last_look returned None. asked holds the requests to
    Gitea after that."""

    def go(self, way, change=lambda: None):
        look, looks, out = gate.last_look, [], io.StringIO()

        def last_look(*args, **kw):
            why = look(*args, **kw)
            looks.append(why)
            change()
            self.gitea.requests.clear()
            return why
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(gate, "last_look", last_look), \
                mock.patch.multiple(core, STATE=self.env["ORK_STATE"], GH=self.env["ORK_GH"],
                                    WT_ROOT=self.env["ORK_WORKTREES"], GITEA_ENV=self.env["ORK_GITEA_ENV"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            said = way()
        self.assertEqual(looks, [None], f"{said} {out.getvalue()}")
        self.requests = [(method, path.rsplit("/", 1)[-1]) for method, path, *_ in self.gitea.requests]
        return f"{said} {out.getvalue()}"

    def assert_open(self, state="pr_open"):
        self.assertNotIn(("POST", "merge"), self.requests)
        self.assertFalse(self.gitea.prs[1]["merged"])
        self.assertEqual(self.write("SELECT state FROM attempts"), [(state,)])

    def assert_merged(self):
        self.assertEqual(self.requests[0], ("POST", "merge"))
        self.assertTrue(self.gitea.prs[1]["merged"])
        self.assertEqual(self.write("SELECT state FROM attempts"), [("merged",)])


class LastMomentGitea(AfterTheLastAnswer, harness.GiteaBase):
    def setUp(self):
        super().setUp()
        self.task(1)
        self.aid = self.through_review(1)["attempt"]

    def land(self):
        return f"exit {cli.main(['land', self.aid])}"

    def test_a_change_after_the_last_answer_stops_the_merge(self):
        """The first case opens the pull request, the others find it open."""
        changed = "loop.ci.expect, SUITE or SETUP changed"
        for before, option, value, back, said in (
                ("approved", "--suite", "test -d .", None, changed), ("pr_open", "--setup", "true", None, changed),
                ("pr_open", "--base", "dev", "main", "job j now lands with gitea into dev"),
                ("pr_open", "--loop", "loop.ci.expect=OTHER", None, changed)):
            with self.subTest(option):
                self.assertEqual(self.write("SELECT state FROM attempts"), [(before,)])
                got = self.go(self.land, lambda: self.ork("plan-set", "j", option, value))
                self.assertIn("exit 1 ", got)
                self.assertIn(f"PR #1 not merged: {said}", got)
                self.assertIn(f"run ork land {self.aid}", got)
                self.assertNotIn("ork reconcile", got)
                self.assert_open()
                self.assertEqual(self.requests, [])
                [(kind, why)] = self.write("SELECT kind, detail FROM events WHERE ref=? ORDER BY rowid DESC LIMIT 1", self.aid)
                self.assertEqual(kind, "merge-waiting")
                self.assertIn(f"PR #1 not merged: {why}", got)
                if back:
                    self.ork("plan-set", "j", option, back)

    def test_an_attempt_that_is_not_approved_any_more(self):
        got = self.go(self.land, lambda: self.ork("attempt-set", self.aid, "--state", "failed"))
        self.assertIn("exit 3 ", got)
        self.assertIn(f"{self.aid} changed before the merge: failed", got)
        self.assert_open("failed")

    def test_without_a_change(self):
        got = self.go(self.land)
        self.assertIn("exit 0 ", got)
        self.assertIn(f"MERGED {self.aid} as PR #1", got)
        self.assert_merged()


class LastMomentGiteaLoop(AfterTheLastAnswer, harness.GiteaLand):
    def step(self):
        """The verdict of a land step after a trial that passed with the settings of the loop."""
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            loop = c.execute("SELECT * FROM loops").fetchone()
            cfg = store.loop_cfg(c, loop)
            base = harness.run("git", "-C", self.origin, "rev-parse", "main")
            c.execute("UPDATE loops SET merge_probe=?", (trial._probe(self.head, base, cfg),))
            c.commit()
            unit = c.execute("SELECT * FROM loop_units ORDER BY id DESC").fetchone()
            return json.dumps(land._land(c, {"loop": loop, "cfg": cfg, "unit": unit}))

    def test_the_suite_of_the_loop_counts(self):
        """A stop that opens the pull request, one that finds it open, then a merge although the job has another SUITE."""
        self.head = self.approved()[2]
        self.gitea.statuses[self.head] = [{"context": "CI", "status": "success"}]
        for state, suite in (("approved", "test -d ."), ("pr_open", "test -e .")):
            with self.subTest(state):
                self.assertEqual(self.sql("SELECT state FROM attempts"), [(state,)])
                got = self.go(self.step, lambda: self.sql(
                    "UPDATE loops SET config=json_set(config, '$.\"job.suite\"', json(?))",
                    json.dumps({"value": suite, "level": "resume"})))
                self.assertIn('"event": "merge-pending"', got)
                self.assertIn("SUITE or SETUP changed", got)
                self.assert_open()
        got = self.go(self.step, lambda: self.ork("plan-set", "j", "--suite", "test -d src"))
        self.assertIn('"event": "merged"', got)
        self.assert_merged()


if __name__ == "__main__":
    unittest.main()
