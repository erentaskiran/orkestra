#!/usr/bin/env python3
"""Tests for the promise proofs in the loop (#366): the verify step wants each proof seen failing at the attempt's base
before any suite and runs it alone at the head after every other check, the trial step runs the proofs on the merge
commit, and a covered task that a loop landed is `built`. Run: python3 -I tests/test_loop_proofrun.py -v"""
import contextlib, json, os, shlex, sqlite3, sys, unittest
from unittest import mock
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_loop_flow, test_loop_land
from test_loop import read_file, result
from test_loop_steps import JUNIT, SCRIPTS

sys.path.insert(0, SCRIPTS)
import ork
from orkloop import core, flow, proof, runner

ACCEPT, SUITE = "test -d src && echo accept-ran", "test -d src && echo suite-ran"
ONE, TWO = "echo wants-one; grep -q 'x = 1' src/x.py", "echo wants-two; grep -q 'x = 2' src/x.py"
SKIPPED = "printf 'Ran 2 tests in 0.1s\\n\\nOK (skipped=2)\\n' >&2"
NO_TEST = "printf 'Ran 0 tests in 0.0s\\n\\nNO TESTS RAN\\n' >&2"
OTHER = "0" * 40
NEVER = "was never seen failing: run ork brief-check j 1"


class Proofs:
    """What both classes share: the covers of j T1 and what the proofs did."""

    def cover(self, *commands, red="base"):
        """j T1 covers S-1, S-2... with these proofs, each seen failing at red (None: no proof-red row)."""
        self.base = self.sql("SELECT base_sha FROM attempts")[0][0]
        self.sql("INSERT INTO specs(id, repo, title) VALUES('S', ?, 'spec')", os.path.realpath(self.repo))
        for n, command in enumerate(commands, 1):
            self.sql("INSERT INTO promises(id, spec, n, text, state) VALUES(?, 'S', ?, 'p', 'active')", f"S-{n}", n)
            self.sql("INSERT INTO task_promises(job, n, promise, proof) VALUES('j', 1, ?, ?)", f"S-{n}", command)
            if red:
                self.sql("INSERT INTO checks VALUES('j', 1, 'proof-red', ?, 1, ?, '2026-01-01 00:00')",
                         proof.key(f"S-{n}", command), self.base if red == "base" else red)

    def rows(self, kind):
        """(key, ok, sha) of the checks rows of this kind, without the ones cover made for another sha."""
        return self.sql("SELECT key, ok, detail FROM checks WHERE job='j' AND n=1 AND kind=? AND detail<>?"
                        " ORDER BY rowid", kind, OTHER)

    def proof_runs(self):
        """The commands that ran without network in trial/L1p, in order."""
        trial = os.path.join(self.state_dir, "trial", "L1p")
        return [b["command"][-1] for b in self.calls("bwrap")
                if ["--ro-bind", trial, trial] in b["options"] and ["--unshare-net"] in b["options"]]

    def commands(self):
        """Every command the steps ran in a trial worktree, in order."""
        trials = os.path.join(self.state_dir, "trial") + os.sep
        return [b["command"][-1] for b in self.calls("bwrap") if (b["chdir"] or "").startswith(trials)]

    def errors(self, role):
        return [e for (e,) in self.sql("SELECT error FROM loop_units WHERE role=? ORDER BY seq", role)]

    def counted_setup(self):
        """A job SETUP that fails on every second run after count_from_here."""
        self.counter = os.path.join(self.d, "setups")
        name = shlex.quote(self.counter)
        self.ork("plan-set", "j", "--setup", f"echo x >> {name}; test $(( $(wc -l < {name}) % 2 )) = 1")

    def count_from_here(self):
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.counter)


class Issue366Verify(Proofs, test_loop_flow.Flow):
    def begin(self, *commands, red="base", plan=(), greens=(1,), accept=ACCEPT, suite=SUITE):
        self.started(*plan)
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", accept)
        self.sql("UPDATE jobs SET suite=? WHERE id='j'", suite)
        self.take_suite()
        self.scenario("green", [test_loop_flow.green(i) for i in greens] + [{"hang": True}])
        self.scenario("review", [{"hang": True}])
        if commands:
            self.cover(*commands, red=red)

    def detail(self):
        """The unit-end detail of the newest verify step."""
        return self.sql("SELECT detail FROM events WHERE kind='unit-end' AND detail LIKE '% step verify %'"
                        " ORDER BY rowid DESC LIMIT 1")[0][0]

    def verified(self):
        return self.sql("SELECT verified_head FROM loops")[0][0]

    def assert_passed(self, *commands):
        self.assertEqual(self.roles()[-2:], ["verify", "review"])
        self.assertIn("verify ok verify-pass", self.detail())
        self.assertTrue(self.detail().endswith(f"; {len(commands)} proof(s) passed"), self.detail())
        self.assertRegex(self.verified(), "^[0-9a-f]{40}$")
        self.assertEqual(self.rows("proof-green"), [(proof.key(f"S-{n}", command), 1, self.verified())
                                                    for n, command in enumerate(commands, 1)])

    def assert_failed(self, *texts):
        self.assertEqual(self.roles()[-2:], ["verify", "green"])
        self.assertIn("verify ok verify-fail", self.detail())
        self.assertEqual(self.sql("SELECT blocked_rounds, verified_head FROM loops"), [(1, None)])
        self.assertEqual(self.rows("proof-green"), [])
        for text in texts:
            self.assertIn(text, self.rounds()[-1])
            self.assertIn(text, self.prompts("green")[-1])

    def assert_parked(self, text):
        self.assertEqual(self.loop_row()[1:3], ("parked", "failed-twice"))
        self.assertEqual(self.roles().count("green"), 1)
        self.assertEqual(self.sql("SELECT blocked_rounds FROM loops"), [(0,)])
        self.assertEqual(self.rows("proof-green"), [])
        errors = self.errors("verify")
        self.assertEqual(len(errors), 2)
        for error in errors:
            self.assertIn(text, error)

    def test_a_proof_that_holds_passes_without_junit(self):
        self.begin(ONE)
        self.drive(7)
        self.assert_passed(ONE)
        self.assertEqual(self.commands(), [ACCEPT, SUITE, ONE])
        self.assertEqual(self.proof_runs(), [ONE])
        self.assertIn("; ACCEPT and SUITE passed; 1", self.detail())
        self.assertEqual(os.listdir(os.path.join(self.state_dir, "trial")), [])

    def test_a_proof_that_holds_passes_with_junit(self):
        self.begin(ONE, plan=("loop.tdd=off", f"loop.suite_junit_cmd={JUNIT}"))
        self.drive(7)
        self.assert_passed(ONE)
        self.assertEqual(self.proof_runs(), [ONE])
        self.assertEqual(self.commands()[-1], ONE)
        self.assertIn("; 3 test(s) passed; 1", self.detail())

    def test_without_covers_nothing_changes(self):
        self.begin()
        self.drive(7)
        self.assertIn("verify ok verify-pass", self.detail())
        self.assertNotIn("proof", self.detail())
        self.assertEqual(self.commands(), [ACCEPT, SUITE])
        self.assertEqual(self.rows("proof-green"), [])

    def test_a_failed_proof_starts_a_green_round_and_the_next_head_passes(self):
        self.begin(TWO, greens=(1, 2))
        self.drive(7)
        first = self.sql("SELECT head FROM attempts")[0][0]
        self.assert_failed("the proof of S-1 failed at the head (exit 1):", "wants-two")
        self.drive(10)
        self.assert_passed(TWO)
        self.assertNotEqual(self.verified(), first)
        self.assertEqual(self.proof_runs(), [TWO, TWO])

    def test_only_skipped_tests_do_not_pass(self):
        self.begin(SKIPPED)
        self.drive(7)
        self.assert_failed("the proof of S-1 has only skipped tests at the head (exit 0)", "OK (skipped=2)")

    def test_no_test_does_not_pass(self):
        self.begin(NO_TEST)
        self.drive(7)
        self.assert_failed("the proof of S-1 ran no test at the head (exit 0)", "NO TESTS RAN")

    def test_every_proof_runs_after_one_failed(self):
        self.begin(TWO, ONE)
        self.drive(7)
        self.assert_failed("the proof of S-1 failed at the head")
        self.assertNotIn("S-2", self.rounds()[-1])
        self.assertEqual(self.proof_runs(), [TWO, ONE])

    def test_a_proof_never_checked_parks_before_any_suite(self):
        self.begin(ONE, red=None)
        self.drive()
        self.assert_parked(f"the proof of S-1 {NEVER}")
        self.assertEqual(self.commands(), [])
        self.assertEqual(self.rows("proof-red"), [])

    def seen_on_the_new_base(self, command):
        self.begin(command, red=OTHER)
        self.drive(7)
        self.assertEqual(self.rows("proof-red"), [(proof.key("S-1", command), 1, self.base)])
        self.assertEqual(self.commands(), [command, ACCEPT, SUITE, command])
        self.assertEqual(self.proof_runs(), [command, command])
        self.assert_passed(command)

    def test_a_new_base_runs_the_proof_there_first(self):
        self.seen_on_the_new_base(ONE)

    def test_a_timeout_of_the_proof_on_the_base_counts_as_failed(self):
        self.seen_on_the_new_base("test -e src/x.py || exit 124")

    def test_no_test_on_the_base_counts_as_failed(self):
        self.seen_on_the_new_base(f"test -e src/x.py || {NO_TEST}")

    def green_on_the_base(self, command):
        self.begin(command, red=OTHER)
        self.drive()
        self.assert_parked(f"the proof of S-1 was not seen failing on the base {self.base[:12]}, so it proves nothing: "
                           "cancel the loop, then change --covers or start the task again")
        self.assertEqual(self.rows("proof-red"), [(proof.key("S-1", command), 0, self.base)])
        self.assertEqual(self.commands(), [command])

    def test_a_proof_that_passes_on_the_base_parks(self):
        self.green_on_the_base("test -d src")

    def test_a_proof_that_only_skips_on_the_base_parks(self):
        self.green_on_the_base(SKIPPED)

    def no_run_on_the_base(self, command, text):
        self.begin(command, red=OTHER)
        self.drive()
        self.assert_parked(f"the proof of S-1 could not run on the base {self.base[:12]}: {text}")
        self.assertEqual(self.rows("proof-red"), [])
        self.assertEqual(self.commands(), [command, command])

    def test_a_sandbox_that_did_not_start_on_the_base_is_no_result(self):
        self.no_run_on_the_base("echo 'bwrap: no userns' >&2; exit 1", "the sandbox did not start (exit 1): bwrap: no userns")

    def test_a_killed_proof_on_the_base_is_no_result(self):
        self.no_run_on_the_base("exit 137", "it was killed (exit 137)")

    def test_a_setup_failure_on_the_base_is_no_result(self):
        self.begin(ONE, red=OTHER)
        self.sql("UPDATE jobs SET setup='exit 7' WHERE id='j'")
        self.take_suite()
        self.drive()
        self.assert_parked(f"the proof of S-1 could not run on the base {self.base[:12]}: SETUP failed")
        self.assertEqual(self.rows("proof-red"), [])
        self.assertEqual(self.proof_runs(), [])

    def test_a_setup_failure_at_the_head_starts_no_green_round(self):
        self.counted_setup()
        self.begin(ONE)
        self.count_from_here()
        self.drive()
        self.assert_parked("the proof of S-1 could not run at the head: SETUP failed in the trial worktree (exit 1)")
        self.assertEqual(self.proof_runs(), [])
        self.assertEqual(self.commands().count(SUITE), 2)
        self.assertEqual(self.rounds(), [])

    def test_a_killed_proof_at_the_head_starts_no_green_round(self):
        self.begin("exit 137")
        self.drive()
        self.assert_parked("the proof of S-1 could not run at the head: it was killed (exit 137)")

    def test_a_failed_suite_runs_no_proof(self):
        self.begin(ONE, suite="echo suite-broke; exit 3")
        self.drive(7)
        self.assert_failed("SUITE failed (exit 3)")
        self.assertEqual(self.proof_runs(), [])

    def test_a_failed_accept_runs_no_proof(self):
        self.begin(ONE, accept="echo accept-broke; exit 3")
        self.drive(7)
        self.assert_failed("ACCEPT failed (exit 3)")
        self.assertEqual(self.proof_runs(), [])

    def test_a_proof_that_changes_the_environment_is_tampering(self):
        self.begin("mkdir -p .venv && echo x > .venv/y")
        self.drive(7)
        self.assert_failed("changed during the proof of S-1")
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='tampered'")
        self.assertIn("the proof of S-1", detail)

    def test_a_run_without_an_exit_code_is_no_result(self):
        ctx = {"loop": {"id": 1}, "unit": {"dir": self.d}, "k": 0}
        with mock.patch.object(flow, "trial", lambda *a: contextlib.nullcontext(self.d)), \
                mock.patch.object(flow.tdd, "setup_trial", return_value=None), \
                mock.patch.object(flow.tdd, "step_cmd", return_value=(1, None)):
            err, k, rc, out, tampered = flow.run_proof(None, ctx, self.repo, OTHER, ONE)
        self.assertIn("no exit code", err)
        self.assertEqual((k, rc, out.strip(), tampered), (1, None, "", False))

    def test_flow_gets_record_check(self):
        self.assertIn("record_check", flow.BOUND)
        self.assertIs(flow.ORK["record_check"], ork.record_check)


class Issue366Trial(Proofs, test_loop_land.SyncBase):
    FIRST = "test -f src/land.txt"
    SECOND = "echo wants-unbroken; test -f src/land.txt && test ! -e broken.txt"

    def out(self, role):
        """The verdict of the newest step of this role."""
        [(seq,)] = self.sql("SELECT max(seq) FROM loop_units WHERE role=?", role)
        return json.loads(read_file(os.path.join(self.udir(1, seq), "out.json")))

    def printed(self, role, k):
        [(seq,)] = self.sql("SELECT max(seq) FROM loop_units WHERE role=?", role)
        return read_file(os.path.join(self.udir(1, seq), f"c{k}", "out.json"))

    def test_a_proof_broken_by_the_base_parks_like_a_red_suite(self):
        self.ork("plan-set", "j", "--setup", "echo setup-out", "--suite", "echo suite-out")
        self.approved("src/land.txt", "l\n", "loop.max_syncs=0")
        self.cover(self.FIRST, self.SECOND)
        self.push_other("broken.txt", "b\n")
        os.makedirs(os.path.join(self.state_dir, "pkgcache", "repo"), exist_ok=True)
        self.drive()
        self.assertEqual(self.roles()[-2:], [("land", "ok"), ("trial", "ok")])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "red-suite"))
        verdict = self.out("trial")
        self.assertEqual(verdict["event"], "land-suite-red")
        self.assertIn("the proof of S-2 does not pass on the newest base (exit 1):", verdict["detail"])
        self.assertIn("wants-unbroken", verdict["detail"])
        self.assertEqual(self.proof_runs(), [self.FIRST, self.SECOND])
        self.assertEqual(self.prs(), {})
        self.assertEqual(self.printed("trial", 1), "setup-out\n")
        self.assertEqual(self.printed("trial", 2), "suite-out\n")
        self.assertEqual(self.printed("trial", 6), "wants-unbroken\n")
        self.assertEqual(self.sql("SELECT merge_probe FROM loops"), [(None,)])

    def test_a_red_suite_runs_no_proof_in_the_trial(self):
        self.ork("plan-set", "j", "--suite", "test ! -e broken.txt")
        self.approved("src/land.txt", "l\n", "loop.max_syncs=0")
        self.cover(self.FIRST)
        self.push_other("broken.txt", "b\n")
        self.drive()
        self.assertIn("suite fails on the newest base", self.out("trial")["detail"])
        self.assertEqual(self.proof_runs(), [])

    def test_a_proof_that_could_not_run_fails_the_trial_step(self):
        self.counted_setup()
        self.approved()
        self.cover(self.FIRST)
        os.makedirs(os.path.join(self.state_dir, "pkgcache", "repo"), exist_ok=True)
        self.count_from_here()
        self.drive()
        self.assertEqual(self.roles()[-3:], [("land", "ok"), ("trial", "failed"), ("trial", "failed")])
        self.assertEqual(self.loop_row()[:3], ("land", "parked", "failed-twice"))
        for error in self.errors("trial"):
            self.assertIn("the proof of S-1 could not run on the newest base: SETUP failed", error)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("approved",)])
        self.assertEqual(self.prs(), {})

    def test_after_a_sync_the_proof_is_looked_at_on_the_new_base(self):
        head = self.approved()[2]
        self.record(head)
        self.cover(self.FIRST, self.SECOND)
        old = self.base
        base = self.push_other("broken.txt", "b\n")
        self.scenario("green", [{"hang": True}])
        self.drive(6)
        self.assertEqual([r for r, _ in self.roles()], ["start", "land", "trial", "sync", "verify", "green"])
        self.assertEqual(self.sql("SELECT base_sha FROM attempts"), [(base,)])
        keys = [proof.key("S-1", self.FIRST), proof.key("S-2", self.SECOND)]
        self.assertEqual(self.rows("proof-red"), [(k, 1, sha) for sha in (old, base) for k in keys])
        self.assertEqual(self.out("verify")["event"], "verify-fail")
        [(text,)] = self.sql("SELECT text FROM dossier WHERE section='Rounds'")
        self.assertIn("the proof of S-2 failed at the head", text)
        self.assertNotIn("the proof of S-1", text)
        self.assertEqual(self.rows("proof-green"), [])
        self.assertEqual(self.loop_row()[:2], ("green", "running"))

    def test_a_landed_covered_task_is_built(self):
        head = self.approved("src/land.txt", "l\n", "loop.acceptance=off")[2]
        self.record(head)
        self.cover(self.FIRST)
        self.push_other("other.txt", "o\n")
        self.sql("UPDATE attempts SET state='live'")
        self.sql("UPDATE loops SET phase='verify', state='running', verified_head=NULL WHERE id=1")
        self.scenario("review", [{"out": result({"status": "done", "verdict": "pass", "findings": [],
                                                 "gaming_check": [], "coverage": []})}])
        self.scenario("distill", [{"hang": True}])
        self.drive(9)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.rows("proof-green"), [(proof.key("S-1", self.FIRST), 1, head)])
        self.assertEqual(self.proof_runs(), [self.FIRST, self.FIRST])
        self.assertIn("built: j T1", self.ork("spec", "show", "S"))

    def test_trial_leftovers_keep_the_named_trials_of_an_open_unit(self):
        self.approved()
        root = os.path.join(self.state_dir, "trial")
        for name in ("L1", "L1p", "L7p"):
            os.makedirs(os.path.join(root, name))
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started) VALUES(1, 9, 'step', 'verify',"
                 " 'verify', 'ork-L1-u9', ?, '2100-01-01T00:00:00Z')", self.udir(1, 9))
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        with mock.patch.object(core, "STATE", self.state_dir):
            self.assertEqual(runner.trial_leftovers(c), ["L7p"])
            self.assertEqual(sorted(os.listdir(root)), ["L1", "L1p"])
            c.execute("UPDATE loop_units SET outcome='ok' WHERE seq=9")
            self.assertEqual(runner.trial_leftovers(c), ["L1", "L1p"])


if __name__ == "__main__":
    unittest.main()
