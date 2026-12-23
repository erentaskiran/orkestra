#!/usr/bin/env python3
"""Tests for scripts/orkloop/plan/recheck.py.
Run: python3 -I tests/plan/test_recheck.py -v"""
import argparse
import contextlib
import io
import json
import os
import shlex
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import proofs
from orkloop.plan import recheck, spec
from orkloop.state import core, schema


class Again(harness.Issue365Base):
    """S-1 of j T1 is built; its proof appends a line to `runs` and then sources the file `hook`."""

    def setUp(self):
        super().setUp()
        self.command = f"echo run >> {self.file('runs')} && test -f src/t1.txt && . {self.file('hook')}"
        self.hook("true")
        self.approved(("S-1", self.command))
        self.ork("land", self.aid)

    def file(self, name):
        return shlex.quote(os.path.join(self.d, name))

    def hook(self, text):
        with open(os.path.join(self.d, "hook"), "w") as f:
            f.write(text + "\n")

    def tip(self):
        return harness.run("git", "-C", self.repo, "rev-parse", "main")

    def merge(self, name=None, text="x\n", n=7, job="j", repo=None, base="main"):
        """A commit on main (when it has a name) and the merged event of a later task, as ork writes it."""
        if name:
            self.commit_main(name, text)
        if job != "j":
            self.q("INSERT OR IGNORE INTO jobs(id, title, repo, base, landing, state) VALUES(?,?,?,?,'local','open')",
                   job, job, repo or self.repo, base)
        self.q("INSERT OR IGNORE INTO tasks(job, n, title, role, state, after) VALUES(?,?,?,'implement','queued','')", job, n, f"later {n}")
        self.q("INSERT OR IGNORE INTO attempts(id, job, n, a, role, state) VALUES(?,?,?,1,'implement','merged')", f"{job}/T{n}.1", job, n)
        self.q("INSERT INTO events VALUES('2026-01-01 00:00',?,?,'merged',?)", job, f"{job}/T{n}.1", f"local merge {self.tip()}")
        return self.tip()

    def built_too(self, pid):
        """Make the promise built through j T1 with the proof of S-1."""
        self.q("INSERT INTO task_promises(job, n, promise, proof) VALUES('j',1,?,?)", pid, self.command)
        self.q("INSERT INTO checks SELECT job, n, kind, replace(key, 'S-1', ?), ok, detail, ts FROM checks"
               " WHERE kind LIKE 'proof-%' AND key LIKE 'S-1 %'", pid)

    def shown(self):
        return self.block("S-1")[-1]

    def recheck(self, runs, code=0):
        path = os.path.join(self.d, "runs")
        before = len(harness.read_file(path).splitlines())
        out = self.ork("spec", "recheck", code=code)
        self.assertEqual(len(harness.read_file(path).splitlines()) - before, runs, out)
        return out

    def again(self):
        """(ok, detail) of the one proof-again row."""
        [(ok, detail)] = self.q("SELECT ok, detail FROM checks WHERE kind='proof-again'")
        return ok, json.loads(detail)

    def kinds(self):
        return [kind for (kind,) in self.q("SELECT kind FROM events WHERE job='j' AND ref='T1' AND kind LIKE 'promise-%' ORDER BY rowid")]

    @contextlib.contextmanager
    def inside(self):
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            c = schema.db()
            try:
                yield c
            finally:
                c.close()


class Issue432Recheck(Again):
    def test_flaky_and_failing_everywhere(self):
        self.assertEqual(self.shown(), "built: j T1")
        self.assertEqual(self.recheck(0), "nothing to check\n")
        tip = self.merge("src/a.txt")
        self.assertEqual(self.shown(), "built: j T1 (not checked since the last merge)")
        once = self.file("once")
        self.hook(f"test -f {once} || {{ touch {once}; false; }}")
        self.assertEqual(self.recheck(3), "S-1 built: j T1\n")
        self.assertEqual(self.kinds(), ["promise-flaky"])
        self.assertEqual(self.recheck(0), "nothing to check\n")
        self.merge("src/b.txt")
        self.hook("false")
        self.recheck(2)
        self.assertEqual(self.shown(), f"built: j T1 (cannot be checked at {self.tip()[:12]}: its proof does not pass at "
                                       f"{tip[:12]} either, where it last passed)")
        self.assertNotIn("- S-1", self.ork("spec", "gaps", code=1))
        self.assertEqual(self.kinds(), ["promise-flaky", "promise-unclear"])
        self.recheck(2)
        self.assertEqual(self.kinds(), ["promise-flaky", "promise-unclear"])
        unknown = os.path.join(self.d, "unknown")
        harness.run("git", "init", "-q", unknown)
        self.assertIn("no spec for", self.ork("spec", "recheck", unknown, code=2))

    def test_a_break_and_the_ways_out(self):
        good = self.tip()
        self.hook("test ! -f src/bad.txt")
        bad = self.merge("src/bad.txt")
        broken = f"broken: j T1, failed at {bad[:12]}, last passed at {good[:12]}"
        self.assertIn(f"S-1 {broken}\n", self.recheck(3, code=1))
        self.assertEqual(self.shown(), broken)
        self.assertIn("broken 1", self.ork("status"))
        self.assertIn("- S-1", self.ork("spec", "gaps", code=1))
        [(detail,)] = self.q("SELECT detail FROM events WHERE kind='promise-broken'")
        self.assertEqual(detail, f"S-1 last passed at {good[:12]}, broken at {bad[:12]}, merged between: j T7 later 7")
        ok, row = self.again()
        self.assertEqual((ok, {k: row[k] for k in row if k != "merge"}),
                         (0, {"sha": bad, "good": good, "word": "broken", "broken": bad, "why": ""}))
        self.assertIsInstance(row["merge"], int)
        self.ork("plan-set", "j", "--setup", "false")
        self.recheck(0, code=1)
        self.assertEqual(self.shown(), broken)
        self.ork("plan-set", "j", "--setup", "true")
        self.merge("src/c.txt")
        self.recheck(1, code=1)
        self.assertEqual(self.shown(), broken)
        self.assertEqual(self.again()[1]["sha"], self.tip())
        self.tracked(("S-1", "false"), n=2)
        self.assertEqual(self.shown(), "queued: j T2")
        self.q("UPDATE tasks SET state='cancelled' WHERE n=2")
        self.assertEqual(self.shown(), broken)
        self.hook("true")
        self.assertEqual(self.recheck(1), "S-1 built: j T1\n")
        self.assertEqual(self.kinds(), ["promise-broken", "promise-restored"])
        ok, row = self.again()
        self.assertEqual((ok, row["word"], row["good"], row["broken"]), (1, "held", self.tip(), ""))


class Issue432Rules(Again):
    def test_judge(self):
        P, R, N = ("passed", 1, ""), ("red", 1, ""), ("none", 0, "no")
        S, slow = ("stopped", 10, ""), ("passed", 6, "")
        for answers, broken, want in (
                ([P], False, ("held", False)), ([N], False, ("unclear", False)), ([R, P, R], False, ("broken", False)),
                ([R, P, P], False, ("held", True)), ([R, P, N], False, ("unclear", False)), ([R, R], False, ("unclear", False)),
                ([R, N], False, ("unclear", False)), ([R, S], False, ("unclear", False)), ([S, P, S], False, ("broken", False)),
                ([S, slow, S], False, ("unclear", False)), ([S, slow, R], False, ("broken", False)),
                ([R, slow, S], False, ("broken", False)),
                ([R], True, ("broken", False)), ([S], True, ("broken", False)), ([P], True, ("held", False)), ([N], True, ("unclear", False))):
            with self.subTest(answers=answers, broken=broken):
                left, asked = list(answers), []

                def run(sha):
                    asked.append(sha)
                    return left.pop(0)
                word, why, flaky = recheck.judge(run, "new", "old", 10, broken)
                self.assertEqual((word, flaky), want)
                self.assertEqual((left, asked), ([], ["new", "old", "new"][:len(answers)]))
                self.assertEqual(bool(why), word == "unclear")
        self.assertEqual(recheck.judge(lambda sha: R, "new", None, 10)[0], "unclear")

    def test_what_a_run_answers(self):
        self.assertEqual(proofs.PROOF_LIMIT_S, 600)
        for gave, want in (((None, 0, ""), "passed"), ((None, 1, ""), "red"), ((None, -11, ""), "red"),
                           ((None, 0, "Ran 1 test in 0.0s\n\nOK (skipped=1)\n"), "red"),
                           ((None, 0, "Ran 0 tests in 0.0s\n\nNO TESTS RAN\n"), "red"),
                           ((None, 137, ""), "none"), ((None, -9, ""), "none"), (("SETUP failed", None, ""), "none"),
                           (core.Stopped("late"), "stopped"), (core.Failed("no worktree"), "none")):
            with self.subTest(gave=gave):
                limits = []

                def proof_run(job, sha, cmd, held=False, limit=None, took=None):
                    limits.append((held, limit))
                    took.append(2.5)
                    if isinstance(gave, Exception):
                        raise gave
                    return gave
                with mock.patch.object(proofs, "proof_run", proof_run):
                    answer, seconds, why = recheck.run_by_hand({}, "true")("sha")
                self.assertEqual((answer, bool(why), limits), (want, want == "none", [(False, 600)]))
                if want != "none":
                    self.assertEqual(seconds, 2.5)

    def test_range_and_last_good_commit(self):
        good = self.tip()
        with self.inside() as c:
            text = lambda a, b: recheck.range_text(c, self.repo, "main", a, b)
            self.assertEqual(text(good, good), f"last passed at {good[:12]}, broken at {good[:12]}")
            self.merge("src/r0.txt")
            one = self.tip()
            self.assertEqual(text(good, one), f"last passed at {good[:12]}, broken at {one[:12]}, merged between: j T7 later 7")
            for i in range(1, 7):
                self.commit_main(f"src/r{i}.txt")
            subjects = harness.run("git", "-C", self.repo, "log", "-5", "--format=%s").splitlines()
            self.assertEqual(text(good, self.tip()), f"last passed at {good[:12]}, broken at {self.tip()[:12]}, merged between: "
                                                     f"{'; '.join(subjects)}; and 2 more")
            other = harness.run("git", "-C", self.repo, "commit-tree", f"{good}^{{tree}}", "-m", "other")
            self.assertEqual(text(other, one), f"last passed at {other[:12]}, broken at {one[:12]}; {other[:12]} is not in "
                                               "the history of main, which was rewritten")
            for detail, row, want in ((f"local merge {one[:12]}", {}, one), ("pr #1 merge unknown", {}, good), ("x merge " + "1" * 40, {}, good),
                                      (f"local merge {one}", {"good": good}, good), ("x merge " + "1" * 40, {"good": "2" * 40}, good)):
                with self.subTest(detail=detail, row=row):
                    self.assertEqual(recheck.last_good(self.repo, {"row": row, "merged": {"detail": detail, "head": good}}), want)
            self.assertIsNone(recheck.last_good(self.repo, {"row": {}, "merged": {"detail": "", "head": "3" * 40}}))

    def test_due_and_changed_rows(self):
        due = lambda c: [x["due"] for x in recheck.candidates(c)]
        with self.inside() as c:
            self.commit_main("src/plain.txt")
            self.assertEqual(due(c), [False])
            self.merge(job="k", base="other")
            self.assertEqual(due(c), [False])
            other = os.path.join(self.d, "other")
            harness.run("git", "init", "-q", other)
            self.merge(job="m", repo=other)
            self.assertEqual(due(c), [False])
            self.merge("src/a.txt", job="s", repo=os.path.join(self.repo, "src"))
            self.assertEqual(due(c), [True])
            [item] = recheck.candidates(c)
            item = recheck.begin(c, item)
            job = core.get_job(c, "j")
            result = recheck.check(c, item, job, recheck.newest_base(job), lambda sha: ("passed", 1, ""), 10)
            meanwhile = '{"merge": 0, "word": "held"}'
            self.q("INSERT INTO checks VALUES('j',1,'proof-again',?,1,?,'')", self.key("S-1", self.command), meanwhile)
            self.assertIsNone(recheck.store(c, item, result))
            self.assertEqual(self.again(), (1, json.loads(meanwhile)))
            self.assertIsNone(recheck.store(c, dict(item, text='{"merge": 1}'), result))
            self.q("DELETE FROM checks WHERE kind='proof-again'")
            self.q("INSERT INTO tasks(job, n, title, role, state, after) VALUES('j',9,'t','implement','queued','')")
            self.q("INSERT INTO task_promises(job, n, promise, proof) VALUES('j',9,'S-1','false')")
            self.assertIsNone(recheck.store(c, item, result))
            self.q("DELETE FROM task_promises WHERE n=9")
            self.assertEqual(recheck.store(c, item, result), "")
            c.commit()
            self.assertEqual(due(c), [False])

    def test_which_promises_are_checked(self):
        self.q("INSERT INTO task_promises(job, n, promise, proof) VALUES('j',1,'S-2','manual')")
        self.q("UPDATE promises SET state='accepted', state_why='seen' WHERE id='S-3'")
        for pid in ("S-3", "S-4"):
            self.built_too(pid)
        with self.inside() as c:
            words = lambda: [spec.status(c, spec.promise_row(c, pid)) for pid in ("S-2", "S-3")]
            before = words()
            self.assertEqual([word for word, _ in before], ["needs a look", "accepted"])
            self.merge("src/a.txt")
            self.assertEqual(words(), before)
            self.assertEqual([x["promise"] for x in recheck.candidates(c)], ["S-1", "S-4"])
            newest_base, calls = recheck.newest_base, []

            def once(job):
                calls.append(job)
                if len(calls) == 1:
                    raise core.Failed("git fetch failed: no")
                return newest_base(job)
            out = io.StringIO()
            with mock.patch.object(recheck, "newest_base", once), contextlib.redirect_stdout(out):
                recheck.cmd_recheck(argparse.Namespace(repo=None))
            self.assertEqual(out.getvalue(), "S-1 was not checked: git fetch failed: no\nS-4 built: j T1\n")
            self.assertEqual(self.q("SELECT key FROM checks WHERE kind='proof-again'"), [(self.key("S-4", self.command),)])
            self.assertEqual([x["promise"] for x in recheck.candidates(c)], ["S-1", "S-4"])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                recheck.cmd_recheck(argparse.Namespace(repo=self.repo))
            self.assertEqual(out.getvalue(), "S-1 built: j T1\n")
            self.assertEqual([x["promise"] for x in recheck.candidates(c)], ["S-4", "S-1"])
            self.merge("src/b.txt")
            self.assertEqual([x["promise"] for x in recheck.candidates(c)], ["S-4", "S-1"])
            with contextlib.redirect_stdout(io.StringIO()):
                with mock.patch.object(recheck, "candidates", lambda *a, real=recheck.candidates: real(*a)[:1]):
                    recheck.cmd_recheck(argparse.Namespace(repo=self.repo))
            self.assertEqual([x["promise"] for x in recheck.candidates(c)], ["S-1", "S-4"])

    def test_no_base_no_answer_and_the_limit(self):
        with self.inside() as c:
            job, took = dict(core.get_job(c, "j")), []
            with self.assertRaises(core.Stopped):
                proofs.proof_run(job, self.tip(), "sleep 60", limit=0.2, took=took)
            self.assertEqual(len(took), 1)
            self.assertGreaterEqual(took[0], 0.2)
            self.assertEqual(proofs.proof_run(job, self.tip(), "echo a; exit 3", limit=60), (None, 3, "a\n"))
            origin = os.path.join(self.d, "far.git")
            harness.run("git", "clone", "-q", "--bare", self.repo, origin)
            harness.run("git", "-C", origin, "branch", "feature/gone", "main")
            clone = os.path.join(self.d, "clone")
            harness.run("git", "clone", "-q", origin, clone)
            job.update(repo=clone, landing="pr", base="gone")
            self.assertEqual(recheck.newest_base(job), (None, "the branch gone is gone"))
            job["base"] = "main"
            self.assertEqual(recheck.newest_base(job), (self.tip(), None))
            with mock.patch.object(recheck, "FETCH_LIMIT_S", 0):
                with self.assertRaisesRegex(core.Failed, "gave no answer"):
                    recheck.newest_base(job)
            shutil.rmtree(origin)
            with self.assertRaisesRegex(core.Failed, "git fetch failed"):
                recheck.newest_base(job)
            job.update(landing="local", base="gone")
            self.assertEqual(recheck.newest_base(job), (None, "the branch gone is gone"))
            job["repo"] = os.path.join(self.d, "nowhere")
            self.assertEqual(recheck.newest_base(job), (None, f"the folder {job['repo']} is gone"))
            self.merge("src/a.txt")
        os.rename(self.repo, self.repo + "-moved")
        self.assertIn("cannot be checked: the folder", self.recheck(0))


if __name__ == "__main__":
    unittest.main()
