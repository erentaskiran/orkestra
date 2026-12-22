#!/usr/bin/env python3
"""Tests for `ork spec gaps` and the Promises lines of status and close (#367).
Run: python3 -I tests/test_loop_gaps.py"""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_loop_spec
from test_ork import run

AFTER = "2999-01-01 00:00"
BEFORE = "2000-01-01 00:00"


class Helpers:
    def setUp(self):
        if self._testMethodName.startswith("test_no_spec"):
            test_loop_spec.SpecBase.setUp(self)
        else:
            super().setUp()

    def gaps(self, *a, code=1):
        return self.ork("spec", "gaps", *a, code=code)

    def real(self, path=None):
        return os.path.realpath(path or self.repo)

    def second_repo(self, name="other"):
        path = os.path.join(self.d, name)
        run("git", "init", "-q", "-b", "main", path)
        return path

    def merged(self, n, job="j", ts=AFTER, role="implement"):
        aid = f"{job}/T{n}.{role}"
        self.q("INSERT OR IGNORE INTO attempts(id, job, n, a, role, state) VALUES(?,?,?,1,?,'merged')",
               aid, job, n, role)
        self.q("INSERT INTO events(ts, job, ref, kind, detail) VALUES(?,?,?,'merged','')", ts, job, aid)

    def link(self, n, pid="S-1", proof="true", job="j"):
        self.q("INSERT INTO task_promises VALUES(?,?,?,?)", job, n, pid, proof)

    def job_row(self, jid, repo):
        self.q("INSERT INTO jobs(id, repo, state) VALUES(?,?,'next')", jid, repo)

    def merge_lines(self, out):
        return [x for x in out.splitlines() if x.startswith("  last ")]

    def promise_lines(self, out):
        return [x for x in out.splitlines() if x.startswith("Promises: ")]


class Issue367Gaps(Helpers, test_loop_spec.CoversBase):
    def test_no_spec(self):
        for args in ((), (self.repo,), (os.path.join(self.d, "missing"),)):
            self.assertEqual(self.gaps(*args, code=0).strip(), "no specs")

    def test_every_owed_state(self):
        self.add("S", "p4", "p5", "p6", "p7", "p8", "p9")
        self.approve()
        self.ork("spec", "accept", "S-6", "--why", "seen")
        self.ork("spec", "drop", "S-7", "--why", "no")
        self.approve()
        self.ork("spec", "drop", "S-2", "--why", "old")
        self.ork("spec", "accept", "S-3", "--why", "done")
        self.cover(1, "S-4=true")
        self.ork("task-set", "j", "1", "parked")
        self.cover(2, "S-5=manual")
        self.merged(2)
        self.cover(3, "S-8=true")
        self.cover(4, "S-9=true")
        self.ork("attempt-new", "j", "4")
        self.add("S", "p10")
        out = self.gaps()
        self.assertEqual(out.splitlines()[:14], [
            f"{self.real()} | 6 of 10 promises open | not approved 1, asks to drop 1, asks to accept 1, accepted 1, "
            "dropped 1, no task 1, queued 1, in work 1, stalled 1, needs a look 1",
            "  S: A title | 6 of 10 open",
            "    - S-1 one", "        no task",
            "    - S-2 two", "        asks to drop: old",
            "    - S-3 three", "        asks to accept: done",
            "    - S-4 p4", "        stalled: j T1 parked",
            "    - S-5 p5", "        needs a look: j T2",
            "    - S-10 p10", "        not approved"])
        for pid in ("S-6", "S-7", "S-8", "S-9"):
            self.assertNotIn(f"- {pid} ", out)
        self.assertIn("6 open promise(s)", out)
        self.assertNotIn("nothing is open", out)

    def test_nothing_open(self):
        self.ork("spec", "accept", "S-1", "--why", "r")
        self.ork("spec", "drop", "S-2", "--why", "r")
        self.approve()
        self.cover(1, "S-3=true")
        out = self.gaps(code=0)
        self.assertIn("nothing is open", out.splitlines())
        self.assertNotIn("    - ", out)
        self.assertEqual(self.merge_lines(out), [])

    def test_spec_lines_and_order(self):
        self.new("A")
        self.new("Z")
        self.add("Z", "z")
        self.q("UPDATE specs SET created='2001-01-01 00:00'")
        self.q("UPDATE specs SET created=? WHERE id='Z'", BEFORE)
        lines = self.gaps().splitlines()
        self.assertEqual(lines[0], f"{self.real()} | 4 of 4 promises open | not approved 1, no task 3")
        self.assertEqual([x for x in lines if x.startswith("  ") and not x.startswith("    ")],
                         ["  Z: A title | 1 of 1 open", "  A: A title | 0 of 0 open", "  S: A title | 3 of 3 open"])

    def test_two_repositories_and_paths(self):
        other = self.second_repo()
        self.new("T", other)
        self.add("T", "elsewhere")
        self.approve("T")
        here, there = f"{self.real()} | ", f"{self.real(other)} | "
        out = self.gaps()
        self.assertEqual([x.split(" | ")[0] + " | " for x in out.splitlines() if x.startswith(self.real(self.d))],
                         [there, here])
        self.assertIn("4 open promise(s)", out)
        own = self.gaps(self.repo)
        self.assertNotIn("T-1", own)
        self.assertIn("3 open promise(s)", own)
        link = os.path.join(self.d, "link")
        os.symlink(self.repo, link)
        linked = os.path.join(self.d, "linked")
        run("git", "-C", self.repo, "worktree", "add", "-q", "-b", "side", linked)
        for path in (os.path.join(self.repo, "src"), link, linked):
            self.assertEqual(self.gaps(path), own)
        self.ork("spec", "accept", "T-1", "--why", "r")
        self.approve("T")
        done = self.gaps(other, code=0)
        self.assertNotIn("S-1", done)
        stored = self.real(other)
        os.rename(other, other + ".moved")
        self.assertEqual(self.gaps(stored, code=0), done)
        none = self.second_repo("none")
        self.assertIn(f"no spec for {self.real(none)}; known: {stored}, {self.real()}", self.gaps(none, code=2))
        self.gaps(os.path.join(self.d, "missing"), code=2)

    def test_newest_merges(self):
        self.assertEqual(self.merge_lines(self.gaps()), [])
        for n in range(101, 122):
            self.merged(n)
        for n in (101, 102, 103):
            self.link(n, "S-1", "part")
        names = ", ".join(f"j T{n}" for n in range(121, 103, -1))
        self.assertEqual(self.merge_lines(self.gaps()),
                         [f"  last 20 merges since the first spec: 2 for a promise, 18 for none: {names}"])
        for n in range(104, 122):
            self.link(n, "S-1", "part")
        self.assertEqual(self.merge_lines(self.gaps()),
                         ["  last 20 merges since the first spec: 20 for a promise, 0 for none"])

    def test_excluded_merges(self):
        self.job_row("k", self.second_repo())
        self.merged(1)
        self.merged(1)
        self.merged(2, ts=BEFORE)
        self.merged(3, job="k")
        self.merged(4, role="review")
        self.q("INSERT INTO attempts(id, job, n, a, role, state) VALUES('j/T5.1','j',5,1,'implement','cleaned')")
        self.assertEqual(self.merge_lines(self.gaps()),
                         ["  last 1 merges since the first spec: 0 for a promise, 1 for none: j T1"])

    def test_part_cover_counts(self):
        self.cover(1, "S-1=true")
        self.cover(2, "S-2=part")
        self.cover(3)
        for n in (1, 2, 3):
            self.merged(n)
        self.assertEqual(self.merge_lines(self.gaps()),
                         ["  last 3 merges since the first spec: 2 for a promise, 1 for none: j T3"])

    def test_job_repositories(self):
        linked = os.path.join(self.d, "linked")
        run("git", "-C", self.repo, "worktree", "add", "-q", "-b", "side", linked)
        self.job_row("a", os.path.join(self.repo, "src"))
        self.job_row("b", linked)
        self.job_row("g", os.path.join(self.d, "gone"))
        self.job_row("e", None)
        for job in ("a", "b", "g", "e"):
            self.merged(1, job=job)
        self.link(2, job="g")
        self.merged(2, job="g")
        self.assertEqual(self.merge_lines(self.gaps()),
                         ["  last 3 merges since the first spec: 1 for a promise, 2 for none: b T1, a T1"])

    def test_in_a_round(self):
        outside = self.gaps()
        self.env.update(ORK_ROUND="1", ORK_ROUND_STATE=self.env["ORK_STATE"])
        self.assertEqual(self.gaps(), outside)
        self.assertEqual(self.gaps(self.repo), outside)

    def test_writes_nothing(self):
        def snapshot():
            tables = [r[0] for r in self.q("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {t: self.q(f"SELECT * FROM {t}") for t in tables}

        self.cover(1, "S-1=true")
        self.merged(1)
        before = snapshot()
        self.gaps()
        self.assertEqual(snapshot(), before)
        self.q("UPDATE promises SET state='dropped'")
        before = snapshot()
        self.gaps(code=0)
        self.assertEqual(snapshot(), before)

    def test_functions(self):
        other = self.second_repo()
        self.new("T", other)
        self.cover(1, "S-1=part")
        self.cover(2)
        self.merged(1)
        self.merged(2)
        c, lib = self.library()
        self.assertIsNone(lib.repo_key(None))
        self.assertIsNone(lib.repo_key(""))
        self.assertEqual(lib.repo_key(os.path.join(self.repo, "src")), self.real())
        missing = os.path.join(self.d, "missing")
        self.assertEqual(lib.repo_key(missing), self.real(missing))
        self.assertEqual(lib.repos(c), [self.real(other), self.real()])
        self.assertIsNone(lib.repo_line(c, missing))
        self.assertEqual(lib.repo_line(c, self.real(other)), f"{self.real(other)} | 0 of 0 promises open")
        self.assertEqual(lib.repo_line(c, self.real()), f"{self.real()} | 3 of 3 promises open | no task 3")
        self.assertEqual(lib.merges(c, self.real()), [("j", 2, False), ("j", 1, True)])
        self.assertEqual(lib.merges(c, self.real(other)), [])
        self.assertEqual(lib.merges(c, missing), [])


class Issue367Lines(Helpers, test_loop_spec.CoversBase):
    def line(self, counts, open_=3, total=3, repo=None):
        return f"Promises: {repo or self.real()} | {open_} of {total} promises open | {counts}"

    def test_no_spec(self):
        self.assertEqual(self.promise_lines(self.ork("status")), [])
        self.assertEqual(self.promise_lines(self.ork("status", "j")), [])
        out = self.ork("close", "j")
        self.assertIn("Closed: j", out)
        self.assertEqual(self.promise_lines(out), [])
        self.assertEqual(self.ork("status"), "")

    def two_repositories(self):
        other = self.second_repo()
        self.new("T", other)
        self.add("T", "elsewhere")
        return [self.line("not approved 1", 1, 1, self.real(other)), self.line("no task 3")]

    def test_status_of_all(self):
        want = self.two_repositories()
        for closed in (False, True):
            if closed:
                self.q("UPDATE jobs SET state='done'")
            lines = self.ork("status").splitlines()
            self.assertEqual(self.promise_lines("\n".join(lines)), want)
            self.assertEqual(lines[-2:], want)
        self.assertEqual(lines, want)

    def test_status_of_a_job(self):
        want = self.two_repositories()[1]
        self.assertEqual(self.promise_lines(self.ork("status", "j")), [want])
        linked = os.path.join(self.d, "linked")
        run("git", "-C", self.repo, "worktree", "add", "-q", "-b", "side", linked)
        for path in (os.path.join(self.repo, "src"), linked):
            self.q("UPDATE jobs SET repo=?", path)
            self.assertEqual(self.promise_lines(self.ork("status", "j")), [want])
        for repo in (None, self.second_repo("none")):
            self.q("UPDATE jobs SET repo=?", repo)
            self.assertEqual(self.promise_lines(self.ork("status", "j")), [])

    def test_status_with_a_gone_folder(self):
        gone = os.path.join(self.real(self.d), "gone")
        self.q("UPDATE jobs SET repo=?", gone)
        out = self.ork("status", "j")
        self.assertIn("Done: j | ", out)
        self.assertEqual(self.promise_lines(out), [])
        self.q("UPDATE specs SET repo=?", gone)
        out = self.ork("status", "j")
        self.assertIn("Done: j | ", out)
        self.assertEqual(self.promise_lines(out), [self.line("no task 3", repo=gone)])

    def test_close_counts_after_the_job_is_closed(self):
        self.job("d", ready=False)
        self.job("k")
        self.ork("plan-set", "k", "--after-jobs", "d")
        self.cover(1, "S-1=true", job="k")
        self.assertEqual(self.promise_lines(self.ork("status", "k")), [self.line("no task 2, stalled 1")])
        out = self.ork("close", "d")
        self.assertIn("Closed: d", out)
        want = self.line("no task 2, queued 1", 2)
        self.assertEqual(self.promise_lines(out), [want])
        self.assertEqual(out.splitlines()[-1], want)
        self.assertEqual(self.q("SELECT state FROM jobs WHERE id='d'"), [("done",)])

    def test_close_with_a_cancelled_task(self):
        self.cover(1, "S-1=true")
        self.ork("task-set", "j", "1", "cancelled")
        out = self.ork("close", "j")
        self.assertIn("Closed: j", out)
        self.assertEqual(self.promise_lines(out), [self.line("no task 3")])
        self.assertEqual(out.splitlines()[-1], self.line("no task 3"))
        self.assertEqual(self.q("SELECT state FROM jobs WHERE id='j'"), [("done",)])


if __name__ == "__main__":
    unittest.main()
