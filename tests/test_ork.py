#!/usr/bin/env python3
"""Tests for ork.py against a scratch repo with a bare origin and a fake gh.
Run: python3 -I tests/test_ork.py -v"""
import fcntl, glob, io, json, os, shutil, sqlite3, subprocess, sys, tempfile, time, unittest
sys.dont_write_bytecode = True
from contextlib import redirect_stdout, redirect_stderr

HERE = os.path.dirname(os.path.abspath(__file__))
ORK = os.path.join(os.path.dirname(HERE), "scripts", "ork.py")
sys.path.insert(0, os.path.join(HERE, "bin"))
import orkfork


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
        if self.landing != "gitea":
            self.ork("preflight", "j")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def ork(self, *a, code=0):
        p = orkfork.run(a, self.env)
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
        self.ork("review", at["attempt"], "--round", "2", "--verdict", "pass", code=3)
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

    def test_pr_number_kept_when_the_move_is_refused(self):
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

    def test_trial_worktree_under_state_dir(self):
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
        self.ork("close", "j", code=3)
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


class Issue286FixesLine(Base):
    def land_task(self, n, title, *land_args):
        self.ork("task-add", "j", str(n), "--title", title, "--accept", f"test -f src/t{n}.txt",
                 "--after", "", "--brief", self.brief)
        at = self.through_review(n)
        head = json.loads(self.ork("attempt-show", at["attempt"]))["head"]
        self.assertIn("MERGED", self.ork("land", at["attempt"], *land_args))
        with open(self.env["FAKE_GH_STATE"]) as f:
            prs = json.load(f)["prs"]
        default = (f"Task T{n} of j.\n\nACCEPT: `test -f src/t{n}.txt`\n"
                   f"Verified and reviewed by orkestra at {head}.")
        return prs[str(max(map(int, prs)))]["body"], default

    def test_issue_title_ends_body_with_fixes(self):
        body, default = self.land_task(1, "#286: loop PR bodies close their issue")
        self.assertEqual(body, default + "\n\nFixes #286")

    def test_other_titles_get_no_closing_line(self):
        titles = ["task 2", "see #12: not at the start", "#12 no colon", "#x: not a number",
                  "#237 part 1/3: a partial fix"]
        for n, title in enumerate(titles, 2):
            body, default = self.land_task(n, title)
            self.assertEqual(body, default, title)

    def test_explicit_body_is_kept_verbatim(self):
        body, _ = self.land_task(1, "#286: loop PR bodies close their issue", "--body", "hand written")
        self.assertEqual(body, "hand written")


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
    """ork reconcile merges a pr_open GitHub PR only after a fresh trial merge on the newest base passed."""
    PENDING = {"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}
    PASS = {"name": "lint", "state": "SUCCESS", "bucket": "pass"}
    FAIL = {"name": "CI", "state": "FAILURE", "bucket": "fail"}

    def gh(self, pr=None, **knobs):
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

    def counting_suite(self):
        self.counter = os.path.join(self.d, "suite.count")
        self.ork("plan-set", "j", "--suite", f"echo x >> {self.counter} && test -f a.txt")
        self.ork("preflight", "j")

    def runs(self):
        if not os.path.exists(self.counter):
            return 0
        with open(self.counter) as f:
            return len(f.read().splitlines())

    def push_main(self, name, text=None):
        other = tempfile.mkdtemp(dir=self.d)
        run("git", "clone", "-q", self.origin, other)
        if text is None:
            run("git", "-C", other, "rm", "-q", name)
        else:
            with open(os.path.join(other, *name.split("/")), "w") as f:
                f.write(text)
        subprocess.run(["git", "-C", other, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", other, "commit", "-qm", "base moves"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")

    def land_pending(self, n):
        self.task(n)
        aid = self.through_review(n)["attempt"]
        self.assertIn("waiting for checks: CI", self.ork("land", aid))
        return aid

    def test_conflict_fails_the_attempt_and_leaves_the_pr_open(self):
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.push_main("src/t1.txt", "from main\n")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("conflict with the newest base", out)
        self.assertNotIn("MERGED j/T1.1", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "failed")

    def test_passing_trial_merges_as_before(self):
        self.counting_suite()
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.push_main("src/other.txt", "other\n")
        self.gh(1, checks=[self.PASS])
        before = self.runs()
        out = self.ork("reconcile", "j")
        self.assertIn("MERGED j/T1.1 as PR #1", out)
        self.assertNotIn("TRIAL MERGE FAILED", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "MERGED")
        self.assertEqual(self.runs() - before, 1)
        self.assertIn("remove j/T1.1", out)

    def test_red_suite_on_the_newest_base_fails_the_attempt(self):
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.push_main("a.txt", None)
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("suite fails on the newest base", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "failed")

    def test_setup_failure_is_blamed_on_the_environment(self):
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        self.ork("plan-set", "j", "--setup", "test ! -f src/late.txt")
        self.push_main("src/late.txt", "late\n")
        self.gh(1, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("not the attempt's fault", out)
        self.assertIn("SETUP failed", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "pr_open")

    def test_no_trial_while_checks_are_pending_or_failed(self):
        self.counting_suite()
        self.gh(checks=[self.PENDING])
        aid = self.land_pending(1)
        before = self.runs()
        self.assertIn("waiting for checks", self.ork("reconcile", "j"))
        self.assertEqual(self.runs(), before)
        self.gh(1, checks=[self.FAIL])
        out = self.ork("reconcile", "j")
        self.assertIn("checks failed", out)
        self.assertNotIn("TRIAL MERGE FAILED", out)
        self.assertEqual(self.runs(), before)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.state(aid), "pr_open")

    def test_a_failed_trial_does_not_stop_the_next_attempt(self):
        self.gh(checks=[self.PENDING])
        a1 = self.land_pending(1)
        a2 = self.land_pending(2)
        self.push_main("src/t1.txt", "from main\n")
        self.gh(1, checks=[self.PASS])
        self.gh(2, checks=[self.PASS])
        out = self.ork("reconcile", "j")
        self.assertIn("TRIAL MERGE FAILED", out)
        self.assertIn("MERGED j/T2.1 as PR #2", out)
        self.assertEqual(self.gh()["prs"]["1"]["state"], "OPEN")
        self.assertEqual(self.gh()["prs"]["2"]["state"], "MERGED")
        self.assertEqual(self.state(a1), "failed")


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
        self.gitea.merge(1)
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

    def test_pr_number_kept_when_the_move_is_refused(self):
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
        self.assertEqual(self.detect(), "local")
        run("git", "-C", self.repo, "remote", "set-url", "origin", self.origin)
        self.assertEqual(self.detect(), "local")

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


class Issue286FixesLineGitea(GiteaBase):
    def land_task(self, n, title):
        self.ork("task-add", "j", str(n), "--title", title, "--accept", f"test -f src/t{n}.txt",
                 "--after", "", "--brief", self.brief)
        at = self.through_review(n)
        head = json.loads(self.ork("attempt-show", at["attempt"]))["head"]
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        posts = [r for r in self.gitea.requests if r[0] == "POST" and r[1].endswith("/pulls")]
        default = (f"Task T{n} of j.\n\nACCEPT: `test -f src/t{n}.txt`\n"
                   f"Verified and reviewed by orkestra at {head}.")
        return posts[-1][3]["body"], default

    def test_issue_title_ends_body_with_fixes(self):
        body, default = self.land_task(1, "#286: loop PR bodies close their issue")
        self.assertEqual(body, default + "\n\nFixes #286")

    def test_plain_title_has_no_closing_line(self):
        body, default = self.land_task(1, "task 1")
        self.assertEqual(body, default)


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
        self.gitea.statuses[head] = [{"context": "review-bot", "status": "error"}]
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
        self.assertIn("password=wrong", p.stdout)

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
        subprocess.run("touch $(git rev-parse --git-dir)/built", shell=True, cwd=at["wt"], check=True)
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
        self.assertIn("1/1 merged", self.ork("plans"))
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


class Issue371Cleaned(Base):
    """Issue #371: a discarded attempt that was cleaned does not count as merged."""

    landing = "local"

    def state(self, attempt):
        return json.loads(self.ork("attempt-show", attempt))["state"]

    def discard_and_clean(self):
        self.task(1); self.task(2, after="1")
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.ork("attempt-set", at["attempt"], "--state", "discarded")
        self.ork("clean", "--job", "j")
        self.assertEqual(self.state(at["attempt"]), "cleaned")

    def test_discarded_task_stays_open(self):
        self.discard_and_clean()
        ready = self.ork("ready", "j")
        self.assertIn("T1", ready)
        self.assertNotIn("T2", ready)
        self.assertIn("0/2 merged", self.ork("plans"))
        out = self.ork("close", "j", code=3)
        self.assertIn("T1", out)
        self.assertNotIn("Closed: j", out)
        self.assertEqual(json.loads(self.ork("attempt-new", "j", "1"))["attempt"], "j/T1.2")

    def test_discarded_task_can_be_cancelled(self):
        self.discard_and_clean()
        self.assertNotIn("T1 is merged", self.ork("task-set", "j", "1", "cancelled"))

    def test_merged_task_stays_merged_after_clean(self):
        self.task(1); self.task(2, after="1")
        at = self.through_review(1)
        self.ork("land", at["attempt"])
        self.ork("clean", "--job", "j")
        self.assertEqual(self.state(at["attempt"]), "cleaned")
        ready = self.ork("ready", "j")
        self.assertIn("T2", ready)
        self.assertNotIn("T1", ready)
        self.ork("task-set", "j", "1", "cancelled", code=3)

    def test_superseded_attempt_is_kept_without_a_merge(self):
        self.task(1)
        first = self.start(1)
        self.work(first["wt"], "src/t1.txt", "first\n")
        second = self.start(1)
        self.work(second["wt"], "src/t1.txt", "second\n")
        self.ork("verify", second["attempt"])
        self.ork("attempt-set", second["attempt"], "--state", "discarded")
        self.ork("clean", "--job", "j")
        self.assertEqual(self.state(second["attempt"]), "cleaned")
        self.assertIn("superseded, but its task is not merged yet", self.ork("clean", "--job", "j"))
        self.assertEqual(self.state(first["attempt"]), "superseded")
        self.assertTrue(os.path.isdir(first["wt"]))


class Issue371ClosedPRs(Base):
    """Issue #371: ork close names only merged PRs."""

    def test_close_names_only_merged_prs(self):
        self.task(1)
        first = self.through_review(1)
        self.ork("land", first["attempt"], "--no-merge")
        second = self.through_review(1)
        self.ork("land", second["attempt"])
        out = self.ork("close", "j")
        self.assertEqual([x for x in out.splitlines() if x.startswith("PRs merged:")], ["PRs merged: #2"])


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
        self.ork("attempt-new", "o", "1", code=3)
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
        self.ork("verify", a2["attempt"])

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
        self.ork("review", at["attempt"], "--dangerously-skip-review", code=2)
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
        self.ork("dispatch", at["attempt"], "--role", "review", code=2)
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


class Issue118AcceptRepeatsSuite(BriefCheck):
    SUITE = "printf '%s\\n' tests/test_a.py tests/test_b*.py | xargs -n 1 python3 -I"
    HEAD = "test -f src/t1.txt && "
    BRIEF = "ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n"
    TAIL = "; keep only the new test class in ACCEPT"

    def check(self, accept, suite=None, code=0):
        self.ork("plan-set", "j", "--suite", self.SUITE if suite is None else suite)
        self.add(self.BRIEF, accept=accept)
        return self.ork("brief-check", "j", "1", code=code)

    def warning(self, out):
        lines = [x for x in out.splitlines() if x.startswith("warning: ACCEPT repeats the SUITE:")]
        self.assertEqual(len(lines), 1, out)
        self.assertTrue(lines[0].endswith(self.TAIL), lines[0])
        return lines[0]

    def ok(self, out):
        self.assertIn("BRIEF OK", out)
        self.assertNotIn("BRIEF CHECK FAILED", out)
        self.assertIn("BEFORE on ", out)

    def test_verbatim_suite_warns(self):
        out = self.check(self.HEAD + self.SUITE)
        self.assertIn(self.SUITE, self.warning(out))
        self.ok(out)

    def test_glob_warns_and_names_the_glob_without_the_separator(self):
        out = self.check(self.HEAD + 'for f in tests/test_b*.py; do python3 -I "$f"; done')
        line = self.warning(out)
        self.assertIn("tests/test_b*.py", line)
        self.assertNotIn("tests/test_b*.py;", line)
        self.ok(out)

    def test_whole_suite_file_warns(self):
        out = self.check(self.HEAD + "python3 -I tests/test_a.py -v")
        self.assertIn("tests/test_a.py", self.warning(out))
        self.ok(out)

    def test_file_matching_a_suite_glob_warns(self):
        out = self.check(self.HEAD + "python3 -I tests/test_b2.py")
        self.assertIn("tests/test_b2.py", self.warning(out))
        self.ok(out)

    def test_single_class_does_not_warn(self):
        out = self.check(self.HEAD + "python3 -I tests/test_a.py SomeClass")
        self.assertNotIn("ACCEPT repeats the SUITE", out)
        self.ok(out)

    def test_real_suite_and_single_class_accepts_do_not_warn(self):
        suite = ("printf '%s\\n' tests/test_ork.py tests/test_version.py tests/test_loop*.py "
                 "| xargs -P 6 -n 1 python3 -I")
        for accept in ("python3 -I tests/test_loop.py Issue113PartialLogLine",
                       "python3 -I tests/test_loop_post.py A && python3 -I tests/test_loop_sandbox.py B"):
            self.assertNotIn("ACCEPT repeats the SUITE", self.check(self.HEAD + accept, suite=suite))

    def test_command_boundaries_not_substring(self):
        self.assertNotIn("ACCEPT repeats the SUITE", self.check(self.HEAD + "make test-foo", suite="make test"))
        self.assertIn("`make test`", self.warning(self.check(self.HEAD + "make test", suite="make test")))

    def test_file_after_or_is_split_and_reported_once(self):
        out = self.check("test -f src/t1.txt || python3 -I tests/test_a.py")
        self.assertIn("tests/test_a.py", self.warning(out))
        self.ok(out)
        out = self.check(self.HEAD + "python3 -I tests/test_a.py && python3 -I tests/test_a.py -v")
        self.assertEqual(self.warning(out).count("tests/test_a.py"), 1)
        self.ok(out)

    def test_empty_suite_and_unbalanced_quote_never_crash(self):
        out = self.check(self.HEAD + "python3 -I tests/test_a.py", suite="")
        self.assertNotIn("ACCEPT repeats the SUITE", out)
        self.ok(out)
        out = self.check(self.HEAD + 'echo "oops')
        self.assertNotIn("Traceback", out)
        self.assertTrue(out.strip().splitlines()[-1].startswith(("BRIEF OK", "BRIEF CHECK FAILED")), out)


class Issue190ProtectedEdit(BriefCheck):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, ".github", "workflows"))
        with open(os.path.join(self.repo, ".github", "workflows", "t.yml"), "w") as f:
            f.write("on: push\n")
        run("git", "-C", self.repo, "add", "."); run("git", "-C", self.repo, "commit", "-qm", "workflow")
        run("git", "-C", self.repo, "push", "-q", "origin", "main")

    ALLOW = "ALLOW-PROTECTED: a person makes this change\n"

    def test_allowed_protected_edit_warns_and_the_brief_passes(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt, .github/workflows/t.yml\nCREATE: src/t1.txt\n"
                 + self.ALLOW + "ACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**)", out)
        self.assertIn(": a loop round cannot edit it; allowed by ALLOW-PROTECTED: a person makes this change", out)
        self.assertIn("BRIEF OK", out)
        self.assertNotIn("EDIT src/m.txt matches loop.protected_globs", out)

    def test_protected_create_fails(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: CLAUDE.md\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("- CREATE CLAUDE.md matches loop.protected_globs (CLAUDE.md)", out)
        self.assertIn("BRIEF CHECK FAILED", out)

    def test_unprotected_paths_do_not_warn(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.assertNotIn("matches loop.protected_globs", self.ork("brief-check", "j", "1"))

    def test_task_override_replaces_the_defaults(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.ork("plan-set", "j", "--loop", "loop.protected_globs=src/**")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("- EDIT src/m.txt matches loop.protected_globs (src/**)", out)
        self.assertIn("- CREATE src/t1.txt matches loop.protected_globs (src/**)", out)

    def test_globby_edit_warns_for_each_matching_base_file(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: .github/**\nCREATE: src/t1.txt\n" + self.ALLOW + "ACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**)", out)


class Issue239GlobScope(Base):
    def scope(self, path, entries):
        sys.path.insert(0, os.path.dirname(ORK))
        import ork
        return ork.in_scope(path, entries)

    def publish(self, name):
        os.makedirs(os.path.dirname(os.path.join(self.repo, *name.split("/"))), exist_ok=True)
        with open(os.path.join(self.repo, *name.split("/")), "w") as f:
            f.write("x\n")
        run("git", "-C", self.repo, "add", "."); run("git", "-C", self.repo, "commit", "-qm", f"add {name}")
        run("git", "-C", self.repo, "push", "-q", "origin", "main")

    def check(self, brief):
        path = os.path.join(self.d, "b.md")
        with open(path, "w") as f:
            f.write(brief)
        self.ork("task-add", "j", "1", "--title", "t", "--accept", "test -f src/t1.txt", "--brief", path)
        return self.ork("brief-check", "j", "1")

    def verify_nested(self):
        self.task(1)
        at = self.start(1)
        os.makedirs(os.path.join(at["wt"], "src", "a"))
        self.work(at["wt"], "src/t1.txt")
        self.work(at["wt"], "src/a/b.txt")
        return at

    def test_single_star_stays_in_one_segment(self):
        self.assertTrue(self.scope("src/a.py", ["src/*"]))
        self.assertFalse(self.scope("src/a/b.py", ["src/*"]))

    def test_double_star_matches_any_depth(self):
        self.assertTrue(self.scope("src/a/b.py", ["src/**"]))
        self.assertTrue(self.scope("src/a.py", ["src/**"]))

    def test_question_mark_and_slashless_globs(self):
        self.assertFalse(self.scope("src/a/b.py", ["src/?.py", "src/*.py"]))
        self.assertTrue(self.scope("src/a/b.py", ["src/?/b.py"]))
        self.assertTrue(self.scope("src/t1.txt", ["t?.txt"]))
        self.assertTrue(self.scope("tests/deep/x.py", ["*.py"]))
        self.assertFalse(self.scope("tests/deep/x.py", ["*.txt"]))

    def test_plain_entries_unchanged(self):
        self.assertTrue(self.scope("src/a/b.py", ["src"]))
        self.assertTrue(self.scope("src/a/b.py", ["src/"]))
        self.assertTrue(self.scope("a.txt", ["a.txt"]))
        self.assertFalse(self.scope("sub/a.txt", ["a.txt"]))
        self.assertFalse(self.scope("srcx/a.py", ["src"]))

    def test_verify_single_star_rejects_nested_file(self):
        at = self.verify_nested()
        out = self.ork("verify", at["attempt"], code=1)
        self.assertIn("files outside EDIT/CREATE: src/a/b.txt", out)
        line = next(l for l in out.splitlines() if "outside EDIT/CREATE" in l)
        self.assertNotIn("src/t1.txt", line)

    def test_verify_double_star_accepts_nested_file(self):
        with open(self.brief, "w") as f:
            f.write("ROLE: implement\nTASK: add a file\nEDIT: src/**\nCREATE: none\nACCEPT: see task\n")
        at = self.verify_nested()
        self.assertNotIn("outside EDIT/CREATE", self.ork("verify", at["attempt"]))

    def test_brief_check_single_star_matches_one_segment_of_the_base(self):
        self.publish("lib/x/y.txt")
        out = self.check("ROLE: implement\nTASK: x\nEDIT: lib/*\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.assertIn("warning: EDIT lib/* matches nothing on the base", out)
        self.assertIn("BRIEF OK", out)

    def test_brief_check_double_star_matches_nested_base_file(self):
        self.publish("lib/x/y.txt")
        out = self.check("ROLE: implement\nTASK: x\nEDIT: lib/**\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.assertNotIn("matches nothing on the base", out)
        self.assertIn("BRIEF OK", out)

    def test_brief_check_protected_expansion_uses_path_segments(self):
        self.publish(".github/workflows/t.yml")
        out = self.check("ROLE: implement\nTASK: x\nEDIT: src/m.txt, .github/*\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.assertNotIn(".github/workflows/t.yml matches loop.protected_globs", out)


class Issue240BriefCheckImpact(BriefCheck):
    def setUp(self):
        super().setUp()
        files = {
            "src/timer.py": "DEFAULT_WAIT = 30 * 60\n\n\ndef wait_for(seconds):\n    return seconds\n",
            "tests/test_timer.py": "import unittest\nfrom src.timer import wait_for\n\n\n"
                                   "class T(unittest.TestCase):\n    def test_a(self):\n"
                                   "        self.assertEqual(wait_for(1), 30 * 60 + 60)\n"
                                   "        self.assertIn(\"kind='merge-wait'\", self.id())\n",
            "tests/test_other.py": "X = 29 * 60\nY = \"merge-waiting\"\nZ = {\"kind\": \"merge\"}\n",
        }
        for name, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(self.repo, *name.split("/"))), exist_ok=True)
            with open(os.path.join(self.repo, *name.split("/")), "w") as f:
                f.write(text)
        run("git", "-C", self.repo, "add", "."); run("git", "-C", self.repo, "commit", "-qm", "timer")
        run("git", "-C", self.repo, "push", "-q", "origin", "main")

    def pinned(self, out):
        return [x for x in out.splitlines() if x.startswith("warning: pinned: ")]

    def test_pinned_findings_are_warnings_and_the_brief_passes(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/timer.py\nCHANGES: `1860`, merge-wait\n"
                 "CREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.pinned(out), [
            "warning: pinned: tests/test_timer.py:2 (name wait_for from src/timer.py)",
            "warning: pinned: tests/test_timer.py:7 (value 1860: 30 * 60 + 60)",
            "warning: pinned: tests/test_timer.py:8 (kind merge-wait)"])
        self.assertNotIn("test_other.py", out)
        self.assertIn("BEFORE on ", out)
        self.assertIn("BRIEF OK", out)

    def test_every_changes_line_counts(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCHANGES: 1800\nCREATE: src/t1.txt\nACCEPT: x\n"
                 "CHANGES: `merge-wait`\n")
        self.assertEqual(self.pinned(self.ork("brief-check", "j", "1")), [
            "warning: pinned: tests/test_timer.py:7 (value 1800: 30 * 60)",
            "warning: pinned: tests/test_timer.py:8 (kind merge-wait)"])

    def in_scope(self, edit):
        self.add(f"ROLE: implement\nTASK: x\nEDIT: {edit}\nCHANGES: 1860, merge-wait\n"
                 "CREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.pinned(out), [])
        self.assertIn("BRIEF OK", out)

    def test_literal_test_file_in_scope_is_not_reported(self):
        self.in_scope("src/timer.py, tests/test_timer.py")

    def test_globbed_test_files_in_scope_are_not_reported(self):
        self.in_scope("src/timer.py, tests/*.py")

    def test_nothing_to_scan_prints_no_pinned_line(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertNotIn("pinned:", out)
        self.assertIn("BRIEF OK", out)
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCHANGES: none\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertNotIn("pinned:", out)
        self.assertIn("BRIEF OK", out)

    def test_findings_print_when_the_brief_fails(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/timer.py, src/gone.txt\nCHANGES: merge-wait\n"
                 "CREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("EDIT src/gone.txt does not exist", out)
        self.assertIn("warning: pinned: tests/test_timer.py:8 (kind merge-wait)", out)

    def test_findings_print_when_accept_passes_on_the_base(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/timer.py\nCHANGES: merge-wait\nCREATE: src/t1.txt\n"
                 "ACCEPT: x\n", accept="test -f a.txt")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("ACCEPT passes on the base", out)
        self.assertIn("warning: pinned: tests/test_timer.py:2 (name wait_for from src/timer.py)", out)

    def test_scan_reads_the_base_not_the_checkout(self):
        with open(os.path.join(self.repo, "tests", "test_local.py"), "w") as f:
            f.write("Z = 1860\n")
        run("git", "-C", self.repo, "add", "."); run("git", "-C", self.repo, "commit", "-qm", "local")
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCHANGES: 1860\nCREATE: src/t1.txt\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: pinned: tests/test_timer.py:7 (value 1860: 30 * 60 + 60)", out)
        self.assertNotIn("test_local.py", out)

    def test_brief_changes_parser(self):
        sys.path.insert(0, os.path.dirname(ORK))
        from orkloop import impact
        text = ("TASK: x\nCHANGES: `1800`, merge-wait ,, loop.step_timeout_m\nEDIT: a\nCHANGES: none\n"
                "CHANGES:wait_for\n  CHANGES: indented\nNOTE CHANGES: x\nCHANGES: ` `\n")
        self.assertEqual(impact.brief_changes(text), ["1800", "merge-wait", "loop.step_timeout_m", "wait_for"])
        self.assertEqual(impact.brief_changes("TASK: x\n"), [])


class Issue241BriefContradiction(BriefCheck):
    PROBLEM = ": a loop round cannot edit it; do this change outside the loop, drop it, or add a line ALLOW-PROTECTED: <reason>"
    DENY_TAIL = (": green cannot run it in a round (ork's verify step runs it outside the round); "
                 "give green a command it can run under PITFALLS")
    W1_SUITE = "printf '%s\\n' tests/test_ork.py tests/test_version.py tests/test_loop*.py | xargs -P 6 -n 1 python3 -I"
    RULES = ["Bash(*/ork.py*)", "Bash(ork.py*)", "Bash(* ork.py*)", "Bash(ork:*)", "Bash(* ork *)"]

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, ".github", "workflows"))
        with open(os.path.join(self.repo, ".github", "workflows", "t.yml"), "w") as f:
            f.write("on: push\n")
        run("git", "-C", self.repo, "add", "."); run("git", "-C", self.repo, "commit", "-qm", "workflow")
        run("git", "-C", self.repo, "push", "-q", "origin", "main")

    def deny_lines(self, out):
        return [x for x in out.splitlines() if "matches the round Bash deny" in x]

    def ork_module(self):
        sys.path.insert(0, os.path.dirname(ORK))
        import ork as module
        return module

    def test_protected_paths_without_an_allow_line_fail(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt, .github/workflows/t.yml\nCREATE: CLAUDE.md\n"
                 "ACCEPT: x\n")
        out = self.ork("brief-check", "j", "1", code=1)
        self.assertIn("BRIEF CHECK FAILED", out)
        self.assertIn("- EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**)" + self.PROBLEM, out)
        self.assertIn("- CREATE CLAUDE.md matches loop.protected_globs (CLAUDE.md)" + self.PROBLEM, out)
        self.assertNotIn("warning: EDIT .github/workflows/t.yml", out)
        self.assertNotIn("src/m.txt matches loop.protected_globs", out)
        self.assertNotIn("BEFORE on ", out)

    def test_allow_line_turns_the_problem_into_a_warning(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt, .github/workflows/t.yml\nCREATE: src/t1.txt\n"
                 "ALLOW-PROTECTED: a person edits the workflow by hand\nACCEPT: x\n")
        out = self.ork("brief-check", "j", "1")
        self.assertIn("warning: EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**): "
                      "a loop round cannot edit it; allowed by ALLOW-PROTECTED: a person edits the workflow by hand",
                      out)
        self.assertIn("BEFORE on ", out)
        self.assertIn("BRIEF OK", out)
        self.assertNotIn("BRIEF CHECK FAILED", out)

    def test_only_a_column_zero_line_with_a_reason_counts(self):
        for line in ("ALLOW-PROTECTED:", "ALLOW-PROTECTED:   ", "  ALLOW-PROTECTED: x", "NOTE ALLOW-PROTECTED: x"):
            with self.subTest(line=line):
                self.add(f"ROLE: implement\nTASK: x\nEDIT: .github/workflows/t.yml\n{line}\nACCEPT: x\n")
                out = self.ork("brief-check", "j", "1", code=1)
                self.assertIn("- EDIT .github/workflows/t.yml matches loop.protected_globs (.github/**)"
                              + self.PROBLEM, out)

    def test_accept_matching_the_round_deny_warns_and_still_runs(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n",
                 accept="python3 -I scripts/ork.py x")
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.deny_lines(out), ["warning: ACCEPT matches the round Bash deny "
                                                "Bash(python3 -I scripts/ork.py*)" + self.DENY_TAIL])
        self.assertIn("BEFORE on ", out)
        self.assertIn("BRIEF OK", out)

    def test_suite_matching_the_round_deny_warns(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n")
        self.ork("plan-set", "j", "--suite", "test -f a.txt && ork loops")
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.deny_lines(out), ["warning: SUITE matches the round Bash deny Bash(ork:*)"
                                                + self.DENY_TAIL])
        self.assertIn("BRIEF OK", out)

    def test_test_ork_accept_and_the_real_suite_do_not_warn(self):
        self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n",
                 accept="python3 -I tests/test_ork.py Issue286FixesLine")
        self.ork("plan-set", "j", "--suite", self.W1_SUITE)
        out = self.ork("brief-check", "j", "1")
        self.assertEqual(self.deny_lines(out), [])
        self.assertNotIn("commit or PR text", out)
        self.assertIn("BEFORE on ", out)
        self.assertIn("BRIEF OK", out)

    def test_deny_hits(self):
        ork = self.ork_module()
        one = ["Bash(*/ork.py*)"]
        cases = [("python3 scripts/ork.py loops", one), ("python3 -I scripts/ork.py loop show L1", one),
                 ("./scripts/ork.py loops", one), ("/abs/path/scripts/ork.py loops", one),
                 ("python3 ork.py loops", ["Bash(* ork.py*)"]), ("ork loops", ["Bash(ork:*)"]),
                 ("test -f a.txt && ork", ["Bash(ork:*)"]),
                 ("python3 -I tests/test_ork.py X && ork loops", ["Bash(ork:*)", "Bash(* ork *)"]),
                 ("python3 -I tests/test_ork.py", []), ("python3 -I tests/test_ork.py NoComments", []),
                 ("python3 foo_ork.py", []), ("git log --oneline", []), (self.W1_SUITE, []), ("", [])]
        for cmd, want in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(ork.deny_hits(cmd, self.RULES), want)
        self.assertEqual(ork.deny_hits(None, self.RULES), [])

    def test_accept_reading_commit_or_pr_text_fails(self):
        for accept in ("git log -1 --format=%B | grep -q 'Fixes #1'", "gh pr view 1 --json body",
                       "test -f src/t1.txt && git -C . show -s --pretty=%s HEAD",
                       "git log --grep 'Fixes #1' --oneline"):
            with self.subTest(accept=accept):
                self.add("ROLE: implement\nTASK: x\nEDIT: src/m.txt\nCREATE: src/t1.txt\nACCEPT: x\n", accept=accept)
                out = self.ork("brief-check", "j", "1", code=1)
                self.assertIn("- ACCEPT reads commit or PR text (`", out)
                self.assertNotIn("BEFORE on ", out)

    def test_land_text_part(self):
        ork = self.ork_module()
        cases = [("git log -1 --format=%B | grep -q 'Fixes #1'", "git log -1 --format=%B"),
                 ("gh pr view 1 --json body", "gh pr view 1 --json body"),
                 ("test -f a && /usr/bin/git -C x show -s --pretty=%s HEAD", "/usr/bin/git -C x show -s --pretty=%s HEAD"),
                 ("git log --grep 'Fixes #1' --oneline", "git log --grep 'Fixes #1' --oneline"),
                 ("git shortlog --format=%s HEAD~1..", "git shortlog --format=%s HEAD~1.."),
                 ("python3 -I tests/test_ork.py Issue286FixesLine", None), ("git rev-list --count HEAD", None),
                 ("git show HEAD:src/m.txt", None), ("git diff --name-only HEAD~1 | grep -q src/t1.txt", None),
                 ("grep -q 'gh pr view' notes.txt", None), ("echo 'oops", None), ("", None)]
        for cmd, want in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(ork.land_text_part(cmd), want)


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


class Issue249DecisionAuthor(Base):
    """#249: a decision recorded without --by is the orchestrator's; --by user makes it the user's."""

    def sql(self, q, *args):
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        try:
            r = c.execute(q, args).fetchall()
            c.commit()
            return r
        finally:
            c.close()

    def author(self, ident, show=("plan-show", "j")):
        [line] = [ln for ln in self.ork(*show).splitlines() if ln.startswith(f"- {ident} ")]
        return line.split(" | by: ")[1].split(" | ")[0]

    def decided(self):
        return [ln for ln in self.ork("status").splitlines() if ln.startswith("Decided for you: ")]

    def replaced(self):
        return self.sql("SELECT COUNT(*) FROM events WHERE kind='decision-replaced'")[0][0]

    def rows(self):
        return self.sql("SELECT n, text, by FROM decisions WHERE job='j' ORDER BY n")

    def test_default_is_the_orchestrators(self):
        self.ork("decide", "j", "use sqlite")
        self.ork("decide", "j", "keep the cli", "--by", "user")
        self.assertEqual((self.author("D1"), self.author("D2")), ("orkestra", "user"))
        self.assertEqual(self.rows(), [(1, "use sqlite", "orkestra"), (2, "keep the cli", "user")])
        self.assertEqual(self.decided(), ["Decided for you: j D1 use sqlite"])
        handoff = self.ork("handoff")
        self.assertIn("decided for the user: D1 use sqlite", handoff)
        self.assertNotIn("keep the cli", handoff)

    def test_other_author_is_stored_as_given(self):
        self.ork("decide", "j", "picked at night", "--by", "orkestra (full send)")
        self.assertEqual(self.author("D1"), "orkestra (full send)")
        self.assertEqual(self.decided(), ["Decided for you: j D1 picked at night"])

    def test_plain_repeat_changes_nothing(self):
        self.ork("decide", "j", "use sqlite", "--by", "user")
        self.ork("decide", "j", "keep the cli")
        before = self.rows()
        self.assertEqual(self.ork("decide", "j", "use sqlite").strip(), "D1 (already recorded by user)")
        self.assertEqual(self.ork("decide", "j", "keep the cli", "--by", "user").strip(),
                         "D2 (already recorded by orkestra)")
        self.assertEqual(self.ork("decide", "j", "use sqlite", "--by", "orkestra (full send)").strip(),
                         "D1 (already recorded by user)")
        self.assertEqual(self.rows(), before)

    def test_replace_with_same_text_keeps_the_users_decision(self):
        self.ork("decide", "j", "use sqlite", "--by", "user")
        for by in ((), ("--by", "user")):
            self.assertEqual(self.ork("decide", "j", "use sqlite", "--replace", "1", *by).strip(), "D1 unchanged")
        self.assertEqual(self.author("D1"), "user")
        self.assertEqual(self.replaced(), 0)
        self.assertEqual(self.decided(), [])

    def test_replace_with_new_text(self):
        self.ork("decide", "j", "use sqlite", "--by", "user")
        self.assertIn("D1 (replaced; ork uses j D1", self.ork("decide", "j", "use postgres", "--replace", "1"))
        self.assertEqual(self.author("D1"), "orkestra")
        self.assertEqual(self.decided(), ["Decided for you: j D1 use postgres"])
        self.ork("decide", "j", "use mariadb", "--replace", "1", "--by", "user")
        self.assertEqual(self.author("D1"), "user")
        self.assertEqual(self.decided(), [])

    def test_replace_changes_only_the_author(self):
        self.ork("decide", "j", "use sqlite")
        out = self.ork("decide", "j", "use sqlite", "--replace", "1", "--by", "user")
        self.assertEqual(out.strip(), "D1 now by user")
        self.assertNotIn("ork uses", out)
        self.assertEqual(self.replaced(), 1)
        self.assertEqual(self.author("D1"), "user")
        self.assertEqual(self.decided(), [])

    def test_program_decisions(self):
        self.ork("program-new", "tm", "--title", "translator milestones")
        self.ork("plan-set", "j", "--program", "tm")
        self.ork("decide", "tm", "full coverage")
        self.ork("decide", "tm", "stdlib only", "--by", "user")
        show = ("program-show", "tm")
        self.assertEqual((self.author("P1", show), self.author("P2", show)), ("orkestra", "user"))
        self.assertEqual(self.decided(), ["Decided for you: tm P1 full coverage"])

    def test_stored_authors_are_not_rewritten(self):
        self.ork("decide", "j", "first")
        self.sql("INSERT INTO decisions VALUES('j', 2, 'old row', 'user', '2026-01-01 00:00')")
        self.ork("decide", "j", "third")
        self.ork("decide", "j", "first, again", "--replace", "1")
        self.assertEqual(self.sql("SELECT by FROM decisions WHERE job='j' AND n=2"), [("user",)])
        self.assertEqual(self.author("D2"), "user")

    def test_help_states_the_default(self):
        text = lambda *a: " ".join(self.ork(*a, "--help").split())
        self.assertIn("user: the user said it (default: orkestra)", text("decide"))
        self.assertIn("--by {user,orkestra}", text("loop", "say"))
        loop = text("loop")
        self.assertIn("add a note to a loop's dossier", loop)
        self.assertNotIn("user note", loop)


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
        self.later(31, "watchdog", code=1)
        self.assertEqual(self.read(mark).count("STALLED"), 1)
        self.ork("watchdog")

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


SHIM314 = """#!{python}
import fcntl, glob, os, sys
a = sys.argv[1:]
if "worktree" in a:
    i = a.index("worktree")
    if i + 1 < len(a) and a[i + 1] in ("add", "remove", "prune"):
        held = False
        for p in glob.glob(os.path.join(os.environ["ORK_STATE"], "repo-*.lock")):
            with open(p, "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held = True
        with open({log!r}, "a") as f:
            f.write(a[i + 1] + " " + ("held" if held else "free") + chr(10))
os.execv({git!r}, [{git!r}] + a)
"""

PROBE314 = """import fcntl, glob, os, sys
held = False
for p in glob.glob(os.path.join(os.environ["ORK_STATE"], "repo-*.lock")):
    with open(p, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            held = True
with open(sys.argv[1], "a") as f:
    f.write("suite " + ("held" if held else "free") + chr(10))
"""

RECORD314 = """import contextlib, json, sys
sys.path.insert(0, sys.argv[1])
import ork
seen = []
held = []
real = ork.locked


@contextlib.contextmanager
def spy(key="state"):
    seen.append([key, list(held)])
    with real(key):
        held.append(key)
        try:
            yield
        finally:
            held.remove(key)


ork.locked = spy
rc = ork.main(sys.argv[3:])
with open(sys.argv[2], "w") as f:
    json.dump(seen, f)
sys.exit(rc)
"""


class Issue314WorktreeLock(Base):
    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.d, "wt.log")
        shim_dir = os.path.join(self.d, "gitshim")
        os.makedirs(shim_dir)
        shim = os.path.join(shim_dir, "git")
        with open(shim, "w") as f:
            f.write(SHIM314.format(python=sys.executable, log=self.log, git=shutil.which("git")))
        os.chmod(shim, 0o755)
        self.env["PATH"] = shim_dir + os.pathsep + self.env["PATH"]
        self.probe = os.path.join(self.d, "probe.py")
        with open(self.probe, "w") as f:
            f.write(PROBE314)
        self.record = os.path.join(self.d, "record.py")
        with open(self.record, "w") as f:
            f.write(RECORD314)

    def ork(self, *a, code=0):
        p = orkfork.run(a, self.env, timeout=180)
        self.assertEqual(p.returncode, code, f"ork {' '.join(a)}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def lines(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            out = f.read().split()
        os.remove(self.log)
        return [" ".join(out[i:i + 2]) for i in range(0, len(out), 2)]

    def locks(self):
        return sorted(os.path.basename(p) for p in glob.glob(os.path.join(self.env["ORK_STATE"], "repo-*.lock")))

    def repo_lock_held(self):
        for p in glob.glob(os.path.join(self.env["ORK_STATE"], "repo-*.lock")):
            with open(p, "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
        return False

    def ork_behind_state_lock(self, *args):
        f = open(os.path.join(self.env["ORK_STATE"], "ork.lock"), "a")
        fcntl.flock(f, fcntl.LOCK_EX)
        p = subprocess.Popen([sys.executable, ORK, *args], env=self.env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
        try:
            start = time.time()
            while not self.repo_lock_held():
                self.assertIsNone(p.poll(), f"ork {' '.join(args)} exited before taking the repo lock")
                if time.time() - start > 30:
                    self.fail(f"ork {' '.join(args)} did not take the repo lock before the state lock")
                time.sleep(0.02)
        finally:
            f.close()
            try:
                out, _ = p.communicate(timeout=120)
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate()
                raise
        self.assertEqual(p.returncode, 0, f"ork {' '.join(args)}\n{out}")
        return out

    def set_suite(self, cmd):
        self.ork("plan-set", "j", "--suite", cmd)

    def landed(self):
        self.task(1)
        at = self.through_review(1)
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.lines()
        return at

    def test_preflight_and_brief_check_lock_git_not_the_suite(self):
        self.set_suite(f"{sys.executable} {self.probe} {self.log} && test -f a.txt")
        self.lines()
        self.ork("preflight", "j")
        self.assertEqual(self.lines(), ["add held", "suite free", "remove held", "prune held"])
        self.task(1)
        self.lines()
        self.ork("brief-check", "j", "1")
        self.assertEqual(self.lines(), ["add held", "remove held", "prune held"])
        self.assertEqual(len(self.locks()), 1)

    def test_clean_takes_the_repo_lock_before_the_state_lock(self):
        at = self.landed()
        out = self.ork_behind_state_lock("clean", at["attempt"])
        self.assertIn("remove j/T1.1", out)
        self.assertEqual(self.lines(), ["remove held", "prune held"])
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertEqual(len(self.locks()), 1)

    def test_close_takes_the_repo_lock_before_the_state_lock(self):
        at = self.landed()
        out = self.ork_behind_state_lock("close", "j")
        self.assertIn("Closed: j", out)
        got = self.lines()
        self.assertEqual(set(got), {"add held", "remove held", "prune held"})
        self.assertEqual(got.count("add held"), 1)
        self.assertFalse(os.path.exists(at["wt"]))
        self.assertEqual(len(self.locks()), 1)

    def test_reconcile_takes_the_repo_lock_before_the_state_lock(self):
        at = self.landed()
        seen_path = os.path.join(self.d, "seen.json")
        p = subprocess.run([sys.executable, "-I", self.record, os.path.dirname(ORK), seen_path, "reconcile", "j"],
                           env=self.env, capture_output=True, text=True, timeout=180)
        self.assertEqual(p.returncode, 0, f"{p.stdout}\n{p.stderr}")
        self.assertIn("remove j/T1.1", p.stdout)
        self.assertEqual(self.lines(), ["remove held", "prune held"])
        with open(seen_path) as f:
            seen = json.load(f)
        self.assertIn([self.repo, []], seen)
        for key, held in seen:
            if "state" in held:
                self.assertEqual(key, "state", f"{key} locked while the state lock was held")
        self.assertFalse(os.path.exists(at["wt"]))

    def test_discard_takes_the_repo_lock_before_the_state_lock(self):
        self.task(1)
        at = self.start(1)
        self.lines()
        self.ork_behind_state_lock("discard", "j", "--yes", "--reason", "x")
        self.assertEqual(self.lines(), ["remove held", "prune held"])
        self.assertFalse(os.path.exists(at["wt"]))

    def test_cleanup_takes_the_repo_lock_before_the_state_lock(self):
        at = self.landed()
        out = self.ork_behind_state_lock("cleanup")
        self.assertIn("remove j/T1.1", out)
        self.assertEqual(self.lines(), ["remove held", "prune held"])
        self.assertFalse(os.path.exists(at["wt"]))

    def test_land_does_not_wait_for_its_own_lock(self):
        self.task(1)
        at = self.through_review(1)
        self.lines()
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertEqual(self.lines(), ["add held", "remove held", "prune held"])


class NoComments(unittest.TestCase):
    CHECK = os.path.join(os.path.dirname(HERE), "scripts", "check_comments.py")

    def lint(self, name, text):
        d = tempfile.mkdtemp(prefix="ork-comments-")
        self.addCleanup(shutil.rmtree, d)
        path = os.path.join(d, name)
        with open(path, "w") as f:
            f.write(text)
        return subprocess.run([sys.executable, self.CHECK, path], capture_output=True, text=True)

    def test_repo_has_no_comment_lines(self):
        r = subprocess.run([sys.executable, self.CHECK], cwd=os.path.dirname(HERE), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_flags_line_and_trailing_comments(self):
        r = self.lint("a.py", "x = 1\n# a\ny = 2  # b\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.py:2:", r.stderr)
        self.assertIn("a.py:3:", r.stderr)
        r = self.lint("a.sh", "#!/bin/sh\n# a\necho hi  # b\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.sh:2:", r.stderr)
        self.assertIn("a.sh:3:", r.stderr)
        self.assertNotIn("a.sh:1:", r.stderr)

    def test_hash_in_strings_and_shebang_pass(self):
        self.assertEqual(self.lint("a.py", "#!/usr/bin/env python3\nx = '# no'\ny = \"a # b\"\n").returncode, 0)
        self.assertEqual(self.lint("a.sh", "#!/bin/sh\necho '# no' \"a # b\" ${#x} $#\n").returncode, 0)
        self.assertEqual(self.lint("a.txt", "# not code\n").returncode, 0)


if __name__ == "__main__":
    unittest.main()
