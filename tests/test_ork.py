#!/usr/bin/env python3
"""Tests for ork.py against a scratch repo with a bare origin and a fake gh.
Run: python3 -I tests/test_ork.py -v"""
import io, json, os, shutil, subprocess, sys, tempfile, unittest
sys.dont_write_bytecode = True
from contextlib import redirect_stdout, redirect_stderr

HERE = os.path.dirname(os.path.abspath(__file__))
ORK = os.path.join(os.path.dirname(HERE), "scripts", "ork.py")


def run(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Base(unittest.TestCase):
    landing = "pr"

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="ork-test-")
        self.origin = os.path.join(self.d, "origin.git")
        self.repo = os.path.join(self.d, "repo")
        run("git", "init", "-q", "--bare", "-b", "main", self.origin)
        run("git", "init", "-q", "-b", "main", self.repo)
        g = lambda *a: run("git", "-C", self.repo, *a)
        g("config", "user.name", "t"); g("config", "user.email", "t@t")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("a\n")
        os.makedirs(os.path.join(self.repo, "src"))
        with open(os.path.join(self.repo, "src", "m.txt"), "w") as f:
            f.write("m\n")
        g("add", "."); g("commit", "-qm", "init")
        g("remote", "add", "origin", self.origin); g("push", "-q", "origin", "main")
        fake = os.path.join(self.d, "gh")
        with open(fake, "w") as f:
            f.write(f"#!/bin/sh\nexec {sys.executable} {os.path.join(HERE, 'fake_gh.py')} \"$@\"\n")
        os.chmod(fake, 0o755)
        self.env = dict(os.environ, ORK_STATE=os.path.join(self.d, "state"),
                        ORK_WORKTREES=os.path.join(self.d, "wts"), ORK_GH=fake,
                        FAKE_GH_STATE=os.path.join(self.d, "gh.json"), FAKE_ORIGIN=self.origin,
                        ORK_GITEA_ENV=os.path.join(self.d, "gitea.env"), ORK_BRIEFS=os.path.join(self.d, "briefs"),
                        GIT_AUTHOR_NAME="w", GIT_AUTHOR_EMAIL="w@w", GIT_COMMITTER_NAME="w",
                        GIT_COMMITTER_EMAIL="w@w")
        self.env.pop("FAKE_GH_REQUIRE_CHECKS", None)
        self.brief = os.path.join(self.d, "brief.md")
        with open(self.brief, "w") as f:
            f.write("ROLE: implement\nTASK: add a file\nEDIT: src/*\nCREATE: none\nACCEPT: see task\n")
        self.ork("plan-new", "Test job", "--id", "j")
        self.ork("plan-set", "j", "--repo", self.repo, "--landing", self.landing, "--suite", "test -f a.txt",
                 "--done", "test -f a.txt", "--done-cond", "a.txt exists")
        self.ork("plan-move", "j", "next")
        if self.landing != "gitea":  # GiteaBase runs it once its fake server is up
            self.ork("preflight", "j")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def ork(self, *a, code=0):
        p = subprocess.run([sys.executable, ORK, *a], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, f"ork {' '.join(a)}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def task(self, n, after=""):
        self.ork("task-add", "j", str(n), "--title", f"task {n}", "--accept", f"test -f src/t{n}.txt",
                 "--after", after, "--brief", self.brief)

    def start(self, n, dispatch=True):
        if dispatch:
            self.ork("brief-check", "j", str(n))
        at = json.loads(self.ork("attempt-new", "j", str(n)))
        if dispatch:
            self.ork("dispatch", at["attempt"])
        return at

    def review(self, attempt, *args, code=0):
        self.ork("dispatch", attempt, "--role", "review", *(
            ["--previous-blockers", self.brief] if "2" in args[:2] else []))
        return self.ork("review", attempt, *args, code=code)

    def work(self, wt, name, text="x\n"):
        with open(os.path.join(wt, *name.split("/")), "w") as f:
            f.write(text)
        subprocess.run(["git", "-C", wt, "add", "-A"], check=True, env=self.env)
        subprocess.run(["git", "-C", wt, "commit", "-qm", f"work {name}"], check=True, env=self.env)
        return run("git", "-C", wt, "rev-parse", "HEAD")

    def through_review(self, n):
        at = self.start(n)
        self.work(at["wt"], f"src/t{n}.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--round", "1", "--verdict", "pass")
        return at

    def branches(self):
        return run("git", "-C", self.repo, "branch", "--list", "ork/*")

    def remote_branches(self):
        return run("git", "--git-dir", self.origin, "branch", "--list", "ork/*")


class PRFlow(Base):
    def test_happy_path_with_dependency_and_cleanup(self):
        self.task(1); self.task(2, after="1")
        self.assertIn("T1", self.ork("ready", "j"))
        self.assertNotIn("T2", self.ork("ready", "j"))
        at = self.through_review(1)
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertIn("T2", self.ork("ready", "j"))
        out = self.ork("reconcile", "j")
        self.assertIn("remove j/T1.1", out)
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertEqual(self.branches(), "")
        self.assertEqual(self.remote_branches(), "")

    def test_review_round_limit(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.assertIn("BLOCKED r1", self.review(at["attempt"], "--round", "1", "--verdict", "block",
                                              "--blockers", "1"))
        self.ork("review", at["attempt"], "--round", "2", "--verdict", "pass", code=3)  # verify first
        self.work(at["wt"], "src/t1.txt", "fixed\n")
        self.ork("verify", at["attempt"])
        self.assertIn("Parked", self.review(at["attempt"], "--round", "2", "--verdict", "block"))
        self.assertIn("round limit", self.ork("review", at["attempt"], "--round", "3", "--verdict", "pass",
                                               code=3))

    def test_scope_violation(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.work(at["wt"], "a.txt", "changed\n")
        self.assertIn("outside EDIT/CREATE: a.txt", self.ork("verify", at["attempt"], code=1))

    def test_parent_written_by_worker(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        with open(os.path.join(self.repo, "stray.txt"), "w") as f:
            f.write("oops\n")
        self.assertIn("new uncommitted changes since dispatch (a worker wrote there, or you did): stray.txt",
                      self.ork("verify", at["attempt"], code=1))

    def test_moved_tip_blocks_land_and_clean(self):
        self.task(1)
        at = self.through_review(1)
        self.work(at["wt"], "src/t1.txt", "sneaky\n")
        self.assertIn("head moved", self.ork("land", at["attempt"], code=3))
        self.ork("attempt-set", at["attempt"], "--state", "discarded")
        self.assertIn("unreviewed commits", self.ork("clean", at["attempt"]))
        self.assertTrue(os.path.exists(at["wt"]))

    def test_dirty_worktree_is_kept(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("attempt-set", at["attempt"], "--state", "discarded")
        with open(os.path.join(at["wt"], "src", "wip.txt"), "w") as f:
            f.write("wip\n")
        self.assertIn("uncommitted", self.ork("clean", at["attempt"]))
        self.assertTrue(os.path.exists(at["wt"]))

    def test_superseded_waits_for_task_merge(self):
        self.task(1)
        first = self.start(1)
        self.work(first["wt"], "src/t1.txt", "first\n")
        second = self.start(1)
        self.assertIn("superseded, but its task is not merged", self.ork("clean", "--dry-run", "--job", "j"))
        self.work(second["wt"], "src/t1.txt", "second\n")
        self.ork("verify", second["attempt"])
        self.review(second["attempt"], "--round", "1", "--verdict", "pass")
        self.ork("land", second["attempt"])
        self.ork("reconcile", "j")
        self.assertFalse(os.path.exists(first["wt"]))
        self.assertFalse(os.path.exists(second["wt"]))
        self.assertEqual(self.branches(), "")

    def test_squash_merge_cleans_with_recorded_head(self):
        self.task(1)
        at = self.through_review(1)
        self.ork("land", at["attempt"], "--squash")
        self.ork("reconcile", "j")
        self.assertEqual(self.branches(), "")

    def test_pr_number_kept_when_the_move_is_refused(self):  # the next land reuses the PR, no second create
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.env["FAKE_GH_ON_CREATE"] = f"{sys.executable} {ORK} attempt-set {aid} --state kept"
        self.assertIn("kept -> pr_open is not allowed", self.ork("land", aid, code=3))
        del self.env["FAKE_GH_ON_CREATE"]
        self.assertEqual(json.loads(self.ork("attempt-show", aid))["pr"], 1)
        self.ork("verify", aid)
        self.review(aid, "--round", "1", "--verdict", "pass")
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("land", aid))
        with open(self.env["FAKE_GH_STATE"]) as f:
            self.assertEqual(list(json.load(f)["prs"]), ["1"])

    def test_trial_worktree_under_state_dir(self):  # V-B4: never under $TMPDIR
        log = os.path.join(self.d, "pwd.log")
        self.ork("plan-set", "j", "--suite", f"pwd >> {log} && test -f a.txt")
        self.ork("preflight", "j")
        self.task(1)
        at = self.through_review(1)
        with open(log) as f:
            before = len(f.read().splitlines())
        self.env["TMPDIR"] = "/nonexistent"
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        with open(log) as f:
            ran = f.read().splitlines()[before:]
        trial = os.path.join(self.env["ORK_STATE"], "trial")
        self.assertEqual(len(ran), 1)
        self.assertTrue(ran[0].startswith(os.path.join(trial, "p")), ran)
        self.assertEqual(os.listdir(trial), [])

    def test_crash_between_auto_merge_and_clean(self):
        self.env["FAKE_GH_REQUIRE_CHECKS"] = "1"
        self.task(1)
        at = self.through_review(1)
        self.assertIn("auto-merge", self.ork("land", at["attempt"]))
        self.assertIn("pr_open -> pr_open", self.ork("reconcile", "j"))
        subprocess.run([sys.executable, os.path.join(HERE, "fake_gh.py"), "complete", "1"],
                       env=self.env, check=True)
        out = self.ork("reconcile", "j")
        self.assertIn("pr_open -> merged", out)
        self.assertIn("remove j/T1.1", out)

    def test_trial_merge_conflict_fails_attempt(self):
        self.task(1); self.task(2)
        a1 = self.through_review(1)
        a2 = self.start(2)
        self.work(a2["wt"], "src/m.txt", "from t2\n")
        self.work(a2["wt"], "src/t2.txt")
        self.ork("land", a1["attempt"])
        # someone else changes m.txt on main, so T2 conflicts
        other = os.path.join(self.d, "other")
        run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, "src", "m.txt"), "w") as f:
            f.write("from main\n")
        subprocess.run(["git", "-C", other, "commit", "-qam", "main edit"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")
        self.ork("verify", a2["attempt"])
        self.review(a2["attempt"], "--round", "1", "--verdict", "pass")
        self.assertIn("conflict", self.ork("land", a2["attempt"], code=1))

    def test_discard_needs_yes(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.assertIn("would discard", self.ork("discard", "j", code=3))
        self.assertTrue(os.path.exists(at["wt"]))
        self.ork("discard", "j", "--yes", "--reason", "user dropped it")
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertIn("removed", self.ork("log", "j"))

    def test_close_and_show(self):
        self.task(1)
        at = self.through_review(1)
        self.ork("close", "j", code=3)  # not merged yet
        self.ork("land", at["attempt"])
        self.assertIn("Closed: j", self.ork("close", "j"))
        show = self.ork("plan-show", "j")
        self.assertIn("(j · done)", show)
        self.assertIn("T1.1 | thread", show)
        self.assertIn("review r1 | pass", show)

    def test_crashed_planned_attempt_reconciles(self):
        self.task(1)
        sys.path.insert(0, os.path.dirname(ORK))
        os.environ.update({k: v for k, v in self.env.items() if k.startswith("ORK_")})
        import importlib, ork
        importlib.reload(ork)
        c = ork.db()
        c.execute("INSERT INTO attempts(id, job, n, a, role, wt, branch, state, created, updated)"
                  " VALUES('j/T1.9','j',1,9,'implement','/nonexistent','b','planned','x','x')")
        c.commit()
        self.assertIn("planned -> failed", self.ork("reconcile", "j"))


class LandChecks(Base):
    """D15: ork land merges a GitHub PR only once every check on its verified head passed."""
    PENDING = {"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}
    PASS = {"name": "lint", "state": "SUCCESS", "bucket": "pass"}

    def gh(self, pr=None, **knobs):
        """Knobs of the fake gh's state file; with pr, knobs of that PR."""
        path = self.env["FAKE_GH_STATE"]
        s = {"n": 0, "prs": {}}
        if os.path.exists(path):
            with open(path) as f:
                s = json.load(f)
        (s["prs"][str(pr)] if pr else s).update(knobs)
        with open(path, "w") as f:
            json.dump(s, f)
        return s

    def state(self, aid):
        return json.loads(self.ork("attempt-show", aid))["state"]

    def test_pending_waits_and_reconcile_merges_once_all_pass(self):
        self.gh(checks=[self.PENDING, self.PASS])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("PR #1 open, waiting for checks: CI", self.ork("land", aid, "--squash"))
        self.assertEqual(self.state(aid), "pr_open")
        self.assertIn("PR #1 open, waiting for checks: CI", self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.gh(1, checks=[{"name": "CI", "state": "SKIPPED", "bucket": "skipping"}, self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("MERGED j/T1.1 as PR #1", out)
        self.assertIn("remove j/T1.1", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "MERGED")
        self.assertIn("squash", run("git", "--git-dir", self.origin, "log", "-1", "--format=%s", "main"))

    def test_failed_or_cancelled_checks_refuse(self):
        self.gh(checks=[{"name": "CI", "state": "FAILURE", "bucket": "fail"}, self.PASS,
                        {"name": "deploy", "state": "CANCELLED", "bucket": "cancel"}, self.PENDING])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("PR #1 checks failed: CI, deploy", self.ork("land", aid, code=1))
        self.assertEqual(self.state(aid), "pr_open")
        self.assertIn("PR #1 checks failed: CI, deploy", self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")

    def test_no_checks_yet_waits_when_the_head_has_workflows(self):
        os.makedirs(os.path.join(self.repo, ".github", "workflows"))
        with open(os.path.join(self.repo, ".github", "workflows", "ci.yml"), "w") as f:
            f.write("on: pull_request\n")
        run("git", "-C", self.repo, "add", ".")
        run("git", "-C", self.repo, "commit", "-qm", "ci")
        run("git", "-C", self.repo, "push", "-q", "origin", "main")
        self.gh(checks=[])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("PR #1 open, waiting for checks: none posted yet", self.ork("land", aid))
        self.assertIn("waiting for checks: none posted yet", self.ork("reconcile", "j"))
        self.gh(1, checks=[self.PASS])
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("reconcile", "j"))

    def test_no_checks_and_no_workflows_merges_at_once(self):
        self.gh(checks=[])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("land", aid))
        self.assertEqual(self.state(aid), "merged")

    def test_reconcile_refuses_a_moved_head(self):
        self.gh(checks=[self.PENDING])
        self.task(1)
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        self.gh(1, checks=[self.PASS])
        moved = self.work(at["wt"], "src/t1.txt", "after review\n")
        run("git", "-C", at["wt"], "push", "-q", "origin", "HEAD:refs/heads/" + self.gh()["prs"]["1"]["head"])
        self.assertIn(f"PR head {moved[:12]} is not the verified head", self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(at["attempt"]), "pr_open")

    def test_reconcile_leaves_a_no_merge_pr_open(self):
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("not merged (--no-merge)", self.ork("land", aid, "--no-merge"))
        self.assertIn("pr_open -> pr_open", self.ork("reconcile", "j"))
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "pr_open")

    def test_squash_kept_after_failed_checks_rerun(self):
        self.gh(checks=[{"name": "CI", "state": "FAILURE", "bucket": "fail"}])
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("PR #1 checks failed: CI", self.ork("land", aid, "--squash", code=1))
        self.gh(1, checks=[self.PASS])
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("reconcile", "j"))
        self.assertIn("squash", run("git", "--git-dir", self.origin, "log", "-1", "--format=%s", "main"))


class Issue86ReconcileTrial(Base):
    """#86: ork reconcile merges an open GitHub PR only after a fresh trial merge of the verified head on the
    newest base (no conflict, SETUP and the suite green); a failed trial leaves the PR open."""
    PENDING = LandChecks.PENDING
    PASS = LandChecks.PASS
    gh = LandChecks.gh
    state = LandChecks.state

    def setUp(self):
        super().setUp()
        self.counter = os.path.join(self.d, "count")  # one line per suite run, outside every worktree
        self.suite(f"test -f a.txt && echo x >> {self.counter}")
        self.ork("preflight", "j")

    def suite(self, cmd):
        self.ork("plan-set", "j", "--suite", cmd)

    def count(self):
        try:
            with open(self.counter) as f:
                return len(f.read().splitlines())
        except FileNotFoundError:
            return 0

    def reviewed(self, n, *files):
        at = self.start(n)
        for name, text in files:
            self.work(at["wt"], name, text)
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--round", "1", "--verdict", "pass")
        return at

    def push_main(self, name, text):
        other = tempfile.mkdtemp(dir=self.d)
        run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, *name.split("/")), "w") as f:
            f.write(text)
        subprocess.run(["git", "-C", other, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", other, "commit", "-qm", f"main edit {name}"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")

    def pr_state(self, n=1):
        return self.gh()["prs"][str(n)]["state"]

    def head_in_main(self, aid):
        head = json.loads(self.ork("attempt-show", aid))["head"]
        return subprocess.run(["git", "--git-dir", self.origin, "merge-base", "--is-ancestor", head, "main"]
                              ).returncode == 0

    def pending_land(self, *files, flag="--squash"):
        self.gh(checks=[self.PENDING, self.PASS])
        self.task(1)
        at = self.reviewed(1, *files)
        self.assertIn("PR #1 open, waiting for checks: CI", self.ork("land", at["attempt"], flag))
        self.assertEqual(self.state(at["attempt"]), "pr_open")
        return at["attempt"]

    def test_conflict_on_the_newest_base_fails_the_attempt(self):
        aid = self.pending_land(("src/m.txt", "from t1\n"), ("src/t1.txt", "x\n"))
        self.push_main("src/m.txt", "from main\n")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("conflict with the newest base", out)
        self.assertNotIn("MERGED", out)
        self.assertEqual(self.pr_state(), "OPEN")
        self.assertFalse(self.head_in_main(aid))
        self.assertEqual(self.state(aid), "failed")
        self.assertIn("conflict with the newest base", json.loads(self.ork("attempt-show", aid))["note"])

    def test_red_suite_on_the_newest_base_fails_the_attempt(self):
        aid = self.pending_land(("src/t1.txt", "x\n"))
        self.push_main("broken.txt", "b\n")
        self.suite(f"test -f a.txt && echo x >> {self.counter} && ! test -f broken.txt")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("suite fails on the newest base", out)
        self.assertIn("! test -f broken.txt", out)
        self.assertNotIn("not the attempt's fault", out)
        self.assertEqual(self.pr_state(), "OPEN")
        self.assertFalse(self.head_in_main(aid))
        self.assertEqual(self.state(aid), "failed")

    def test_setup_failure_is_not_the_attempts_fault(self):
        aid = self.pending_land(("src/t1.txt", "x\n"))
        self.ork("plan-set", "j", "--setup", "false")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("not the attempt's fault", out)
        self.assertIn("SETUP failed", out)
        self.assertEqual(self.pr_state(), "OPEN")
        self.assertFalse(self.head_in_main(aid))
        self.assertEqual(self.state(aid), "pr_open")

    def test_green_trial_merges_after_one_fresh_trial(self):
        aid = self.pending_land(("src/t1.txt", "x\n"))
        self.push_main("src/other.txt", "o\n")  # the base moved, no conflict
        self.gh(1, checks=[self.PASS])
        before = self.count()
        out = self.ork("reconcile", "j")
        self.assertIn("MERGED j/T1.1 as PR #1", out)
        self.assertNotIn("TRIAL MERGE FAILED", out)
        self.assertEqual(self.count() - before, 1)
        self.assertEqual(self.pr_state(), "MERGED")
        self.assertIn("squash", run("git", "--git-dir", self.origin, "log", "-1", "--format=%s", "main"))
        self.assertIn(f"remove {aid}", out)

    def test_no_trial_while_the_merge_is_not_due(self):
        aid = self.pending_land(("src/t1.txt", "x\n"))
        before = self.count()
        self.assertIn("waiting for checks: CI", self.ork("reconcile", "j"))
        self.gh(1, checks=[{"name": "CI", "state": "FAILURE", "bucket": "fail"}, self.PASS])
        self.assertIn("checks failed", self.ork("reconcile", "j"))
        self.gh(1, checks=[self.PASS])
        wt = json.loads(self.ork("attempt-show", aid))["wt"]
        moved = self.work(wt, "src/t1.txt", "after review\n")
        run("git", "-C", wt, "push", "-q", "origin", "HEAD:refs/heads/" + self.gh()["prs"]["1"]["head"])
        self.assertIn(f"PR head {moved[:12]} is not the verified head", self.ork("reconcile", "j"))
        self.assertEqual(self.count(), before)
        self.assertEqual(self.pr_state(), "OPEN")
        self.assertEqual(self.state(aid), "pr_open")

    def test_a_failed_trial_does_not_stop_reconcile(self):
        self.gh(checks=[self.PENDING, self.PASS])
        self.task(1); self.task(2)
        a1 = self.reviewed(1, ("src/m.txt", "from t1\n"), ("src/t1.txt", "x\n"))
        a2 = self.reviewed(2, ("src/t2.txt", "x\n"))
        self.assertIn("waiting for checks", self.ork("land", a1["attempt"]))
        self.assertIn("waiting for checks", self.ork("land", a2["attempt"]))
        self.push_main("src/m.txt", "from main\n")  # conflicts with T1 only
        self.gh(1, checks=[self.PASS])
        self.gh(2, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("MERGED j/T2.1 as PR #2", out)
        self.assertEqual(self.state(a1["attempt"]), "failed")
        self.assertEqual(self.pr_state(1), "OPEN")
        self.assertEqual(self.pr_state(2), "MERGED")

    def test_trial_runs_without_the_state_lock_and_under_the_repo_lock(self):
        flag, ran = os.path.join(self.d, "check-locks"), os.path.join(self.d, "locks-checked")
        script = os.path.join(self.d, "locks.py")
        with open(script, "w") as f:
            f.write("import fcntl, os, re, sys\n"
                    "state, repo, flag, ran = sys.argv[1:5]\n"
                    "if not os.path.exists(flag):\n    sys.exit(0)\n"
                    "def free(path):\n"
                    "    f = open(path, 'w')\n"
                    "    try:\n        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                    "    except BlockingIOError:\n        return False\n"
                    "    return True\n"
                    "name = 'repo-' + re.sub(r'[^A-Za-z0-9]+', '_', repo)[-80:] + '.lock'\n"
                    "if not free(os.path.join(state, 'ork.lock')):\n    sys.exit(3)\n"
                    "if free(os.path.join(state, name)):\n    sys.exit(4)\n"
                    "open(ran, 'w').close()\n")
        self.pending_land(("src/t1.txt", "x\n"))
        self.suite(f"test -f a.txt && {sys.executable} {script} {self.env['ORK_STATE']} "
                   f"{os.path.abspath(self.repo)} {flag} {ran}")
        self.gh(1, checks=[self.PASS])
        open(flag, "w").close()
        out = self.ork("reconcile", "j")
        self.assertIn("MERGED j/T1.1 as PR #1", out)
        self.assertTrue(os.path.exists(ran), "the suite did not run under the lock check")

    def test_land_still_runs_exactly_one_trial(self):
        self.gh(checks=[self.PASS])
        self.task(1)
        at = self.reviewed(1, ("src/t1.txt", "x\n"))
        before = self.count()
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("land", at["attempt"]))
        self.assertEqual(self.count() - before, 1)
        self.assertEqual(self.state(at["attempt"]), "merged")


class GiteaBase(Base):
    """A fake Gitea API in a thread, git through a local bare repo."""
    landing = "gitea"

    def setUp(self):
        super().setUp()
        sys.path.insert(0, HERE)
        import fake_gitea
        self.token = fake_gitea.TOKEN
        self.gitea = fake_gitea.FakeGitea(self.origin)
        self.set_origin(self.gitea.url + "/o/r.git")
        self.write_env()
        self.ork("preflight", "j")
        self.gitea.requests.clear()

    def tearDown(self):
        self.gitea.stop()
        super().tearDown()

    def set_origin(self, url):
        """origin shows a Gitea URL; git itself still talks to the bare repo."""
        run("git", "-C", self.repo, "remote", "set-url", "origin", url)
        run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", url)

    def write_env(self, token=True, mode=0o600, url=None):
        path = self.env["ORK_GITEA_ENV"]
        with open(path, "w") as f:
            f.write(f"GITEA_URL={url or self.gitea.url}\nGITEA_USER=ork\n"
                    "GITEA_IGNORE_CHECKS=review-bot\nGITEA_REVIEWERS=review-bot\n"
                    + (f"GITEA_TOKEN={self.token}\n" if token else ""))
        os.chmod(path, mode)

    def state(self, aid):
        return json.loads(self.ork("attempt-show", aid))["state"]

    def main_sha(self):
        return run("git", "--git-dir", self.origin, "rev-parse", "main")

    def detect(self):
        return json.loads(self.ork("plan-set", "j", "--repo", self.repo))["landing"]

    def move_remote_branch(self, branch):
        other = tempfile.mkdtemp(dir=self.d)
        run("git", "clone", "-q", "-b", branch, self.origin, other)
        with open(os.path.join(other, "src", "late.txt"), "w") as f:
            f.write("late\n")
        subprocess.run(["git", "-C", other, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", other, "commit", "-qm", "late push"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", branch)


class GiteaFlow(GiteaBase):
    """The same flow on a Gitea origin (CI green and reviewed by the fake's default)."""

    def test_happy_path_with_dependency_and_cleanup(self):
        self.task(1); self.task(2, after="1")
        self.assertNotIn("T2", self.ork("ready", "j"))
        at = self.through_review(1)
        head = json.loads(self.ork("attempt-show", at["attempt"]))["head"]
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertEqual(run("git", "--git-dir", self.origin, "show", "main:src/t1.txt"), "x")
        merges = [r for r in self.gitea.requests if r[1].endswith("/merge")]
        self.assertEqual([r[3] for r in merges], [{"do": "merge", "head_commit_id": head}])
        api = [r for r in self.gitea.requests if r[1].startswith("/api/v1/repos/o/r/")]
        self.assertTrue(api and all(r[2] == f"token {self.token}" for r in api))
        self.assertNotIn("merge_when_checks_succeed", json.dumps(self.gitea.requests))
        self.assertEqual(self.state(at["attempt"]), "merged")
        self.assertIn("T2", self.ork("ready", "j"))
        out = self.ork("reconcile", "j")
        self.assertIn("remove j/T1.1", out)
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertEqual(self.branches(), "")
        self.assertEqual(self.remote_branches(), "")

    def test_moved_tip_blocks_land_and_clean(self):
        self.task(1)
        at = self.through_review(1)
        self.work(at["wt"], "src/t1.txt", "sneaky\n")
        self.assertIn("head moved", self.ork("land", at["attempt"], code=3))
        self.assertEqual(self.gitea.requests, [])
        self.ork("attempt-set", at["attempt"], "--state", "discarded")
        self.assertIn("unreviewed commits", self.ork("clean", at["attempt"]))
        self.assertTrue(os.path.exists(at["wt"]))

    def test_dirty_worktree_is_kept(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("attempt-set", at["attempt"], "--state", "discarded")
        with open(os.path.join(at["wt"], "src", "wip.txt"), "w") as f:
            f.write("wip\n")
        self.assertIn("uncommitted", self.ork("clean", at["attempt"]))
        self.assertTrue(os.path.exists(at["wt"]))

    def test_crash_between_merge_and_clean(self):
        self.task(1)
        at = self.through_review(1)
        self.assertIn("not merged (--no-merge)", self.ork("land", at["attempt"], "--no-merge"))
        self.assertIn("pr_open -> pr_open", self.ork("reconcile", "j"))
        self.gitea.merge(1)  # merged on Gitea while ork was down
        out = self.ork("reconcile", "j")
        self.assertIn("pr_open -> merged", out)
        self.assertIn("remove j/T1.1", out)
        self.assertEqual(self.remote_branches(), "")

    def test_trial_merge_conflict_fails_attempt(self):
        self.task(1); self.task(2)
        a1 = self.through_review(1)
        a2 = self.start(2)
        self.work(a2["wt"], "src/m.txt", "from t2\n")
        self.work(a2["wt"], "src/t2.txt")
        self.ork("land", a1["attempt"])
        other = os.path.join(self.d, "other")
        run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, "src", "m.txt"), "w") as f:
            f.write("from main\n")
        subprocess.run(["git", "-C", other, "commit", "-qam", "main edit"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")
        self.ork("verify", a2["attempt"])
        self.review(a2["attempt"], "--round", "1", "--verdict", "pass")
        self.assertIn("conflict", self.ork("land", a2["attempt"], code=1))
        self.assertEqual(self.state(a2["attempt"]), "failed")
        self.assertEqual(len(self.gitea.prs), 1)

    def test_pr_number_kept_when_the_move_is_refused(self):  # the next land reuses the PR, no second POST
        self.task(1)
        aid = self.through_review(1)["attempt"]

        def kept(method, path):
            if method == "POST" and path.endswith("/pulls"):
                subprocess.run([sys.executable, ORK, "attempt-set", aid, "--state", "kept"], env=self.env, check=True,
                               capture_output=True)
        self.gitea.hook = kept
        self.assertIn("kept -> pr_open is not allowed", self.ork("land", aid, code=3))
        self.gitea.hook = None
        self.assertEqual(json.loads(self.ork("attempt-show", aid))["pr"], 1)
        self.ork("verify", aid)
        self.review(aid, "--round", "1", "--verdict", "pass")
        self.assertIn("MERGED", self.ork("land", aid))
        self.assertEqual(list(self.gitea.prs), [1])

    def test_merge_refused_leaves_pr_open(self):
        self.gitea.refuse_merge = True
        self.task(1)
        at = self.through_review(1)
        before = self.main_sha()
        self.assertIn("HTTP 405", self.ork("land", at["attempt"], code=1))
        self.assertEqual(self.state(at["attempt"]), "pr_open")
        self.assertEqual(self.main_sha(), before)
        self.assertIn("merge-refused", self.ork("log", "j"))
        self.assertIn("pr_open -> pr_open", self.ork("reconcile", "j"))

    def test_head_mismatch_at_merge_is_refused(self):
        self.task(1)
        at = self.through_review(1)
        self.gitea.hook = lambda m, p: p.endswith("/merge") and self.move_remote_branch(at["branch"])
        before = self.main_sha()
        self.assertIn("HTTP 409", self.ork("land", at["attempt"], code=1))
        self.assertEqual(self.state(at["attempt"]), "pr_open")
        self.assertEqual(self.main_sha(), before)

    def test_head_moved_before_merge_is_not_merged(self):
        self.task(1)
        at = self.through_review(1)
        self.gitea.hook = lambda m, p: m == "GET" and p.endswith("/pulls/1") and \
            self.move_remote_branch(at["branch"])
        self.assertIn("is not the verified head", self.ork("land", at["attempt"], code=1))
        self.assertFalse([r for r in self.gitea.requests if r[1].endswith("/merge")])
        self.assertEqual(self.state(at["attempt"]), "pr_open")

    def test_discard_closes_pr(self):
        self.task(1)
        at = self.through_review(1)
        self.ork("land", at["attempt"], "--no-merge")
        self.assertIn("would discard", self.ork("discard", "j", code=3))
        self.ork("discard", "j", "--yes", "--reason", "user dropped it")
        self.assertIn(("PATCH", "/api/v1/repos/o/r/pulls/1", f"token {self.token}", {"state": "closed"}),
                      self.gitea.requests)
        self.assertEqual(self.gitea.prs[1]["state"], "closed")
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertEqual(self.remote_branches(), "")

    def test_close_and_show(self):
        self.task(1)
        at = self.through_review(1)
        self.ork("close", "j", code=3)
        self.ork("land", at["attempt"])
        out = self.ork("close", "j")
        self.assertIn("Closed: j", out)
        self.assertIn("PRs merged: #1", out)
        self.assertIn("(j · done)", self.ork("plan-show", "j"))

    def test_detect_gitea_by_version(self):
        self.assertEqual(self.detect(), "gitea")
        version = [r for r in self.gitea.requests if r[1] == "/api/v1/version"]
        self.assertEqual(version[-1][2], f"token {self.token}")

    def test_detect_gitea_by_401_message(self):
        self.write_env(token=False)
        self.assertEqual(self.detect(), "gitea")
        version = [r for r in self.gitea.requests if r[1] == "/api/v1/version"]
        self.assertEqual(version[-1][2], None)

    def test_detect_not_gitea(self):
        self.gitea.version_mode = "html"
        self.assertEqual(self.detect(), "local")
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        self.write_env(url=f"http://127.0.0.1:{port}")
        self.set_origin(f"http://127.0.0.1:{port}/o/r.git")
        self.assertEqual(self.detect(), "local")  # nothing listens: not Gitea, no hang
        run("git", "-C", self.repo, "remote", "set-url", "origin", self.origin)
        self.assertEqual(self.detect(), "local")  # a local path has no host

    def test_detect_github_does_not_probe(self):
        run("git", "-C", self.repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
        self.assertEqual(self.detect(), "pr")
        self.assertEqual(self.gitea.requests, [])

    def test_token_file_must_be_0600(self):
        self.write_env(mode=0o644)
        self.task(1)
        at = self.through_review(1)
        self.assertIn("0600", self.ork("land", at["attempt"], code=3))
        self.assertEqual(self.state(at["attempt"]), "approved")
        self.assertIn("0600", self.ork("plan-set", "j", "--repo", self.repo, code=3))
        self.assertEqual(self.gitea.requests, [])


class GiteaGate(GiteaBase):
    """A Gitea PR merges only with CI green on the verified head and review-bot's review of it."""
    CI = "CI / fmt, clippy, test (pull_request)"

    def setUp(self):
        super().setUp()
        self.gitea.auto_green = False
        self.env["ORK_POLL_SECONDS"] = "0.05"

    def opened(self):
        """An attempt whose PR is open; its first land waits because no CI status exists yet."""
        self.task(1)
        at = self.through_review(1)
        self.before = self.main_sha()
        out = self.ork("land", at["attempt"], code=1)
        self.assertIn("waiting for CI: CI statuses (none posted yet)", out)
        self.assertEqual(self.state(at["attempt"]), "pr_open")
        return at, json.loads(self.ork("attempt-show", at["attempt"]))["head"]

    def ci(self, sha, status, bot="error"):
        self.gitea.statuses[sha] = [{"context": self.CI, "status": status}, {"context": "review-bot", "status": bot}]

    def reviewed(self, sha):
        self.gitea.reviews[1] = [self.gitea.review("review-bot", sha)]

    def not_merged(self, at):
        self.assertEqual(self.state(at["attempt"]), "pr_open")
        self.assertEqual(self.main_sha(), self.before)
        self.assertFalse([r for r in self.gitea.requests if r[1].endswith("/merge")])

    def test_ci_pending_blocks_merge(self):
        at, head = self.opened()
        self.gitea.statuses[head] = [{"context": "review-bot", "status": "error"}]  # only ignored ones
        self.reviewed(head)
        self.assertIn("none posted yet", self.ork("land", at["attempt"], code=1))
        self.ci(head, "pending")
        self.assertIn(f"waiting for CI: {self.CI} pending", self.ork("land", at["attempt"], code=1))
        self.not_merged(at)
        self.assertIn("merge-waiting", self.ork("log", "j"))

    def test_reentry_trial_merge_on_newest_base(self):
        self.task(1)
        a1 = self.start(1)
        self.work(a1["wt"], "src/m.txt", "from t1\n")
        self.work(a1["wt"], "src/t1.txt")
        self.ork("verify", a1["attempt"])
        self.review(a1["attempt"], "--round", "1", "--verdict", "pass")
        self.assertIn("none posted yet", self.ork("land", a1["attempt"], code=1))
        head = json.loads(self.ork("attempt-show", a1["attempt"]))["head"]
        other = os.path.join(self.d, "other")
        run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, "src", "m.txt"), "w") as f:
            f.write("from main\n")
        subprocess.run(["git", "-C", other, "commit", "-qam", "sibling landed"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")
        before = self.main_sha()
        self.ci(head, "success")
        self.reviewed(head)
        self.assertIn("TRIAL MERGE FAILED", self.ork("land", a1["attempt"], code=1))
        self.assertEqual(self.state(a1["attempt"]), "failed")
        self.assertEqual(self.main_sha(), before)
        self.assertFalse([r for r in self.gitea.requests if r[1].endswith("/merge")])

    def test_ci_failure_blocks(self):
        at, head = self.opened()
        self.ci(head, "failure")
        self.reviewed(head)
        self.assertIn(f"CI failed: {self.CI} failure", self.ork("land", at["attempt"], code=1))
        self.not_merged(at)

    def test_ignored_review_bot_error_does_not_block(self):
        at, head = self.opened()
        self.ci(head, "success", bot="error")
        self.reviewed(head)
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertEqual(self.state(at["attempt"]), "merged")

    def test_no_reviewer_or_ignored_check_by_default(self):
        self.write_env()
        with open(self.env["ORK_GITEA_ENV"]) as f:
            lines = [l for l in f if not l.startswith(("GITEA_REVIEWERS", "GITEA_IGNORE_CHECKS"))]
        with open(self.env["ORK_GITEA_ENV"], "w") as f:
            f.writelines(lines)
        at, head = self.opened()
        self.gitea.statuses[head] = [{"context": self.CI, "status": "success"}]
        self.gitea.reviews[1] = []
        self.assertIn("MERGED", self.ork("land", at["attempt"]))

    def test_ignore_list_comes_from_gitea_env(self):
        with open(self.env["ORK_GITEA_ENV"], "a") as f:
            f.write("GITEA_IGNORE_CHECKS=other\n")
        at, head = self.opened()
        self.ci(head, "success", bot="error")
        self.reviewed(head)
        self.assertIn("CI failed: review-bot error", self.ork("land", at["attempt"], code=1))
        self.not_merged(at)

    def test_missing_review_blocks(self):
        at, head = self.opened()
        self.ci(head, "success")
        self.assertIn("waiting for a review from review-bot", self.ork("land", at["attempt"], code=1))
        self.gitea.reviews[1] = [self.gitea.review("someone-else", head)]
        self.assertIn("waiting for a review from review-bot", self.ork("land", at["attempt"], code=1))
        self.not_merged(at)

    def test_review_on_older_sha_does_not_count(self):
        at, head = self.opened()
        self.ci(head, "success")
        self.reviewed(self.before)
        self.assertIn("waiting for a review from review-bot", self.ork("land", at["attempt"], code=1))
        self.assertIn("(older head, does not count)", self.ork("pr", at["attempt"]))
        self.not_merged(at)

    def test_all_green_and_reviewed_merges(self):
        at, head = self.opened()
        self.ci(head, "success")
        self.reviewed(head)
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertEqual(self.state(at["attempt"]), "merged")
        self.assertEqual(run("git", "--git-dir", self.origin, "show", "main:src/t1.txt"), "x")
        self.assertEqual(len([r for r in self.gitea.requests if r[0] == "POST" and r[1].endswith("/pulls")]), 1)
        merges = [r[3] for r in self.gitea.requests if r[1].endswith("/merge")]
        self.assertEqual(merges, [{"do": "merge", "head_commit_id": head}])
        self.assertNotIn("merge_when_checks_succeed", json.dumps(self.gitea.requests))

    def test_pr_shows_statuses_and_reviews(self):
        at, head = self.opened()
        self.ci(head, "success")
        self.reviewed(head)
        out = self.ork("pr", at["attempt"])
        self.assertIn(f"status {self.CI}: success", out)
        self.assertIn("status review-bot: error (ignored)", out)
        self.assertIn(f"review review-bot COMMENT on {head[:12]}", out)
        self.assertIn("### Code review", out)
        self.assertIn("GATES: green, ready to merge", out)
        self.assertNotIn(self.token, out)
        self.not_merged(at)

    def test_pr_wait_returns_when_settled(self):
        at, head = self.opened()
        self.ci(head, "pending")
        polls = []

        def settle(method, path):
            if path.endswith(f"/commits/{head}/status"):
                polls.append(path)
                if len(polls) == 3:
                    self.ci(head, "success")
                    self.reviewed(head)
        self.gitea.hook = settle
        out = self.ork("pr", at["attempt"], "--wait", "--timeout", "30")
        self.assertEqual(len(polls), 3)
        self.assertIn("GATES: green, ready to merge", out)
        self.not_merged(at)

    def test_pr_wait_times_out(self):
        at, head = self.opened()
        self.ci(head, "pending")
        out = self.ork("pr", at["attempt"], "--wait", "--timeout", "0.3", code=1)
        self.assertIn(f"timed out after 0.3 s: waiting for CI: {self.CI} pending", out)
        self.assertIn("waiting for a review from review-bot", out)

    def test_reconcile_does_not_merge_green_pr(self):
        at, head = self.opened()
        self.ci(head, "success")
        self.reviewed(head)
        self.assertIn("pr_open -> pr_open", self.ork("reconcile", "j"))
        self.not_merged(at)


class GiteaCredential(Base):
    """ork.py git-credential answers git for GITEA_URL's host only; plan-set installs it."""
    URL, HOST, TOKEN = "https://git.example.test", "git.example.test", "s3cret-token"

    def setUp(self):
        super().setUp()
        with open(self.env["ORK_GITEA_ENV"], "w") as f:
            f.write(f"GITEA_URL={self.URL}\nGITEA_USER=ork\nGITEA_TOKEN={self.TOKEN}\n")
        os.chmod(self.env["ORK_GITEA_ENV"], 0o600)

    def cred(self, op, stdin, code=0):
        p = subprocess.run([sys.executable, ORK, "git-credential", op], input=stdin, env=self.env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, code, p.stderr)
        return p.stdout, p.stderr

    def helpers(self):
        p = subprocess.run(["git", "-C", self.repo, "config", "--local", "--get-all",
                            f"credential.{self.URL}.helper"], capture_output=True, text=True)
        return p.stdout.split("\n")[:-1]

    def test_get_for_matching_host(self):
        out, _ = self.cred("get", f"protocol=https\nhost={self.HOST}\ncapability[]=authtype\n\n")
        self.assertEqual(out, f"username=ork\npassword={self.TOKEN}\n")

    def test_silent_for_other_host(self):
        self.assertEqual(self.cred("get", "protocol=https\nhost=github.com\n\n")[0], "")
        self.assertEqual(self.cred("get", f"protocol=http\nhost={self.HOST}\n\n")[0], "")

    def test_store_and_erase_are_noops(self):
        for op in ("store", "erase"):
            self.assertEqual(self.cred(op, f"protocol=https\nhost={self.HOST}\nusername=ork\n"
                                           f"password={self.TOKEN}\n\n"), ("", ""))

    def test_refuses_token_file_not_0600(self):
        os.chmod(self.env["ORK_GITEA_ENV"], 0o644)
        out, err = self.cred("get", f"protocol=https\nhost={self.HOST}\n\n", code=3)
        self.assertEqual(out, "")
        self.assertIn("0600", err)

    def test_plan_set_installs_host_scoped_helper_once(self):
        run("git", "-C", self.repo, "remote", "set-url", "origin", f"{self.URL}/o/r.git")
        run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", f"{self.URL}/o/r.git")
        for _ in range(2):
            self.assertEqual(json.loads(self.ork("plan-set", "j", "--repo", self.repo,
                                                 "--landing", "gitea"))["landing"], "gitea")
        helper = f"!{sys.executable} {os.path.abspath(ORK)} git-credential"
        self.assertEqual(self.helpers(), ["", helper])
        with open(os.path.join(self.repo, ".git", "config")) as f:
            self.assertNotIn(self.TOKEN, f.read())
        # A global helper that would answer wrongly is reset by the empty entry for this host.
        glob = os.path.join(self.d, "global.gitconfig")
        with open(glob, "w") as f:
            f.write('[credential]\n\thelper = "!f() { echo username=x; echo password=wrong; }; f"\n')
        env = dict(self.env, GIT_CONFIG_GLOBAL=glob, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
                   GIT_ASKPASS="false", SSH_ASKPASS="false")
        p = subprocess.run(["git", "-C", self.repo, "credential", "fill"], env=env, capture_output=True,
                           text=True, timeout=30, input=f"protocol=https\nhost={self.HOST}\n\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"username=ork\npassword={self.TOKEN}\n", p.stdout)
        p = subprocess.run(["git", "-C", self.repo, "credential", "fill"], env=env, capture_output=True,
                           text=True, timeout=30, input="protocol=https\nhost=other.example.test\n\n")
        self.assertIn("password=wrong", p.stdout)  # other hosts keep their own helpers

    def test_no_install_when_gitea_url_is_another_host(self):
        run("git", "-C", self.repo, "remote", "set-url", "origin", "https://elsewhere.test/o/r.git")
        self.ork("plan-set", "j", "--repo", self.repo, "--landing", "gitea")
        self.assertEqual(self.helpers(), [])

    def test_token_not_sent_across_redirect(self):
        sys.path.insert(0, HERE)
        import fake_gitea
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading
        second = fake_gitea.FakeGitea(self.origin)
        self.addCleanup(second.stop)
        seen = []

        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(302)
                self.send_header("Location", second.url + "/api/v1/version")
                self.send_header("Content-Length", "0")
                self.end_headers()

        first = HTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=first.serve_forever, daemon=True).start()
        self.addCleanup(first.server_close)
        self.addCleanup(first.shutdown)
        sys.path.insert(0, os.path.dirname(ORK))
        import ork
        status, _ = ork.http_json("GET", f"http://127.0.0.1:{first.server_port}/api/v1/version", "tok")
        self.assertEqual(seen, ["token tok"])
        self.assertEqual([r[2] for r in second.requests], [None])
        self.assertEqual(status, 401)


class Fixes(Base):
    def test_setup_runs_in_fresh_worktrees(self):
        flag = "test -f $(git rev-parse --git-dir)/built"
        self.ork("plan-set", "j", "--setup", "touch $(git rev-parse --git-dir)/built", "--suite", flag,
                 "--done", flag)
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        subprocess.run("touch $(git rev-parse --git-dir)/built", shell=True, cwd=at["wt"], check=True)  # the worker's SETUP
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--round", "1", "--verdict", "pass")
        self.ork("land", at["attempt"])
        self.assertIn("Closed: j", self.ork("close", "j"))

    def test_merged_leftover_does_not_break_reconcile(self):
        self.task(1); self.task(2, after="1")
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        with open(os.path.join(at["wt"], "src", "wip.txt"), "w") as f:
            f.write("wip\n")
        out = self.ork("reconcile", "j")
        self.assertIn("keep   j/T1.1", out)
        self.assertIn("T2", self.ork("ready", "j"))
        self.assertNotIn("T1 ", self.ork("ready", "j"))

    def test_drop_task_then_close(self):
        self.task(1); self.task(2)
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        self.ork("close", "j", code=3)
        self.assertIn("1/2 merged", self.ork("plans"))
        self.ork("task-set", "j", "2", "cancelled", "--note", "user dropped it")
        self.assertIn("1/1 merged", self.ork("plans"))  # a dropped task is out of the count
        self.assertIn("j | 1/1 tasks merged", self.ork("status"))
        self.assertIn("Closed: j", self.ork("close", "j"))

    def test_brief_survives_missing_file(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "a.txt", "changed\n")
        os.remove(self.brief)
        self.assertIn("outside EDIT/CREATE: a.txt", self.ork("verify", at["attempt"], code=1))
        self.assertIn("EDIT: src/*", self.ork("attempt-show", at["attempt"], "--brief"))
        self.assertIn('"base_sha"', self.ork("attempt-show", at["attempt"]))


class Config(Base):
    def test_profile(self):
        self.assertIn("no profile yet", self.ork("config-show"))
        self.ork("config-set", "model.review", "claude-opus-5-5")
        self.ork("config-set", "nope", "x", code=2)
        out = self.ork("config-show")
        self.assertIn("model.review = claude-opus-5-5", out)
        self.assertIn("model.lookup = (default)", out)


class Plans(Base):
    def test_next_gate_and_open_on_first_attempt(self):
        self.ork("plan-new", "Other", "--id", "o")
        self.assertIn("missing done_cond, repo, suite", self.ork("plan-move", "o", "next", code=3))
        self.ork("task-add", "o", "1", "--title", "x", "--accept", "true")
        self.ork("attempt-new", "o", "1", code=3)  # draft: no work yet
        self.task(1)
        self.start(1)
        self.assertIn("(j · open)", self.ork("plan-show", "j"))

    def test_decisions_notes_and_status(self):
        self.assertEqual(self.ork("decide", "j", "use sqlite").strip(), "D1")
        self.ork("decide", "j", "picked by me", "--by", "orkestra (full send)")
        self.ork("decide", "j", "use postgres", "--replace", "1")
        q = self.ork("note", "j", "question", "which port?").strip()
        self.ork("note", "j", "followup", "rename helper", "--source", "src/m.txt:1")
        show = self.ork("plan-show", "j")
        self.assertIn("D1 use postgres", show)
        self.assertIn("was: use sqlite", show)
        self.assertIn("which port?", show)
        status = self.ork("status")
        self.assertIn("Decided for you: j D2 picked by me", status)
        self.assertIn("Waiting on you: j " + q, status)
        self.ork("note-close", "j", q, "--reason", "8080")
        self.assertNotIn("which port?", self.ork("plan-show", "j").split("## Log")[0])
        self.assertIn("next", self.ork("plans"))

    def test_run(self):
        self.ork("run-start", "--mode", "night", "--until", "08:00", "--when-dry", "stop")
        self.ork("run-note", "service", "npm run dev | http://localhost:3000 | pid 42")
        self.ork("run-end", "--brief", "all good")
        out = self.ork("run-show")
        self.assertIn("night", out); self.assertIn("pid 42", out); self.assertIn("all good", out)


class Decisions(Base):
    def test_uses_lists_running_attempts(self):
        self.ork("task-add", "j", "1", "--title", "a", "--accept", "true", "--uses", "D1,D3")
        self.ork("task-add", "j", "2", "--title", "b", "--accept", "true", "--uses", "D2")
        at = self.start(1, dispatch=False)
        out = self.ork("uses", "j", "D3")
        self.assertIn(at["attempt"], out)
        self.assertNotIn("T2", out)


class LocalFlow(Base):
    landing = "local"

    def test_second_task_verifies_after_first_lands(self):
        self.task(1); self.task(2)
        a1 = self.start(1); a2 = self.start(2)
        self.work(a1["wt"], "src/t1.txt"); self.work(a2["wt"], "src/t2.txt")
        self.ork("verify", a1["attempt"])
        self.review(a1["attempt"], "--round", "1", "--verdict", "pass")
        self.ork("land", a1["attempt"])
        self.ork("verify", a2["attempt"])  # parent moved by a merge: not a worker write

    def test_local_merge(self):
        self.task(1)
        at = self.through_review(1)
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertTrue(os.path.exists(os.path.join(self.repo, "src", "t1.txt")))
        self.ork("clean", "--job", "j")
        self.assertEqual(self.branches(), "")
        self.assertFalse(os.path.exists(at["wt"]))


class ReviewGate(Base):
    def test_attempt_set_cannot_approve(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        out = self.ork("attempt-set", at["attempt"], "--state", "approved", code=3)
        self.assertIn("only by ork review", out)
        self.assertIn("dangerously-skip-review", out)

    def test_review_needs_a_review_dispatch(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.assertIn("no review worker was dispatched",
                      self.ork("review", at["attempt"], "--verdict", "pass", code=3))
        self.ork("dispatch", at["attempt"], "--role", "review")
        self.assertIn("APPROVED", self.ork("review", at["attempt"], "--verdict", "pass"))

    def test_skip_review_is_logged_and_shown_at_close(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.ork("review", at["attempt"], "--dangerously-skip-review", code=2)  # needs a reason
        self.assertIn("WITHOUT REVIEW", self.ork("review", at["attempt"], "--dangerously-skip-review",
                                                 "--reason", "docs only, user agreed"))
        self.assertIn("review skipped: docs only", self.ork("status"))
        self.ork("land", at["attempt"])
        self.assertIn("Review skipped: j/T1.1 | docs only, user agreed", self.ork("close", "j"))

    def test_commit_after_approval_needs_a_new_review(self):
        self.task(1)
        at = self.through_review(1)
        self.work(at["wt"], "src/t1.txt", "orkestra added docs after the review\n")
        self.assertIn("head moved", self.ork("land", at["attempt"], code=3))
        self.ork("verify", at["attempt"])
        self.assertIn("no review worker was dispatched for j/T1.1 round 1",
                      self.ork("review", at["attempt"], "--verdict", "pass", code=3))
        self.review(at["attempt"], "--verdict", "pass")
        self.assertIn("MERGED", self.ork("land", at["attempt"]))

    def test_round_two_dispatch_carries_the_fix_diff_and_blockers(self):
        self.task(1)
        at = self.start(1)
        old = self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "block", "--blockers", "1")
        new = self.work(at["wt"], "src/t1.txt", "fixed\n")
        self.ork("verify", at["attempt"])
        self.ork("dispatch", at["attempt"], "--role", "review", code=2)  # round 2 needs the blockers
        blockers = os.path.join(self.d, "blockers.txt")
        with open(blockers, "w") as f:
            f.write("- critical | blocks: yes | t1 is wrong\n")
        out = self.ork("dispatch", at["attempt"], "--role", "review", "--previous-blockers", blockers)
        self.assertIn(f"DIFF: git diff {old} {new}", out)
        self.assertIn("ROUND: 2", out)
        self.assertIn("t1 is wrong", out)

    def test_large_fix_after_block_is_a_new_attempt(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "block", "--blockers", "1")
        self.work(at["wt"], "src/t1.txt", "".join(f"line {i}\n" for i in range(30)))
        self.assertIn("limit.fix_lines", self.ork("verify", at["attempt"], code=1))


class Dispatch(Base):
    def test_attempts_from_before_the_upgrade_are_not_blocked(self):
        self.task(1)
        at = self.start(1, dispatch=False)
        sys.path.insert(0, os.path.dirname(ORK))
        os.environ.update({k: v for k, v in self.env.items() if k.startswith("ORK_")})
        import importlib, ork
        importlib.reload(ork)
        c = ork.db()
        c.execute("UPDATE attempts SET collapsed=NULL WHERE id=?", (at["attempt"],))
        c.commit()
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.ork("review", at["attempt"], "--verdict", "pass")
        self.assertIn("MERGED", self.ork("land", at["attempt"]))

    def test_dispatch_needs_a_checked_brief(self):
        self.task(1)
        at = json.loads(self.ork("attempt-new", "j", "1"))
        self.assertIn("brief-check", self.ork("dispatch", at["attempt"], code=3))
        self.ork("brief-check", "j", "1")
        out = self.ork("dispatch", at["attempt"])
        self.assertIn("worker-rules.md completely before anything else", out)
        self.assertIn("No Co-Authored-By line", out)
        path = os.path.join(self.d, "briefs", "j", "T1.md")
        self.assertIn(f"Then read {path} completely", out)
        self.assertTrue(os.path.exists(path))
        self.assertIn(f"REPO: {at['wt']}", out)
        # the brief changes: the old check no longer counts
        with open(self.brief, "a") as f:
            f.write("PITFALLS:\n- new\n")
        self.task(1)
        self.assertIn("brief-check", self.ork("dispatch", at["attempt"], code=3))

    def test_brief_survives_lost_tmp(self):
        self.task(1)
        os.remove(self.brief)
        at = self.start(1)
        with open(os.path.join(self.d, "briefs", "j", "T1.md")) as f:
            self.assertIn("TASK: add a file", f.read())
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])

    def test_land_needs_a_worker_dispatch(self):
        self.task(1)
        at = self.start(1, dispatch=False)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "pass")
        self.assertIn("no worker was dispatched", self.ork("land", at["attempt"], code=3))

    def test_collapsed_attempt_lands_but_is_capped(self):
        self.task(1)
        self.task(2)
        at = json.loads(self.ork("attempt-new", "j", "1", "--collapse"))
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "pass")
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        big = json.loads(self.ork("attempt-new", "j", "2", "--collapse"))
        self.work(big["wt"], "src/t2.txt", "".join(f"line {i}\n" for i in range(60)))
        self.assertIn("this is worker work", self.ork("verify", big["attempt"], code=1))


class BriefCheck(Base):
    def add(self, brief, accept="test -f src/t1.txt", uses=""):
        path = os.path.join(self.d, "b.md")
        with open(path, "w") as f:
            f.write(brief)
        self.ork("task-add", "j", "1", "--title", "t", "--accept", accept, "--brief", path, "--uses", uses)

    def test_accept_that_passes_on_base_proves_nothing(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: none\nACCEPT: x\n", accept="test -f a.txt")
        self.assertIn("ACCEPT passes on the base", self.ork("brief-check", "j", "1", code=1))

    def test_fields_paths_decisions_and_attribution(self):
        self.ork("decide", "j", "keep it small")
        self.add("ROLE: implement\nEDIT: src/gone.txt\nCREATE: a.txt\nACCEPT: x\nEnd commits with Co-Authored-By: x\n",
                 uses="D1,D7")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("no TASK: line", out)
        self.assertIn("EDIT src/gone.txt does not exist", out)
        self.assertIn("--uses D7: no such decision", out)
        self.assertIn("attribution line", out)
        self.assertIn("CREATE a.txt already exists", out)
        self.assertIn("does not carry it", out)

    def test_test_file_beside_edit_is_a_warning(self):
        with open(os.path.join(self.repo, "src", "m_test.txt"), "w") as f:
            f.write("t\n")
        run("git", "-C", self.repo, "add", "."); run("git", "-C", self.repo, "commit", "-qm", "test file")
        run("git", "-C", self.repo, "push", "-q", "origin", "main")
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: src/m_test.txt sits beside EDIT src/m.txt", out)
        self.assertIn("BRIEF OK", out)


class Preflight(Base):
    def test_first_attempt_needs_preflight(self):
        self.ork("plan-new", "Other", "--id", "k")
        self.ork("plan-set", "k", "--repo", self.repo, "--landing", "pr", "--suite", "true", "--done-cond", "x")
        self.ork("plan-move", "k", "next")
        self.ork("task-add", "k", "1", "--title", "t", "--accept", "false")
        self.assertIn("ork preflight k", self.ork("attempt-new", "k", "1", code=3))
        self.ork("preflight", "k")
        self.ork("attempt-new", "k", "1")

    def test_stale_local_base_and_moved_paths(self):
        self.task(1)
        other = os.path.join(self.d, "other")
        run("git", "clone", "-q", self.origin, other)
        run("git", "-C", other, "config", "user.name", "o"); run("git", "-C", other, "config", "user.email", "o@o")
        with open(os.path.join(other, "src", "m.txt"), "w") as f:
            f.write("someone else\n")
        run("git", "-C", other, "commit", "-qam", "teammate changed m"); run("git", "-C", other, "push", "-q")
        out = self.ork("preflight", "j")
        self.assertIn("local main is 1 commits behind origin/main", out)
        self.assertIn("touch task paths", out)
        self.assertIn("teammate changed m", out)

    def test_red_suite_on_base_fails_and_none_setup_is_no_setup(self):
        self.ork("plan-set", "j", "--suite", "test -f nope.txt", "--setup", "none")
        out = self.ork("preflight", "j", code=1)
        self.assertIn("the suite fails on the base", out)
        self.assertNotIn("SETUP failed", out)


class LocalPreflight(Base):
    landing = "local"

    def test_repo_without_remote_passes_preflight(self):
        bare = os.path.join(self.d, "noremote")
        run("git", "init", "-q", "-b", "main", bare)
        run("git", "-C", bare, "config", "user.name", "t"); run("git", "-C", bare, "config", "user.email", "t@t")
        with open(os.path.join(bare, "a.txt"), "w") as f:
            f.write("a\n")
        run("git", "-C", bare, "add", "."); run("git", "-C", bare, "commit", "-qm", "init")
        self.ork("plan-new", "No remote", "--id", "k")
        self.ork("plan-set", "k", "--repo", bare, "--suite", "test -f a.txt", "--done-cond", "x")
        self.ork("plan-move", "k", "next")
        self.ork("task-add", "k", "1", "--title", "t", "--accept", "false")
        self.assertIn("PREFLIGHT OK k", self.ork("preflight", "k"))
        self.ork("attempt-new", "k", "1")

    def test_task_add_brief_must_be_a_file(self):
        out = self.ork("task-add", "j", "1", "--title", "t", "--accept", "true",
                       "--brief", "ROLE: implement\nTASK: x\n", code=2)
        self.assertIn("is not a file", out)
        self.assertNotIn("Traceback", out)

    def test_briefs_default_under_ork_state(self):
        self.env["HOME"] = os.path.join(self.d, "home")
        self.env.pop("ORK_BRIEFS")
        self.task(1)
        self.assertTrue(os.path.isfile(os.path.join(self.env["ORK_STATE"], "briefs", "j", "T1.md")))
        self.assertFalse(os.path.exists(os.path.join(self.d, "home", ".local", "share", "orkestra", "briefs")))


class Programs(Base):
    def test_program_decisions_bind_jobs_and_order_them(self):
        self.ork("program-new", "tm", "--title", "translator milestones")
        self.assertIn("P1", self.ork("decide", "tm", "100% coverage", "--by", "user"))
        self.assertIn("already recorded", self.ork("decide", "tm", "100% coverage"))
        self.ork("note", "tm", "pitfall", "Cargo.lock is stale")
        self.ork("plan-new", "Second", "--id", "k")
        self.ork("plan-set", "j", "--program", "tm")
        self.ork("plan-set", "k", "--program", "tm", "--after-jobs", "j", "--repo", self.repo, "--landing", "pr",
                 "--suite", "true", "--done-cond", "x")
        self.ork("plan-move", "k", "next")
        self.ork("preflight", "k")
        self.ork("task-add", "k", "1", "--title", "k1", "--accept", "false", "--uses", "P1")
        show = self.ork("plan-show", "k")
        self.assertIn("P1 100% coverage", show)
        self.assertIn("pitfall: Cargo.lock is stale", show)
        self.assertNotIn("k T1", self.ork("ready"))
        self.assertIn("comes after j", self.ork("attempt-new", "k", "1", code=3))
        self.assertIn("k waits for j", self.ork("status"))
        self.assertIn("k T1", self.ork("uses", "tm", "P1"))
        self.assertIn("- k | next", self.ork("program-show", "tm"))
        self.task(1)
        self.ork("land", self.through_review(1)["attempt"])
        self.ork("close", "j")
        self.assertIn("k T1", self.ork("ready"))


class Followups(Base):
    def test_close_needs_triaged_followups(self):
        self.task(1)
        self.ork("land", self.through_review(1)["attempt"])
        self.ork("note", "j", "followup", "extract the helper", "--source", "src/m.txt:1")
        self.ork("note", "j", "followup", "rename x")
        out = self.ork("close", "j", code=3)
        self.assertIn("2 open follow-ups", out)
        self.assertIn("extract the helper", out)
        self.assertIn("2 follow-ups moved to draft j-next", self.ork("followups", "j", "--promote", "j-next"))
        self.assertIn("extract the helper", self.ork("plan-show", "j-next"))
        self.assertIn("Closed: j", self.ork("close", "j"))
        self.assertIn("T1 task 1 | sonnet | after: none | merged", self.ork("plan-show", "j"))


class Watch(Base):
    @staticmethod
    def read(path):
        with open(path) as f:
            return f.read()

    def later(self, minutes, *a, code=0):
        import time as _t
        stamp = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(_t.time() + minutes * 60))
        p = subprocess.run([sys.executable, ORK, *a], env=dict(self.env, ORK_NOW=stamp), capture_output=True, text=True)
        self.assertEqual(p.returncode, code, f"{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def test_no_run_is_quiet(self):
        self.assertIn("no active run", self.ork("watchdog"))

    def test_stall_wakes_once(self):
        self.ork("run-start", "--mode", "night")
        self.task(1)
        mark = os.path.join(self.d, "woke")
        self.ork("config-set", "watchdog.wake", f"echo \"$ORK_WATCHDOG_REASON\" >> {mark}")
        self.assertIn("STALLED", self.later(30, "watchdog", code=1))
        self.assertIn("STALLED", self.read(mark))
        self.later(31, "watchdog", code=1)  # within the stale period: no second wake
        self.assertEqual(self.read(mark).count("STALLED"), 1)
        self.ork("watchdog")  # now: fresh events, not stalled

    def test_end_time_stops_new_attempts(self):
        import time as _t
        until = _t.strftime("%H:%M", _t.localtime(_t.time() + 60))
        self.ork("run-start", "--mode", "night", "--until", until)
        self.task(1)
        self.assertIn("PAST END", self.later(120, "watchdog", code=1))
        self.assertIn("run ended at", self.later(120, "attempt-new", "j", "1", code=3))

    def test_units(self):
        out = self.ork("watchdog", "--units")
        self.assertIn("OnUnitActiveSec=5min", out)
        self.assertIn("watchdog", out)

    def test_handoff(self):
        self.ork("run-start", "--mode", "full send", "--authorized", "commit,push")
        self.ork("run-note", "user", "ignore the review bot, look at CI")
        self.ork("decide", "j", "corpus without SIMD", "--by", "orkestra (full send)")
        self.task(1)
        out = self.ork("handoff")
        self.assertIn("full send", out)
        self.assertIn("ignore the review bot, look at CI", out)
        self.assertIn("decided for the user: D1 corpus without SIMD", out)
        self.assertIn("ready: T1 task 1", out)
        self.assertIn("ork dispatch", out)


class ReviewFixes(Base):
    def test_fix_cap_survives_a_second_verify(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "block", "--blockers", "1")
        self.work(at["wt"], "src/t1.txt", "fixed\n")
        self.ork("verify", at["attempt"])
        self.work(at["wt"], "src/t1.txt", "".join(f"line {i}\n" for i in range(200)))
        self.assertIn("limit.fix_lines", self.ork("verify", at["attempt"], code=1))

    def test_newest_brief_check_counts(self):
        self.task(1)
        self.ork("brief-check", "j", "1")
        with open(os.path.join(self.repo, "src", "t1.txt"), "w") as f:
            f.write("already there\n")
        run("git", "-C", self.repo, "add", "."); run("git", "-C", self.repo, "commit", "-qm", "t1 lands elsewhere")
        run("git", "-C", self.repo, "push", "-q", "origin", "main")
        self.ork("brief-check", "j", "1", code=1)
        at = json.loads(self.ork("attempt-new", "j", "1"))
        self.assertIn("brief-check", self.ork("dispatch", at["attempt"], code=3))

    def test_preflight_no_run_does_not_unlock(self):
        self.ork("plan-new", "Other", "--id", "k")
        self.ork("plan-set", "k", "--repo", self.repo, "--landing", "pr", "--suite", "true", "--done-cond", "x")
        self.ork("plan-move", "k", "next")
        self.ork("task-add", "k", "1", "--title", "t", "--accept", "false")
        self.assertIn("does not unlock", self.ork("preflight", "k", "--no-run"))
        self.ork("attempt-new", "k", "1", code=3)

    def test_replace_with_the_wrong_prefix(self):
        self.ork("decide", "j", "one")
        self.ork("decide", "j", "two", "--replace", "P1", code=2)
        self.assertIn("D1", self.ork("decide", "j", "two", "--replace", "D1"))

    def test_skip_resets_the_round_count(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "block", "--blockers", "1")
        self.work(at["wt"], "src/t1.txt", "fix\n")
        self.ork("verify", at["attempt"])
        self.ork("review", at["attempt"], "--dangerously-skip-review", "--reason", "user said so")
        self.work(at["wt"], "src/t1.txt", "fix 2\n")
        self.ork("verify", at["attempt"])
        self.assertIn("ROUND: 1", self.ork("dispatch", at["attempt"], "--role", "review"))


class WatchFixes(Base):
    def later(self, minutes, *a, code=0, timeout=20):
        import time as _t
        stamp = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(_t.time() + minutes * 60))
        p = subprocess.run([sys.executable, ORK, *a], env=dict(self.env, ORK_NOW=stamp), capture_output=True,
                           text=True, timeout=timeout)
        self.assertEqual(p.returncode, code, f"{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def test_wake_command_may_call_ork(self):
        self.ork("run-start", "--mode", "night")
        self.ork("config-set", "watchdog.wake", f"{sys.executable} {ORK} run-note log woke")
        self.later(30, "watchdog", code=1)
        self.assertIn("log: woke", self.ork("run-show"))

    def test_past_end_alone_is_flagged(self):
        import time as _t
        until = _t.strftime("%H:%M", _t.localtime(_t.time() + 60))
        self.ork("run-start", "--mode", "night", "--until", until)
        self.ork("note", "j", "context", "fresh event")
        out = self.later(3, "watchdog", code=1)
        self.assertIn("PAST END", out)
        self.assertNotIn("no ork event", out)


if __name__ == "__main__":
    unittest.main()
