#!/usr/bin/env python3
"""Tests for cli/orkloop/forge/gitea.py.
Run: python3 -I cli/tests/forge/test_gitea.py -v"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import gitea

COLD_STARTS = 2, "git-credential reads stdin, and the hook of the fake Gitea runs a second ork while ork land waits"


class GiteaFlow(harness.GiteaBase):
    """The same flow on a Gitea origin (CI green and reviewed by the fake's default)."""

    def test_happy_path_with_dependency_and_cleanup(self):
        self.task(1); self.task(2, after="1")
        self.assertNotIn("T2", self.ork("ready", "j"))
        at = self.through_review(1)
        head = json.loads(self.ork("attempt-show", at["attempt"]))["head"]
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "show", "main:src/t1.txt"), "x")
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
        harness.run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, "src", "m.txt"), "w") as f:
            f.write("from main\n")
        subprocess.run(["git", "-C", other, "commit", "-qam", "main edit"], env=self.env, check=True)
        harness.run("git", "-C", other, "push", "-q", "origin", "main")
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
                subprocess.run([sys.executable, harness.ORK, "attempt-set", aid, "--state", "kept"], env=self.env, check=True,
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
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", self.origin)
        self.assertEqual(self.detect(), "local")

    def test_detect_github_does_not_probe(self):
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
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


class Issue286FixesLineGitea(harness.GiteaBase):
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


class GiteaGate(harness.GiteaBase):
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
        harness.run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, "src", "m.txt"), "w") as f:
            f.write("from main\n")
        subprocess.run(["git", "-C", other, "commit", "-qam", "sibling landed"], env=self.env, check=True)
        harness.run("git", "-C", other, "push", "-q", "origin", "main")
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
        self.assertEqual(harness.run("git", "--git-dir", self.origin, "show", "main:src/t1.txt"), "x")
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


class Issue507GiteaOtherBase(harness.GiteaBase):
    def test_a_pull_request_into_another_base_is_not_merged(self):
        """The base is another one before the land, then a person changes it while the trial runs."""
        self.task(1)
        aid = self.through_review(1)["attempt"]
        self.assertIn("open, not merged", self.ork("land", aid, "--no-merge"))
        before, pr = self.main_sha(), self.gitea.prs[1]
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main:refs/heads/dev")
        said = "PR #1 not merged: it goes into dev, and the base of job j is main"
        pr["base"] = "dev"
        self.assertIn(said, self.ork("land", aid, code=1))
        pr["base"] = None
        self.assertIn("PR #1 not merged: it goes into ?, and", self.ork("land", aid, code=1))
        pr["base"] = "main"
        reads = []

        def moved(method, path):
            if method == "GET" and path.endswith("/pulls/1"):
                reads.append(path)
                pr["base"] = "main" if len(reads) == 1 else "dev"
        self.gitea.hook = moved
        self.assertIn(said, self.ork("land", aid, code=1))
        self.gitea.hook = None
        self.assertEqual((self.state(aid), pr["merged"], self.main_sha()), ("pr_open", False, before))
        pr["base"] = "main"
        self.assertIn("MERGED j/T1.1 as PR #1", self.ork("land", aid))


class GiteaCredential(harness.Base):
    """ork.py git-credential answers git for GITEA_URL's host only; plan-set installs it."""
    URL, HOST, TOKEN = "https://git.example.test", "git.example.test", "s3cret-token"

    def setUp(self):
        super().setUp()
        with open(self.env["ORK_GITEA_ENV"], "w") as f:
            f.write(f"GITEA_URL={self.URL}\nGITEA_USER=ork\nGITEA_TOKEN={self.TOKEN}\n")
        os.chmod(self.env["ORK_GITEA_ENV"], 0o600)

    def cred(self, op, stdin, code=0):
        p = subprocess.run([sys.executable, harness.ORK, "git-credential", op], input=stdin, env=self.env,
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
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", f"{self.URL}/o/r.git")
        harness.run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", f"{self.URL}/o/r.git")
        for _ in range(2):
            self.assertEqual(json.loads(self.ork("plan-set", "j", "--repo", self.repo,
                                                 "--landing", "gitea"))["landing"], "gitea")
        helper = f"!{sys.executable} {os.path.abspath(harness.ORK)} git-credential"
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
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", "https://elsewhere.test/o/r.git")
        self.ork("plan-set", "j", "--repo", self.repo, "--landing", "gitea")
        self.assertEqual(self.helpers(), [])

    def test_token_not_sent_across_redirect(self):
        sys.path.insert(0, harness.HERE)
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
        sys.path.insert(0, os.path.dirname(harness.ORK))
        status, _ = gitea.http_json("GET", f"http://127.0.0.1:{first.server_port}/api/v1/version", "tok")
        self.assertEqual(seen, ["token tok"])
        self.assertEqual([r[2] for r in second.requests], [None])
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()
