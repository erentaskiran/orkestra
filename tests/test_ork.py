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
                        ORK_GITEA_ENV=os.path.join(self.d, "gitea.env"),
                        GIT_AUTHOR_NAME="w", GIT_AUTHOR_EMAIL="w@w", GIT_COMMITTER_NAME="w",
                        GIT_COMMITTER_EMAIL="w@w")
        self.env.pop("FAKE_GH_REQUIRE_CHECKS", None)
        self.brief = os.path.join(self.d, "brief.md")
        with open(self.brief, "w") as f:
            f.write("ROLE: implement\nEDIT: src/*\nCREATE: none\n")
        self.ork("plan-new", "Test job", "--id", "j")
        self.ork("plan-set", "j", "--repo", self.repo, "--landing", self.landing, "--suite", "test -f a.txt",
                 "--done", "test -f a.txt", "--done-cond", "a.txt exists")
        self.ork("plan-move", "j", "next")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def ork(self, *a, code=0):
        p = subprocess.run([sys.executable, ORK, *a], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, f"ork {' '.join(a)}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def task(self, n, after=""):
        self.ork("task-add", "j", str(n), "--title", f"task {n}", "--accept", f"test -f src/t{n}.txt",
                 "--after", after, "--brief", self.brief)

    def start(self, n):
        return json.loads(self.ork("attempt-new", "j", str(n)))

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
        self.ork("review", at["attempt"], "--round", "1", "--verdict", "pass")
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
        self.assertIn("BLOCKED r1", self.ork("review", at["attempt"], "--round", "1", "--verdict", "block",
                                              "--blockers", "1"))
        self.ork("review", at["attempt"], "--round", "2", "--verdict", "pass", code=3)  # verify first
        self.work(at["wt"], "src/t1.txt", "fixed\n")
        self.ork("verify", at["attempt"])
        self.assertIn("Parked", self.ork("review", at["attempt"], "--round", "2", "--verdict", "block"))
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
        self.ork("review", second["attempt"], "--round", "1", "--verdict", "pass")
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
        self.ork("review", a2["attempt"], "--round", "1", "--verdict", "pass")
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
        c.execute("INSERT INTO attempts VALUES('j/T1.9','j',1,9,'implement',NULL,'/nonexistent','b',NULL,NULL,"
                  "NULL,NULL,'planned',NULL,'x','x')")
        c.commit()
        self.assertIn("planned -> failed", self.ork("reconcile", "j"))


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
        self.ork("review", a2["attempt"], "--round", "1", "--verdict", "pass")
        self.assertIn("conflict", self.ork("land", a2["attempt"], code=1))
        self.assertEqual(self.state(a2["attempt"]), "failed")
        self.assertEqual(len(self.gitea.prs), 1)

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
        self.ork("review", a1["attempt"], "--round", "1", "--verdict", "pass")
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
        self.ork("review", at["attempt"], "--round", "1", "--verdict", "pass")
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
        at = self.start(1)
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
        self.ork("review", a1["attempt"], "--round", "1", "--verdict", "pass")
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


if __name__ == "__main__":
    unittest.main()
