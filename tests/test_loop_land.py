#!/usr/bin/env python3
"""Tests for the ork loop land step, its merge wait and the end of a loop (design §3, §9, §14, §15): GitHub, Gitea and
local landing through cmd_land, waiting:merge with backoff, parks on conflict, red suite, failed CI, merge_wait_max_h
and 5 identical refusals, a land step killed after the merge, distill and the dossier archive, trial worktrees
under STATE/trial (V-S1, V-S1b, V-S1c, V-Q3c land part, V-Q7 c/f, V-M7 parts, V-B4).
Run: python3 -I tests/test_loop_land.py -v"""
import calendar, json, os, shlex, subprocess, sys, time, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_loop import ORK, fakelib, read_file, result, run  # noqa: E402
from test_loop_steps import Steps  # noqa: E402

DISTILL = {"status": "done", "lessons": ["pin the venv"], "reviewer_patterns": ["look for retries"]}


def epoch(ts):
    return calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))


class Land(Steps):
    landing = "pr"

    def setUp(self):
        super().setUp()
        self.gh_state = os.path.join(self.d, "gh.json")
        gh = os.path.join(self.d, "gh")
        with open(gh, "w") as f:  # steps run under env -i: the fake's own variables are baked in
            f.write(f"#!/bin/sh\nFAKE_GH_STATE={shlex.quote(self.gh_state)} FAKE_ORIGIN={shlex.quote(self.origin)} "
                    f"exec {shlex.quote(sys.executable)} {shlex.quote(os.path.join(HERE, 'fake_gh.py'))} \"$@\"\n")
        os.chmod(gh, 0o755)
        self.env["ORK_GH"] = gh
        self.mem = os.path.join(self.home, ".local", "share", "orkestra", "memory", "repo", "ork")
        self.trial = os.path.join(self.state_dir, "trial", "L1")
        self.ork("plan-set", "j", "--landing", self.landing)

    def gh(self, **knobs):
        s = json.loads(read_file(self.gh_state) or '{"n": 0, "prs": {}}')
        s.update(knobs)
        with open(self.gh_state, "w") as f:
            json.dump(s, f)

    def prs(self):
        return json.loads(read_file(self.gh_state) or '{"prs": {}}')["prs"]

    def approved(self, path="src/land.txt", text="l\n", *plan_loop):
        """L1 past its start step, a commit in its worktree, the attempt approved at it and the loop in land."""
        aid, wt = self.started(*plan_loop)[:2]
        with open(os.path.join(wt, *path.split("/")), "w") as f:
            f.write(text)
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", wt, "commit", "-qm", "work"], env=self.env, check=True)
        head = run("git", "-C", wt, "rev-parse", "HEAD")
        self.sql("UPDATE attempts SET state='approved', head=? WHERE id=?", head, aid)
        self.sql("UPDATE loops SET phase='land', verified_head=? WHERE id=1", head)
        return aid, wt, head

    def drive(self, stop_at=None, limit=40):
        """Tick, then wait for each open unit's rc and tick again, until no unit is open or u<stop_at> is."""
        self.tick()
        for _ in range(limit):
            open_ = self.sql("SELECT seq FROM loop_units WHERE loop=1 AND outcome IS NULL")
            if not open_ or (stop_at and open_[0][0] >= stop_at):
                return
            self.wait_rc(1, open_[0][0])
            self.tick()
        self.fail("the loop did not settle")

    def roles(self):
        return [(u[2], u[3]) for u in self.units()]

    def verdicts(self):
        return [json.loads(read_file(os.path.join(self.udir(1, s), "out.json")))["event"]
                for (s,) in self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' ORDER BY seq")]

    def trials(self):
        """Trial-merge suite runs: step sandbox commands with the trial bound read-only."""
        return [b for b in self.calls("bwrap") if ["--ro-bind", self.trial, self.trial] in b["options"]]

    def events(self, kind):
        return [r[0] for r in self.sql("SELECT detail FROM events WHERE kind=? ORDER BY rowid", kind)]

    def notifies(self):
        return [json.loads(p)["reason"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]

    def waiting(self):
        [(since, kind, backoff)] = self.sql("SELECT wait_since, wait_kind, backoff_s FROM loops WHERE id=1")
        return since and epoch(since), kind, backoff

    def posts(self):
        self.tick()
        while self.sql("SELECT seq FROM loop_units WHERE loop IS NULL AND outcome IS NULL"):
            self.wait_rc(0, self.sql("SELECT seq FROM loop_units WHERE loop IS NULL AND outcome IS NULL")[0][0])
            self.tick()


class GitHub(Land):
    def test_merge_method_squash(self):  # loop.merge_method (user 2026-12-05: squash merges)
        aid, wt, head = self.approved("src/land.txt", "l\n", "loop.merge_method=squash")
        self.scenario("distill", [{"out": result(DISTILL)}])
        self.drive()
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(run("git", "--git-dir", self.origin, "log", "-1", "--format=%P", "main").count(" "), 0)
        self.assertEqual(self.events("merge-asked"), ["--squash"])

    def test_land_distill_done_and_archive(self):  # V-S1, V-M7 parts, V-B4 loop land
        self.env["TMPDIR"] = "/nonexistent"
        aid, wt, head = self.approved()
        self.scenario("distill", [{"out": result(DISTILL)}])
        self.drive()
        self.assertEqual(self.roles(), [("start", "ok"), ("land", "ok"), ("distill", "ok"), ("collect", "ok")])
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("merged", 1)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(run("git", "--git-dir", self.origin, "rev-parse", "main^2"), head)
        [t] = self.trials()  # the trial merge ran the job's suite in the step sandbox, under STATE/trial
        self.assertEqual((t["command"][-1], t["options"][-1]), ("true", ["--chdir", self.trial]))
        self.assertFalse(os.path.exists(self.trial))
        self.assertEqual(len(self.events("landed")), 1)
        self.assertEqual(json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])["head"], head)
        self.assertEqual(self.sql("SELECT file, text, state FROM memory_entries ORDER BY id"),
                         [("lessons", "pin the venv", "proposed"), ("reviewer", "look for retries", "proposed")])
        self.posts()
        archived = os.path.join(self.mem, "archive", "j T1 t.md")
        self.assertIn("# j T1 t", read_file(archived))
        self.assertFalse(os.path.exists(os.path.join(self.mem, "tasks", "j T1 t.md")))
        self.assertEqual(self.events("distilled"), [f"dossier archived to {archived}"])
        self.assertIn("## Proposed\n\n- [L1] pin the venv\n", read_file(os.path.join(self.mem, "lessons.md")))
        self.assertEqual(self.notifies(), [])

    def test_auto_merge_waits_until_merged(self):  # V-S1b (gh)
        self.gh(require_checks=True)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        since, kind, backoff = self.waiting()
        self.assertEqual((kind, backoff), ("merge", 10))
        self.advance(9)
        self.drive()
        self.assertEqual(len(self.units()), 2)  # the backoff has not passed: no re-run
        self.advance(1)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting(), (since, "merge", 20))
        subprocess.run([sys.executable, os.path.join(HERE, "fake_gh.py"), "complete", "1"],
                       env=dict(self.env, FAKE_GH_STATE=self.gh_state, FAKE_ORIGIN=self.origin), check=True)
        self.advance(20)
        self.drive(5)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertEqual(len(self.trials()), 1)  # PR head and base unchanged: the re-runs only polled

    def test_five_identical_refusals_park(self):  # V-S1c
        self.gh(refuse="GraphQL: something odd (mergePullRequest)")
        self.approved()
        self.drive()
        for runs, backoff in enumerate((10, 20, 40, 60), 1):  # capped at MERGE_BACKOFF_MAX (60 s)
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
            self.assertEqual(self.waiting()[2], backoff)
            self.advance(backoff - 1)
            self.drive()
            self.assertEqual(len(self.verdicts()), runs)  # not re-run before the backoff
            self.advance(1)
            self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending"] * 4 + ["land-refused"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "refused-5-times"))
        self.assertEqual(len(self.events("merge-refused")), 5)
        self.assertEqual(len(self.trials()), 1)  # one trial-merge suite per (PR head, base sha)
        self.assertEqual(self.notifies(), ["refused-5-times"])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_conflict_parks(self):  # V-S1
        aid, wt, head = self.approved("a.txt", "mine\n")
        other = os.path.join(self.d, "other")
        run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, "a.txt"), "w") as f:
            f.write("theirs\n")
        subprocess.run(["git", "-C", other, "commit", "-qam", "theirs"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "conflict"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("failed",)])
        self.assertEqual(self.prs(), {})
        self.assertEqual(self.notifies(), ["conflict"])

    def test_red_suite_parks(self):  # V-S1
        self.ork("plan-set", "j", "--suite", "test ! -f src/land.txt")
        self.approved()
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "red-suite"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("failed",)])
        self.assertEqual([t["command"][-1] for t in self.trials()], ["test ! -f src/land.txt"])

    def test_merge_wait_max_parks_and_wait_long_notifies(self):  # V-Q7 (f), wait-long for a merge
        self.gh(require_checks=True)
        self.approved()
        self.drive()
        since = self.waiting()[0]
        self.set_clock(since + 3 * 3600)
        self.drive()
        self.assertEqual(self.notifies(), ["wait-long"])
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.set_clock(since + 24 * 3600)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.set_clock(since + 24 * 3600 + 1)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))
        self.assertEqual(self.notifies(), ["wait-long", "merge-wait-max"])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_pending_checks_wait_then_merge(self):  # D15: no merge before every check on the head passed
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        s = json.loads(read_file(self.gh_state))
        s["prs"]["1"]["checks"] = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]
        self.gh(prs=s["prs"])
        self.advance(20)
        self.drive(5)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(len(self.trials()), 1)

    def test_failed_checks_park(self):  # D15: a failed check parks the loop, the PR stays open
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.drive()
        s = json.loads(read_file(self.gh_state))
        s["prs"]["1"]["checks"] = [{"name": "CI", "state": "FAILURE", "bucket": "fail"}]
        self.gh(prs=s["prs"])
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_failed_checks_at_first_land_park(self):  # D15: through cmd_land on the approved attempt
        self.gh(checks=[{"name": "CI", "state": "CANCELLED", "bucket": "cancel"}])
        self.approved()
        self.drive()
        self.assertEqual(self.verdicts(), ["land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_killed_after_the_merge_reruns_to_distill(self):  # V-Q3c (land), Q7 retry once
        self.gh(hang_after_merge=True)
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.tick()
        self.until(lambda: self.prs().get("1", {}).get("state") == "MERGED", "the fake forge merged")
        self.active("ork-L1-u2")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u2"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u2", {}).get("ActiveState") != "active",
                   "step scope ended")
        self.gh(hang_after_merge=False)
        self.advance(20)
        self.drive(4)
        self.assertEqual(self.roles(), [("start", "ok"), ("land", "lost"), ("land", "ok"), ("distill", None)])
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(run("git", "--git-dir", self.origin, "rev-list", "--merges", "--count", "main"), "1")


class Gitea(Land):
    landing = "gitea"

    def setUp(self):
        super().setUp()
        import fake_gitea
        self.gitea = fake_gitea.FakeGitea(self.origin)
        self.addCleanup(self.gitea.stop)
        self.gitea.auto_green = False
        url = self.gitea.url + "/o/r.git"
        run("git", "-C", self.repo, "remote", "set-url", "origin", url)
        run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", url)
        env = os.path.join(self.d, "gitea.env")
        with open(env, "w") as f:
            f.write(f"GITEA_URL={self.gitea.url}\nGITEA_USER=ork\nGITEA_TOKEN={fake_gitea.TOKEN}\n")
        os.chmod(env, 0o600)
        self.env["ORK_GITEA_ENV"] = env
        self.ork("plan-set", "j", "--landing", "gitea")

    def test_no_ci_waits_then_merges(self):  # V-S1b (Gitea)
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("pr_open", 1)])
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(len(self.trials()), 1)
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(20)
        self.drive(5)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertTrue(self.gitea.prs[1]["merged"])
        self.assertEqual(len(self.trials()), 2)  # the gate state changed: one more trial before the merge

    def test_failed_ci_parks(self):  # V-S1b (Gitea)
        aid, wt, head = self.approved()
        self.drive()
        self.gitea.statuses[head] = [{"context": "CI", "status": "failure"}]
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertFalse(self.gitea.prs[1]["merged"])


class RunnerStart(Land):
    def test_trial_leftovers_removed_at_runner_start(self):  # V-B4
        self.approved()
        root = os.path.join(self.state_dir, "trial")
        dead = subprocess.Popen(["true"])
        dead.wait()
        for name in ("L1", "L7", f"p{dead.pid}-x", f"p{os.getpid()}-y"):
            os.makedirs(os.path.join(root, name, "src"))
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started) VALUES(1, 9, 'step', 'land',"
                 " 'land', 'ork-L1-u9', ?, '2100-01-01T00:00:00Z')", self.udir(1, 9))  # an open unit of L1
        self.seed_check()
        runner = subprocess.Popen([sys.executable, ORK, "loop", "runner"], env=self.env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(runner.wait)
        self.addCleanup(fakelib.kill_tree, runner.pid)
        self.until(lambda: self.events("runner-start"), "runner start")
        self.assertEqual(sorted(os.listdir(root)), ["L1", f"p{os.getpid()}-y"])
        self.assertIn(f"trial leftovers removed: L7, p{dead.pid}-x", self.events("runner-start")[0])


if __name__ == "__main__":
    unittest.main()
