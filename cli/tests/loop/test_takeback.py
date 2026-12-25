#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/takeback.py.
Run: python3 -I cli/tests/loop/test_takeback.py -v"""
import contextlib
import fcntl
import json
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import create, states
from orkloop.forge import issues, pull
from orkloop.loop import post, takeback
from orkloop.state import core, schema


AID, HEAD, OTHER = "j/T1.1", "a" * 40, "b" * 40
QUEUED = "merge-waiting", pull.QUEUED
AUTO, CALLED = ("auto-merge", "pr #1"), ("merge-called", f"PR #1 at {HEAD}")
LEFT = (AUTO, QUEUED, CALLED)
LOST = [("verified", "approval taken back")]
PENDING = [{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}]


class Queue(harness.Land):
    def path(self, name):
        return os.path.join(self.d, name)

    def pr(self, **change):
        prs = self.prs()
        prs["1"].update(change)
        self.gh(prs=prs)

    def waits(self):
        """(whether PR #1 has a queue entry, an auto-merge) in the double."""
        pr = self.prs()["1"]
        return bool(pr.get("queued")), bool(pr.get("auto"))

    def calls_of_gh(self):
        """The calls of gh since the last time, from the first time on."""
        found = [json.loads(line) for line in harness.read_file(self.path("gh-calls")).splitlines()]
        open(self.path("gh-calls"), "w").close()
        return found

    def rows(self):
        return [state for (state,) in self.sql("SELECT state FROM outbox WHERE kind='takeback' ORDER BY id")]

    def done(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='merge-taken-back'")

    def told(self):
        return [text for text in self.notifies() if "PR #1" in text]

    @contextlib.contextmanager
    def inside(self):
        """ork.db and the double of gh for calls in this process."""
        with mock.patch.object(core, "STATE", self.state_dir), mock.patch.object(core, "GH", self.env["ORK_GH"]), \
                mock.patch.dict(os.environ, ORK_CLOCK=self.env["ORK_CLOCK"]), contextlib.closing(schema.db()) as c:
            yield c

    def scene(self, c, state, /, *events, **pr):
        """Only this attempt with PR #1, these events and this PR in the double."""
        for table in ("attempts", "events", "outbox"):
            c.execute(f"DELETE FROM {table}")
        c.execute("UPDATE jobs SET landing='pr'")
        c.execute("INSERT INTO attempts(id, job, n, a, pr, head, state) VALUES(?, 'j', 1, 1, 1, ?, ?)", (AID, HEAD, state))
        self.happened(c, *events)
        self.gh(n=1, keep_entries=False, prs={"1": {"base": "main", "head": "main", "state": "OPEN", **pr}})
        self.calls_of_gh()

    def happened(self, c, *events):
        for kind, detail in events:
            core.event(c, "j", AID, kind, detail)
        c.commit()

    def look(self, c):
        """What a tick does here: the question, and the rows only when it finds something."""
        if takeback.due(c):
            with core.locked():
                takeback.add_rows(c)
                c.commit()

    def post_step(self, c):
        """What a post step does with the rows due now."""
        d = self.path("post")
        os.makedirs(d, exist_ok=True)
        ids = [r["id"] for r in c.execute("SELECT id FROM outbox WHERE state='pending' AND next_at<=?", (post.clock(),))]
        with open(os.path.join(d, "rows.json"), "w") as f:
            json.dump(ids, f)
        post.claim(c, ids)
        c.commit()
        post.step_post(c, {"unit": {"dir": d}, "cfg": post.profile_cfg(c)})

    def passes(self, c, n=1):
        for _ in range(n):
            self.look(c)
            self.post_step(c)

    def queued_loop(self, code=0, *plan_loop):
        """L1 up to a merge call that puts PR #1 into the merge queue and exits with code."""
        self.gh(queue_entries=code)
        aid = self.approved("src/land.txt", "l\n", *plan_loop)[0]
        self.drive()
        self.assertEqual((self.waits(), self.sql("SELECT state FROM attempts")), ((True, False), [("pr_open",)]))
        return aid

    def assert_only_the_api(self, calls):
        self.assertEqual({tuple(a[:2]) for a in calls}, {("pr", "view"), ("api", "graphql")})
        self.assertEqual((self.prs()["1"]["state"], self.waits()), ("OPEN", (False, False)))

    def free(self):
        """Whether another process could take the state lock and write to ork.db now."""
        with open(os.path.join(self.state_dir, "ork.lock"), "a") as f, \
                contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"), timeout=0)) as other:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                lock = True
            except BlockingIOError:
                lock = False
            try:
                other.execute("BEGIN IMMEDIATE")
                return lock, True
            except sqlite3.OperationalError:
                return lock, False


class TakeBack(Queue):
    def test_a_queue_entry_stays_while_approved_and_goes_after_a_cancel(self):
        aid = self.queued_loop()
        self.advance(70)
        self.drive()
        self.posts()
        self.assertEqual((self.waits(), self.rows(), self.done()), ((True, False), [], []))
        self.assertGreater(len(self.events("merge-called")), 1)
        self.ork("loop", "cancel", "L1")
        self.calls_of_gh()
        self.tick(post=False)
        self.assertEqual((self.rows(), self.calls_of_gh(), self.waits()), (["pending"], [], (True, False)))
        self.posts()
        self.assert_only_the_api(self.calls_of_gh())
        self.assertEqual(self.done(), [(aid, "PR #1 has no merge queue entry any more")])
        for _ in range(2):
            self.advance(4000)
            self.posts()
        self.assertEqual((self.rows(), len(self.done()), self.calls_of_gh(), self.told()), (["done"], 1, [], []))

    def test_github_does_not_answer_for_over_an_hour(self):
        aid = self.queued_loop()
        self.sql("UPDATE loops SET state='parked'")
        with self.inside() as c:
            states.unapprove(c, aid, 1, "review u9 at abc")
            c.commit()
        open(self.path("broken-api-graphql"), "w").close()
        self.posts()
        for wait, want in ((61, "pending"), (121, "pending"), (241, "pending"), (481, "failed")):
            self.advance(wait)
            self.posts()
            self.assertEqual(self.rows(), [want])
        self.advance(1800)
        self.posts()
        self.assertEqual(self.rows(), ["failed"])
        self.advance(1000)
        for wait in (0, 61, 121, 241, 481):
            self.advance(wait)
            self.posts()
        self.assertEqual((self.rows(), self.done(), self.waits()), (["failed", "failed"], [], (True, False)))
        self.assertEqual(len(self.notifies()), 1, self.notifies())
        self.assertIn(f"PR #1 of {aid}: ork could not take back the merge", self.told()[0])
        self.assertIn("PR #1 cannot be read: oops", self.told()[0])
        os.remove(self.path("broken-api-graphql"))
        self.advance(2800)
        self.posts()
        self.assertEqual((self.rows()[2:], len(self.done()), self.waits(), len(self.told())), (["done"], 1, (False, False), 1))

    def test_an_auto_merge_of_an_older_ork_ends_and_the_loop_goes_on(self):
        self.gh(checks=PENDING)
        aid = self.approved()[0]
        self.drive()
        self.pr(auto=True)
        self.sql("INSERT INTO events(job, ref, kind, detail) VALUES('j', ?, ?, ?)", aid, *AUTO)
        self.posts()
        self.assertEqual((self.waits(), self.done()), ((False, False), [(aid, "PR #1 has no auto-merge any more")]))
        self.assertEqual((self.loop_row()[:2], self.sql("SELECT state FROM attempts")), (("land", "waiting:merge"), [("pr_open",)]))
        self.gh(checks=[{"name": "CI", "state": "SUCCESS", "bucket": "pass"}])
        self.scenario("distill", [{"hang": True}])
        self.advance(70)
        self.drive(5)
        self.until(lambda: self.events("landed"), "the loop landed")
        self.assertEqual(self.rows(), ["done"])

    def test_a_merge_call_that_was_cut_off(self):
        aid = self.queued_loop(core.NO_ANSWER)
        self.assertNotIn(pull.QUEUED, self.events("merge-waiting"))
        self.ork("loop", "cancel", "L1")
        self.calls_of_gh()
        self.posts()
        self.assert_only_the_api(self.calls_of_gh())
        self.assertEqual(self.done(), [(aid, "PR #1 has no merge queue entry any more")])

    def test_a_yes_of_github_is_not_enough(self):
        with self.inside() as c:
            self.scene(c, "kept", QUEUED, ("kept", ""), queued=True, auto=True)
            self.gh(keep_entries=True)
            self.passes(c, 2)
            self.assertEqual((self.rows(), self.done(), self.waits()), (["pending"], [], (True, True)))
            self.assertEqual(sum("mutation" in a[-1] for a in self.calls_of_gh()), 2)
            self.advance(61)
            self.passes(c)
            self.assertEqual((sum("mutation" in a[-1] for a in self.calls_of_gh()), self.done()), (2, []))
            self.gh(keep_entries=False)
            self.advance(121)
            self.passes(c, 2)
            self.assertEqual((self.rows(), self.waits()), (["done"], (False, False)))
            self.assertEqual(self.done(), [(AID, "PR #1 has no merge queue entry and auto-merge any more")])

    def test_what_is_owed(self):
        with self.inside() as c:
            for left in LEFT:
                for state in create.FLOW:
                    approved = state in ("approved", "pr_open", "merged")
                    for after, want in (((), left == AUTO or not approved), (LOST, True), ([*LOST, ("approved", "")], True),
                                        ([("pr_open", ""), ("approved", "")], left == AUTO or not approved),
                                        ([("merged", "")], False), ([*LOST, ("merge-taken-back", "")], False)):
                        with self.subTest(left=left, state=state, after=after):
                            self.scene(c, state, left, *after)
                            self.assertEqual([r["id"] for r in takeback.owed(c)], [AID] if want else [])
                for end, want in (("merged", []), ("discarded", [AID]), ("superseded", [AID]), ("kept", [AID])):
                    with self.subTest(left=left, cleaned_after=end):
                        self.scene(c, "cleaned", left, (end, ""), ("cleaned", ""))
                        self.assertEqual([r["id"] for r in takeback.owed(c)], want)
            self.scene(c, "kept", ("merge-waiting", pull.CHECKS + "CI"), ("merge-refused", "no"), ("kept", ""))
            self.assertEqual(takeback.owed(c), [])

    def test_a_blocked_head_and_the_approved_one_after_it(self):
        again = [*LOST, ("approved", "")]
        newer = "merge-called", f"PR #1 at {OTHER}"
        with self.inside() as c:
            for left in LEFT:
                with self.subTest(left=left):
                    self.scene(c, "approved", left, *again, queued=True)
                    self.passes(c, 2)
                    self.assertEqual((self.waits(), self.rows(), len(self.done())), ((False, False), ["done"], 1))
                with self.subTest(left=left, called="before the tick"):
                    self.scene(c, "approved", left, *again, newer, queued=True)
                    self.passes(c)
                    self.assertEqual((self.waits(), self.rows(), self.calls_of_gh()), ((True, False), [], []))
                with self.subTest(left=left, called="after the row"):
                    self.scene(c, "approved", left, *again, queued=True)
                    self.look(c)
                    self.happened(c, newer)
                    self.post_step(c)
                    self.passes(c)
                    self.assertEqual((self.waits(), self.rows(), self.calls_of_gh(), self.done()), ((True, False), ["done"], [], []))
            real = pull.gh

            def meanwhile(*args, **kw):
                if args[:2] == ("pr", "view"):
                    self.happened(c, newer)
                return real(*args, **kw)
            self.scene(c, "approved", QUEUED, *again, queued=True)
            with mock.patch.object(pull, "gh", meanwhile):
                self.passes(c)
            self.assertEqual((self.waits(), self.rows(), self.done()), ((True, False), ["done"], []))

    def test_a_merge_call_while_github_is_changed_is_still_known(self):
        """The newer call may have queued the pull request again, so the older reading does not settle it."""
        real = pull.gh

        def meanwhile(*args, **kw):
            answer = real(*args, **kw)
            if "mutation" in args[-1]:
                self.happened(c, CALLED, ("kept", ""))
            return answer
        with self.inside() as c:
            self.scene(c, "kept", QUEUED, ("kept", ""), queued=True)
            with mock.patch.object(pull, "gh", meanwhile):
                self.passes(c)
            self.assertEqual((self.rows(), self.done()), (["done"], []))
            self.passes(c, 2)
            self.assertEqual((self.rows(), len(self.done())), (["done", "done"], 1))

    def test_nothing_is_changed_when_nothing_waits(self):
        with self.inside() as c:
            for pr, want, told in (({"state": "MERGED", "queued": True}, "PR #1 is merged already", 1),
                                   ({"state": "CLOSED", "auto": True}, "PR #1 is closed already", 0),
                                   ({}, "PR #1 had no merge queue entry and no auto-merge", 0)):
                with self.subTest(pr=pr):
                    self.scene(c, "kept", CALLED, ("kept", ""), **pr)
                    self.passes(c, 2)
                    self.advance(8000)
                    self.passes(c, 2)
                    self.assertEqual((self.done(), self.rows()), ([(AID, want)], ["done"]))
                    self.assertEqual([a[:2] for a in self.calls_of_gh()], [["pr", "view"], ["api", "graphql"]])
                    self.assertEqual(len(self.notifies()), told)
                    if told:
                        self.assertIn(f"PR #1 of {AID} was merged on GitHub, but the attempt is not approved (kept)", self.told()[0])

    def test_what_a_person_made_stays(self):
        with self.inside() as c:
            self.scene(c, "kept", ("merge-waiting", pull.CHECKS + "CI"), ("merge-refused", "no"), ("kept", ""), queued=True, auto=True)
            self.passes(c, 2)
            self.assertEqual((self.rows(), self.waits(), self.calls_of_gh()), ([], (True, True), []))

    def test_a_job_that_lands_another_way_now(self):
        with self.inside() as c:
            for landing, rows, waits in (("gitea", [], (True, False)), ("local", ["done"], (False, False))):
                with self.subTest(landing=landing):
                    self.scene(c, "kept", QUEUED, ("kept", ""), queued=True)
                    c.execute("UPDATE jobs SET landing=?", (landing,))
                    c.commit()
                    self.passes(c, 2)
                    self.assertEqual((self.rows(), self.waits(), bool(self.calls_of_gh())), (rows, waits, landing == "local"))

    def test_github_is_asked_without_the_state_lock(self):
        real, seen = pull.gh, []

        def watched(*args, **kw):
            seen.append(self.free())
            return real(*args, **kw)
        with self.inside() as c, mock.patch.object(pull, "gh", watched):
            self.scene(c, "kept", QUEUED, ("kept", ""), queued=True, auto=True)
            self.look(c)
            self.assertEqual(seen, [])
            self.post_step(c)
            self.assertEqual((seen, self.waits()), ([(True, True)] * 5, (False, False)))

    def test_the_merge_call_is_on_disk_before_gh_starts(self):
        seen, real = [], pull.gh

        def watched(*args, **kw):
            if args[:2] == ("pr", "merge"):
                seen.append((self.sql("SELECT ref, detail FROM events WHERE kind='merge-called'"), self.free()[1]))
                return 1, "no"
            return real(*args, **kw)
        with self.inside() as c, mock.patch.object(pull, "gh", watched), \
                mock.patch.object(pull, "pr_checks", return_value=([], [])):
            self.scene(c, "pr_open")
            for still in ("the base moved", None):
                job, at = core.get_job(c, "j"), core.get_attempt(c, AID)
                merge = lambda: pull.pr_merge(c, job, at, "--merge", before_merge=lambda: None, still=lambda: still)
                if still:
                    self.assertEqual(merge(), ("stopped", [still]))
                    self.assertEqual(self.events("merge-called"), [])
                else:
                    self.assertRaises(core.Failed, merge)
            self.assertEqual(seen, [([(AID, f"PR #1 at {HEAD}")], True)])


class Issue681Parked(Queue):
    def closed_issue(self, state):
        self.gh(issues={"7": {"title": "t", "body": "b", "state": state}})

    def issue_run(self, state):
        self.closed_issue(state)
        self.sql("INSERT INTO issue_runs(job, n, repo, number, text, hash) VALUES('j', 1, 'o/r', 7, '', ?)",
                 issues.digest("t", "b"))

    def park(self, reason):
        """Drive L1 until it parks with reason; the entry is still there, and the post step takes it out."""
        for _ in range(12):
            if self.loop_row()[1] == "parked":
                break
            self.advance(4000)
            self.drive()
        self.assertEqual((self.loop_row()[2], self.waits(), self.done()), (reason, (True, False), []))
        self.posts()
        self.assertEqual((self.waits(), self.prs()["1"]["state"], len(self.done())), ((False, False), "OPEN", 1))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])

    def later(self):
        for _ in range(3):
            self.advance(4000)
            self.drive()
            self.posts()

    def test_a_closed_issue_and_a_resume(self):
        aid = self.queued_loop()
        self.issue_run("CLOSED")
        self.park("refused-5-times")
        self.assertEqual(self.done(), [(aid, "PR #1 has no merge queue entry any more")])
        self.pr(queued=True)
        self.later()
        self.assertEqual((self.waits(), len(self.done())), ((True, False), 1))
        self.pr(queued=False)
        self.closed_issue("OPEN")
        self.ork("loop", "resume", "L1")
        self.drive()
        self.later()
        self.assertEqual((self.loop_row()[1], self.waits(), len(self.done())), ("waiting:merge", (True, False), 1))

    def test_a_claim_that_another_ork_took(self):
        self.queued_loop()
        self.issue_run("OPEN")
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "HEAD:refs/ork/issues/7")
        self.park("refused-5-times")

    def test_a_conflict_with_the_base(self):
        self.queued_loop(0, "loop.max_syncs=0")
        other = self.path("other")
        harness.run("git", "clone", "-q", self.origin, other)
        os.makedirs(os.path.join(other, "src"), exist_ok=True)
        with open(os.path.join(other, "src", "land.txt"), "w") as f:
            f.write("theirs\n")
        harness.run("git", "-C", other, "add", "-A")
        harness.run("git", "-C", other, "-c", "user.name=o", "-c", "user.email=o@o", "commit", "-qm", "theirs")
        harness.run("git", "-C", other, "push", "-q", "origin", "HEAD:main")
        self.park("conflict")

    def parked(self, c, reason, state="parked", lid=1, aid=AID):
        """Loop lid of attempt aid with this state and park reason in its row."""
        c.execute("INSERT OR REPLACE INTO loops(id, job, n, attempt, state, park_reason) VALUES(?, 'j', ?, ?, ?, ?)",
                  (lid, lid, aid, state, reason))
        c.commit()

    def park_event(self, c, reason, lid=1):
        core.event(c, "j", f"L{lid}", "parked", f"{reason}: why")
        c.commit()

    def rows_of(self, c, *steps, state="pr_open"):
        """owed for this attempt after these steps: an event of the attempt, or the number of a loop that parks."""
        self.scene(c, state)
        c.execute("DELETE FROM loops")
        for step in steps:
            if isinstance(step, int):
                self.park_event(c, "conflict", step)
            else:
                self.happened(c, step)

    def owed(self, c):
        found = [r["id"] for r in takeback.owed(c)]
        self.assertEqual([r["id"] for r in takeback.owed(c, AID)], found)
        return found

    def test_the_parks_that_make_a_merge_owed(self):
        with self.inside() as c:
            for reason in ("conflict", "red-suite", "failed-ci", "ci-missing", "refused-5-times"):
                for left in LEFT:
                    for state, steps in (("approved", (left, 1)), ("pr_open", (left, 1)), ("pr_open", (left, 1, left, 1))):
                        with self.subTest(reason=reason, state=state, steps=steps):
                            self.rows_of(c, *steps, state=state)
                            self.parked(c, reason)
                            self.assertEqual(self.owed(c), [AID])

    def test_the_parks_that_keep_the_entry(self):
        with self.inside() as c:
            for reason, state, steps in (
                    ("merge-wait-max", "parked", (CALLED, 1)), ("loop-usd", "parked", (CALLED, 1)),
                    ("failed-twice", "parked", (CALLED, 1)), (None, "running", (CALLED, 1)), (None, "paused", (CALLED, 1)),
                    ("conflict", "waiting:merge", (CALLED, 1)), ("conflict", "parked", (CALLED, 1, CALLED)),
                    ("refused-5-times", "parked", (1, QUEUED)), ("conflict", "parked", (1,)),
                    ("conflict", "parked", (CALLED, 1, ("merge-taken-back", "")))):
                with self.subTest(reason=reason, state=state, steps=steps):
                    self.rows_of(c, *steps)
                    self.parked(c, reason, state)
                    self.assertEqual(self.owed(c), [])

    def test_the_park_of_another_loop(self):
        with self.inside() as c:
            for reason, state, steps in ((None, "running", (CALLED, 2)), ("conflict", "parked", (1, CALLED, 2))):
                with self.subTest(reason=reason, state=state, steps=steps):
                    self.rows_of(c, *steps)
                    self.parked(c, reason, state)
                    self.parked(c, "conflict", lid=2, aid="j/T2.1")
                    self.assertEqual(self.owed(c), [])


if __name__ == "__main__":
    unittest.main()
