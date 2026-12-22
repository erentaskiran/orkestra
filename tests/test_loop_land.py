#!/usr/bin/env python3
"""Tests for the ork loop land step, its merge wait and the end of a loop (design §3, §9, §14, §15): GitHub, Gitea and
local landing through cmd_land, waiting:merge with backoff, parks on conflict, red suite, failed CI, merge_wait_max_h
and 5 identical refusals, a land step killed after the merge, distill and the dossier archive, trial worktrees
under STATE/trial (V-S1, V-S1b, V-S1c, V-Q3c land part, V-Q7 c/f, V-M7 parts, V-B4).
Run: python3 -I tests/test_loop_land.py -v"""
import calendar, contextlib, fcntl, glob, io, json, os, shlex, shutil, sqlite3, subprocess, sys, time, unittest
import unittest.mock
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_loop import ORK, fakelib, read_file, result, run
from test_loop_steps import SCRIPTS, Steps

sys.path.insert(0, SCRIPTS)
import ork
from orkloop import flow, landing, steps

DISTILL = {"status": "done", "lessons": ["pin the venv"], "reviewer_patterns": ["look for retries"]}


def epoch(ts):
    return calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Land(Steps):
    landing = "pr"

    def setUp(self):
        super().setUp()
        self.gh_state = os.path.join(self.d, "gh.json")
        gh = os.path.join(self.d, "gh")
        with open(gh, "w") as f:
            f.write(f"#!/bin/sh\nFAKE_GH_STATE={shlex.quote(self.gh_state)} FAKE_ORIGIN={shlex.quote(self.origin)} "
                    f"exec {shlex.quote(sys.executable)} {shlex.quote(os.path.join(HERE, 'fake_gh.py'))} \"$@\"\n")
        os.chmod(gh, 0o755)
        self.env["ORK_GH"] = gh
        self.mem = os.path.join(self.memory_root(), "repo", "ork")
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
        events = [json.loads(read_file(os.path.join(self.udir(1, s), "out.json")))["event"]
                  for (s,) in self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' ORDER BY seq")]
        return [e for e in events if e != "trial-due"]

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
    def test_merge_method_squash(self):
        aid, wt, head = self.approved("src/land.txt", "l\n", "loop.merge_method=squash")
        self.scenario("distill", [{"out": result(DISTILL)}])
        self.drive()
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(run("git", "--git-dir", self.origin, "log", "-1", "--format=%P", "main").count(" "), 0)
        self.assertEqual(self.events("merge-asked"), ["--squash"])

    def test_land_distill_done_and_archive(self):
        self.env["TMPDIR"] = "/nonexistent"
        aid, wt, head = self.approved()
        self.scenario("distill", [{"out": result(DISTILL)}])
        self.drive()
        self.assertEqual(self.roles(), [("start", "ok"), ("land", "ok"), ("trial", "ok"), ("land", "ok"),
                                        ("distill", "ok"), ("collect", "ok")])
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("merged", 1)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(run("git", "--git-dir", self.origin, "rev-parse", "main^2"), head)
        [t] = self.trials()
        self.assertEqual((t["command"][-1], t["options"][-1]), ("true", ["--chdir", self.trial]))
        self.assertFalse(os.path.exists(self.trial))
        self.assertEqual(len(self.events("landed")), 1)
        self.assertEqual(json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])["head"], head)
        self.assertEqual(self.sql("SELECT file, text, state FROM memory_entries ORDER BY id"),
                         [("lessons", "pin the venv", "proposed"), ("reviewer", "look for retries", "proposed")])
        self.posts()
        archived = os.path.join(self.mem, "archive", "j T1 L1 t.md")
        self.assertIn("# j T1 t", read_file(archived))
        self.assertFalse(os.path.exists(os.path.join(self.mem, "tasks", "j T1 t.md")))
        self.assertEqual(self.events("distilled"), [f"dossier archived to {archived}"])
        self.assertIn("## Proposed\n\n- [L1] pin the venv\n", read_file(os.path.join(self.mem, "lessons.md")))
        self.assertEqual(self.notifies(), ["landed", "memory-proposed"])

    def test_auto_merge_waits_until_merged(self):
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
        self.assertEqual(len(self.units()), 4)
        self.advance(1)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting(), (since, "merge", 20))
        self.assertFalse(self.prs()["1"].get("auto"))
        self.gh(require_checks=False)
        self.advance(20)
        self.drive(7)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertEqual(len(self.trials()), 1)

    def test_five_identical_refusals_park(self):
        self.gh(refuse="GraphQL: something odd (mergePullRequest)")
        self.approved()
        self.drive()
        for runs, backoff in enumerate((10, 20, 40, 60), 1):
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
            self.assertEqual(self.waiting()[2], backoff)
            self.advance(backoff - 1)
            self.drive()
            self.assertEqual(len(self.verdicts()), runs)
            self.advance(1)
            self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending"] * 4 + ["land-refused"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "refused-5-times"))
        self.assertEqual(len(self.events("merge-refused")), 5)
        self.assertEqual(len(self.trials()), 1)
        self.assertEqual(self.notifies(), ["refused-5-times"])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_conflict_goes_to_green(self):
        aid, wt, head = self.approved("a.txt", "mine\n")
        other = os.path.join(self.d, "other")
        run("git", "clone", "-q", self.origin, other)
        with open(os.path.join(other, "a.txt"), "w") as f:
            f.write("theirs\n")
        subprocess.run(["git", "-C", other, "commit", "-qam", "theirs"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")
        self.scenario("green", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        self.assertEqual(self.prs(), {})
        self.assertEqual(self.notifies(), [])

    def test_red_suite_syncs_then_fails_verify(self):
        self.ork("plan-set", "j", "--suite", "test ! -f src/land.txt")
        aid, wt, head = self.approved()
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'green')", head)
        self.scenario("green", [{"hang": True}])
        self.drive(6)
        self.assertEqual(self.roles()[:5], [("start", "ok"), ("land", "ok"), ("trial", "ok"), ("sync", "ok"),
                                            ("verify", "ok")])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        self.assertEqual([t["command"][-1] for t in self.trials()][:1], ["test ! -f src/land.txt"])

    def test_red_suite_parks_without_syncs(self):
        self.ork("plan-set", "j", "--suite", "test ! -f src/land.txt")
        self.approved("src/land.txt", "l\n", "loop.max_syncs=0")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "red-suite"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        self.assertEqual([t["command"][-1] for t in self.trials()], ["test ! -f src/land.txt"])
        self.assertEqual([r for r in self.roles() if r[0] == "sync"], [])

    def test_merge_wait_max_parks_and_wait_long_notifies(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.drive()
        since = self.waiting()[0]
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','86400','test')")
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

    def test_pending_checks_wait_then_merge(self):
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
        self.drive(7)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(len(self.trials()), 1)

    def test_failed_checks_park(self):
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

    def test_failed_checks_at_first_land_park(self):
        self.gh(checks=[{"name": "CI", "state": "CANCELLED", "bucket": "cancel"}])
        self.approved()
        self.drive()
        self.assertEqual(self.verdicts(), ["land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_killed_after_the_merge_reruns_to_distill(self):
        self.gh(hang_after_merge=True)
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive(4)
        self.until(lambda: self.prs().get("1", {}).get("state") == "MERGED", "the fake forge merged")
        self.active("ork-L1-u4")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u4"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u4", {}).get("ActiveState") != "active",
                   "step scope ended")
        self.gh(hang_after_merge=False)
        self.advance(20)
        self.drive(6)
        self.assertEqual(self.roles(), [("start", "ok"), ("land", "ok"), ("trial", "ok"), ("land", "lost"),
                                        ("land", "ok"), ("distill", None)])
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(run("git", "--git-dir", self.origin, "rev-list", "--merges", "--count", "main"), "1")


def _link(run, job):
    return f"https://github.com/o/r/actions/runs/{run}/job/{job}"


RED = [{"name": "test (3.14)", "state": "FAILURE", "bucket": "fail", "link": _link(77, 1)},
       {"name": "test (3.10)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 2)}]
GREEN = [{"name": "test (3.14)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 3)},
         {"name": "test (3.10)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 4)}]
PENDING = [{"name": "test (3.14)", "state": "IN_PROGRESS", "bucket": "pending", "link": _link(77, 1)},
           {"name": "test (3.10)", "state": "IN_PROGRESS", "bucket": "pending", "link": _link(77, 2)}]
RED_AGAIN = [{"name": "test (3.14)", "state": "FAILURE", "bucket": "fail", "link": _link(77, 3)},
             {"name": "test (3.10)", "state": "SUCCESS", "bucket": "pass", "link": _link(77, 2)}]
RED_RUNNING = RED + [{"name": "lint", "state": "IN_PROGRESS", "bucket": "pending", "link": _link(77, 5)}]
RED_NO_LINK = [{"name": "test (3.14)", "state": "FAILURE", "bucket": "fail"}]
HEAD = "a" * 40
OTHER_HEAD = "b" * 40


class Issue214FlakeRerun(Land):
    def setUp(self):
        super().setUp()
        self.patched = None

    def tearDown(self):
        if self.patched is not None:
            self.patched.stop()
        super().tearDown()

    def set_checks(self, checks, **knobs):
        s = json.loads(read_file(self.gh_state))
        for pr in s["prs"].values():
            pr["checks"] = checks
        s.update(knobs)
        with open(self.gh_state, "w") as f:
            json.dump(s, f)

    def gh_state_now(self):
        return json.loads(read_file(self.gh_state))

    def reruns(self):
        return self.gh_state_now().get("reruns", [])

    def last(self):
        [(s,)] = self.sql("SELECT MAX(seq) FROM loop_units WHERE role='land' AND outcome='ok'")
        return json.loads(read_file(os.path.join(self.udir(1, s), "out.json")))

    def parked(self):
        return self.sql("SELECT 1 FROM events WHERE kind='parked'")

    def rerun_events(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='ci-rerun'")

    def waiting_pr(self, checks=PENDING):
        self.gh(checks=checks)
        aid, wt, head = self.approved()
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        return head

    def test_flake_reruns_once_then_merges(self):
        head = self.waiting_pr()
        self.set_checks(RED, after_rerun=GREEN)
        self.advance(10)
        self.drive()
        self.assertEqual(self.last()["event"], "merge-pending")
        self.assertTrue(self.last()["detail"].startswith("ci-rerun:"))
        self.assertEqual(self.reruns(), [["77", True]])
        [(ref, detail)] = self.rerun_events()
        self.assertEqual(ref, "L1")
        self.assertTrue(detail.startswith(head + " "))
        self.assertIn("runs 77 jobs 1", detail)
        [comment] = self.prs()["1"]["comments"]
        for part in ("Reran the failed jobs once", "test (3.14)", "77"):
            self.assertIn(part, comment)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.parked(), [])
        self.scenario("distill", [{"hang": True}])
        self.advance(20)
        self.drive(7)
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(len(self.rerun_events()), 1)

    def test_red_twice_parks(self):
        self.waiting_pr()
        self.set_checks(RED, after_rerun=RED_AGAIN)
        self.advance(10)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.advance(20)
        self.drive()
        self.assertEqual(self.last()["event"], "land-ci-failed")
        self.assertIn("red again after one rerun", self.last()["detail"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(len(self.reruns()), 1)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])

    def test_run_in_progress_waits_for_it(self):
        self.waiting_pr()
        self.set_checks(RED_RUNNING)
        self.advance(10)
        self.drive()
        self.assertEqual(self.last()["event"], "merge-pending")
        self.assertIn("waiting for run", self.last()["detail"])
        self.assertEqual(self.reruns(), [])
        self.assertEqual(self.rerun_events(), [])
        self.set_checks(RED)
        self.advance(20)
        self.drive()
        self.assertEqual(self.reruns(), [["77", True]])
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))

    def test_rerun_not_visible_yet(self):
        self.waiting_pr()
        self.set_checks(RED)
        self.advance(10)
        self.drive()
        self.assertEqual(len(self.reruns()), 1)
        self.advance(20)
        self.drive()
        self.assertEqual(self.last()["event"], "merge-pending")
        self.assertIn("rerun not visible yet", self.last()["detail"])
        self.assertEqual(self.parked(), [])
        self.assertEqual(len(self.reruns()), 1)

    def in_process(self, stub):
        self.patched = unittest.mock.patch.dict(landing.ORK, {"gh": stub})
        self.patched.start()
        self.approved()
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        ctx = {"loop": dict(id=1, job="j")}
        job = {"repo": self.repo, "landing": "pr", "id": "j"}
        at = {"pr": 1, "head": HEAD}
        verdict = {"event": "land-ci-failed", "detail": "PR #1 failed"}
        return landing._ci_rerun(c, ctx, job, at, verdict)

    def test_no_failed_checks_on_the_second_read(self):
        out = self.in_process(lambda *a, **k: (0, json.dumps(GREEN)))
        self.assertEqual(out["event"], "merge-pending")
        self.assertIn("checks changed since pr_merge read them", out["detail"])
        self.assertEqual(self.rerun_events(), [])

    def test_network_error_on_the_checks_read(self):
        def stub(*a, **k):
            return 1, "error connecting to api.github.com"
        out = self.in_process(stub)
        self.assertEqual(out["event"], "merge-pending")
        self.assertTrue(out["detail"].startswith("network: "))
        self.assertEqual(self.rerun_events(), [])

    def test_unreadable_checks_keep_the_verdict(self):
        out = self.in_process(lambda *a, **k: (1, "GraphQL: Could not resolve to a PullRequest"))
        self.assertEqual(out, {"event": "land-ci-failed", "detail": "PR #1 failed"})
        self.assertEqual(self.rerun_events(), [])

    def test_network_error_on_the_rerun(self):
        def stub(*a, **k):
            if a[:2] == ("pr", "checks"):
                return 0, json.dumps(RED)
            return 1, "error connecting to api.github.com"
        out = self.in_process(stub)
        self.assertEqual(out["event"], "merge-pending")
        self.assertTrue(out["detail"].startswith("network: "))
        self.assertEqual(self.rerun_events(), [])

    def test_new_head_gets_its_own_rerun(self):
        self.waiting_pr()
        self.sql("INSERT INTO events VALUES('2026-01-01T00:00:00Z', 'j', 'L1', 'ci-rerun', ?)",
                 f"{OTHER_HEAD} test (3.14): runs 77 jobs 1")
        self.set_checks(RED, after_rerun=GREEN)
        self.advance(10)
        self.drive()
        self.assertEqual(len(self.reruns()), 1)
        self.assertEqual(self.parked(), [])
        self.assertTrue(self.last()["detail"].startswith("ci-rerun:"))

    def test_no_run_link_parks(self):
        self.waiting_pr()
        self.set_checks(RED_NO_LINK)
        self.advance(10)
        self.drive()
        self.assertEqual(self.last()["event"], "land-ci-failed")
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.reruns(), [])

    def test_refused_rerun_parks(self):
        self.waiting_pr()
        self.set_checks(RED, refuse_rerun="run 77 cannot be rerun")
        self.advance(10)
        self.drive()
        self.assertEqual(self.last()["event"], "land-ci-failed")
        self.assertIn("rerun failed", self.last()["detail"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.rerun_events(), [])

    def test_first_land_reruns(self):
        self.gh(checks=RED)
        self.approved()
        self.drive()
        self.assertEqual(self.reruns(), [["77", True]])
        self.assertTrue(self.last()["detail"].startswith("ci-rerun:"))
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))


class Issue375RepairRedCI(Land):
    """#375: a loop parked after its PR was opened is repaired with `ork loop resume L1 --phase green`: the pr_open
    attempt is live again, so the verify after the repair is recorded."""

    def set_checks(self, checks):
        s = json.loads(read_file(self.gh_state))
        for pr in s["prs"].values():
            pr["checks"] = checks
        self.gh(prs=s["prs"])

    def state_of_attempt(self):
        [(state,)] = self.sql("SELECT state FROM attempts")
        return state

    def moves(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='live' AND detail LIKE '%resumed in%'")

    def rounds_run(self):
        return self.sql("SELECT COUNT(*) FROM loop_units WHERE kind='round'")[0][0]

    def park_red(self):
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.advance(10)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.state_of_attempt(), "pr_open")

    def red_ci_after_real_rounds(self):
        k1 = {"id": "K1", "text": "x is set", "proof": "manual", "how": "read src/x.py", "generatable": False}
        green = [{"write": {"src/x.py": f"x = {i}\n"},
                  "out": result({"status": "done", "summary": f"green {i}", "disputes": []})} for i in (1, 2)]
        review = {"out": result({"status": "done", "verdict": "pass", "findings": [], "gaming_check": [],
                                 "coverage": [{"criterion": "K1", "manual": "m"}]})}
        met = {"out": result({"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"}],
                              "request_met": "met", "evidence": "all met"})}
        self.scenario("contract", [{"out": result({"status": "done", "criteria": [k1], "deps": []})}])
        self.scenario("green", green)
        self.scenario("review", [review] * 2)
        self.scenario("acceptance", [met] * 2)
        self.scenario("distill", [{"out": result(DISTILL)}])
        aid = self.started()[0]
        self.gh(checks=RED, after_rerun=RED_AGAIN)
        self.park_red()
        return aid

    def red_ci(self):
        self.gh(checks=RED, after_rerun=RED_AGAIN)
        aid, wt, head = self.approved()
        self.park_red()
        return aid, head

    def assert_merged(self):
        self.assertEqual(list(self.prs()), ["1"])
        self.assertEqual(json.loads(read_file(self.gh_state))["n"], 1)
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.state_of_attempt(), "merged")

    def test_resume_green_repairs_and_merges_the_same_pr(self):
        aid = self.red_ci_after_real_rounds()
        [(first,)] = self.sql("SELECT head FROM attempts")
        parked_at = self.units()[-1][0]
        self.ork("loop", "resume", "L1", "--phase", "green")
        self.assertEqual(self.state_of_attempt(), "live")
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.assertEqual(self.moves(), [(aid, "L1 resumed in green")])
        self.set_checks(GREEN)
        self.drive()
        after = [(role, outcome) for seq, _, role, outcome in self.units() if seq > parked_at]
        for role in ("green", "verify", "review", "acceptance", "land"):
            self.assertIn((role, "ok"), after)
        self.assertEqual({outcome for _, outcome in after}, {"ok"}, after)
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        [(new,)] = self.sql("SELECT head FROM attempts")
        self.assertNotEqual(new, first)
        self.assertEqual(self.prs()["1"]["headRefOid"], new)
        self.assertEqual(run("git", "--git-dir", self.origin, "rev-parse", "main^2"), new)
        self.assert_merged()

    def test_plain_resume_of_a_loop_parked_in_verify_records_the_verify(self):
        aid, head = self.red_ci()
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'green')", head)
        self.sql("UPDATE loops SET phase='verify', state='parked', park_reason='failed-twice' WHERE id=1")
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.state_of_attempt(), "live")
        self.assertEqual(self.moves(), [(aid, "L1 resumed in verify")])
        self.tick()
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE loop=1 AND outcome IS NULL")
        self.wait_rc(1, seq)
        self.collect()
        self.assertEqual(self.units()[-1][2:], ("verify", "ok"))
        self.assertEqual(self.state_of_attempt(), "verified")
        self.assertEqual(self.loop_row()[:2], ("review", "running"))

    def test_plain_resume_of_the_red_ci_park_stays_in_land(self):
        self.red_ci()
        rounds = self.rounds_run()
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.loop_row()[0], "land")
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.drive()
        self.assertEqual(self.loop_row()[0], "land")
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.assertEqual(self.moves(), [])
        self.assertEqual(self.rounds_run(), rounds)

    def test_resume_of_a_paused_merge_wait_keeps_pr_open(self):
        self.gh(checks=PENDING)
        self.approved()
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.ork("loop", "pause", "L1")
        self.assertEqual(self.loop_row()[:2], ("land", "paused"))
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.loop_row()[:2], ("land", "running"))
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.assertEqual(self.moves(), [])

    def test_resume_review_keeps_pr_open_and_merges(self):
        self.red_ci_after_real_rounds()
        self.set_checks(GREEN)
        self.ork("loop", "resume", "L1", "--phase", "review")
        self.assertEqual(self.state_of_attempt(), "pr_open")
        self.drive()
        self.assertEqual(self.moves(), [])
        self.assert_merged()

    def park_with(self, phase, attempt_state):
        self.sql("UPDATE loops SET phase=?, state='parked', park_reason='failed-twice' WHERE id=1", phase)
        self.sql("UPDATE attempts SET state=?", attempt_state)

    def test_resume_moves_a_pr_open_attempt_only_when_verify_is_ahead(self):
        self.approved()
        ahead = ("start", "contract", "red", "green", "verify", "judge")
        for phase in ahead + ("review", "acceptance", "land", "sync", "distill"):
            with self.subTest(phase=phase):
                self.park_with(phase, "pr_open")
                self.ork("loop", "resume", "L1", "--phase", phase)
                self.assertEqual(self.state_of_attempt(), "live" if phase in ahead else "pr_open")

    def test_resume_keeps_an_attempt_that_is_not_pr_open(self):
        self.approved()
        for state in ("live", "verified", "approved"):
            for phase in ("green", "verify"):
                with self.subTest(state=state, phase=phase):
                    self.park_with(phase, state)
                    self.ork("loop", "resume", "L1", "--phase", phase)
                    self.assertEqual(self.state_of_attempt(), state)
                    self.assertEqual(self.moves(), [])


class Issue375OtherPhaseStep(Land):
    """#375: a loop retries a lost, timed-out or failed step only while it is in the phase of that step."""

    set_checks = Issue375RepairRedCI.set_checks
    state_of_attempt = Issue375RepairRedCI.state_of_attempt
    red_ci_after_real_rounds = Issue375RepairRedCI.red_ci_after_real_rounds
    assert_merged = Issue375RepairRedCI.assert_merged

    def park_red(self):
        """Where red_ci_after_real_rounds parks, here with no red CI: the PR waits with pending checks, then gh is
        gone, so the land step fails twice."""
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.set_checks(PENDING)
        gh = self.env["ORK_GH"]
        os.rename(gh, gh + ".away")
        self.advance(10)
        self.drive()
        os.rename(gh + ".away", gh)
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        self.assertEqual(self.state_of_attempt(), "pr_open")

    def resume_after_failed_land(self, *phase):
        """Park with a failed land step, resume, drive to the end; returns the id of the last failed land step and
        the (id, kind, role, outcome, retry_of) of every unit after it."""
        self.red_ci_after_real_rounds()
        [(last, seq, role, outcome)] = self.sql("SELECT id, seq, role, outcome FROM loop_units ORDER BY seq DESC"
                                                " LIMIT 1")
        self.assertEqual((role, outcome), ("land", "failed"))
        self.set_checks(GREEN)
        self.ork("loop", "resume", "L1", *phase)
        self.drive()
        after = self.sql("SELECT id, kind, role, outcome, retry_of FROM loop_units WHERE loop=1 AND seq>?"
                         " ORDER BY seq", seq)
        self.assertEqual({u[3] for u in after}, {"ok"}, after)
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assert_merged()
        return last, after

    def test_resume_green_runs_the_green_round_and_merges_the_same_pr(self):
        _, after = self.resume_after_failed_land("--phase", "green")
        self.assertEqual(after[0][1:3], ("round", "green"))

    def test_resume_verify_runs_verify_and_merges_the_same_pr(self):
        _, after = self.resume_after_failed_land("--phase", "verify")
        self.assertEqual(after[0][1:3], ("step", "verify"))
        self.assertIsNone(after[0][4])

    def test_plain_resume_retries_the_land_step(self):
        last, after = self.resume_after_failed_land()
        self.assertEqual(after[0][1:3], ("step", "land"))
        self.assertEqual(after[0][4], last)

    def add_step(self, phase, role, outcome):
        [(seq,)] = self.sql("SELECT MAX(seq) + 1 FROM loop_units WHERE loop=1")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome)"
                 " VALUES(1, ?, 'step', ?, ?, ?, ?, ?, ?)",
                 seq, role, phase, f"ork-L1-u{seq}", self.udir(1, seq), iso(0), outcome)
        [(uid,)] = self.sql("SELECT id FROM loop_units WHERE loop=1 AND seq=?", seq)
        return uid

    def due_in(self, phase):
        """steps.step_due of L1 in phase, the retry unit given as its id."""
        self.sql("UPDATE loops SET phase=? WHERE id=1", phase)
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        try:
            due = steps.step_due(c, c.execute("SELECT * FROM loops WHERE id=1").fetchone())
            return due and (due[0], due[1] and due[1]["id"])
        finally:
            c.close()

    def test_a_step_of_another_phase_is_not_retried(self):
        self.started()
        for outcome in ("failed", "lost", "timeout"):
            for started_in, role, phase, want in (("land", "land", "verify", ("verify", None)),
                                                  ("land", "land", "sync", ("sync", None)),
                                                  ("land", "land", "review", None),
                                                  ("verify", "verify", "land", ("land", None))):
                with self.subTest(outcome=outcome, role=role, phase=phase):
                    self.add_step(started_in, role, outcome)
                    self.assertEqual(self.due_in(phase), want)

    def test_a_step_of_the_current_phase_is_retried(self):
        self.started()
        for outcome in ("failed", "lost", "timeout"):
            for phase, role in (("verify", "verify"), ("sync", "sync"), ("land", "land"), ("green", "commit")):
                with self.subTest(outcome=outcome, role=role, phase=phase):
                    uid = self.add_step(phase, role, outcome)
                    self.assertEqual(self.due_in(phase), (role, uid))


class Issue375ReconcileLive(Land):
    """#375: `ork reconcile` settles an attempt in repair whose PR a person merged."""

    set_checks = Issue375RepairRedCI.set_checks
    state_of_attempt = Issue375RepairRedCI.state_of_attempt
    park_red = Issue375RepairRedCI.park_red
    red_ci_after_real_rounds = Issue375RepairRedCI.red_ci_after_real_rounds

    def live(self):
        aid = self.red_ci_after_real_rounds()
        [(wt, branch, head)] = self.sql("SELECT wt, branch, head FROM attempts")
        self.ork("loop", "resume", "L1", "--phase", "green")
        self.assertEqual(self.state_of_attempt(), "live")
        return aid, wt, branch, head

    def person_merges(self, head):
        subprocess.run([self.env["ORK_GH"], "pr", "merge", "1", "--squash", "--match-head-commit", head],
                       env=self.env, check=True)

    def commit(self, wt, path="src/more.txt"):
        with open(os.path.join(wt, *path.split("/")), "w") as f:
            f.write("more\n")
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", wt, "commit", "-qm", "more"], env=self.env, check=True)
        return run("git", "-C", wt, "rev-parse", "HEAD")

    def recorded(self):
        [row] = self.sql("SELECT state, head FROM attempts")
        return row

    def assert_kept_with_branch(self, wt, branch):
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(run("git", "-C", self.repo, "rev-parse", "--verify", f"refs/heads/{branch}"))

    def add_review(self, aid, verdict, head):
        self.sql("INSERT INTO reviews(attempt, round, verdict, blockers, followups, dismissed, thread, ts, head)"
                 " VALUES(?, 9, ?, 0, 0, 0, '', ?, ?)", aid, verdict, iso(0), head)

    def stays(self, aid, head, state="live"):
        return f"{aid}: PR #1: merged head {head[:12]} is not the verified head; the attempt stays {state}"

    def settle(self, head, commit="c0ffee"):
        """ork.settle_merged on the one attempt; returns the new state and what it printed."""
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                state = ork.settle_merged(c, c.execute("SELECT * FROM attempts").fetchone(), head, commit)
            c.commit()
            return state, out.getvalue()
        finally:
            c.close()

    def reset(self, state):
        self.sql("UPDATE attempts SET state=?, head=?, pr=1, note=NULL", state, HEAD)
        self.sql("DELETE FROM reviews")

    def note(self):
        return self.sql("SELECT note FROM attempts")[0][0]

    def test_merged_at_the_reviewed_head(self):
        aid, wt, branch, head = self.live()
        out = self.ork("reconcile", "j")
        self.assertNotIn(aid, out)
        self.assertEqual(self.state_of_attempt(), "live")
        self.person_merges(head)
        out = self.ork("reconcile", "j")
        self.assertIn(f"{aid}: live -> merged", out)
        self.assertEqual(self.recorded(), ("merged", head))
        self.assertIn("j | 1/1 tasks merged", self.ork("status", "j"))
        self.assertTrue(os.path.isdir(wt))

    def test_a_newer_recorded_head_becomes_the_merged_head_again(self):
        aid, wt, branch, head = self.live()
        new = self.commit(wt)
        self.sql("UPDATE attempts SET head=?", new)
        self.person_merges(head)
        self.assertIn(f"{aid}: live -> merged", self.ork("reconcile", "j"))
        self.assertEqual(self.recorded(), ("merged", head))
        self.ork("loop", "cancel", "L1")
        self.assertIn("unreviewed commits", self.ork("reconcile", "j"))
        self.assert_kept_with_branch(wt, branch)

    def test_a_merged_head_no_review_passed_stays_live(self):
        aid, wt, branch, head = self.live()
        new = self.commit(wt)
        run("git", "-C", wt, "push", "-q", "origin", branch)
        self.person_merges(new)
        out = self.ork("reconcile", "j")
        self.assertIn(self.stays(aid, new), out.splitlines())
        self.assertNotIn("live ->", out)
        self.assertEqual(self.recorded(), ("live", head))

    def test_a_later_block_takes_the_pass_back(self):
        aid, wt, branch, head = self.live()
        self.add_review(aid, "block", head)
        self.person_merges(head)
        self.assertIn(self.stays(aid, head), self.ork("reconcile", "j").splitlines())
        self.assertEqual(self.state_of_attempt(), "live")

    def test_settle_merged_of_an_attempt_in_repair(self):
        aid = self.approved()[0]
        for state in ("live", "verified", "review_block"):
            for verdict in ("pass", "skipped"):
                with self.subTest(state=state, verdict=verdict):
                    self.reset(state)
                    self.add_review(aid, "block", OTHER_HEAD)
                    self.add_review(aid, verdict, OTHER_HEAD)
                    self.assertEqual(self.settle(OTHER_HEAD), ("merged", ""))
                    self.assertEqual(self.recorded(), ("merged", OTHER_HEAD))
            with self.subTest(state=state, verdict=None):
                self.reset(state)
                self.add_review(aid, "pass", OTHER_HEAD)
                self.assertEqual(self.settle(HEAD), (state, self.stays(aid, HEAD, state) + "\n"))
                self.assertEqual(self.recorded(), (state, HEAD))

    def test_settle_merged_of_a_pr_open_or_approved_attempt(self):
        aid = self.approved()[0]
        note = f"merged head {OTHER_HEAD[:12]} is not the verified head"
        for state in ("pr_open", "approved"):
            with self.subTest(state=state, head="recorded"):
                self.reset(state)
                self.assertEqual(self.settle(HEAD), ("merged", ""))
                self.assertEqual(self.recorded(), ("merged", HEAD))
            for reviewed in (False, True):
                with self.subTest(state=state, head="other", reviewed=reviewed):
                    self.reset(state)
                    if reviewed:
                        self.add_review(aid, "pass", OTHER_HEAD)
                    self.assertEqual(self.settle(OTHER_HEAD), ("kept", ""))
                    self.assertEqual(self.recorded(), ("kept", HEAD))
                    self.assertEqual(self.note(), note)

    def test_the_note_names_the_merge_commit(self):
        self.approved()
        for commit, want in (("c0ffee", "c0ffee"), ("", ork.proof.UNKNOWN), (None, ork.proof.UNKNOWN)):
            with self.subTest(commit=commit):
                self.reset("approved")
                self.settle(HEAD, commit)
                self.assertEqual(self.note(), f"pr #1 merge {want}")

    def test_settle_gitea_of_a_live_attempt(self):
        aid = self.approved()[0]
        info = {"merged": True, "head": {"sha": OTHER_HEAD}, "merge_commit_sha": "c0ffee"}
        for reviewed, want in ((False, ("live", HEAD)), (True, ("merged", OTHER_HEAD))):
            with self.subTest(reviewed=reviewed):
                self.reset("live")
                if reviewed:
                    self.add_review(aid, "pass", OTHER_HEAD)
                c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
                c.row_factory = sqlite3.Row
                try:
                    with unittest.mock.patch.object(ork, "Gitea") as api, contextlib.redirect_stdout(io.StringIO()):
                        api.return_value.call.return_value = (200, info)
                        state = ork.settle_gitea(c, {"repo": self.repo},
                                                 c.execute("SELECT * FROM attempts").fetchone())
                    c.commit()
                finally:
                    c.close()
                self.assertEqual(state, want[0])
                self.assertEqual(self.recorded(), want)

    def test_a_closed_pr_moves_only_a_pr_open_attempt(self):
        aid = self.approved()[0]
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        self.gh(n=1, prs={"1": {"base": "main", "head": branch, "state": "CLOSED"}})
        self.sql("UPDATE attempts SET pr=1")
        for state in ("live", "verified", "review_block"):
            with self.subTest(state=state):
                self.sql("UPDATE attempts SET state=?", state)
                self.assertNotIn(aid, self.ork("reconcile", "j"))
                self.assertEqual(self.state_of_attempt(), state)
        self.sql("UPDATE attempts SET state='pr_open'")
        self.assertIn(f"{aid}: pr_open -> kept", self.ork("reconcile", "j"))
        self.assertEqual(self.state_of_attempt(), "kept")

    def test_a_failing_verify_of_the_repair_cannot_change_the_merged_attempt(self):
        aid, wt, branch, head = self.live()
        self.person_merges(head)
        self.assertIn(f"{aid}: live -> merged", self.ork("reconcile", "j"))
        parked_at = self.units()[-1][0]
        self.sql("""UPDATE loops SET config=json_set(config, '$."job.suite".value', 'false')""")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("verify", "parked", "failed-twice"))
        errors = self.sql("SELECT error FROM loop_units WHERE loop=1 AND role='verify' AND seq>?", parked_at)
        self.assertTrue(errors)
        for (error,) in errors:
            self.assertIn(f"{aid} is merged already; ork loop resume L1 --phase land ends the loop", error)
        self.assertEqual(self.recorded(), ("merged", head))
        repair = run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertNotEqual(repair, head)
        self.ork("loop", "cancel", "L1")
        self.ork("reconcile", "j")
        self.assert_kept_with_branch(wt, branch)
        self.assertEqual(run("git", "-C", self.repo, "rev-parse", f"refs/heads/{branch}"), repair)
        self.assertEqual(self.state_of_attempt(), "merged")


class Issue75LandAndMemoryNotify(Land):
    def payloads(self):
        return [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def test_landed_and_memory_proposed_rows(self):
        self.approved()
        self.scenario("distill", [{"out": result(DISTILL)}])
        self.drive()
        self.posts()
        landed, memory = self.payloads()
        self.assertEqual(set(landed), {"loop", "reason", "text"})
        self.assertEqual((landed["loop"], landed["reason"], landed["text"]),
                         (1, "landed", "L1 j T1 landed: PR #1 merged"))
        self.assertEqual(set(memory), {"loop", "reason", "text"})
        [(project,)] = self.sql("SELECT DISTINCT project FROM memory_entries")
        self.assertEqual((memory["loop"], memory["reason"], memory["text"]),
                         (1, "memory-proposed", f"L1 j T1: 2 memory entries proposed for {project} (ork memory list)"))
        self.assertEqual(self.sql("SELECT loop FROM outbox WHERE kind='notify'"), [(1,), (1,)])

    def test_auto_accepted_entries_send_no_memory_row(self):
        self.ork("config-set", "memory.auto_accept", "on")
        self.approved()
        self.scenario("distill", [{"out": result({"status": "done", "lessons": ["pin the venv"],
                                                  "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.sql("SELECT state FROM memory_entries"), [("accepted",)])
        self.assertEqual(self.notifies(), ["landed"])

    def test_killed_land_rerun_writes_one_landed_row(self):
        self.gh(hang_after_merge=True)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive(4)
        self.until(lambda: self.prs().get("1", {}).get("state") == "MERGED", "the fake forge merged")
        self.active("ork-L1-u4")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u4"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u4", {}).get("ActiveState") != "active",
                   "step scope ended")
        self.gh(hang_after_merge=False)
        self.advance(20)
        self.drive(6)
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.notifies(), ["landed"])


class SyncBase(Land):
    def push_other(self, path, text):
        other = os.path.join(self.d, "other")
        if not os.path.exists(other):
            run("git", "clone", "-q", self.origin, other)
        os.makedirs(os.path.dirname(os.path.join(other, path)), exist_ok=True)
        with open(os.path.join(other, path), "w") as f:
            f.write(text)
        subprocess.run(["git", "-C", other, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", other, "commit", "-qm", f"other {path}"], env=self.env, check=True)
        run("git", "-C", other, "push", "-q", "origin", "main")
        return run("git", "--git-dir", self.origin, "rev-parse", "main")

    def record(self, head):
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'green')", head)

    def sync_roles(self):
        return [(u[2], u[3]) for u in self.units() if u[2] in ("land", "sync")]

    def sync_verdict(self, seq):
        return json.loads(read_file(os.path.join(self.udir(1, seq), "out.json")))["event"]


class Issue164LandSync(SyncBase):
    def test_conflict_leaves_the_merge_for_green(self):
        aid, wt, head = self.approved("a.txt", "mine\n")
        base = self.push_other("a.txt", "theirs\n")
        self.scenario("green", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT state, base_sha FROM attempts"), [("live", base)])
        self.assertEqual(self.sync_roles(), [("land", "ok"), ("sync", "ok")])
        self.assertEqual(self.sync_verdict(4), "sync-conflict")
        gitdir = run("git", "-C", wt, "rev-parse", "--absolute-git-dir")
        self.assertTrue(os.path.exists(os.path.join(gitdir, "MERGE_HEAD")))
        self.assertIn("<<<<<<< ", read_file(os.path.join(wt, "a.txt")))
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), head)
        self.assertEqual(self.prs(), {})
        self.assertEqual(self.notifies(), [])

    def test_clean_sync_merges_and_verifies(self):
        aid, wt, head = self.approved("src/land.txt")
        self.record(head)
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.scenario("review", [{"hang": True}])
        self.drive(4)
        self.assertEqual(self.sync_verdict(2), "synced")
        new = run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(run("git", "-C", wt, "rev-list", "--parents", "-n1", "HEAD").split(), [new, head, base])
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("verified", base, new)])
        self.assertEqual(self.sql("SELECT role FROM loop_commits WHERE loop=1 AND sha=?", new), [("sync",)])
        self.assertEqual([r[0] for r in self.sql("SELECT role FROM loop_units WHERE kind='step' ORDER BY seq")][:3],
                         ["start", "sync", "verify"])
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '%verify-pass%'")
        self.assertIn(new, detail)
        self.assertEqual(self.loop_row()[0], "review")
        self.assertEqual(self.events("synced"), [f"u2 {base[:12]}: merged {base[:12]} into {head[:12]}: {new}"])

    def test_sync_leaves_the_attempt_live_with_the_new_base(self):
        aid, wt, head = self.approved("src/land.txt")
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.tick()
        self.wait_rc(1, 2)
        self.collect()
        new = run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("live", base, new)])
        self.assertEqual(self.sql("SELECT role FROM loop_commits WHERE sha=?", new), [("sync",)])
        self.assertEqual(self.sync_verdict(2), "synced")

    def test_base_already_in_head_syncs_without_a_commit(self):
        aid, wt, head = self.approved("src/land.txt")
        base = run("git", "--git-dir", self.origin, "rev-parse", "main")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.tick()
        self.wait_rc(1, 2)
        self.collect()
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("live", base, head)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits"), [(0,)])
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), head)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))

    def test_max_syncs_zero_parks_in_land(self):
        aid, wt, head = self.approved("a.txt", "mine\n", "loop.max_syncs=0")
        self.push_other("a.txt", "theirs\n")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "conflict"))
        self.assertEqual([r for r in self.roles() if r[0] == "sync"], [])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        self.assertEqual(self.notifies(), ["conflict"])

    def test_pr_open_conflict_goes_to_green(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved("a.txt", "mine\n")
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.push_other("a.txt", "theirs\n")
        self.advance(10)
        self.scenario("green", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.assertEqual(self.sync_roles(), [("land", "ok"), ("land", "ok"), ("land", "ok"), ("sync", "ok")])

    def test_reland_after_sync_is_a_fast_forward(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        aid, wt, head = self.approved("src/land.txt")
        self.drive()
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        [(branch,)] = self.sql("SELECT branch FROM attempts")
        self.assertEqual(run("git", "--git-dir", self.origin, "rev-parse", f"refs/heads/{branch}"), head)
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running', wait_since=NULL, wait_kind=NULL, backoff_s=NULL"
                 " WHERE id=1")
        self.tick()
        self.wait_rc(1, 5)
        self.collect()
        new = run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("live", base, new)])
        self.sql("UPDATE attempts SET state='approved' WHERE id=?", aid)
        self.sql("UPDATE loops SET phase='land', state='running', verified_head=? WHERE id=1", new)
        self.drive()
        self.assertEqual(run("git", "--git-dir", self.origin, "rev-parse", f"refs/heads/{branch}"), new)
        self.assertEqual(run("git", "--git-dir", self.origin, "merge-base", "--is-ancestor", head, new) or "ok", "ok")
        self.assertEqual(list(self.prs()), ["1"])
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("pr_open", 1)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_resume_phase_sync_after_max_syncs(self):
        self.approved("a.txt", "mine\n", "loop.max_syncs=0")
        self.push_other("a.txt", "theirs\n")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "conflict"))
        self.ork("loop", "resume", "L1", "--phase", "sync", code=3)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome) VALUES(1, 50,"
                 " 'step', 'sync', 'sync', 'x', 'x', '2100-01-01T00:00:00Z', 'ok')")
        self.ork("loop", "resume", "L1", "--phase", "sync")
        self.assertEqual(self.loop_row()[:2], ("sync", "running"))


class Issue298SyncNothingToResolve(SyncBase):
    """#298: a sync step with nothing to resolve never starts a green round. A moved worktree head parks
    git-tamper at once; a merge that fails with no conflicted files fails the step (one retry, then failed-twice)."""

    def settle(self):
        """Tick and collect until no unit is open or a round (green, review) is open."""
        self.tick()
        for _ in range(20):
            open_ = self.sql("SELECT seq, kind FROM loop_units WHERE loop=1 AND outcome IS NULL ORDER BY seq")
            if not open_ or open_[0][1] == "round":
                return
            self.wait_rc(1, open_[0][0])
            self.tick()
        self.fail("the loop did not settle")

    def in_sync(self):
        aid, wt, head = self.approved("src/land.txt")
        self.record(head)
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.scenario("green", [{"hang": True}])
        self.scenario("review", [{"hang": True}])
        return aid, wt, head, base

    def greens(self):
        return self.sql("SELECT COUNT(*) FROM loop_units WHERE role='green'")

    def test_moved_head_parks_git_tamper_without_a_green_round(self):
        aid, wt, head, base = self.in_sync()
        with open(os.path.join(wt, "src", "sneak.txt"), "w") as f:
            f.write("s\n")
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", wt, "commit", "-qm", "outside the loop"], env=self.env, check=True)
        moved = run("git", "-C", wt, "rev-parse", "HEAD")
        self.settle()
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "git-tamper"))
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.sync_roles(), [("sync", "ok")])
        self.assertEqual(self.sync_verdict(2), "git-tamper")
        [detail] = self.events("git-tamper")
        self.assertTrue(detail.startswith("u2 sync: worktree head moved"), detail)
        self.assertEqual(self.events("sync-conflict"), [])
        self.assertEqual(self.notifies(), ["git-tamper"])
        self.assertEqual(self.sql("SELECT state, head FROM attempts"), [("approved", head)])
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), moved)

    def test_sync_merge_left_by_a_killed_step_still_syncs(self):
        aid, wt, head, base = self.in_sync()
        run("git", "-C", wt, "fetch", "-q", "origin", "main")
        run("git", "-C", wt, "merge", "-q", "--no-ff", "--no-edit", base)
        new = run("git", "-C", wt, "rev-parse", "HEAD")
        self.settle()
        self.assertEqual(self.sync_verdict(2), "synced")
        self.assertEqual(self.sql("SELECT base_sha, head FROM attempts"), [(base, new)])
        self.assertEqual(self.events("git-tamper"), [])
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))

    def test_sync_merge_of_an_older_base_left_by_a_killed_step_still_syncs(self):
        aid, wt, head, base = self.in_sync()
        run("git", "-C", wt, "fetch", "-q", "origin", "main")
        run("git", "-C", wt, "merge", "-q", "--no-ff", "--no-edit", base)
        new = run("git", "-C", wt, "rev-parse", "HEAD")
        self.push_other("later.txt", "l\n")
        self.settle()
        self.assertEqual(self.sync_verdict(2), "synced")
        self.assertEqual(self.sql("SELECT base_sha, head FROM attempts"), [(base, new)])
        self.assertEqual(self.sql("SELECT role FROM loop_commits WHERE sha=?", new), [("sync",)])
        self.assertEqual(self.events("git-tamper"), [])
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))

    def test_merge_failure_without_conflicted_files_fails_twice_without_a_green_round(self):
        aid, wt, head, base = self.in_sync()
        base = self.push_other("new.txt", "theirs\n")
        with open(os.path.join(wt, "new.txt"), "w") as f:
            f.write("mine\n")
        self.settle()
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "failed-twice"))
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.sync_roles(), [("sync", "failed"), ("sync", "failed")])
        errors = [e for (e,) in self.sql("SELECT error FROM loop_units WHERE role='sync' ORDER BY seq")]
        for e in errors:
            self.assertIn("no conflicted files", e)
            self.assertIn("new.txt", e)
        self.assertEqual(self.events("sync-conflict"), [])
        self.assertEqual(self.notifies(), ["failed-twice"])
        self.assertEqual(self.sql("SELECT state, head FROM attempts"), [("approved", head)])
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), head)
        self.assertFalse(os.path.exists(os.path.join(run("git", "-C", wt, "rev-parse", "--absolute-git-dir"),
                                                     "MERGE_HEAD")))
        self.assertEqual(read_file(os.path.join(wt, "new.txt")), "mine\n")

    def test_merge_of_a_commit_not_in_the_base_parks_git_tamper(self):
        aid, wt, head, base = self.in_sync()
        run("git", "-C", wt, "checkout", "-q", "-b", "side", head + "~1")
        with open(os.path.join(wt, "src", "side.txt"), "w") as f:
            f.write("s\n")
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        subprocess.run(["git", "-C", wt, "commit", "-qm", "side"], env=self.env, check=True)
        side = run("git", "-C", wt, "rev-parse", "HEAD")
        run("git", "-C", wt, "checkout", "-q", "--detach", head)
        run("git", "-C", wt, "merge", "-q", "--no-ff", "--no-edit", side)
        moved = run("git", "-C", wt, "rev-parse", "HEAD")
        self.settle()
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "git-tamper"))
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.sql("SELECT state, head FROM attempts"), [("approved", head)])
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), moved)

    def test_merge_of_a_base_already_in_the_attempt_head_parks_git_tamper(self):
        aid, wt, head, base = self.in_sync()
        [(old,)] = self.sql("SELECT base_sha FROM attempts")
        with open(os.path.join(wt, "src", "evil.txt"), "w") as f:
            f.write("e\n")
        subprocess.run(["git", "-C", wt, "add", "-A"], env=self.env, check=True)
        tree = run("git", "-C", wt, "write-tree")
        forged = run("git", "-C", wt, "commit-tree", tree, "-p", head, "-p", old, "-m", "L1 u2 sync")
        run("git", "-C", wt, "reset", "-q", "--soft", forged)
        self.settle()
        self.assertEqual(self.loop_row()[:3], ("sync", "parked", "git-tamper"))
        self.assertEqual(self.greens(), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_commits WHERE sha=?", forged), [(0,)])
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), forged)


RESOLVE_HEAD ="RESOLVE: MERGE CONFLICTS WITH THE NEWEST BASE"
MARKED = "<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> origin\n"


class Issue164Resolve(SyncBase):
    def prompt(self, seq):
        return read_file(os.path.join(self.udir(1, seq), "prompt.txt"))

    def gitdir(self, wt):
        return run("git", "-C", wt, "rev-parse", "--absolute-git-dir")

    def conflicted(self, *plan_loop):
        aid, wt, head = self.approved("a.txt", "mine\n", *plan_loop)
        base = self.push_other("a.txt", "theirs\n")
        return aid, wt, head, base

    def resolved(self, text="mine\ntheirs\n", extra=None, reviews=True):
        aid, wt, head, base = self.conflicted()
        self.record(head)
        if extra:
            for path in extra:
                base = self.push_other(path, "o\n")
            self.sql("UPDATE attempts SET base_sha=? WHERE id=?", base, aid)
        self.scenario("green", [{"write": {"a.txt": text}, "out": result({"status": "done", "summary": "s",
                                                                         "disputes": []})}])
        self.scenario("review", [{"hang": True}])
        return aid, wt, head, base

    def verify_out(self):
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE role='verify' ORDER BY seq DESC LIMIT 1")
        return json.loads(read_file(os.path.join(self.udir(1, seq), "out.json")))

    def test_conflict_leaves_the_merge_and_prompts_green(self):
        aid, wt, head, base = self.conflicted()
        self.scenario("green", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT state, base_sha FROM attempts"), [("live", base)])
        self.assertTrue(os.path.exists(os.path.join(self.gitdir(wt), "MERGE_HEAD")))
        self.assertIn("<<<<<<< ", read_file(os.path.join(wt, "a.txt")))
        out = json.loads(read_file(os.path.join(self.udir(1, 4), "out.json")))
        self.assertEqual((out["event"], out["files"], out["detail"]), ("sync-conflict", ["a.txt"], "conflict in a.txt"))
        self.assertEqual(self.events("sync-conflict"), [f"u4 {base[:12]}: conflict in a.txt"])
        self.assertEqual(self.notifies(), [])
        p = self.prompt(5)
        for want in (RESOLVE_HEAD, "- a.txt", base, "Do not run git", "ork commits the merge"):
            self.assertIn(want, p)
        self.assertLess(p.index("## " + RESOLVE_HEAD), p.index("## FINDINGS TO ADDRESS"))

    def test_resolved_merge_is_committed_and_verified(self):
        aid, wt, head, base = self.resolved()
        self.drive(8)
        self.assertEqual(self.units()[4:], [(5, "round", "green", "ok"), (6, "step", "commit", "ok"),
                                            (7, "step", "verify", "ok"), (8, "round", "review", None)])
        new = run("git", "-C", wt, "rev-parse", "HEAD")
        self.assertEqual(run("git", "-C", wt, "rev-list", "--parents", "-n1", "HEAD").split(), [new, head, base])
        self.assertEqual(run("git", "-C", wt, "log", "-1", "--format=%b"), "L1 u5 green")
        self.assertEqual(self.sql("SELECT role FROM loop_commits WHERE sha=?", new), [("green",)])
        self.assertFalse(os.path.exists(os.path.join(self.gitdir(wt), "MERGE_HEAD")))
        self.assertEqual(run("git", "-C", wt, "status", "--porcelain"), "")
        self.assertEqual(read_file(os.path.join(wt, "a.txt")), "mine\ntheirs\n")
        self.assertEqual(self.verify_out()["event"], "verify-pass")
        self.assertEqual(self.sql("SELECT state, base_sha, head FROM attempts"), [("verified", base, new)])
        self.assertEqual(self.sql("SELECT verified_head FROM loops"), [(new,)])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))
        self.assertIn(RESOLVE_HEAD, self.prompt(5))
        self.assertNotIn("RESOLVE:", self.prompt(8))

    def test_markers_left_fail_verify_and_go_back_to_green(self):
        aid, wt, head, base = self.resolved(MARKED)
        self.scenario("green", [{"write": {"a.txt": MARKED}, "out": result({"status": "done", "summary": "s",
                                                                          "disputes": []})},
                                {"hang": True}])
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-fail")
        self.assertIn("conflict markers left in: a.txt", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(1,)])
        [(text,)] = self.sql("SELECT text FROM dossier WHERE section='Rounds' AND author='ork'")
        self.assertIn("conflict markers left in: a.txt", text)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])
        self.assertNotIn("RESOLVE:", self.prompt(8))

    def test_base_only_files_are_not_green_changes_with_red_head(self):
        aid, wt, head, base = self.resolved(extra=["other.txt", "tests/test_o.py"])
        self.sql("UPDATE loops SET red_head=? WHERE id=1", head)
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-pass", out)
        self.assertNotIn("test_o.py", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))
        self.assertEqual(self.sql("SELECT red_head FROM loops"), [(head,)])

    def test_green_edits_beside_the_resolve_stay_checked_with_red_head(self):
        aid, wt, head, base = self.resolved()
        self.sql("UPDATE loops SET red_head=? WHERE id=1", head)
        self.scenario("green", [{"write": {"a.txt": "mine\ntheirs\n", "tests/test_sneak.py": "x = 1\n",
                                           "outside.txt": "o\n"},
                                 "out": result({"status": "done", "summary": "s", "disputes": []})},
                                {"hang": True}])
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-fail")
        self.assertIn("(T5): tests/test_sneak.py", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_markers_left_fail_verify_with_red_head(self):
        aid, wt, head, base = self.resolved(MARKED)
        self.sql("UPDATE loops SET red_head=? WHERE id=1", head)
        self.scenario("green", [{"write": {"a.txt": MARKED}, "out": result({"status": "done", "summary": "s",
                                                                          "disputes": []})},
                                {"hang": True}])
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-fail")
        self.assertIn("conflict markers left in: a.txt", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_wrong_git_pointer_parks_without_a_green_round(self):
        aid, wt, head = self.approved("a.txt", "mine\n")
        self.push_other("a.txt", "theirs\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        with open(os.path.join(wt, ".git"), "w") as f:
            f.write("gitdir: /nonexistent\n")
        self.drive()
        self.assertEqual(self.loop_row()[1], "parked")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE role='green'"), [(0,)])

    def test_marker_lines(self):
        for line, hit in (("<<<<<<< HEAD", True), (">>>>>>> x", True), ("=======", False), ("=======\r", False),
                          ("==== ", False), ("x<<<<<<< ", False), ("<<<<<<<", False), ("======= x", False),
                          ("  =======", False), ("", False)):
            with self.subTest(line=line):
                self.assertEqual(flow.has_conflict_marker(f"a\n{line}\nb\n".encode()), hit)
        self.assertFalse(flow.has_conflict_marker(b"\0\n=======\n"))
        self.assertTrue(flow.has_conflict_marker(b"<<<<<<< x\nx"))

    def test_marker_files_skip_missing_and_binary(self):
        d = os.path.join(self.d, "mf")
        os.makedirs(d)
        for name, data in (("b.txt", MARKED.encode()), ("a.txt", b"=======\n"), ("ok.txt", b"x\n"),
                           ("bin.dat", b"\0" + MARKED.encode())):
            with open(os.path.join(d, name), "wb") as f:
                f.write(data)
        self.assertEqual(flow.conflict_marker_files(d, ["b.txt", "gone.txt", "a.txt", "ok.txt", "bin.dat", ""]),
                         ["b.txt"])


class Issue420CommitSubject(SyncBase):
    TITLE = "#420: A loop commit has the title of its task as subject"
    set_checks = Issue375RepairRedCI.set_checks
    state_of_attempt = Issue375RepairRedCI.state_of_attempt
    park_red = Issue375RepairRedCI.park_red
    red_ci_after_real_rounds = Issue375RepairRedCI.red_ci_after_real_rounds
    assert_merged = Issue375RepairRedCI.assert_merged

    def setUp(self):
        super().setUp()
        self.ork("task-add", "j", "1", "--title", self.TITLE, "--accept", "true")
        run("git", "-C", self.repo, "config", "commit.cleanup", "strip")

    def parked_after_green(self):
        aid = self.red_ci_after_real_rounds()
        [(wt, base)] = self.sql("SELECT wt, base_sha FROM attempts WHERE id=?", aid)
        return wt, base

    def commits(self, fmt, base, head):
        shas = run("git", "-C", self.repo, "rev-list", "--reverse", f"{base}..{head}").split()
        return [run("git", "-C", self.repo, "log", "-1", f"--format={fmt}", sha) for sha in shas]

    def rerun_commit(self):
        self.sql("DELETE FROM loop_commits")
        out = json.loads(self.ork("loop", "step", "L1", "commit", "--unit", "5"))
        self.assertEqual(out["event"], "pass")

    def test_first_green_commit_has_the_title_as_subject(self):
        wt, base = self.parked_after_green()
        self.assertEqual(self.commits("%B", base, run("git", "-C", wt, "rev-parse", "HEAD")),
                         [f"{self.TITLE}\n\nL1 u4 green"])

    def test_both_green_commits_keep_the_title_and_the_pr_closes_the_issue(self):
        wt, base = self.parked_after_green()
        self.ork("loop", "resume", "L1", "--phase", "green")
        self.set_checks(GREEN)
        self.drive()
        self.assert_merged()
        [(head,)] = self.sql("SELECT head FROM attempts")
        greens = [seq for seq, _, role, _ in self.units() if role == "green"]
        self.assertEqual(self.commits("%s", base, head), [self.TITLE] * 2)
        self.assertEqual(self.commits("%b", base, head), [f"L1 u{seq} green" for seq in greens])
        self.assertNotIn("Fixes #420", "\n".join(self.commits("%B", base, head)))
        self.assertTrue(self.prs()["1"]["body"].strip().endswith("Fixes #420"))

    def test_sync_commit_names_the_base(self):
        aid, wt, head = self.approved("src/land.txt")
        self.record(head)
        base = self.push_other("other.txt", "o\n")
        self.sql("UPDATE loops SET phase='sync', state='running' WHERE id=1")
        self.scenario("review", [{"hang": True}])
        self.drive(4)
        self.assertEqual(self.sync_verdict(2), "synced")
        self.assertEqual(run("git", "-C", wt, "log", "-1", "--format=%B"), f"Merge main {base[:12]}\n\nL1 u2 sync")

    def test_rerun_finds_the_commit_after_the_title_changed(self):
        wt = self.parked_after_green()[0]
        sha = run("git", "-C", wt, "rev-parse", "HEAD")
        self.ork("task-add", "j", "1", "--title", "#420: another title", "--accept", "true")
        self.rerun_commit()
        self.assertEqual(self.sql("SELECT sha FROM loop_commits"), [(sha,)])
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), sha)

    def test_rerun_finds_a_commit_of_an_older_ork(self):
        wt = self.parked_after_green()[0]
        subprocess.run(["git", "-C", wt, "commit", "-q", "--amend", "-m", "L1 u4 green"], env=self.env, check=True)
        sha = run("git", "-C", wt, "rev-parse", "HEAD")
        self.rerun_commit()
        self.assertEqual(self.sql("SELECT sha FROM loop_commits"), [(sha,)])
        self.assertEqual(run("git", "-C", wt, "rev-parse", "HEAD"), sha)

    def test_commit_text_puts_the_title_on_one_line(self):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute("CREATE TABLE tasks(job TEXT, n INTEGER, title TEXT)")
        c.executemany("INSERT INTO tasks VALUES('j', ?, ?)",
                      [(1, " a\ttitle\r\n of\n\nlines "), (2, ""), (3, " \n\t"), (4, None)])
        text = lambda n: steps.commit_text(c, {"job": "j", "n": n}, "L1 u4 green")
        self.assertEqual(text(1), "a title of lines\n\nL1 u4 green")
        for n in (2, 3, 4, 5):
            self.assertEqual(text(n), "L1 u4 green")


class Issue297HeadingUnderline(SyncBase):
    conflicted = Issue164Resolve.conflicted
    resolved = Issue164Resolve.resolved
    verify_out = Issue164Resolve.verify_out

    def test_heading_underline_is_not_a_marker(self):
        for data in (b"Changes\n=======\n\n- fixed\n", b"Changes\r\n=======\r\n", b"=======\n", b"=======",
                     b"a\n=======\nb\n=======\n"):
            with self.subTest(data=data):
                self.assertFalse(flow.has_conflict_marker(data))

    def test_real_markers_still_hit(self):
        for data in (MARKED.encode(), b"Changes\n=======\n" + MARKED.encode(), b"x\n<<<<<<< HEAD\nmine\n",
                     b"mine\n>>>>>>> origin\n", b"<<<<<<< HEAD\r\nmine\r\n",
                     b"<<<<<<< HEAD\nmine\n||||||| base\nold\n=======\ntheirs\n>>>>>>> origin\n"):
            with self.subTest(data=data):
                self.assertTrue(flow.has_conflict_marker(data))

    def test_marker_files_skip_a_heading_file(self):
        d = os.path.join(self.d, "mf")
        os.makedirs(d)
        for name, data in (("README.md", b"Changes\n=======\n"), ("doc.rst", b"Title\r\n=======\r\n"),
                           ("a.txt", MARKED.encode())):
            with open(os.path.join(d, name), "wb") as f:
                f.write(data)
        self.assertEqual(flow.conflict_marker_files(d, ["README.md", "doc.rst", "a.txt"]), ["a.txt"])

    def test_heading_in_a_resolved_file_passes_verify(self):
        text = "Changes\n=======\n\nmine\ntheirs\n"
        aid, wt, head, base = self.resolved(text)
        self.drive(8)
        out = self.verify_out()
        self.assertEqual(out["event"], "verify-pass", out)
        self.assertNotIn("conflict markers", out["detail"])
        self.assertEqual(self.loop_row()[:2], ("review", "running"))
        self.assertEqual(read_file(os.path.join(wt, "a.txt")), text)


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

    def test_no_ci_waits_then_merges(self):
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
        self.drive(7)
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending", "merged"])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertTrue(self.gitea.prs[1]["merged"])
        self.assertEqual(len(self.trials()), 1)

    def test_a_trial_for_each_gate_state(self):
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.advance(10)
        self.drive()
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(20)
        self.drive(7)
        due, passed, pending = ("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending")
        self.assertEqual(Issue340TrialStep.steps(self), [due, passed, pending, pending, ("land", "merged")])
        self.assertEqual(Issue340TrialStep.suites(self), ["trial"])
        probe = json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])
        self.assertIn("gates", probe)
        self.assertIsNone(probe["gates"])

    def test_failed_ci_parks(self):
        aid, wt, head = self.approved()
        self.drive()
        self.gitea.statuses[head] = [{"context": "CI", "status": "failure"}]
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "land-ci-failed"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertFalse(self.gitea.prs[1]["merged"])


class Issue344GiteaOneTrial(Gitea):
    test_no_ci_waits_then_merges = test_a_trial_for_each_gate_state = test_failed_ci_parks = None
    push_other = SyncBase.push_other

    def pending_pr(self):
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("pr_open", 1)])
        self.assertFalse(self.gitea.prs[1]["merged"])
        return head

    def probe_base(self):
        return json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])["base"]

    def test_checks_turning_green_merge_without_a_second_trial(self):
        head = self.pending_pr()
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(10)
        self.drive(6)
        due, passed, pending = ("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending")
        self.assertEqual(Issue340TrialStep.steps(self), [due, passed, pending, ("land", "merged")])
        self.assertEqual(Issue340TrialStep.suites(self), ["trial"])
        self.assertTrue(self.gitea.prs[1]["merged"])

    def test_a_base_moved_while_pending_needs_one_more_trial(self):
        head = self.pending_pr()
        old = self.probe_base()
        new = self.push_other("other.txt", "other\n")
        self.assertNotEqual(old, new)
        self.advance(10)
        self.drive()
        due, passed, pending = ("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending")
        self.assertEqual(Issue340TrialStep.steps(self), [due, passed, pending, pending])
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.advance(20)
        self.drive(7)
        self.assertEqual(Issue340TrialStep.steps(self)[:5], [due, passed, pending, pending, due])
        self.assertFalse(self.gitea.prs[1]["merged"])
        self.drive(9)
        self.assertEqual(Issue340TrialStep.steps(self),
                         [due, passed, pending, pending, due, passed, ("land", "merged")])
        self.assertEqual(Issue340TrialStep.suites(self), ["trial", "trial"])
        self.assertEqual(self.probe_base(), new)
        self.assertTrue(self.gitea.prs[1]["merged"])


class RunnerStart(Land):
    def test_trial_leftovers_removed_at_runner_start(self):
        self.approved()
        root = os.path.join(self.state_dir, "trial")
        dead = subprocess.Popen(["true"])
        dead.wait()
        for name in ("L1", "L7", f"p{dead.pid}-x", f"p{os.getpid()}-y"):
            os.makedirs(os.path.join(root, name, "src"))
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started) VALUES(1, 9, 'step', 'land',"
                 " 'land', 'ork-L1-u9', ?, '2100-01-01T00:00:00Z')", self.udir(1, 9))
        self.seed_check()
        runner = subprocess.Popen([sys.executable, ORK, "loop", "runner"], env=self.env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(runner.wait)
        self.addCleanup(fakelib.kill_tree, runner.pid)
        self.until(lambda: self.events("runner-start"), "runner start")
        self.assertEqual(sorted(os.listdir(root)), ["L1", f"p{os.getpid()}-y"])
        self.assertIn(f"trial leftovers removed: L7, p{dead.pid}-x", self.events("runner-start")[0])


class Issue172LandLock(Land):
    PENDING = [{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}]
    PASS = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]

    def last_detail(self):
        [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' ORDER BY seq DESC LIMIT 1")
        return json.loads(read_file(os.path.join(self.udir(1, seq), "out.json")))["detail"]

    def test_trial_suite_runs_outside_the_repo_lock(self):
        marker = os.path.join(self.d, "suite.started")
        fifo = os.path.join(self.d, "suite.fifo")
        os.mkfifo(fifo)
        self.approved()
        self.ork("plan-set", "j", "--suite", f": > {shlex.quote(marker)}; read x < {shlex.quote(fifo)}")
        self.take_suite()
        self.scenario("distill", [{"hang": True}])
        self.drive(3)
        self.until(lambda: os.path.exists(marker), "the trial suite started")
        locks = glob.glob(os.path.join(self.state_dir, "repo-*.lock"))
        self.assertTrue(locks)
        for path in locks:
            with open(path, "w") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def release():
            try:
                fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                return False
            os.write(fd, b"go\n")
            os.close(fd)
            return True
        self.until(release, "the suite reading the fifo")
        self.wait_rc(1, 3)
        self.tick()
        self.wait_rc(1, 4)
        self.tick()
        self.assertIn(self.verdicts()[0], ("merge-pending", "merged"))

    def test_base_moved_before_the_merge_waits_and_retrials(self):
        self.gh(checks=self.PENDING)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertTrue(self.sql("SELECT merge_probe FROM loops")[0][0])
        self.assertEqual(len(self.trials()), 1)
        before = run("git", "--git-dir", self.origin, "rev-parse", "main")
        s = json.loads(read_file(self.gh_state))
        s["prs"]["1"]["checks"] = self.PASS
        self.gh(prs=s["prs"], push_base_on_checks=True)
        self.advance(10)
        self.drive()
        self.assertNotEqual(run("git", "--git-dir", self.origin, "rev-parse", "main"), before)
        self.assertFalse(json.loads(read_file(self.gh_state)).get("push_base_on_checks"))
        self.assertEqual(self.verdicts()[-1], "merge-pending")
        self.assertIn("base moved", self.last_detail())
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(len(self.trials()), 1)
        self.advance(20)
        self.drive(9)
        self.assertEqual(len(self.trials()), 2)
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual(self.verdicts()[-1], "merged")

    def test_loop_never_queues_auto_merge(self):
        self.gh(require_checks=True)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending"])
        self.assertFalse(self.prs()["1"].get("auto"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])


NET_LINE = "fatal: unable to access 'https://github.com/x/y.git/': Could not resolve host: github.com"
GH_NET = "error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com"
PATTERNS = (
    "Could not resolve host", "Failed to connect", "Connection timed out", "Connection reset", "Connection refused",
    "Operation timed out", "The requested URL returned error: 5", "TLS handshake",
    "Temporary failure in name resolution", "Name or service not known", "Network is unreachable",
    "No route to host", "error connecting to", "no such host", "Bad Gateway", "Service Unavailable",
    "Gateway Timeout", "HTTP 502", "HTTP 503", "HTTP 504", "rate limit", "i/o timeout",
)
SHIM = """#!/bin/sh
D=%s
prev=
sub=
for a in "$@"; do
  if [ "$prev" = "-C" ] || [ "$prev" = "-c" ]; then prev=; continue; fi
  case "$a" in
    -C|-c) prev=$a;;
    -*) ;;
    *) sub=$a; break;;
  esac
done
if [ "$sub" = fetch ]; then
  s=$(cat "$D/skip" 2>/dev/null || echo 0)
  f=$(cat "$D/fail" 2>/dev/null || echo 0)
  if [ "$s" -gt 0 ]; then
    echo $((s-1)) > "$D/skip"
  elif [ "$f" -gt 0 ]; then
    echo $((f-1)) > "$D/fail"
    cat "$D/msg" >&2
    exit 128
  fi
fi
exec %s "$@"
"""


class Issue197NetworkTransient(Land):
    PENDING = [{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}]
    PASS = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]

    def setUp(self):
        super().setUp()
        self.shimdir = os.path.join(self.d, "gitshim")
        os.makedirs(self.shimdir)
        git = os.path.join(self.shimdir, "git")
        with open(git, "w") as f:
            f.write(SHIM % (shlex.quote(self.shimdir), shlex.quote(shutil.which("git"))))
        os.chmod(git, 0o755)
        self.ork("config-set", "loop.step_path", f"{self.shimdir}:~/.local/bin:/usr/local/bin:/usr/bin:/bin")

    def fetch_fails(self, count, msg=NET_LINE, skip=0):
        for name, text in (("fail", str(count)), ("skip", str(skip)), ("msg", msg + "\n")):
            with open(os.path.join(self.shimdir, name), "w") as f:
                f.write(text)

    def land_outcomes(self):
        return [r[0] for r in self.sql("SELECT outcome FROM loop_units WHERE role='land' ORDER BY seq")]

    def out(self, seq):
        return json.loads(read_file(os.path.join(self.udir(1, seq), "out.json")))

    def land_outs(self):
        outs = [self.out(s) for (s,) in self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' "
                                                 "ORDER BY seq")]
        return [o for o in outs if o["event"] != "trial-due"]

    def assert_never_parked(self):
        self.assertNotEqual(self.loop_row()[1], "parked")
        self.assertEqual(self.events("parked"), [])
        everything = json.dumps(self.sql("SELECT kind, detail FROM events")) + json.dumps(
            self.sql("SELECT park_reason, state FROM loops"))
        self.assertNotIn("failed-twice", everything)

    def test_approved_path_waits_then_lands(self):
        self.approved()
        self.fetch_fails(1)
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting()[1], "merge")
        self.assertEqual(self.land_outcomes(), ["ok"])
        [v] = self.land_outs()
        self.assertEqual(v["event"], "merge-pending")
        self.assertTrue(v["detail"].startswith("network: "))
        self.assertIn("Could not resolve host", v["detail"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        self.advance(10)
        self.drive(6)
        self.assertEqual(self.verdicts(), ["merge-pending", "merged"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assert_never_parked()

    def test_pr_open_path_waits_and_doubles_backoff(self):
        self.gh(checks=self.PENDING)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        since, kind, backoff = self.waiting()
        self.assertEqual((kind, backoff), ("merge", 10))
        self.fetch_fails(1)
        self.advance(10)
        self.drive()
        last = self.land_outs()[-1]
        self.assertEqual(last["event"], "merge-pending")
        self.assertTrue(last["detail"].startswith("network: "))
        self.assertEqual(self.waiting(), (since, "merge", 20))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        s = json.loads(read_file(self.gh_state))
        s["prs"]["1"]["checks"] = self.PASS
        self.gh(prs=s["prs"])
        self.advance(20)
        self.drive(7)
        self.assertEqual(self.verdicts()[-1], "merged")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assert_never_parked()

    def test_later_fetch_in_cmd_land_is_network_too(self):
        self.approved()
        self.fetch_fails(1, skip=3)
        self.scenario("distill", [{"hang": True}])
        self.drive()
        self.assertEqual(self.land_outcomes(), ["ok", "ok"])
        [v] = self.land_outs()
        self.assertEqual(v["event"], "merge-pending")
        self.assertTrue(v["detail"].startswith("network: "))
        self.assertIn(self.sql("SELECT state FROM attempts")[0][0], ("approved", "pr_open"))
        self.advance(10)
        self.drive(6)
        self.assertEqual(self.verdicts()[-1], "merged")
        self.assert_never_parked()

    def test_network_error_in_the_trial_step(self):
        self.approved()
        self.fetch_fails(1, skip=1)
        self.scenario("distill", [{"hang": True}])
        self.drive(3)
        since = self.waiting()[0]
        self.wait_rc(1, 3)
        self.advance(5)
        self.drive()
        v = self.out(3)
        self.assertEqual(v["event"], "merge-pending")
        self.assertTrue(v["detail"].startswith("network: "), v)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting(), (since, "merge", 10))
        self.advance(9)
        self.drive()
        self.assertEqual(len(self.units()), 3)
        self.advance(1)
        self.drive(7)
        self.assertEqual(Issue340TrialStep.steps(self), [
            ("land", "trial-due"), ("trial", "merge-pending"), ("land", "trial-due"), ("trial", "trial-pass"),
            ("land", "merged")])
        self.assert_never_parked()

    def test_non_network_fetch_failure_still_fails(self):
        self.approved()
        self.fetch_fails(1000, msg="fatal: couldn't find remote ref loop-fixes")
        self.drive()
        self.assertEqual(self.land_outcomes(), ["failed", "failed"])
        self.assertEqual(self.loop_row()[1], "parked")
        self.assertIn("failed-twice", self.loop_row()[2])

    def test_gh_network_error_is_classified_on_the_full_text(self):
        self.gh(refuse=GH_NET)
        self.approved()
        self.drive()
        for backoff in (10, 20, 40, 60, 60, 60):
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
            self.assertEqual(self.waiting()[2], backoff)
            self.advance(backoff)
            self.drive()
        outs = self.land_outs()
        self.assertEqual(len(outs), 7)
        for v in outs:
            self.assertEqual(v["event"], "merge-pending")
            self.assertTrue(v["detail"].startswith("network: error connecting to"), v)
            self.assertNotIn("refusal", v)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assert_never_parked()

    def test_network_classification(self):
        from orkloop import landing
        self.assertEqual(landing.NETWORK, PATTERNS)
        for p in PATTERNS:
            for text in (p, p.upper(), p.lower()):
                line = f"git said: {text} while talking"
                self.assertEqual(landing._network(f"fatal: ok\n{line}\nnext line"), line)
        self.assertEqual(landing._network(GH_NET), "error connecting to api.github.com")
        self.assertEqual(landing._network(NET_LINE), NET_LINE)
        for text in ("", "fatal: couldn't find remote ref x", "Permission denied (publickey)"):
            self.assertIsNone(landing._network(text))
        for code in (401, 403, 404):
            self.assertIsNone(landing._network(
                f"fatal: unable to access 'https://github.com/x/y.git/': The requested URL returned error: {code}"))
        self.assertEqual(landing._network("x\nThe requested URL returned error: 503\ny"),
                         "The requested URL returned error: 503")

    def test_step_land_classification(self):
        from orkloop import landing
        from orkloop import core
        failed = core.Failed
        with unittest.mock.patch.object(landing, "_land", side_effect=failed(NET_LINE)):
            self.assertEqual(landing.step_land(None, None),
                             {"event": "merge-pending", "detail": f"network: {NET_LINE}"})
        trial = failed("TRIAL MERGE FAILED (not the attempt's fault)\nConnection refused")
        marked = failed("SETUP failed\nConnection refused")
        marked.no_network = True
        plain = failed("fatal: couldn't find remote ref x")
        refused = core.Refused("PR #1 is closed without merge\nConnection refused")
        for exc in (trial, marked, plain, refused):
            with unittest.mock.patch.object(landing, "_land", side_effect=exc):
                with self.assertRaises(type(exc)) as cm:
                    landing.step_land(None, None)
                self.assertIs(cm.exception, exc)


class Issue340TrialStep(SyncBase):
    """#340: the trial merge and its suite run in a trial step, never in a land step."""
    CI = [{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}]
    DUE, PASSED = ("land", "trial-due"), ("trial", "trial-pass")

    def steps(self):
        """(role, verdict event or outcome) of the land, trial and sync steps."""
        out = []
        for seq, _, role, outcome in self.units():
            if role in ("land", "trial", "sync"):
                v = json.loads(read_file(os.path.join(self.udir(1, seq), "out.json")) or "{}")
                out.append((role, v.get("event", outcome) if outcome == "ok" else outcome))
        return out

    def ended(self, seq):
        return epoch(self.sql("SELECT ended FROM loop_units WHERE loop=1 AND seq=?", seq)[0][0])

    def suites(self):
        """The roles of the steps that ran a step command."""
        return [role for seq, kind, role, _ in self.units() if kind == "step"
                and glob.glob(os.path.join(self.udir(1, seq), "c[0-9]*"))]

    def probe(self):
        return json.loads(self.sql("SELECT merge_probe FROM loops")[0][0])

    def parents(self):
        return run("git", "--git-dir", self.origin, "log", "-1", "--format=%P", "main").split()

    def pass_checks(self):
        s = json.loads(read_file(self.gh_state))
        s["prs"]["1"]["checks"] = [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]
        self.gh(prs=s["prs"])

    def moving_suite(self):
        """A suite that pushes a commit to the base, so no trial is ever of the newest base."""
        other = os.path.join(self.d, "other")
        run("git", "clone", "-q", self.origin, other)
        git = f"git -C {shlex.quote(other)} -c user.name=o -c user.email=o@x"
        self.ork("plan-set", "j", "--suite",
                 f"{git} commit -q --allow-empty -m moved && {git} push -q origin HEAD:main")
        self.take_suite()

    def test_the_suite_runs_in_a_trial_step(self):
        aid, wt, head = self.approved()
        base = self.push_other("other.txt", "o\n")
        self.scenario("distill", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.steps(), [self.DUE, self.PASSED, ("land", "merged")])
        self.assertEqual(self.suites(), ["trial"])
        self.assertEqual(list(self.probe().items()), [("head", head), ("base", base), ("gates", None),
                                                      ("suite", "true"), ("setup", "")])
        self.assertEqual(self.parents(), [base, head])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_polls_run_no_trial_until_the_base_moves(self):
        self.gh(checks=self.CI)
        aid, wt, head = self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive()
        since = self.waiting()[0]
        self.assertEqual(since, self.ended(2))
        for backoff in (10, 20):
            self.assertEqual(self.waiting(), (since, "merge", backoff))
            self.advance(backoff)
            self.drive()
        self.assertEqual(self.steps(), [self.DUE, self.PASSED] + [("land", "merge-pending")] * 3)
        base = self.push_other("other.txt", "o\n")
        self.pass_checks()
        self.advance(40)
        self.drive(10)
        self.assertEqual(self.steps()[5:], [self.DUE, self.PASSED, ("land", "merged")])
        self.assertEqual(self.suites(), ["trial", "trial"])
        self.assertEqual(self.probe()["base"], base)
        self.assertEqual(self.parents(), [base, head])

    def test_a_red_suite_parks_and_ends_the_wait(self):
        self.ork("plan-set", "j", "--suite", "echo boom; test ! -f src/land.txt")
        self.approved("src/land.txt", "l\n", "loop.max_syncs=0")
        self.drive()
        self.assertEqual(self.steps(), [self.DUE, ("trial", "land-suite-red")])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "red-suite"))
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertIsNone(self.sql("SELECT merge_probe FROM loops")[0][0])
        self.assertIn("boom", json.loads(read_file(os.path.join(self.udir(1, 3), "out.json")))["detail"])

    def test_a_red_suite_syncs_and_ends_the_wait(self):
        self.ork("plan-set", "j", "--suite", "test ! -f src/land.txt")
        self.approved()
        self.drive(4)
        self.assertEqual(self.steps(), [self.DUE, ("trial", "land-suite-red"), ("sync", None)])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_a_conflict_syncs_and_ends_the_wait(self):
        self.approved("a.txt", "mine\n")
        self.push_other("a.txt", "theirs\n")
        self.scenario("green", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.steps(), [self.DUE, ("trial", "land-conflict"), ("sync", "sync-conflict")])
        self.assertEqual(self.suites(), [])
        self.assertEqual(self.waiting(), (None, None, None))

    def test_a_setup_failure_parks_and_a_resume_starts_with_land(self):
        broken = os.path.join(self.d, "broken")
        self.ork("plan-set", "j", "--setup",
                 f"test ! -e {shlex.quote(broken)} || {{ echo Connection refused; exit 7; }}")
        self.approved()
        open(broken, "w").close()
        os.makedirs(os.path.join(self.state_dir, "pkgcache", "repo"))
        self.drive()
        self.assertEqual(self.steps(), [self.DUE, ("trial", "failed"), ("trial", "failed")])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertIn("\nConnection refused", self.sql("SELECT error FROM loop_units WHERE role='trial'")[0][0])
        os.remove(broken)
        self.ork("loop", "resume", "L1")
        self.advance(3600)
        self.scenario("distill", [{"hang": True}])
        self.drive(6)
        self.assertEqual(self.waiting()[0], self.ended(5))
        self.drive(8)
        self.assertEqual(self.steps()[3:], [self.DUE, self.PASSED, ("land", "merged")])

    def test_a_lost_trial_runs_again_on_the_same_clock(self):
        self.approved()
        self.ork("plan-set", "j", "--suite", f"test -e {shlex.quote(self.d)}/go || sleep 600")
        self.take_suite()
        self.drive(3)
        since = self.waiting()
        self.assertEqual(since, (self.ended(2), "merge", 10))
        self.active("ork-L1-u3-c2")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u3"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u3", {}).get("ActiveState") != "active",
                   "step scope ended")
        open(os.path.join(self.d, "go"), "w").close()
        self.advance(20)
        self.scenario("distill", [{"hang": True}])
        self.drive(4)
        self.assertEqual(self.waiting(), since)
        self.drive(6)
        self.assertEqual(self.steps(), [self.DUE, ("trial", "lost"), self.PASSED, ("land", "merged")])

    def test_a_trial_that_passed_before_runs_no_suite(self):
        aid, wt, head = self.approved()
        self.drive(2)
        self.ork("loop", "pause", "L1")
        self.wait_rc(1, 2)
        self.tick()
        base = run("git", "--git-dir", self.origin, "rev-parse", "main")
        self.sql("UPDATE loops SET state='running', merge_probe=? WHERE id=1",
                 json.dumps({"head": head, "base": base, "gates": None, "suite": "true", "setup": ""}))
        self.scenario("distill", [{"hang": True}])
        self.drive(5)
        self.assertEqual(self.steps(), [self.DUE, self.PASSED, ("land", "merged")])
        self.assertEqual(self.suites(), [])

    def test_a_base_that_always_moves_keeps_one_clock_and_parks(self):
        self.approved()
        self.moving_suite()
        self.drive(3)
        since = self.ended(2)
        self.advance(60)
        self.drive(7)
        self.assertEqual(self.steps()[:5], [self.DUE, self.PASSED] * 2 + [self.DUE])
        self.assertEqual(self.waiting(), (since, "merge", 10))
        self.assertEqual(self.notifies(), [])
        self.wait_rc(1, 7)
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','86400','test')")
        self.set_clock(since + 3 * 3600)
        self.drive(9)
        self.assertEqual(self.notifies(), ["wait-long"])
        self.assertEqual(self.waiting()[0], since)
        self.wait_rc(1, 9)
        self.set_clock(since + 24 * 3600)
        self.drive(11)
        self.assertEqual(self.loop_row()[:2], ("land", "running"))
        self.wait_rc(1, 11)
        self.set_clock(since + 24 * 3600 + 1)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))
        self.assertEqual(self.notifies(), ["wait-long", "merge-wait-max"])
        self.assertEqual(self.waiting(), (None, None, None))
        n = len(self.units())
        self.sql("DELETE FROM config WHERE key='loop.tick_s'")
        self.ork("loop", "resume", "L1")
        self.drive(n + 2)
        self.assertEqual(self.steps()[n - 1], self.DUE)
        self.assertEqual(self.waiting(), (self.ended(n + 1), "merge", 10))
        self.assertEqual(self.loop_row()[:2], ("land", "running"))

    def held_trial(self):
        """L1 in a trial step whose suite waits for the file this returns."""
        go = os.path.join(self.d, "go")
        self.approved()
        self.ork("plan-set", "j", "--suite", f"while test ! -e {shlex.quote(go)}; do sleep 0.05; done")
        self.take_suite()
        self.drive(3)
        return go

    def test_the_limit_spares_a_running_trial(self):
        go = self.held_trial()
        self.sql("UPDATE loops SET wait_since='1970-01-10T13:00:00Z'")
        self.tick()
        self.assertEqual((self.loop_row()[:2], self.roles()[-1]), (("land", "running"), ("trial", None)))
        open(go, "w").close()
        self.wait_rc(1, 3)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))

    def test_a_new_time_limit_of_a_live_loop_keeps_the_clock(self):
        go = self.held_trial()
        since = self.waiting()
        self.assertEqual(since[1], "merge")
        self.ork("loop", "resume", "L1", "--set", "loop.step_timeout_min=90")
        self.assertEqual(self.waiting(), since)
        open(go, "w").close()

    def test_a_pull_request_merged_by_hand_gets_no_trial(self):
        self.gh(checks=self.CI)
        self.approved("a.txt", "mine\n")
        self.drive()
        self.push_other("other.txt", "o\n")
        self.advance(10)
        self.drive(5)
        self.wait_rc(1, 5)
        Issue83MergeClock.set_mem(self, 1)
        self.tick()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.assertEqual(self.steps()[-1], self.DUE)
        self.push_other("a.txt", "mine\n")
        self.push_other("a.txt", "later\n")
        s = json.loads(read_file(self.gh_state))
        s["prs"]["1"]["state"] = "MERGED"
        self.gh(prs=s["prs"])
        Issue83MergeClock.set_mem(self, 24)
        self.scenario("distill", [{"hang": True}])
        self.drive(8)
        self.assertEqual(self.steps()[4:], [self.PASSED, ("land", "merged")])
        self.assertEqual(self.suites(), ["trial"])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])

    def test_a_resumed_pause_starts_with_land_on_a_new_clock(self):
        self.approved()
        self.drive(2)
        self.ork("loop", "pause", "L1")
        self.wait_rc(1, 2)
        self.tick()
        self.assertEqual(self.loop_row()[:2], ("land", "paused"))
        self.assertEqual(self.waiting()[1], "merge")
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.waiting(), (None, None, None))
        self.advance(3600)
        self.drive(4)
        self.assertEqual(self.steps()[:2], [self.DUE, self.DUE])
        self.assertEqual(self.waiting(), (self.ended(3), "merge", 10))

    def test_refusals_are_counted_over_trials(self):
        self.gh(refuse="GraphQL: something odd (mergePullRequest)")
        self.approved()
        self.drive()
        for n, backoff in enumerate((10, 20, 40, 60), 1):
            self.push_other("other.txt", f"{n}\n")
            self.advance(backoff)
            self.drive()
        self.assertEqual(self.steps(), [self.DUE, self.PASSED, ("land", "merge-pending")] * 4
                         + [self.DUE, self.PASSED, ("land", "land-refused")])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "refused-5-times"))

    def test_every_park_ends_a_merge_wait_only(self):
        from orkloop import units
        self.approved()
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        for kind, left in (("merge", (None, None, None)), ("provider", ("2026-01-01T00:00:00Z", "provider", 10))):
            with self.subTest(kind=kind):
                c.execute("UPDATE loops SET state='running', wait_since='2026-01-01T00:00:00Z', wait_kind=?,"
                          " backoff_s=10", (kind,))
                units.loop_park(c, 1, "loop-error", "x")
                row = c.execute("SELECT wait_since, wait_kind, backoff_s FROM loops").fetchone()
                self.assertEqual(tuple(row), left)


class Issue340TrialLocal(Land):
    landing = "local"
    steps, suites, probe = Issue340TrialStep.steps, Issue340TrialStep.suites, Issue340TrialStep.probe

    def test_local_landing_merges_what_the_trial_passed(self):
        aid, wt, head = self.approved()
        self.drive(3)
        old = self.probe()["base"] if self.sql("SELECT merge_probe FROM loops")[0][0] else None
        self.wait_rc(1, 3)
        run("git", "-C", self.repo, "-c", "user.name=o", "-c", "user.email=o@x", "commit", "-q", "--allow-empty",
            "-m", "moved")
        base = run("git", "-C", self.repo, "rev-parse", "main")
        self.scenario("distill", [{"hang": True}])
        self.drive(7)
        self.assertNotEqual(old, base)
        self.assertEqual(self.steps(), [("land", "trial-due"), ("trial", "trial-pass")] * 2 + [("land", "merged")])
        self.assertEqual(self.suites(), ["trial", "trial"])
        self.assertEqual(self.probe(), {"head": head, "base": base, "gates": None, "suite": "true", "setup": ""})
        self.assertEqual(run("git", "-C", self.repo, "log", "-1", "--format=%P", "main").split(), [base, head])


class Issue83MergeClock(Land):
    def set_mem(self, gb):
        with open(os.path.join(self.d, "proc", "meminfo"), "w") as f:
            f.write(f"MemTotal:       32000000 kB\nMemFree:        16000000 kB\n"
                    f"MemAvailable:   {int(gb * 1024 * 1024)} kB\n")

    def admission_waits(self):
        return self.sql("SELECT ref FROM events WHERE kind='admission-wait' ORDER BY rowid")

    def pending(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        since, kind, _ = self.waiting()
        self.assertEqual(kind, "merge")
        return since

    def refuse(self, since, offset=30):
        self.set_mem(4)
        self.set_clock(since + offset)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))

    def test_clock_survives_admission_refusal_and_admitted_rerun(self):
        since = self.pending()
        self.refuse(since)
        self.assertEqual(self.waiting()[:2], (since, "merge"))
        self.set_mem(24)
        self.set_clock(since + 60)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "merge-pending"])
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting()[:2], (since, "merge"))

    def test_refusal_keeps_wait_fields_and_writes_one_event(self):
        since = self.pending()
        self.refuse(since)
        held = self.waiting()
        self.assertEqual(held[:2], (since, "merge"))
        self.assertEqual(self.admission_waits(), [("L1",)])
        for n in range(3):
            self.set_clock(since + 40 + n * 10)
            self.drive()
            self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
            self.assertEqual(self.waiting(), held)
        self.assertEqual(self.admission_waits(), [("L1",)])

    def test_merge_wait_max_parks_while_admission_refuses(self):
        since = self.pending()
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','86400','test')")
        self.set_mem(4)
        self.set_clock(since + 24 * 3600)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.set_clock(since + 24 * 3600 + 1)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))
        self.assertEqual(self.waiting(), (None, None, None))
        self.assertIn("merge-wait-max", self.notifies())

    def test_merge_wait_max_honours_configured_hours(self):
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.merge_wait_max_h','5','test')")
        since = self.pending()
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','86400','test')")
        self.set_mem(4)
        self.set_clock(since + 5 * 3600)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.set_clock(since + 5 * 3600 + 1)
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "merge-wait-max"))

    def test_wait_long_is_one_merge_notice_across_admission_bounces(self):
        since = self.pending()
        self.refuse(since)
        self.set_clock(since + 3 * 3600)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.assertEqual(self.notifies().count("wait-long"), 1)
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='wait-long'"),
                         [(f"merge wait since {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(since))}",)])
        self.set_mem(24)
        self.set_clock(since + 3 * 3600 + 60)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.set_clock(since + 4 * 3600)
        self.drive()
        self.assertEqual(self.notifies().count("wait-long"), 1)


JUMP = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import backup
def jump(c):
    with open(sys.argv[2], "w") as f:
        f.write(sys.argv[3])
backup.daily_copy = jump
ork.loop_tick()
"""

WAITED = """import json, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import alive, core
c = core.db()
for gap in json.loads(sys.argv[2]):
    core.event(c, None, "runner", "host-gap", gap)
print(json.dumps([alive.waited(c, since) for since in json.loads(sys.argv[3])]))
c.rollback()
"""

DAMAGED = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import alive, check, core, units
def damaged(e):
    raise core.Damaged("damaged")
check.stop_if_damaged = damaged
c = core.db()
try:
    alive.tick(c, units.loop_profile(c))
except core.Damaged:
    print("Damaged")
"""

UNSTORED = """import os, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import alive, core, units
replace = os.replace
def failing(src, dst):
    if str(dst).endswith("runner-tick"):
        raise OSError("no mark")
    replace(src, dst)
os.replace = failing
for _ in range(2):
    c = core.db()
    alive.tick(c, units.loop_profile(c))
    c.close()
    c = core.db()
    print(c.execute("SELECT COUNT(*) FROM events WHERE kind='host-gap'").fetchone()[0])
    c.close()
"""

NO_GAP = ("CREATE TRIGGER nogap BEFORE INSERT ON events WHEN NEW.kind='host-gap'"
          " BEGIN SELECT RAISE(ABORT, 'no gap'); END")


class Issue244MergeAlive(SyncBase):
    """#244: time without a runner tick does not count toward loop.merge_wait_max_h."""
    set_mem = Issue83MergeClock.set_mem
    pending = Issue83MergeClock.pending
    refuse = Issue83MergeClock.refuse
    held_trial = Issue340TrialStep.held_trial
    PARKED = ("land", "parked", "merge-wait-max")

    def limit_5h(self):
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.merge_wait_max_h','5','test')")

    def slow_ticks(self, on=True):
        if on:
            self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','3600','test')")
        else:
            self.sql("DELETE FROM config WHERE key='loop.tick_s'")

    def later(self, s):
        self.advance(s)
        self.drive()

    def mark(self):
        return os.path.join(self.env["ORK_STATE"], "loops", "runner-tick")

    def stored(self):
        return read_file(self.mark()).strip()

    def gaps(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='host-gap' ORDER BY rowid")

    def gap(self, start, end):
        return f"{iso(start)} {iso(end)}"

    def child(self, code, *args):
        p = subprocess.run([sys.executable, "-I", "-c", code, SCRIPTS, *args], env=self.env, cwd=self.d,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def waited(self, gaps, *since):
        return json.loads(self.child(WAITED, json.dumps(gaps), json.dumps(since)))

    def parks_one_second_later(self):
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.later(1)
        self.assertEqual(self.loop_row()[:3], self.PARKED)

    def test_pauses_do_not_count_in_waiting_merge(self):
        self.limit_5h()
        since = self.pending()
        self.slow_ticks()
        for _ in range(3):
            self.later(3600)
        self.slow_ticks(False)
        for _ in range(2):
            self.later(10 * 3600)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.waiting()[0], since)
        self.assertEqual(len(self.gaps()), 2)
        self.slow_ticks()
        for _ in range(2):
            self.later(3600)
        self.parks_one_second_later()

    def test_steady_ticks_keep_the_limit(self):
        self.limit_5h()
        self.pending()
        self.slow_ticks()
        for _ in range(5):
            self.later(3600)
        self.parks_one_second_later()
        self.assertEqual(self.gaps(), [])

    def test_a_pause_does_not_park_a_refused_merge_wait(self):
        self.limit_5h()
        since = self.pending()
        self.refuse(since)
        self.later(10 * 3600)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.slow_ticks()
        for _ in range(4):
            self.later(3600)
        self.later(3600 - 30)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:admission"))
        self.later(1)
        self.assertEqual(self.loop_row()[:3], self.PARKED)

    def test_a_pause_does_not_park_a_running_loop_behind_a_closed_gate(self):
        self.limit_5h()
        go = self.held_trial()
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json"), "w") as f:
            json.dump({"ok": False, "failed": ["x"], "ts": "t"}, f)
        open(go, "w").close()
        self.wait_rc(1, 3)
        self.tick()
        self.assertEqual((self.loop_row()[:2], self.roles()[-1]), (("land", "running"), ("trial", "ok")))
        self.later(10 * 3600)
        self.assertEqual(self.loop_row()[:2], ("land", "running"))
        self.slow_ticks()
        for _ in range(5):
            self.later(3600)
        self.assertEqual(self.loop_row()[:2], ("land", "running"))
        self.later(1)
        self.assertEqual(self.loop_row()[:3], self.PARKED)

    def test_a_sleep_inside_a_tick_does_not_park(self):
        self.limit_5h()
        since = self.pending()
        self.set_clock(since + 60)
        self.seed_check()
        self.child(JUMP, os.path.join(self.fake, "clock"), str(since + 60 + 10 * 3600))
        self.assertNotEqual(self.loop_row()[1], "parked")
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(len(self.gaps()), 1)

    def test_a_clock_set_back_does_not_stop_the_count(self):
        self.limit_5h()
        since = self.pending()
        self.set_clock(since + 365 * 86400)
        self.drive()
        self.assertEqual(len(self.gaps()), 1)
        self.set_clock(since + 3600)
        self.drive()
        self.assertEqual((len(self.gaps()), self.stored()), (1, str(since + 3600)))
        self.slow_ticks()
        for _ in range(4):
            self.later(3600)
        self.parks_one_second_later()

    def test_waited_subtracts_the_union_of_the_pauses(self):
        base = 1_000_000
        self.set_clock(base + 1000)
        self.tick()

        def gap(a, b):
            return self.gap(base + a, base + b)
        self.assertEqual(self.waited([gap(100, 300), gap(200, 400)], base), [700])
        self.assertEqual(self.waited([gap(100, 300)], base + 200), [700])
        self.assertEqual(self.waited([gap(100, 200)], base + 200), [800])
        self.assertEqual(self.waited([gap(600, 700), gap(100, 200)], base), [800])
        self.assertEqual(self.waited([gap(100, 200)], base + 2000, base + 1000), [0, 0])
        self.assertEqual(self.waited([gap(900, 1100)], base), [1000])

    def test_a_pause_is_longer_than_the_threshold(self):
        base = 1_000_000
        total = 0
        for tick_s, limit in ((None, 300), (3600, 7200)):
            if tick_s:
                self.slow_ticks()
            self.tick()
            for step, counts in ((limit, limit), (limit + 1, 0)):
                before, n = self.waited([], base)[0], len(self.gaps())
                self.advance(step)
                self.tick()
                total += step
                self.assertEqual(self.waited([], base), [before + counts], step)
                self.assertEqual(len(self.gaps()) - n, 0 if counts else 1, step)
        self.assertEqual(self.stored(), str(base + total))

    def test_a_pause_is_one_event(self):
        base = 1_000_000
        self.tick()
        self.advance(10 * 3600)
        self.tick()
        rows = [("runner", self.gap(base, base + 10 * 3600))]
        self.assertEqual(self.gaps(), rows)
        self.advance(10)
        self.tick()
        self.assertEqual(self.gaps(), rows)

    def test_the_stored_tick(self):
        from orkloop import alive, core
        self.tick()
        with unittest.mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            self.assertEqual((self.stored(), alive.last_tick()), ("1000000", 1_000_000))
            for text in ("", "soon", "1.5"):
                with open(self.mark(), "w") as f:
                    f.write(text)
                self.assertIsNone(alive.last_tick(), text)
            os.remove(self.mark())
            self.assertIsNone(alive.last_tick())

    def test_without_a_stored_tick_the_wall_clock_counts(self):
        self.limit_5h()
        since = self.pending()
        self.later(300)
        self.assertEqual(self.gaps(), [])
        os.remove(self.mark())
        self.set_clock(since + 2 * 3600)
        self.drive()
        self.assertEqual(self.gaps(), [])
        with open(self.mark(), "w"):
            pass
        self.set_clock(since + 5 * 3600)
        self.drive()
        self.assertEqual(self.gaps(), [])
        self.parks_one_second_later()

    def test_an_unrecorded_pause_does_not_stop_the_tick(self):
        self.limit_5h()
        since = self.pending()
        self.sql(NO_GAP)
        self.advance(10 * 3600)
        self.assertEqual(self.child(DAMAGED), "Damaged\n")
        n = len(self.units())
        out = self.tick()
        self.assertEqual(len([line for line in out.splitlines() if "no gap" in line]), 1, out)
        self.assertEqual((self.gaps(), self.stored()), ([], str(since)))
        self.assertGreater(len(self.units()), n)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.sql("DROP TRIGGER nogap")
        self.tick()
        self.assertEqual(self.gaps(), [("runner", self.gap(since, since + 10 * 3600))])

    def test_an_unstored_tick_adds_no_second_event(self):
        self.tick()
        self.advance(10 * 3600)
        self.assertEqual(self.child(UNSTORED), "1\n1\n")
        self.assertEqual(self.stored(), "1000000")


class Issue97ArchiveAtDone(Land):
    def setUp(self):
        super().setUp()
        self.tasks = os.path.join(self.mem, "tasks", "j T1 t.md")
        self.archived = os.path.join(self.mem, "archive", "j T1 L1 t.md")

    def done(self):
        self.approved()
        self.scenario("distill", [{"out": result(DISTILL)}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))

    def edited(self):
        return glob.glob(os.path.join(self.mem, "*", "*.edited-*.md"))

    def test_collect_leaves_the_dossier_in_tasks_until_the_post_step(self):
        self.done()
        self.assertEqual(self.events("distilled"), [])
        self.assertFalse(os.path.exists(self.archived))
        self.assertTrue(self.sql("SELECT 1 FROM outbox WHERE loop=1 AND kind='render' AND state='pending'"))

    def test_archived_header_is_done_and_tasks_is_gone(self):
        self.done()
        self.posts()
        self.assertTrue(os.path.isfile(self.archived))
        self.assertFalse(os.path.exists(self.tasks))
        self.assertTrue(read_file(self.archived).splitlines()[1].startswith("State: done/done"))
        self.assertEqual(self.events("distilled"), [f"dossier archived to {self.archived}"])
        self.assertEqual(self.show()["dossier_path"], self.archived)
        self.assertIn(f"dossier {self.archived}", self.ork("loop", "show", "L1"))

    def test_later_entry_updates_the_archive(self):
        self.done()
        self.posts()
        self.ork("loop", "say", "L1", "a late note")
        self.assertTrue(self.sql("SELECT 1 FROM outbox WHERE loop=1 AND kind='render' AND state='pending'"))
        self.posts()
        self.assertIn("a late note", read_file(self.archived))
        self.assertFalse(os.path.exists(self.tasks))
        self.assertEqual(self.edited(), [])
        self.assertEqual(self.events("distilled"), [f"dossier archived to {self.archived}"])
        self.posts()
        self.assertEqual(self.events("distilled"), [f"dossier archived to {self.archived}"])


class Issue303ArchivePerLoop(Land):
    def setUp(self):
        super().setUp()
        self.tasks = os.path.join(self.mem, "tasks", "j T1 t.md")
        self.first = os.path.join(self.mem, "archive", "j T1 L1 t.md")
        self.second = os.path.join(self.mem, "archive", "j T1 L2 t.md")
        self.legacy = os.path.join(self.mem, "archive", "j T1 t.md")

    def done(self, posts=True):
        self.approved()
        self.scenario("distill", [{"out": result(DISTILL)}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        if posts:
            self.posts()

    def distilled(self):
        return [tuple(r) for r in self.sql("SELECT ref, detail FROM events WHERE kind='distilled' ORDER BY rowid")]

    def edited(self):
        return glob.glob(os.path.join(self.mem, "*", "*.edited-*.md"))

    def test_first_loop_archive_name_has_the_loop_id(self):
        self.done()
        self.assertIn("# j T1 t", read_file(self.first))
        self.assertFalse(os.path.exists(self.tasks))
        self.assertFalse(os.path.exists(self.legacy))
        self.assertEqual(self.distilled(), [("L1", f"dossier archived to {self.first}")])
        self.assertEqual(self.show()["dossier_path"], self.first)

    def test_second_loop_on_the_same_task_keeps_both_archives(self):
        self.done()
        self.sql("INSERT INTO loops(id, job, n, phase, state, seq, blocked_rounds, total_rounds, usd, tokens, depth,"
                 " config, open_blockers, judged_at_max, created, updated)"
                 " SELECT 2, job, n, 'land', 'cancelled', 0, 0, 0, 0, 0, 0, config, '[]', 0, created, updated"
                 " FROM loops WHERE id=1")
        self.ork("loop", "say", "L2", "second run note")
        self.posts()
        self.assertIn("second run note", read_file(self.tasks))
        self.ork("loop", "say", "L1", "late note while L2 runs")
        self.posts()
        self.assertIn("second run note", read_file(self.tasks))
        self.assertIn("late note while L2 runs", read_file(self.first))
        self.assertNotIn("second run", read_file(self.first))
        self.sql("UPDATE loops SET phase='done', state='done' WHERE id=2")
        self.ork("loop", "say", "L2", "second run done")
        self.posts()
        self.assertFalse(os.path.exists(self.tasks))
        self.assertNotIn("second run", read_file(self.first))
        text = read_file(self.second)
        self.assertIn("second run note", text)
        self.assertIn("second run done", text)
        self.assertTrue(text.splitlines()[1].startswith("State: done/done"))
        self.assertEqual(self.distilled(), [("L1", f"dossier archived to {self.first}"),
                                            ("L2", f"dossier archived to {self.second}")])
        self.assertEqual(self.show(1)["dossier_path"], self.first)
        self.assertEqual(self.show(2)["dossier_path"], self.second)
        self.ork("loop", "say", "L1", "late note for L1")
        self.posts()
        self.assertIn("late note for L1", read_file(self.first))
        self.assertNotIn("late note for L1", read_file(self.second))
        self.assertEqual(len(self.distilled()), 2)
        self.assertEqual(self.edited(), [])

    def test_distilled_dedupe_is_per_loop(self):
        self.done(posts=False)
        self.sql("INSERT INTO events VALUES('2026-01-01T00:00:00Z', 'j', 'L9', 'distilled', ?)",
                 f"dossier archived to {self.first}")
        self.posts()
        self.assertIn("# j T1 t", read_file(self.first))
        expected = [("L9", f"dossier archived to {self.first}"), ("L1", f"dossier archived to {self.first}")]
        self.assertEqual(self.distilled(), expected)
        self.ork("loop", "say", "L1", "late note")
        self.posts()
        self.assertEqual(self.distilled(), expected)

    def test_older_archive_path_from_the_distilled_event_is_kept(self):
        self.done()
        os.replace(self.first, self.legacy)
        self.sql("UPDATE events SET detail=? WHERE kind='distilled'", f"dossier archived to {self.legacy}")
        self.sql("UPDATE renders SET path=? WHERE path=?", self.legacy, self.first)
        self.assertEqual(self.show()["dossier_path"], self.legacy)
        self.ork("loop", "say", "L1", "late note")
        self.posts()
        self.assertIn("late note", read_file(self.legacy))
        self.assertFalse(os.path.exists(self.first))
        self.assertEqual(len(self.distilled()), 1)
        self.assertEqual(self.edited(), [])


class Issue76LandingHelpers(Land):
    def source(self, name):
        with open(os.path.join(SCRIPTS, "orkloop", name), encoding="utf-8") as f:
            return f.read()

    def details(self):
        outs = [json.loads(read_file(os.path.join(self.udir(1, s), "out.json")))
                for (s,) in self.sql("SELECT seq FROM loop_units WHERE role='land' AND outcome='ok' ORDER BY seq")]
        return [o["detail"] for o in outs if o["event"] != "trial-due"]

    def test_tdd_uses_the_bound_setup_cmd(self):
        src = self.source("tdd.py")
        self.assertNotIn("_setup_cmd", src)
        self.assertIn('ORK["setup_cmd"]', src)

    def test_setup_cmd_reads_none_tokens(self):
        tokens = ["none", "-", "n/a", ""]
        samples = [None, "", "   ", "\t", "make setup", "  make setup  ", "uv sync\n"]
        for t in tokens:
            for form in (t, t.upper(), t.title()):
                for pad in ("", " ", "  \t"):
                    samples.append(pad + form + pad)
        for s in samples:
            want = None if s is None or s.strip().lower() in ("", "none", "-", "n/a") else s.strip()
            self.assertEqual(ork.setup_cmd({"setup": s}), want, repr(s))
            self.assertEqual(landing.ORK["setup_cmd"]({"setup": s}), want, repr(s))

    def test_checks_failed_is_a_failed(self):
        self.assertTrue(issubclass(ork.core.ChecksFailed, ork.core.Failed))
        self.assertIsNot(ork.core.ChecksFailed, ork.core.Failed)

    def test_pr_merge_raises_checks_failed(self):
        with unittest.mock.patch.object(ork, "pr_checks", return_value=([], ["CI"])), \
                unittest.mock.patch.object(ork, "event"):
            with self.assertRaises(ork.core.ChecksFailed) as cm:
                ork.pr_merge(unittest.mock.MagicMock(), {"id": "j", "repo": "/x"},
                             {"pr": 1, "id": "a", "head": "h"}, "--merge")
        self.assertIn("PR #1 checks failed: CI", str(cm.exception))

    def test_landing_source_has_no_copies(self):
        src = self.source("landing.py")
        self.assertNotIn("checks failed: ", src)
        self.assertIn("ChecksFailed", src)
        self.assertNotIn("not the attempt's fault", src)
        self.assertIn('ORK["trial_gate"]', src)
        self.assertNotIn('STEP_KINDS["collect"]', src)
        self.assertNotIn("_collect", src)

    def test_bound_names(self):
        self.assertIn("pr_waiting", landing.BOUND)
        self.assertIn("trial_gate", landing.BOUND)
        self.assertIs(landing.ORK["pr_waiting"], ork.pr_waiting)
        self.assertIs(landing.ORK["trial_gate"], ork.trial_gate)
        for gone in landing.BOUND:
            with self.assertRaises(TypeError):
                landing.bind(**{k: landing.ORK[k] for k in landing.BOUND if k != gone})

    def test_collect_does_not_depend_on_import_order(self):
        code = ("import sys, ork; "
                "assert sys.modules['orkloop.steps'].STEP_KINDS['collect'] is sys.modules['orkloop.flow'].step_collect")
        p = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {SCRIPTS!r}); {code}"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_no_orkloop_module_imports_ork(self):
        import re
        pattern = re.compile(r"^\s*(import ork\b|from ork import)")
        for path in glob.glob(os.path.join(SCRIPTS, "orkloop", "*.py")):
            with open(path, encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    self.assertIsNone(pattern.match(line), f"{path}:{n}")

    def test_failed_checks_park(self):
        self.gh(checks=[{"name": "CI", "state": "IN_PROGRESS", "bucket": "pending"}])
        self.approved()
        self.drive()
        s = json.loads(read_file(self.gh_state))
        s["prs"]["1"]["checks"] = [{"name": "CI", "state": "FAILURE", "bucket": "fail"}]
        self.gh(prs=s["prs"])
        self.advance(10)
        self.drive()
        self.assertEqual(self.verdicts(), ["merge-pending", "land-ci-failed"])
        self.assertEqual(self.details()[-1], "PR #1 checks failed: CI")
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")

    def test_failed_checks_at_first_land_park(self):
        self.gh(checks=[{"name": "CI", "state": "CANCELLED", "bucket": "cancel"}])
        self.approved()
        self.drive()
        self.assertEqual(self.verdicts(), ["land-ci-failed"])
        self.assertEqual(self.details(), ["PR #1 checks failed: CI"])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-ci"))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")


if __name__ == "__main__":
    unittest.main()
