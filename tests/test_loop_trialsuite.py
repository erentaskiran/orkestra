#!/usr/bin/env python3
"""Tests for loop.trial_suite (#342): with `moved` the trial before the push of a new head runs the promise proofs but
not the suite, and the checks named in loop.ci.expect prove the merged tree; without that proof a trial with the suite
runs before the merge. Run: python3 -I tests/test_loop_trialsuite.py -v"""
import contextlib, inspect, itertools, json, os, random, shlex, sqlite3, string, subprocess, sys, unittest
from unittest import mock
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_loop_land as land
import test_loop_proofrun
from test_loop import read_file, run

sys.path.insert(0, land.SCRIPTS)
from orkloop import config, core, landing, proof

TODAY = ["head", "base", "gates", "suite", "setup"]
LIGHT = " without the suite, which the PR's checks run"
BY_CI = "; its checks ran the suite on the merge"
UNPROVEN = "the PR's checks do not prove the merge: "
DUE, PASSED, PENDING, MERGED = (("land", "trial-due"), ("trial", "trial-pass"), ("land", "merge-pending"),
                                ("land", "merged"))


def check(bucket="pass", name="CI", run_id=7):
    entry = {"name": name, "state": bucket.upper(), "bucket": bucket}
    return {**entry, "link": f"https://github.com/o/r/actions/runs/{run_id}/job/1"} if run_id else entry


class Setting(unittest.TestCase):
    def test_only_always_and_moved_are_accepted(self):
        for value in ("always", "moved"):
            config.check_value("loop.trial_suite", value)
        rng = random.Random(342)
        made = ["".join(rng.choices(string.printable, k=rng.randrange(9))) for _ in range(300)]
        for value in ["", "often", "Always", "moved ", " always", "moved\n", "always,moved", *made]:
            with self.subTest(value=value), self.assertRaises(core.Usage) as e:
                config.check_value("loop.trial_suite", value)
            self.assertIn("loop.trial_suite must be", str(e.exception))

    def test_the_key_and_its_help(self):
        default, levels, live, text = config.LOOP_KEYS["loop.trial_suite"]
        self.assertEqual((default, levels, live), ("always", "PJ", False))
        for part in ("always", "moved", "loop.ci.expect", "merge commit"):
            self.assertIn(part, text)
        keys = list(config.LOOP_KEYS)
        self.assertEqual(keys[keys.index("loop.merge_method") + 1], "loop.trial_suite")

    def test_the_signature_of_loop_trial(self):
        params = inspect.signature(landing.loop_trial).parameters
        self.assertEqual(list(params), ["c", "ctx", "job", "head", "base", "ci"])
        self.assertIs(params["ci"].default, False)


class FakeRunList(land.Land):
    RUNS = [{"id": 1, "sha": "a", "branch": "x", "event": "push"},
            {"id": 2, "sha": "a", "branch": "y", "event": "pull_request"},
            {"id": 3, "sha": "b", "branch": "y", "event": "pull_request"}]

    def runs(self, *args):
        p = subprocess.run([self.env["ORK_GH"], "run", "list", *args, "--json", "databaseId"], capture_output=True,
                           text=True)
        return p.returncode, [x["databaseId"] for x in json.loads(p.stdout)] if p.stdout else p.stderr.strip()

    def test_run_list(self):
        self.assertEqual(self.runs(), (0, []))
        self.gh(runs=self.RUNS)
        self.assertEqual(self.runs("--limit", "2"), (0, [1, 2]))
        values = (("--commit", "sha", (None, "a", "b", "c")), ("--branch", "branch", (None, "x", "y")),
                  ("--event", "event", (None, "push", "pull_request")))
        for picked in itertools.product(*(v for _, _, v in values)):
            chosen = [(opt, key, v) for (opt, key, _), v in zip(values, picked) if v]
            want = [r["id"] for r in self.RUNS if all(r[key] == v for _, key, v in chosen)]
            with self.subTest(picked=picked):
                self.assertEqual(self.runs(*[a for opt, _, v in chosen for a in (opt, v)]), (0, want))
        self.gh(refuse_runs="HTTP 500")
        self.assertEqual(self.runs(), (1, "HTTP 500"))
        text = read_file(os.path.join(HERE, "fake_gh.py")).split('"""')[1]
        for part in ("run list", '"runs"', '"refuse_runs"'):
            self.assertIn(part, text)


class Issue342ModeMoved(test_loop_proofrun.Proofs, land.SyncBase):
    steps, suites = land.Issue340TrialStep.steps, land.Issue340TrialStep.suites
    probe, parents = land.Issue340TrialStep.probe, land.Issue340TrialStep.parents

    def begin(self, path="src/land.txt", text="l\n", *plan, mode="moved", expect="CI", checks=None):
        """L1 approved and in land, with a SETUP and a suite that leave a trace and a pending check on every PR."""
        self.traced = os.path.join(self.d, "trace")
        name = shlex.quote(self.traced)
        self.ork("plan-set", "j", "--setup", f"echo setup >> {name}", "--suite", f"echo suite >> {name}")
        self.gh(checks=checks or [check("pending")])
        plan = [f"loop.trial_suite={mode}", *([f"loop.ci.expect={expect}"] if expect else []), *plan]
        self.aid, self.wt, self.head = self.approved(path, text, *plan)
        self.branch = self.sql("SELECT branch FROM attempts")[0][0]
        self.start_base = self.tip()
        os.makedirs(os.path.join(self.state_dir, "pkgcache", "repo"), exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.traced)
        self.scenario("distill", [{"hang": True}])

    def pushed(self, *args, **kw):
        """begin, then the light trial and the land step that opens the PR."""
        self.begin(*args, **kw)
        self.go(0)
        self.assertEqual(self.steps(), [DUE, PASSED, PENDING])
        self.assertEqual(self.trace(), [])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("pr_open",)])
        self.assertEqual(self.tip(), self.start_base)

    def tip(self, ref="main"):
        return run("git", "--git-dir", self.origin, "rev-parse", ref)

    def remote_branch(self):
        return run("git", "--git-dir", self.origin, "for-each-ref", f"refs/heads/{self.branch}")

    def trace(self):
        return (read_file(self.traced) or "").split()

    def on_pr(self, *checks, **knobs):
        """The PR has these checks, and GitHub knows run 7 for its head."""
        prs = self.prs()
        prs["1"]["checks"] = list(checks)
        self.gh(prs=prs, runs=[{"id": 7, "sha": self.head, "branch": self.branch, "event": "pull_request"}], **knobs)

    def go(self, seconds=60):
        """Advance and drive until the loop waits, is parked or distills."""
        if seconds:
            self.advance(seconds)
        self.tick()
        for _ in range(20):
            open_ = self.sql("SELECT seq, role FROM loop_units WHERE loop=1 AND outcome IS NULL")
            if not open_ or open_[0][1] in ("distill", "green"):
                return
            self.wait_rc(1, open_[0][0])
            self.tick()
        self.fail("the loop did not settle")

    def outs(self, role="land"):
        return [json.loads(read_file(os.path.join(self.udir(1, seq), "out.json"))) for (seq,) in
                self.sql("SELECT seq FROM loop_units WHERE role=? AND outcome='ok' ORDER BY seq", role)]

    def assert_merged(self, base, detail="PR #1 merged"):
        self.assertEqual(self.steps()[-1], MERGED)
        self.assertEqual(self.outs()[-1]["detail"], detail)
        self.assertEqual(self.parents(), [base, self.head])
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))

    def assert_full_probe(self, base):
        self.assertEqual(list(self.probe()), TODAY)
        self.assertEqual((self.probe()["head"], self.probe()["base"]), (self.head, base))

    def db(self):
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        return c

    def test_a_the_checks_prove_the_merge(self):
        self.pushed(checks=[check()])
        self.on_pr(check("pending"))
        probe = self.probe()
        self.assertEqual(list(probe), [*TODAY, "ci"])
        self.assertEqual((probe["head"], probe["base"], probe["ci"]), (self.head, self.start_base, True))
        self.assertTrue(self.events("merge-probe")[0].endswith("passed" + LIGHT))
        self.assertEqual(self.tip(self.branch), self.head)
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.go()
        self.assertEqual(self.steps()[3:], [PENDING])
        self.on_pr(check())
        self.go()
        self.assertEqual(self.steps(), [DUE, PASSED, PENDING, PENDING, MERGED])
        self.assertEqual((self.trace(), self.suites()), ([], []))
        self.assert_merged(self.start_base, "PR #1 merged" + BY_CI)

    def test_b_a_proof_runs_once_and_holds_for_the_merge(self):
        self.begin()
        command = "test -f src/land.txt"
        self.cover(command)
        key = proof.key("S-1", command)
        self.sql("INSERT INTO checks VALUES('j', 1, 'proof-green', ?, 1, ?, '2026-01-01 00:00')", key, self.head)
        self.go(0)
        self.assertEqual(self.proof_runs(), [command])
        [(_, ok, tree)] = self.rows("proof-trial")
        self.on_pr(check())
        self.go()
        self.assert_merged(self.start_base, "PR #1 merged" + BY_CI)
        self.assertEqual((ok, tree), (1, self.tip("main^{tree}")))
        self.assertEqual(self.proof_runs(), [command])
        self.assertNotIn("suite", self.trace())
        self.assertEqual(self.rows("proof-merged"), [(key, 1, self.tip())])

    def test_b_a_proof_broken_by_the_base_pushes_nothing(self):
        self.begin("src/land.txt", "l\n", "loop.max_syncs=0")
        self.cover("test ! -e broken.txt")
        self.push_other("broken.txt", "b\n")
        self.go(0)
        self.assertEqual(self.steps(), [DUE, ("trial", "land-suite-red")])
        self.assertNotIn("suite", self.trace())
        self.assertEqual((self.prs(), self.remote_branch()), ({}, ""))
        self.assertEqual(self.sql("SELECT merge_probe FROM loops"), [(None,)])

    def assert_one_full_trial(self, base):
        self.assertEqual(self.trace(), ["setup", "suite"])
        self.assertEqual(self.suites(), ["trial"])
        self.assertEqual(self.steps().count(PASSED), 2)
        self.assert_full_probe(base)
        self.assert_merged(base)

    def test_c_the_base_moves_before_the_checks_are_green(self):
        self.pushed()
        base = self.push_other("other.txt", "o\n")
        self.go()
        self.assertEqual(self.steps()[3:], [DUE, PASSED, PENDING])
        self.on_pr(check())
        self.go()
        self.assert_one_full_trial(base)

    def test_c_the_base_moves_after_the_checks_are_green(self):
        self.pushed()
        self.on_pr(check())
        base = self.push_other("other.txt", "o\n")
        self.go()
        self.assertEqual(self.steps()[3:], [DUE, PASSED, MERGED])
        self.assert_one_full_trial(base)

    def test_c_the_base_moves_while_the_checks_are_read(self):
        self.pushed()
        self.on_pr(check(), push_base_on_checks=True)
        self.go()
        base = self.tip()
        self.assertNotEqual(base, self.start_base)
        self.assertEqual(self.steps()[3:], [PENDING])
        self.assertIn("base moved since the trial", self.outs()[-1]["detail"])
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.go()
        self.assertEqual(self.steps()[4:], [DUE, PASSED, MERGED])
        self.assert_one_full_trial(base)

    def test_d_a_skipped_check_proves_nothing(self):
        self.pushed()
        self.on_pr(check("skipping"))
        self.go()
        self.assertEqual(self.steps()[3:], [DUE, PASSED, MERGED])
        self.assertEqual(self.outs()[-2]["detail"], f"{UNPROVEN}CI did not pass (skipping)")
        self.assert_one_full_trial(self.start_base)

    AT = {"pr": 4, "head": "a" * 40, "branch": "ork/j/T1", "state": "pr_open"}

    def unproven(self, checks, runs, expect="CI"):
        """landing._ci_unproven with gh giving these answers: a list of runs is filtered as GitHub does, any other
        value is what gh returns; the result and the calls."""
        calls = []

        def gh(*a, **k):
            calls.append((a, k))
            answer = checks if a[:2] == ("pr", "checks") else runs
            if not isinstance(answer, list):
                return answer
            if a[:2] == ("run", "list"):
                want = {key: a[a.index(name) + 1] for key, name in
                        (("sha", "--commit"), ("branch", "--branch"), ("event", "--event"))}
                answer = [{"databaseId": r["id"]} for r in runs if all(r[key] == v for key, v in want.items())]
            return 0, json.dumps(answer)
        with mock.patch.dict(landing.ORK, {"gh": gh}):
            got = landing._ci_unproven({"cfg": {"loop.ci.expect": expect}}, {"repo": "/r", "landing": "pr"}, self.AT)
        return got, calls

    def test_d_what_proves_the_merge(self):
        good = {"id": 7, "sha": self.AT["head"], "branch": self.AT["branch"], "event": "pull_request"}
        got, calls = self.unproven([check()], [good])
        self.assertIsNone(got)
        self.assertEqual(calls, [
            (("pr", "checks", "4", "--json", "name,bucket,link"), {"repo": "/r", "check": False}),
            (("run", "list", "--commit", self.AT["head"], "--branch", self.AT["branch"], "--event", "pull_request",
              "--limit", "100", "--json", "databaseId"), {"repo": "/r", "check": False})])
        cases = {"event": ([check()], [{**good, "event": "push"}]), "head": ([check()], [{**good, "sha": "b" * 40}]),
                 "branch": ([check()], [{**good, "branch": "other"}]), "no run": ([check()], []),
                 "no link": ([check(run_id=None)], [good]), "other run": ([check(run_id=77)], [good]),
                 "one of two": ([check(), check(run_id=8)], [good]),
                 "one of two skipped": ([check(), check("skipping")], [good]),
                 "missing": ([check(name="lint")], [good])}
        for name, (checks, runs) in cases.items():
            with self.subTest(name):
                (reason, read), _ = self.unproven(checks, runs)
                self.assertTrue(reason)
                self.assertIs(read, True)
        for expect in ("unset", "", " ; "):
            with self.subTest(expect=expect):
                self.assertIs(self.unproven([check()], [good], expect)[0][1], True)
        for bad in ((1, "HTTP 502"), (1, json.dumps([check()])), (0, "no list"), (0, "{}"), (0, "")):
            for checks, runs in ((bad, [good]), ([check()], bad)):
                with self.subTest(checks=checks, runs=runs):
                    (reason, read), _ = self.unproven(checks, runs)
                    self.assertIn("GitHub did not answer", reason)
                    self.assertIs(read, False)

    def test_d_generated_lists_of_checks_and_runs(self):
        rng = random.Random(1)
        proven = 0
        for _ in range(3000):
            checks = [check(rng.choice(("pass",) * 5 + ("skipping", "fail", "pending", "cancel")),
                            rng.choice(("A", "B", "C")), rng.choice((7, 7, 8, 8, 9, None)))
                      for _ in range(rng.randrange(6))]
            runs = [{"id": i, "sha": rng.choice((self.AT["head"],) * 5 + ("b" * 40,)),
                     "branch": rng.choice((self.AT["branch"],) * 5 + ("other",)),
                     "event": rng.choice(("pull_request",) * 5 + ("push",))} for i in (7, 8)]
            names = rng.sample(("A", "B"), rng.randrange(3))
            ids = [str(r["id"]) for r in runs if (r["sha"], r["branch"], r["event"]) ==
                   (self.AT["head"], self.AT["branch"], "pull_request")]
            holds = bool(names) and all(
                any(x["name"] == n for x in checks) and all(
                    x["bucket"] == "pass" and any(f"/runs/{i}/" in x.get("link", "") for i in ids)
                    for x in checks if x["name"] == n) for n in names)
            got, _ = self.unproven(checks, runs, ";".join(names))
            with self.subTest(checks=checks, runs=runs, names=names):
                self.assertEqual(got is None, holds)
            proven += holds
        self.assertGreater(proven, 20)

    def suite_first(self):
        """The first trial runs the suite, and the loop merges as with always."""
        self.go(0)
        self.assertEqual(self.steps(), [DUE, PASSED, MERGED])
        self.assertEqual((self.trace(), self.suites()), (["setup", "suite"], ["trial"]))
        self.assertNotIn("without the suite", self.events("merge-probe")[0])
        self.assert_full_probe(self.start_base)
        self.assert_merged(self.start_base)

    def workflow_on_base(self):
        os.makedirs(os.path.join(self.repo, ".github"))
        with open(os.path.join(self.repo, ".github", "ci.yml"), "w") as f:
            f.write("on: pull_request\n")
        for a in (("add", "-A"), ("commit", "-qm", "ci"), ("push", "-q", "origin", "main")):
            run("git", "-C", self.repo, *a)

    def test_e_a_change_of_a_workflow(self):
        self.workflow_on_base()
        self.begin(".github/ci.yml", "on: push\n", checks=[check()])
        self.suite_first()

    def test_e_a_workflow_moved_away(self):
        self.workflow_on_base()
        self.begin(checks=[check()])
        for a in (("mv", ".github/ci.yml", "src/ci.yml"), ("commit", "-qm", "move")):
            subprocess.run(["git", "-C", self.wt, *a], env=self.env, check=True)
        self.head = run("git", "-C", self.wt, "rev-parse", "HEAD")
        self.sql("UPDATE attempts SET head=?", self.head)
        self.sql("UPDATE loops SET verified_head=?", self.head)
        self.suite_first()

    def test_e_a_run_of_the_head_before_the_push(self):
        self.begin(checks=[check()])
        self.gh(runs=[{"id": 3, "sha": self.head, "branch": "other", "event": "push"}])
        self.suite_first()

    def test_e_the_head_is_on_the_branch(self):
        self.begin(checks=[check()])
        run("git", "-C", self.wt, "push", "-q", "origin", f"HEAD:refs/heads/{self.branch}")
        self.suite_first()

    def test_e_gh_does_not_answer(self):
        self.begin(checks=[check()])
        self.gh(refuse_runs="HTTP 500")
        self.suite_first()

    def test_e_no_expected_check(self):
        self.begin(expect=None, checks=[check()])
        self.suite_first()

    def test_e_the_setting_always(self):
        self.begin(mode="always", checks=[check()])
        self.suite_first()

    def test_e_each_condition_of_ci_can_prove(self):
        git = lambda *a: run("git", "-C", self.repo, *a)
        base = git("rev-parse", "HEAD")
        git("checkout", "-q", "-b", "work")
        git("commit", "-q", "--allow-empty", "-m", "work")
        head = git("rev-parse", "HEAD")
        calls = []

        def can(answer=(0, "[]"), base=base, cfg=None, job=None, at=None):
            def gh(*a, **k):
                calls.append(a)
                return answer
            with mock.patch.dict(landing.ORK, {"gh": gh}):
                return landing._ci_can_prove(
                    {"cfg": {"loop.trial_suite": "moved", "loop.ci.expect": "CI", **(cfg or {})}},
                    {"repo": self.repo, "landing": "pr", **(job or {})},
                    {"state": "approved", "head": head, "branch": "work", "pr": None, **(at or {})}, base)
        self.assertIs(can(), True)
        self.assertEqual(calls, [("run", "list", "--commit", head, "--limit", "1", "--json", "databaseId")])
        broken = [{"cfg": {"loop.trial_suite": "always"}}, {"cfg": {"loop.ci.expect": "unset"}},
                  {"cfg": {"loop.ci.expect": ";"}}, {"job": {"landing": "gitea"}}, {"job": {"landing": "local"}},
                  {"at": {"state": "pr_open"}}]
        broken += [{"answer": a} for a in ((0, '[{"databaseId": 3}]'), (1, "[]"), (1, "HTTP 500"), (0, ""),
                                           (0, "{}"), (0, "null"), (0, "no list"))]
        for kw in broken:
            with self.subTest(kw):
                self.assertIs(can(**kw), False)
        with self.subTest("a failed git call"):
            with self.assertRaises((core.Failed, subprocess.CalledProcessError)):
                can(base="0" * 39 + "1")
            git("remote", "set-url", "origin", os.path.join(self.d, "nowhere"))
            with self.assertRaises((core.Failed, subprocess.CalledProcessError)):
                can()
            git("remote", "set-url", "origin", self.origin)
        git("push", "-q", "origin", "work")
        self.assertIs(can(), False)
        self.assertIs(can(at={"branch": "wor"}), True)
        os.makedirs(os.path.join(self.repo, ".github"))
        with open(os.path.join(self.repo, ".github", "x"), "w") as f:
            f.write("x\n")
        git("add", "-A")
        git("commit", "-qm", "ci")
        head = git("rev-parse", "HEAD")
        self.assertIs(can(), False)

    def test_f_the_names_are_taken_away_while_the_pr_is_open(self):
        self.pushed()
        self.on_pr(check())
        self.ork("loop", "resume", "L1", "--set", "loop.ci.expect=unset")
        self.go()
        self.assertEqual(self.steps()[3:], [DUE, PASSED, MERGED])
        self.assertEqual(self.outs()[-2]["detail"], f"{UNPROVEN}loop.ci.expect names no check")
        self.assert_one_full_trial(self.start_base)

    def test_g_gh_does_not_answer_before_the_merge(self):
        self.pushed()
        self.on_pr(check(), refuse_runs="HTTP 500")
        self.go()
        self.assertEqual(self.steps()[3:], [PENDING])
        self.assertIn("GitHub did not answer", self.outs()[-1]["detail"])
        self.assertEqual(self.tip(), self.start_base)
        self.gh(refuse_runs=None)
        self.go()
        self.assertEqual(self.steps()[4:], [MERGED])
        self.assertEqual(self.trace(), [])
        self.assert_merged(self.start_base, "PR #1 merged" + BY_CI)

    def test_h_a_conflict_pushes_nothing(self):
        self.begin("a.txt", "mine\n", "loop.max_syncs=0")
        self.push_other("a.txt", "theirs\n")
        self.go(0)
        self.assertEqual(self.steps(), [DUE, ("trial", "land-conflict")])
        self.assertEqual((self.prs(), self.remote_branch(), self.trace()), ({}, "", []))

    def test_h_a_red_check_does_not_merge(self):
        self.pushed()
        self.on_pr(check("fail"))
        for _ in range(2):
            self.go()
            self.assertEqual(self.tip(), self.start_base)
            self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.assertTrue(self.outs()[2]["detail"].startswith("ci-rerun: "))
        self.assertEqual(self.trace(), [])

    def test_i_another_value_is_refused(self):
        for args in (("config-set", "loop.trial_suite", "often"),
                     ("plan-set", "j", "--loop", "loop.trial_suite=often")):
            self.assertIn("loop.trial_suite must be", self.ork(*args, code=2))
            now = json.loads(self.ork("loop", "config", "j", "1", "--json"))["loop.trial_suite"]
            self.assertEqual(now, {"value": "always", "level": "default"})
        for value in ("moved", "always"):
            self.ork("plan-set", "j", "--loop", f"loop.trial_suite={value}")
            now = json.loads(self.ork("loop", "config", "j", "1", "--json"))["loop.trial_suite"]
            self.assertEqual(now, {"value": value, "level": "J"})

    def test_j_the_landing_becomes_local_before_the_push(self):
        self.begin()
        self.drive(3)
        self.wait_rc(1, 3)
        self.ork("plan-set", "j", "--landing", "local")
        self.go(0)
        self.assertEqual(self.steps(), [DUE, PASSED, DUE, PASSED, MERGED])
        self.assertEqual((self.trace(), self.suites()), (["setup", "suite"], ["trial"]))
        self.assert_full_probe(self.start_base)
        self.assertEqual(self.prs(), {})
        self.assertEqual(self.sql("SELECT state, pr FROM attempts"), [("merged", None)])

    def stored_light_probe(self):
        self.begin()
        c = self.db()
        loop = c.execute("SELECT * FROM loops").fetchone()
        cfg = landing.units.loop_cfg(c, loop)
        self.sql("UPDATE loops SET merge_probe=?", landing._probe(self.head, self.start_base, None, cfg, ci=True))
        return c, {"loop": dict(loop), "cfg": cfg}

    def test_j_a_light_probe_counts_only_for_pull_requests(self):
        c, ctx = self.stored_light_probe()
        moved = lambda how, base: landing._moved(c, ctx, {"landing": how}, self.head, None, base)
        self.assertIsNone(moved("pr", self.start_base))
        self.assertIn("base moved", moved("pr", "1" * 40))
        for how in ("local", "gitea"):
            self.assertIsInstance(moved(how, self.start_base), str)

    def test_c_the_base_is_read_last(self):
        c, ctx = self.stored_light_probe()
        at = {**self.AT, "head": self.head, "id": self.aid}
        for moves in (False, True):
            calls, base = [], [self.start_base]

            def gh(*a, **k):
                calls.append(a[:2])
                if a[:2] == ("pr", "checks"):
                    return 0, json.dumps([check()])
                if moves:
                    base[0] = "1" * 40
                return 0, '[{"databaseId": 7}]'

            def fresh_base(job):
                calls.append("base")
                return base[0]

            def pr_merge(*a, before_merge, **k):
                if before_merge():
                    return "waiting", []
                calls.append("merge")
                return "merged", []
            with self.subTest(moves=moves), mock.patch.object(core, "STATE", self.state_dir), \
                    mock.patch.object(landing, "_merged", lambda c, loop, at, how: {"event": "merged", "detail": how}), \
                    mock.patch.dict(landing.ORK, {"gh": gh, "fresh_base": fresh_base, "pr_merge": pr_merge}):
                got = landing._github(c, ctx, {"repo": self.repo, "landing": "pr", "id": "j"}, at, {})
                self.assertEqual(calls, [("pr", "checks"), ("run", "list"), "base"] + ([] if moves else ["merge"]))
                self.assertEqual(got["event"], "merge-pending" if moves else "merged")


if __name__ == "__main__":
    unittest.main()
