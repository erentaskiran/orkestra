#!/usr/bin/env python3
"""Tests for scripts/orkloop/attempt/mergeproof.py.
Run: python3 -I tests/attempt/test_mergeproof.py -v"""
import contextlib
import inspect
import io
import json
import os
import random
import shlex
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.attempt import mergeproof, prepare, proofs, states, trial as trial_mod
from orkloop.guards import proof
from orkloop.plan import spec
from orkloop.state import core, schema


WRITE_PROBE = """import fcntl, glob, json, os, sqlite3, sys
folder, state = sys.argv[1:]
c = sqlite3.connect(os.path.join(state, "ork.db"), timeout=2)
c.execute("BEGIN IMMEDIATE")
held = []
for path in sorted(glob.glob(os.path.join(state, "**", "*.lock"), recursive=True)):
    with open(path) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            held.append(os.path.basename(path))
first = c.execute("SELECT state FROM attempts WHERE id='k/T1.1'").fetchone()[0]
c.rollback()
with open(os.path.join(folder, "seen"), "w") as f:
    json.dump({"held": held, "first": first}, f)
"""
PROBE = """import fcntl, glob, json, os, sqlite3, sys
folder, state = sys.argv[1:]
if not os.path.exists(os.path.join(folder, "armed")):
    sys.exit(0)
c = sqlite3.connect(os.path.join(state, "ork.db"), timeout=10)
held = []
for path in sorted(glob.glob(os.path.join(state, "**", "*.lock"), recursive=True)):
    with open(path) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            held.append(os.path.basename(path))
seen = {"state": c.execute("SELECT state FROM attempts").fetchone()[0], "held": held,
        "locks": len(glob.glob(os.path.join(state, "*.lock"))),
        "rows": c.execute("SELECT COUNT(*) FROM checks WHERE kind='proof-merged'").fetchone()[0]}
with open(os.path.join(folder, "seen"), "a") as f:
    f.write(json.dumps(seen) + "\\n")
"""


class MergeBase(harness.Issue365Base):
    PENDING = {"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}
    PASS = {"name": "CI", "state": "SUCCESS", "bucket": "pass"}
    gh = harness.ReconcileSteps.gh
    push_main = harness.ReconcileSteps.push_main

    def setUp(self):
        super().setUp()
        self.command = self.proof()

    def proof(self, then="false", n=1):
        """The proof of T<n>: does `then` once the base holds src/late<n>.txt."""
        return (f"echo run >> {shlex.quote(os.path.join(self.d, f'runs{n}'))} && test -f src/t{n}.txt && "
                f"if test -f src/late{n}.txt; then echo late{n}; {then}; fi")

    def runs(self, n=1):
        return len(harness.read_file(os.path.join(self.d, f"runs{n}")).splitlines())

    def ran(self, times, *args, code=0):
        """What this ork command printed; the proof of T1 ran so many times in it."""
        before = self.runs()
        out = self.ork(*args, code=code)
        self.assertEqual(self.runs() - before, times, out)
        return out

    def shown(self, pid="S-1"):
        return self.block(pid)[-1]

    def checks(self, kind):
        return self.q("SELECT key, ok, detail FROM checks WHERE kind=? ORDER BY rowid", kind)

    def row_of(self, ok, commit, pid="S-1", command=None):
        return self.key(pid, command or self.command), ok, commit

    def detail(self, aid=None):
        [(detail,)] = self.q("SELECT detail FROM events WHERE kind='merged' AND ref=?", aid or self.aid)
        return detail

    def set_detail(self, detail):
        self.q("UPDATE events SET detail=? WHERE kind='merged'", detail)

    def tip(self, ref="main"):
        return harness.run("git", "--git-dir", self.origin, "rev-parse", ref)

    def failed_text(self, commit):
        return (f"S-1 is unproven: its proof failed at the merge commit {commit[:12]} (j T1):\n$ {self.command}\n"
                "late1\n")

    def passed_text(self, commit):
        return f"the proof of S-1 passed at the merge commit {commit[:12]} (j T1)"

    def assertBuilt(self, task="j T1"):
        self.assertEqual(self.shown(), f"built: {task}")

    def assertNotRun(self, commit, pid="S-1"):
        self.assertEqual(self.shown(pid), "unproven: j T1 merged, its proof was not run at the merge commit "
                                          f"{commit[:12]}: run ork reconcile j")

    def assertDidNotPass(self, commit, pid="S-1"):
        self.assertEqual(self.shown(pid),
                         f"unproven: j T1 merged, its proof did not pass at the merge commit {commit[:12]}")

    def assertNoProofLine(self, out):
        self.assertNotIn("proof", out)
        self.assertNotIn("unproven", out)


class Issue385GitHub(MergeBase):
    landing = "pr"

    def complete(self):
        """GitHub, or a person on it, merges PR 1; the merge commit."""
        subprocess.run([self.env["ORK_GH"], "complete", "1"], env=self.env, check=True, capture_output=True)
        return self.tip()

    def queued(self, *args, covers=None):
        """T1 landed, but GitHub refused the merge: its PR is open."""
        self.gh(require_checks=True)
        self.approved(*(covers or [("S-1", self.command)]))
        self.assertIn("PR #1 not merged", self.ork("land", self.aid, *args, code=1))

    def pushed_at_merge(self, name):
        """The base gets this file while GitHub merges, after the last look of ork land."""
        other = shlex.quote(os.path.join(self.d, "at-merge"))
        self.env["FAKE_GH_ON_MERGE"] = (
            f"git clone -q {shlex.quote(self.origin)} {other} && cd {other} && echo x > {name} && git add {name} && "
            "git commit -qm late && git push -q origin main")

    def test_a_merge_by_a_person_after_the_base_broke_the_proof(self):
        self.queued()
        self.push_main("src/late1.txt", "x\n")
        merge = self.complete()
        out = self.ran(1, "reconcile", "j")
        self.assertIn("j/T1.1: pr_open -> merged", out)
        self.assertIn(self.failed_text(merge), out)
        self.assertLess(out.index("pr_open -> merged"), out.index("S-1 is unproven"))
        self.assertDidNotPass(merge)
        gaps = self.ork("spec", "gaps", code=1)
        self.assertRegex(gaps, r"- S-1 one\n +unproven: j T1 merged, its proof did not pass")
        self.assertEqual(self.checks("proof-merged"), [self.row_of(0, merge)])
        self.assertEqual(self.attempt()[0], "cleaned")
        self.assertEqual(self.detail(), f"pr #1 merge {merge}")
        self.assertIn(self.failed_text(merge), self.ran(1, "reconcile", "j"))
        self.assertDidNotPass(merge)
        self.assertEqual(self.checks("proof-merged"), [self.row_of(0, merge)] * 2)

    def harmless(self, method):
        self.queued(*method)
        self.push_main("src/other.txt", "x\n")
        merge = self.complete()
        self.assertEqual(self.tip("main^@").count("\n"), 0 if method else 1)
        self.assertIn(self.passed_text(merge), self.ran(1, "reconcile", "j").splitlines())
        self.assertBuilt()
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, merge)])
        self.assertNoProofLine(self.ran(0, "reconcile", "j"))
        self.assertBuilt()

    def test_a_merge_on_another_base_runs_the_proof_once(self):
        self.harmless(())

    def test_a_squash_on_another_base_runs_the_proof_once(self):
        self.harmless(("--squash",))

    def tried_tree(self, method):
        self.queued(*method)
        merge = self.complete()
        self.assertNoProofLine(self.ran(0, "reconcile", "j"))
        self.assertBuilt()
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, merge)])

    def test_a_merge_of_the_tried_tree_runs_nothing(self):
        self.tried_tree(())

    def test_a_squash_of_the_tried_tree_runs_nothing(self):
        self.tried_tree(("--squash",))

    def test_a_person_merges_after_no_merge(self):
        self.approved(("S-1", self.command))
        self.ran(1, "land", self.aid, "--no-merge")
        self.push_main("src/late1.txt", "x\n")
        merge = self.complete()
        self.assertIn(self.failed_text(merge), self.ran(1, "reconcile", "j"))
        self.assertEqual(self.attempt()[0], "cleaned")
        self.assertDidNotPass(merge)

    def test_the_base_moves_at_the_merge_of_land(self):
        self.approved(("S-1", self.command))
        self.pushed_at_merge("src/late1.txt")
        out, merge = self.ran(2, "land", self.aid), self.tip()
        self.assertIn(self.failed_text(merge), out)
        self.assertLess(out.index("MERGED j/T1.1 as PR #1"), out.index("S-1 is unproven"))
        self.assertDidNotPass(merge)
        self.assertEqual(self.attempt()[0], "merged")

    def test_land_on_an_unmoved_base_runs_the_proof_in_the_trial_only(self):
        self.approved(("S-1", self.command))
        self.assertNoProofLine(self.ran(1, "land", self.aid))
        self.assertBuilt()
        self.assertEqual(self.checks("proof-trial"), [self.row_of(1, self.tip("main^{tree}"))])
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, self.tip())])
        self.assertEqual(self.detail(), f"pr #1 merge {self.tip()}")

    def test_reconcile_merges_once_the_checks_are_green(self):
        self.gh(checks=[self.PENDING])
        self.approved(("S-1", self.command))
        self.assertIn("waiting for checks: CI", self.ork("land", self.aid))
        self.gh(1, checks=[self.PASS])
        self.assertIn("MERGED j/T1.1 as PR #1", self.ran(1, "reconcile", "j"))
        self.assertBuilt()

    def test_a_merge_commit_that_cannot_be_read(self):
        self.queued()
        self.push_main("src/other.txt", "x\n")
        merge, gone = self.complete(), "1" * 40
        self.gh(1, mergeCommit=gone)
        out = self.ran(0, "reconcile", "j")
        self.assertRegex(out, rf"(?m)^S-1 is unproven: the merge commit {gone[:12]} cannot be read: .+$")
        self.assertEqual(self.checks("proof-merged"), [])
        self.assertNotRun(gone)
        self.set_detail(f"pr #1 merge {merge}")
        self.assertIn(self.passed_text(merge), self.ran(1, "reconcile", "j"))
        self.assertBuilt()

    def test_a_merge_commit_the_forge_does_not_name(self):
        self.queued()
        self.push_main("src/other.txt", "x\n")
        merge = self.complete()
        self.gh(1, mergeCommit="")
        self.ran(0, "reconcile", "j")
        self.assertEqual(self.detail(), "pr #1 merge unknown")
        self.assertEqual(self.checks("proof-merged"), [])
        self.assertEqual(self.shown(), "unproven: j T1 merged, its merge commit is not known, so its proof cannot run "
                                       "there")
        self.set_detail(f"pr #1 merge {merge}")
        self.ran(1, "reconcile", "j")
        self.assertBuilt()

    def test_a_merge_into_another_branch(self):
        """It does not settle the attempt; one that an older ork recorded as merged is still unproven."""
        self.queued()
        harness.run("git", "--git-dir", self.origin, "branch", "elsewhere", "main")
        self.gh(1, base="elsewhere")
        self.complete()
        merge = self.tip("elsewhere")
        self.assertIn("it was merged into elsewhere", self.ran(0, "reconcile", "j"))
        self.assertEqual(self.attempt()[0], "pr_open")
        with contextlib.closing(self.connect()) as c:
            states.move(c, core.get_attempt(c, self.aid), "merged", f"pr #1 merge {merge}")
            c.commit()
        out = self.ran(0, "reconcile", "j")
        self.assertIn(f"S-1 is unproven: the merge commit {merge[:12]} is not on main", out.splitlines())
        self.assertEqual(self.checks("proof-merged"), [])
        self.assertNotRun(merge)

    def test_a_setup_that_fails_at_the_merge_commit(self):
        self.queued()
        self.push_main("src/other.txt", "x\n")
        merge = self.complete()
        self.ork("plan-set", "j", "--setup", "echo broken-setup && false")
        out = self.ran(0, "reconcile", "j")
        self.assertIn(f"S-1 is unproven: its proof could not run at the merge commit {merge[:12]}: SETUP failed", out)
        self.assertIn("broken-setup", out)
        self.assertEqual(self.checks("proof-merged"), [])
        self.assertNotRun(merge)
        self.ork("plan-set", "j", "--setup", "none")
        self.assertIn(self.passed_text(merge), self.ran(1, "reconcile", "j"))
        self.assertBuilt()

    def test_an_error_of_one_proof_does_not_stop_the_next(self):
        second = f"{self.command} && true"
        self.queued(covers=[("S-1", self.command), ("S-2", second)])
        self.push_main("src/other.txt", "x\n")
        merge = self.complete()
        setups = shlex.quote(os.path.join(self.d, "setups"))
        self.ork("plan-set", "j", "--setup", f"echo x >> {setups} && test $(wc -l < {setups}) -gt 1")
        out = self.ran(1, "reconcile", "j")
        self.assertIn("S-1 is unproven: its proof could not run", out)
        self.assertIn(f"the proof of S-2 passed at the merge commit {merge[:12]} (j T1)", out)
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, merge, "S-2", second)])
        self.assertNotRun(merge)
        self.assertEqual(self.shown("S-2"), "built: j T1")

    def test_skipped_tests_and_no_test_do_not_count(self):
        covers = [("S-1", self.proof(harness.SKIPPED)), ("S-2", self.proof(harness.NO_TEST))]
        self.queued(covers=covers)
        self.push_main("src/late1.txt", "x\n")
        merge = self.complete()
        out = self.ran(2, "reconcile", "j")
        for (pid, command), words in zip(covers, ("has only skipped tests", "ran no test")):
            self.assertIn(f"{pid} is unproven: its proof {words} at the merge commit {merge[:12]} (j T1):\n"
                          f"$ {command}\nlate1\n", out)
            self.assertDidNotPass(merge, pid)
        self.assertEqual(self.checks("proof-merged"), [self.row_of(0, merge, *cover) for cover in covers])

    def test_the_proof_runs_after_the_merge_and_outside_every_lock(self):
        probe = os.path.join(self.d, "probe.py")
        with open(probe, "w") as f:
            f.write(PROBE)
        command = " ".join([self.command, "&&", shlex.quote(sys.executable), "-I", *map(shlex.quote, (
            probe, self.d, self.env["ORK_STATE"]))])
        self.approved(("S-1", command))
        self.pushed_at_merge("src/other.txt")
        with open(os.path.join(self.d, "armed"), "w"):
            pass
        self.ran(2, "land", self.aid)
        trial, after = [json.loads(x) for x in harness.read_file(os.path.join(self.d, "seen")).splitlines()]
        self.assertEqual((trial["state"], len(trial["held"]), trial["rows"]), ("approved", 1, 0))
        self.assertEqual((after["state"], after["held"], after["rows"]), ("merged", [], 0))
        self.assertGreaterEqual(after["locks"], 2)
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, self.tip(), "S-1", command)])
        self.assertBuilt()

    def test_merges_of_an_older_ork_keep_their_state(self):
        self.approved(("S-1", self.command))
        self.ork("land", self.aid)
        merge = self.tip()
        self.q("DELETE FROM checks WHERE kind IN ('proof-trial','proof-merged')")
        for old in (f"pr #1 merge {merge[:12]}", "pr #1 merge "):
            self.set_detail(old)
            self.assertBuilt()
            self.assertNoProofLine(self.ran(0, "reconcile", "j"))
            self.assertBuilt()
        self.assertEqual(self.checks("proof-merged"), [])
        self.set_detail(f"pr #1 merge {merge}")
        self.assertNotRun(merge)
        self.set_detail(f"pr #1 merge {merge[:12]}")
        self.q("DELETE FROM checks WHERE kind='proof-green'")
        self.assertEqual(self.shown(), f"unproven: j T1 merged, {harness.NOT_GREEN}")
        self.ran(0, "reconcile", "j")

    def test_an_older_ork_settles_a_merge_this_one_tried(self):
        self.queued()
        self.push_main("src/late1.txt", "x\n")
        merge = self.complete()
        self.ork("reconcile", "j")
        self.q("DELETE FROM checks WHERE kind='proof-merged'")
        self.set_detail(f"pr #1 merge {merge[:12]}")
        self.assertNotRun(merge)
        self.assertIn(self.failed_text(merge), self.ran(1, "reconcile", "j"))
        self.assertEqual(self.checks("proof-merged"), [self.row_of(0, merge[:12])])
        self.assertDidNotPass(merge)
        self.set_detail("pr #1 merge ")
        self.assertIn("its merge commit is not known", self.shown())

    def test_only_the_newest_merge_of_a_promise_counts(self):
        self.queued()
        self.push_main("src/late1.txt", "x\n")
        merge = self.complete()
        self.ork("reconcile", "j")
        self.assertDidNotPass(merge)
        self.gh(require_checks=False)
        aid = self.approved(("S-1", self.proof(n=2)), n=2)["attempt"]
        self.ran(0, "land", aid)
        self.assertBuilt("j T2")
        self.assertNoProofLine(self.ran(0, "reconcile", "j"))
        self.assertBuilt("j T2")


class Issue385Gitea(MergeBase, harness.GiteaBase):
    landing = "gitea"

    def merged_by_a_person(self, moved=None):
        self.approved(("S-1", self.command))
        self.ork("land", self.aid, "--no-merge")
        if moved:
            self.push_main(moved, "x\n")
        self.gitea.merge(1)
        return self.tip()

    def test_a_person_merges_after_the_base_broke_the_proof(self):
        merge = self.merged_by_a_person("src/late1.txt")
        out = self.ran(1, "reconcile", "j")
        self.assertIn("j/T1.1: pr_open -> merged", out)
        self.assertIn(self.failed_text(merge), out)
        self.assertDidNotPass(merge)
        self.assertEqual(self.detail(), f"pr #1 merge {merge}")

    def test_a_person_merges_the_tried_tree(self):
        merge = self.merged_by_a_person()
        self.assertNoProofLine(self.ran(0, "reconcile", "j"))
        self.assertBuilt()
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, merge)])

    def test_the_base_moves_right_before_the_merge_of_land(self):
        def late(method, path):
            if method == "POST" and path.endswith("/merge"):
                self.push_main("src/late1.txt", "x\n")

        self.approved(("S-1", self.command))
        self.gitea.hook = late
        out, merge = self.ran(2, "land", self.aid), self.tip()
        self.assertIn("MERGED j/T1.1 as PR #1", out)
        self.assertIn(self.failed_text(merge), out)
        self.assertDidNotPass(merge)

    def test_a_merge_commit_gitea_does_not_name(self):
        self.merged_by_a_person()
        self.gitea.prs[1]["merge_commit_sha"] = None
        self.ran(0, "reconcile", "j")
        self.assertEqual(self.detail(), "pr #1 merge unknown")
        self.assertIn("its merge commit is not known", self.shown())


class Issue385Local(MergeBase):
    landing = "local"

    def landed(self):
        self.approved(("S-1", self.command))
        return self.ran(1, "land", self.aid)

    def status(self, pid="S-1"):
        c = self.connect()
        try:
            return spec.status(c, spec.promise_row(c, pid))
        finally:
            c.close()

    def without_the_repository(self):
        """The status is the same while the folder of the repository is not there."""
        before = self.status()
        os.rename(self.repo, self.repo + "-away")
        try:
            self.assertEqual(self.status(), before)
        finally:
            os.rename(self.repo + "-away", self.repo)
        return before

    def test_right_after_the_trial(self):
        self.assertNoProofLine(self.landed())
        self.assertBuilt()
        self.assertEqual(self.detail(), f"local merge {self.base()}")
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, self.base())])
        self.assertEqual(self.without_the_repository(), ("built", "j T1"))

    def test_a_commit_on_the_base_while_the_trial_runs(self):
        self.approved(("S-1", self.command))
        self.suite(f"cd {shlex.quote(self.repo)} && if test ! -f src/late1.txt; then echo x > src/late1.txt && "
                   "git add src/late1.txt && git commit -qm late; fi")
        out = self.ran(1, "land", self.aid, code=1)
        late = self.base()
        self.assertRegex(out, "j/T1.1 not merged: base moved since the trial: .*; run ork land j/T1.1 for a new trial; it stays approved")
        self.assertEqual(self.attempt()[0], "approved")
        self.assertIn("the proof of S-1 failed on the newest base", self.ran(1, "land", self.aid, code=1))
        self.assertEqual((self.attempt()[0], self.base()), ("failed", late))

    def test_a_trial_that_does_not_pass_records_nothing(self):
        self.approved(("S-1", self.command), ("S-2", f"{self.red_proof} && true"))
        self.commit_main("src/late1.txt")
        self.ork("land", self.aid, code=1)
        self.assertEqual(self.checks("proof-trial"), [])

    def test_a_trial_hook_records_nothing(self):
        self.approved(("S-1", self.command))
        c = self.connect()
        self.addCleanup(c.close)
        trial_mod.trial_gate(c, core.get_job(c, "j"), core.get_attempt(c, self.aid), lambda *a: (True, self.base(), None))
        self.assertEqual(self.checks("proof-trial"), [])

    def test_naming_an_owed_proof_runs_nothing(self):
        self.assertEqual([(p.name, p.default) for p in inspect.signature(mergeproof.prove_merges).parameters.values()],
                         [("c", inspect.Parameter.empty), ("job", inspect.Parameter.empty), ("n", None), ("run", True)])
        self.landed()
        self.q("DELETE FROM checks WHERE kind IN ('proof-trial','proof-merged')")
        c, runs = self.connect(), self.runs()
        self.addCleanup(c.close)
        job = core.get_job(c, "j")
        with mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            self.assertEqual(mergeproof.prove_merges(c, job, 2, run=False), [])
            self.assertEqual(mergeproof.prove_merges(c, job, run=False),
                             [f"S-1 is unproven: no passed trial of the merge commit {self.base()[:12]} is recorded; "
                              "run ork reconcile j"])
        self.assertEqual((self.runs(), self.checks("proof-merged")), (runs, []))

    def test_owed_runs(self):
        self.add("S", "five")
        self.approve()
        base, head, full = "b" * 40, "c" * 40, "d" * 40

        def merged(job, n, pid, detail, kinds=("proof-red", "proof-green")):
            command, aid = f"make {pid} {job}{n}", f"{job}/T{n}.1"
            self.q("INSERT INTO tasks(job, n, title, state) VALUES(?,?,'t','running')", job, n)
            self.q("INSERT INTO attempts(id, job, n, a, role, base_sha, head, state) VALUES(?,?,?,1,'implement',?,?,"
                   "'merged')", aid, job, n, base, head)
            self.q("INSERT INTO task_promises VALUES(?,?,?,?)", job, n, pid, command)
            self.q("INSERT INTO events VALUES('',?,?,'merged',?)", job, aid, detail)
            for kind in kinds:
                sha = {"proof-red": base, "proof-green": head, "proof-merged": full}[kind]
                self.q("INSERT INTO checks VALUES(?,?,?,?,1,?,'')", job, n, kind, proof.key(pid, command), sha)

        merged("j", 1, "S-1", f"pr #1 merge {full}", ("proof-red", "proof-green", "proof-merged"))
        merged("j", 2, "S-2", f"pr #2 merge {full}", ("proof-red",))
        merged("j", 3, "S-3", f"pr #3 merge {full}")
        merged("j", 4, "S-4", "pr #4 merge unknown")
        merged("j", 5, "S-5", f"pr #5 merge {full}")
        merged("k", 1, "S-5", f"pr #6 merge {full}")
        c = self.connect()
        self.addCleanup(c.close)
        self.assertEqual([self.status(f"S-{n}")[0] for n in range(1, 6)], ["built"] + ["unproven"] * 4)
        self.assertEqual(spec.owed_runs(c, "j"), [(3, "S-3", "make S-3 j3", full)])
        self.assertEqual(spec.owed_runs(c, "k"), [(1, "S-5", "make S-5 k1", full)])
        self.ork("spec", "drop", "S-3", "--why", "r")
        self.assertEqual(spec.owed_runs(c, "j"), [])

    def test_merge_commit(self):
        pick = random.Random(385)
        for _ in range(200):
            full = "".join(pick.choices("0123456789abcdef", k=40))
            for start in ("local", f"pr #{pick.randrange(1, 999)}"):
                self.assertEqual(proof.merge_commit(f"{start} merge {full}"), full)
                self.assertEqual(proof.merge_commit(f"{start} merge unknown"), "unknown")
                self.assertIsNone(proof.merge_commit(f"{start} merge {full[:12]}"))
                self.assertIsNone(proof.merge_commit(f"{start} merge "))
                self.assertIsNone(proof.merge_commit(f"{start} {full}"))
        for detail in ("", None, "merge", "unknown"):
            self.assertIsNone(proof.merge_commit(detail))

    def test_the_newest_row_at_the_commit_decides(self):
        pick, commits = random.Random(385), ("a" * 40, "b" * 40)
        c = self.connect()
        self.addCleanup(c.close)
        this = c, "j", 1, "S-1", "make a"
        self.assertEqual(proof.merge_evidence(*this, None), "")
        newest = {}
        for _ in range(60):
            for commit in commits:
                self.assertEqual(proof.merge_evidence(*this, commit) == "", newest.get(commit, 0) == 1)
            commit, ok = pick.choice(commits), pick.randrange(2)
            newest[commit] = ok
            self.q("INSERT INTO checks VALUES('j',1,'proof-merged',?,?,?,'')", self.key("S-1", "make a"), ok, commit)
        self.assertNotEqual(proof.merge_evidence(*this, "unknown"), "")
        self.assertEqual(proof.merge_evidence(*this, None), "")


class Issue385Loop(harness.Proofs, harness.SyncBase):
    def begin(self, **knobs):
        """L1 in its land phase, T1 covers S-1 and its head is proof-green."""
        self.counter = os.path.join(self.d, "runs")
        self.command = (f"{{ echo run >> {shlex.quote(self.counter)}; }} 2>/dev/null; test -f src/land.txt && "
                        "test ! -e src/late1.txt")
        self.gh(**knobs)
        head = self.approved()[2]
        self.cover(self.command)
        self.key = proof.key("S-1", self.command)
        self.sql("INSERT INTO checks VALUES('j', 1, 'proof-green', ?, 1, ?, '2026-01-01 00:00')", self.key, head)
        self.scenario("distill", [{"hang": True}])

    def merged_by_a_person(self, moved=None):
        """The loop waits for the merge of PR 1, a person merges it and the loop goes on; the merge commit."""
        self.begin(require_checks=True)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.proof_runs(), [self.command])
        if moved:
            self.push_other(moved, "x\n")
        subprocess.run([self.env["ORK_GH"], "complete", "1"], env=self.env, check=True, capture_output=True)
        self.advance(10)
        self.drive(6)
        return self.tip()

    def tip(self, ref="main"):
        return harness.run("git", "--git-dir", self.origin, "rev-parse", ref)

    def assertLanded(self, how):
        """The loop distills after one proof run, and event, notification and verdict say how it landed."""
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.proof_runs(), [self.command])
        self.assertEqual(self.events("landed"), [f"attempt j/T1.1: {how}"])
        texts = [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]
        self.assertEqual(texts, [f"L1 j T1 landed: {how}"])
        [(seq,)] = self.sql("SELECT max(seq) FROM loop_units WHERE role='land'")
        self.assertEqual(json.loads(harness.read_file(os.path.join(self.udir(1, seq), "out.json"))),
                         {"event": "merged", "detail": how})

    def test_the_loop_merges_itself(self):
        self.begin()
        self.drive(5)
        self.assertLanded("PR #1 merged")
        self.assertIn("    built: j T1\n", self.ork("spec", "show", "S"))
        self.assertEqual(self.rows("proof-trial"), [(self.key, 1, self.tip("main^{tree}"))])
        self.assertEqual(self.rows("proof-merged"), [(self.key, 1, self.tip())])

    def test_a_person_merges_the_tried_tree(self):
        merge = self.merged_by_a_person()
        self.assertLanded("PR #1 merged")
        self.assertIn("    built: j T1\n", self.ork("spec", "show", "S"))
        self.assertEqual(self.rows("proof-merged"), [(self.key, 1, merge)])

    def test_a_person_merges_after_the_base_broke_the_proof(self):
        merge = self.merged_by_a_person("src/late1.txt")
        short = merge[:12]
        self.assertLanded(f"PR #1 merged; S-1 is unproven: no passed trial of the merge commit {short} is recorded; "
                          "run ork reconcile j")
        self.assertIn(f"its proof was not run at the merge commit {short}: run ork reconcile j",
                      self.ork("spec", "show", "S"))
        self.assertEqual(self.rows("proof-merged"), [])
        before = len(harness.read_file(self.counter).splitlines())
        self.assertIn(f"S-1 is unproven: its proof failed at the merge commit {short} (j T1):",
                      self.ork("reconcile", "j"))
        self.assertEqual(len(harness.read_file(self.counter).splitlines()), before + 1)
        self.assertEqual(self.rows("proof-merged"), [(self.key, 0, merge)])
        self.assertIn(f"its proof did not pass at the merge commit {short}", self.ork("spec", "show", "S"))


class Issue430Signals(unittest.TestCase):
    """A second signal never leaves the command of sh_limited running, at whatever line of it the signal arrives
    (#430)."""
    def setUp(self):
        for number in (signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, number, signal.signal(number, signal.SIG_DFL))

    def hung_up(self, n, end):
        """Run sh_limited, whose wait end() ends, and send SIGHUP at the n-th line of it after that: whether SIGHUP
        was sent, whether the command was reaped, and what sh_limited raised."""
        made, waited, lines, sent = [], [], [], []

        class Ended(subprocess.Popen):
            def __init__(popen, *args, **kwargs):
                super().__init__(*args, **kwargs)
                made.append(popen)

            def communicate(popen, *args, **kwargs):
                waited.append(True)
                end()
                return super().communicate(*args, **kwargs)

        def trace(frame, event, arg):
            if frame.f_code is not prepare.sh_limited.__code__:
                return None
            if event == "line" and waited:
                lines.append(frame.f_lineno)
                if len(lines) == n and signal.getsignal(signal.SIGHUP) != signal.SIG_DFL:
                    sent.append(n)
                    os.kill(os.getpid(), signal.SIGHUP)
            return trace

        with mock.patch.object(core.subprocess, "Popen", Ended), \
                self.assertRaises((SystemExit, core.Failed)) as caught:
            old = sys.gettrace()
            sys.settrace(trace)
            try:
                prepare.sh_limited("sleep 60", harness.HERE, 1)
            finally:
                sys.settrace(old)
        [p] = made
        reaped = p.returncode is not None
        if not reaped:
            os.killpg(p.pid, signal.SIGKILL)
            p.stdout.close()
            p.wait()
        return bool(sent), reaped, caught.exception

    def sweep(self, end, code):
        """SIGHUP at every line after the wait: the command is gone and ork exits with code. What sh_limited raised
        when no SIGHUP was sent any more."""
        n = 1
        while True:
            sent, reaped, raised = self.hung_up(n, end)
            with self.subTest(n=n):
                self.assertTrue(reaped, "the command is still running")
                if sent:
                    self.assertEqual(getattr(raised, "code", raised), code)
            if not sent:
                self.assertGreater(n, 1, "no SIGHUP was sent")
                return raised
            n += 1

    def test_a_second_signal_after_the_first(self):
        raised = self.sweep(lambda: os.kill(os.getpid(), signal.SIGTERM), 143)
        self.assertEqual(getattr(raised, "code", raised), 143)

    def test_a_signal_after_the_time_limit(self):
        def end():
            raise subprocess.TimeoutExpired("sleep 60", 30)

        self.assertIsInstance(self.sweep(end, 129), core.Failed)


class Issue418ReconcileHang(MergeBase):
    """Reconcile settles every job before it runs a proof, and a proof at a merge commit has a time limit (#418). The
    proof of S-1 also sources the file `hook`, once a test has written it."""
    landing = "pr"
    complete_pr = Issue385GitHub.complete
    pushed_at_merge = Issue385GitHub.pushed_at_merge

    def hooked(self, command):
        hook = shlex.quote(os.path.join(self.d, "hook"))
        return f"{command} && if test -f {hook}; then . {hook}; fi"

    def setUp(self):
        super().setUp()
        self.command = self.hooked(self.proof())
        self.state_dir = self.env["ORK_STATE"]

    def path_of(self, name):
        return os.path.join(self.d, name)

    def hook(self, text):
        with open(self.path_of("hook"), "w") as f:
            f.write(text + "\n")

    def merge(self, pr=1):
        subprocess.run([self.env["ORK_GH"], "complete", str(pr)], env=self.env, check=True, capture_output=True)
        return self.tip()

    def queued(self):
        """T1 of j landed, but GitHub refused the merge: its PR is open."""
        self.gh(require_checks=True)
        self.approved(("S-1", self.command))
        self.assertIn("PR #1 not merged", self.ork("land", self.aid, code=1))

    def owed(self):
        """j's PR is merged on a moved base, so the proof of S-1 is owed at the merge commit."""
        self.queued()
        self.push_main("src/other.txt", "x\n")
        return self.merge()

    def second_job(self):
        self.ork("plan-new", "Other job", "--id", "k")
        self.ork("plan-set", "k", "--repo", self.repo, "--landing", "pr", "--suite", "test -f a.txt",
                 "--done", "test -f a.txt", "--done-cond", "a.txt exists")
        self.ork("plan-move", "k", "next")
        self.ork("preflight", "k")

    def landed_k(self, n=1, covers=(), args=("--no-merge",), code=0):
        """T<n> of job k with a PR; its attempt."""
        brief = self.path_of(f"brief-k{n}.md")
        with open(brief, "w") as f:
            f.write(harness.read_file(self.brief) + "".join(self.line(pid, command) + "\n" for pid, command in covers))
        cover_args = [x for pid, command in covers for x in ("--covers", f"{pid}={command}")]
        self.ork("task-add", "k", str(n), "--title", f"task {n}", "--accept", f"test -f src/k{n}.txt",
                 "--brief", brief, *cover_args)
        self.ork("brief-check", "k", str(n))
        at = json.loads(self.ork("attempt-new", "k", str(n)))
        self.ork("dispatch", at["attempt"])
        self.work(at["wt"], f"src/k{n}.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--round", "1", "--verdict", "pass")
        self.ork("land", at["attempt"], *args, code=code)
        return at

    @contextlib.contextmanager
    def patched(self, limit=None):
        """ork in this process, as self.ork would run it, with this time limit."""
        patches = [mock.patch.dict(os.environ, self.env, clear=True),
                   mock.patch.object(core, "STATE", self.state_dir), mock.patch.object(core, "STATE", self.state_dir),
                   mock.patch.object(core, "BRIEFS", self.env["ORK_BRIEFS"]),
                   mock.patch.object(core, "GH", self.env["ORK_GH"])]
        if limit is not None:
            patches.append(mock.patch.object(mergeproof, "MERGE_PROOF_LIMIT_S", limit))
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            yield

    def main(self, *args, limit=None):
        out = io.StringIO()
        with self.patched(limit), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            started = time.monotonic()
            code = cli.main(list(args))
        self.assertLess(time.monotonic() - started, 40, out.getvalue())
        self.assertEqual(code, 0, out.getvalue())
        return out.getvalue()

    def stopped_line(self, commit, pid="S-1"):
        return (f"{pid} is unproven: its proof could not run at the merge commit {commit[:12]}: the proof ran longer "
                "than 0.02 minutes and was stopped")

    def child_then_sleep(self, then="true"):
        self.hook(f"sleep 60 & echo $! > {shlex.quote(self.path_of('child'))}; {then}; sleep 60")

    def alive(self, pid):
        try:
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except (FileNotFoundError, ProcessLookupError):
            return False

    def assertNothingLeft(self):
        pid = int(harness.read_file(self.path_of("child")))
        end = time.monotonic() + 10
        while self.alive(pid) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(self.alive(pid), "the child of the proof is still running")
        trial = os.path.join(self.state_dir, "trial")
        self.assertEqual(os.listdir(trial), [])
        self.assertNotIn(trial, harness.run("git", "-C", self.repo, "worktree", "list"))

    def handlers(self):
        return [signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)]

    def handler(self, number, value):
        self.addCleanup(signal.signal, number, signal.signal(number, value))

    def test_every_job_is_settled_before_a_proof_runs(self):
        self.queued()
        self.second_job()
        self.landed_k()
        self.push_main("src/other.txt", "x\n")
        self.merge(1)
        self.merge(2)
        code = ("import sqlite3, sys; c = sqlite3.connect(sys.argv[1], timeout=10); "
                "print(c.execute(\"SELECT state FROM attempts WHERE job='k'\").fetchone()[0])")
        self.hook(f"{shlex.quote(sys.executable)} -I -c {shlex.quote(code)} "
                  f"{shlex.quote(os.path.join(self.state_dir, 'ork.db'))} > {shlex.quote(self.path_of('seen'))}")
        self.ran(1, "reconcile")
        self.assertEqual(harness.read_file(self.path_of("seen")), "cleaned\n")
        self.assertBuilt("j T1 (not checked since the last merge)")

    def test_the_limit(self):
        self.assertEqual(mergeproof.MERGE_PROOF_LIMIT_S, 1800)

    def test_a_hanging_proof_is_stopped_and_records_nothing(self):
        merge = self.owed()
        self.child_then_sleep()
        before = self.handlers()
        out = self.main("reconcile", "j", limit=1.2)
        self.assertIn(self.stopped_line(merge), out.splitlines())
        self.assertEqual(self.handlers(), before)
        self.assertNothingLeft()
        self.assertEqual(self.checks("proof-merged"), [])
        self.assertEqual(self.attempt()[0], "cleaned")
        self.assertNotRun(merge)
        os.remove(self.path_of("hook"))
        self.assertIn(self.passed_text(merge), self.ran(1, "reconcile", "j"))
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, merge)])
        self.assertBuilt()

    def test_the_output_of_a_stopped_proof_is_not_waited_for(self):
        merge = self.owed()
        detached = self.path_of("detached")
        self.hook(f"printf '\\377'; setsid sleep 60 & echo $! > {shlex.quote(detached)}; sleep 60")

        def kill():
            with contextlib.suppress(OSError, ValueError):
                os.kill(int(harness.read_file(detached)), signal.SIGKILL)

        self.addCleanup(kill)
        self.assertIn(self.stopped_line(merge), self.main("reconcile", "j", limit=1.2).splitlines())
        self.assertEqual(self.checks("proof-merged"), [])

    def test_a_stopped_proof_does_not_stop_the_next(self):
        self.queued()
        self.second_job()
        second = "test -f src/k1.txt"
        at = self.landed_k(covers=[("S-2", second)], args=(), code=1)
        self.push_main("src/other.txt", "x\n")
        first = self.merge(1)
        merge = self.merge(2)
        self.hook("sleep 60")
        out = self.main("reconcile", limit=1.2)
        self.assertIn(self.stopped_line(first), out.splitlines())
        self.assertIn(f"the proof of S-2 passed at the merge commit {merge[:12]} (k T1)", out)
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, merge, "S-2", second)])
        self.assertEqual(self.attempt(at["attempt"])[0], "cleaned")

    def test_land_stops_a_hanging_proof(self):
        self.approved(("S-1", self.command))
        self.pushed_at_merge("src/other.txt")
        self.hook("if test -f src/other.txt; then sleep 60; fi")
        out = self.main("land", self.aid, limit=1.2)
        merge = self.tip()
        self.assertLess(out.index("MERGED j/T1.1 as PR #1"), out.index(self.stopped_line(merge)))
        self.assertEqual(self.checks("proof-merged"), [])
        self.assertEqual(self.attempt()[0], "merged")

    def test_a_proof_that_ends_in_time_keeps_its_exit_code_and_output(self):
        self.command = self.hooked(self.proof("echo oops >&2; false"))
        self.queued()
        self.push_main("src/late1.txt", "x\n")
        merge = self.merge()
        out = self.ran(1, "reconcile", "j")
        self.assertIn(self.failed_text(merge) + "oops\n", out)
        self.assertEqual(self.checks("proof-merged"), [self.row_of(0, merge)])
        self.assertDidNotPass(merge)

    def test_the_proof_runs_at_the_merge_commit_that_holds(self):
        self.queued()
        self.push_main("src/other.txt", "x\n")
        merge = self.merge()
        self.push_main("src/late1.txt", "x\n")
        self.ran(1, "reconcile", "j")
        self.assertBuilt()
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, merge)])

    def test_the_proof_runs_at_the_merge_commit_that_does_not_hold(self):
        self.command = self.hooked(self.proof("test -f src/fix.txt"))
        self.queued()
        self.push_main("src/late1.txt", "x\n")
        merge = self.merge()
        self.push_main("src/fix.txt", "x\n")
        self.ran(1, "reconcile", "j")
        self.assertDidNotPass(merge)
        self.assertEqual(self.checks("proof-merged"), [self.row_of(0, merge)])

    def signalled(self, name, raised):
        self.owed()
        self.child_then_sleep(f"kill -{name} $PPID")
        before, started = self.handlers(), time.monotonic()
        with self.assertRaises(raised) as caught:
            self.main("reconcile", "j")
        self.assertLess(time.monotonic() - started, 40)
        self.assertEqual(self.handlers(), before)
        self.assertNothingLeft()
        self.assertEqual(self.checks("proof-merged"), [])
        return caught.exception

    def test_sigterm_stops_the_proof(self):
        self.handler(signal.SIGTERM, signal.SIG_DFL)
        self.assertEqual(self.signalled("TERM", SystemExit).code, 143)

    def test_sighup_stops_the_proof(self):
        self.handler(signal.SIGHUP, signal.SIG_DFL)
        self.assertEqual(self.signalled("HUP", SystemExit).code, 129)

    def test_ctrl_c_stops_the_proof(self):
        self.handler(signal.SIGINT, signal.default_int_handler)
        self.signalled("INT", KeyboardInterrupt)

    def test_a_signal_while_the_proof_is_started_stops_it(self):
        self.owed()
        self.child_then_sleep()
        child, real = self.path_of("child"), prepare.sh_limited
        for number, usual, raised, code in ((signal.SIGTERM, signal.SIG_DFL, SystemExit, 143),
                                            (signal.SIGHUP, signal.SIG_DFL, SystemExit, 129),
                                            (signal.SIGINT, signal.default_int_handler, KeyboardInterrupt, None)):
            class Signalled(subprocess.Popen):
                def __init__(popen, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    end = time.monotonic() + 30
                    while not (os.path.exists(child) and harness.read_file(child).endswith("\n")) and time.monotonic() < end:
                        time.sleep(0.05)
                    os.kill(os.getpid(), number)

            def started(*args):
                with mock.patch.object(core.subprocess, "Popen", Signalled):
                    return real(*args)

            with self.subTest(number.name):
                self.handler(number, usual)
                before, began = self.handlers(), time.monotonic()
                with mock.patch.object(prepare, "sh_limited", started), self.assertRaises(raised) as caught:
                    self.main("reconcile", "j")
                self.assertLess(time.monotonic() - began, 40)
                self.assertEqual(getattr(caught.exception, "code", None), code)
                self.assertEqual(self.handlers(), before)
                self.assertNothingLeft()
                self.assertEqual(self.checks("proof-merged"), [])
                os.remove(child)

    def test_a_signal_while_the_limit_is_cleaned_up_ends_ork(self):
        self.owed()
        self.child_then_sleep()
        self.handler(signal.SIGTERM, signal.SIG_DFL)
        before, real = self.handlers(), prepare.sh_limited

        class Signalled(subprocess.Popen):
            def wait(popen, *args, **kwargs):
                if not args and not kwargs:
                    os.kill(os.getpid(), signal.SIGTERM)
                return super().wait(*args, **kwargs)

        def limited(*args):
            with mock.patch.object(core.subprocess, "Popen", Signalled):
                return real(*args)

        with mock.patch.object(prepare, "sh_limited", limited), self.assertRaises(SystemExit) as caught:
            self.main("reconcile", "j", limit=1.2)
        self.assertEqual(caught.exception.code, 143)
        self.assertEqual(self.handlers(), before)
        self.assertNothingLeft()
        self.assertEqual(self.checks("proof-merged"), [])

    def test_an_ignored_signal_stays_ignored(self):
        self.handler(signal.SIGHUP, signal.SIG_IGN)
        self.owed()
        self.hook("kill -HUP $PPID")
        before = self.handlers()
        self.main("reconcile", "j")
        self.assertEqual(self.handlers(), before)
        self.assertBuilt()

    def locked_k(self, tasks=1):
        """Job k with this many merged PRs, the worktree of the last one locked."""
        self.second_job()
        attempts = [self.landed_k(n) for n in range(1, tasks + 1)]
        for n in range(tasks):
            self.merge(2 + n)
        harness.run("git", "-C", self.repo, "worktree", "lock", attempts[-1]["wt"])

    def test_a_failed_settle_does_not_keep_the_proofs_from_running(self):
        merge = self.owed()
        self.locked_k()
        out = self.ran(1, "reconcile", code=1)
        self.assertIn("locked", out)
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, merge)])

    def test_a_failed_settle_is_named_before_the_proofs(self):
        merge = self.owed()
        self.locked_k()
        out = io.StringIO()
        with self.patched(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(["reconcile"])
        self.assertEqual(code, 1, out.getvalue())
        before, passed, error = out.getvalue().partition(self.passed_text(merge) + "\n")
        self.assertTrue(passed, out.getvalue())
        reminder, _, error = error.partition("\n")
        self.assertEqual(reminder, "1 built promises are not checked since the last merge: ork spec recheck "
                                   + os.path.realpath(self.repo))
        self.assertIn("locked", error)
        self.assertGreater(len(error.splitlines()), 1, error)
        self.assertIn(f"a job could not be settled, the proofs run first: {error.splitlines()[0]}",
                      before.splitlines())

    def test_a_failed_settle_is_rolled_back_before_the_proofs(self):
        probe = self.path_of("probe.py")
        with open(probe, "w") as f:
            f.write(WRITE_PROBE)
        merge = self.owed()
        self.locked_k(tasks=2)
        self.hook(" ".join(map(shlex.quote, (sys.executable, "-I", probe, self.d, self.state_dir))))
        self.ran(1, "reconcile", code=1)
        self.assertEqual(json.loads(harness.read_file(self.path_of("seen"))), {"held": [], "first": "cleaned"})
        self.assertEqual(self.checks("proof-merged"), [self.row_of(1, merge)])
        self.assertEqual(self.attempt("k/T1.1")[0], "cleaned")

    def test_setup_and_the_other_proof_runs_have_no_limit(self):
        merge = self.owed()
        self.ork("plan-set", "j", "--setup", "sleep 1.2")
        self.assertIn(self.passed_text(merge), self.main("reconcile", "j", limit=1))
        self.assertBuilt()
        with self.patched(limit=1):
            c = schema.db()
            self.addCleanup(c.close)
            self.assertEqual(proofs.proof_run(core.get_job(c, "j"), merge, "sleep 1.2; echo done"), (None, 0, "done\n"))


if __name__ == "__main__":
    unittest.main()
