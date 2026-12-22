#!/usr/bin/env python3
"""Tests for the SUITE and SETUP a loop keeps (#368): every step runs the values the job had when the loop was created,
until `ork loop resume <L> --take-job-suite` gives the loop the job's new ones.
Run: python3 -I tests/test_loop_suite.py -v"""
import itertools, json, os, re, shlex, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_loop_flow, test_loop_land, test_loop_queue, test_loop_tdd
from test_loop import result
from test_loop_flow import MET, review
from test_loop_proofrun import ONE, Proofs
from test_loop_steps import SCRIPTS

sys.path.insert(0, SCRIPTS)
from orkloop import units
from orkloop.config import LOOP_KEYS
from orkloop.prompt import schema_errors

OLD, NEW, LATER = [(f"echo {word}-suite", f"echo {word}-setup") for word in ("old", "new", "later")]
RUN = re.compile(r"echo (\w+-(?:suite|setup))\b")
TAKE = ("loop", "resume", "L1", "--take-job-suite")
TAKEN = "L1 has the job's SUITE and SETUP\n"
STORED = "the job's SUITE and SETUP stored: the loop had none"
SUITE_TEXT = "SUITE 'echo old-suite' -> 'echo new-suite'"
SETUP_TEXT = "SETUP 'echo old-setup' -> 'echo new-setup'"
BOTH_TEXT = f"{SUITE_TEXT}; {SETUP_TEXT}"
DISTILLED = {"status": "done", "lessons": [], "reviewer_patterns": []}


class Values(Proofs):
    """What the classes share: the job's SUITE and SETUP, the loop's, and the ones that the steps ran."""

    def job(self, suite, setup):
        self.ork("plan-set", "j", "--suite", suite, "--setup", setup)

    def runs(self):
        """The words of the SUITE and SETUP commands that the steps ran, in order."""
        found = [RUN.search(b["command"][-1]) for b in self.calls("bwrap")]
        return [m.group(1) for m in found if m]

    def config(self):
        return json.loads(self.sql("SELECT config FROM loops WHERE id=1")[0][0])

    def values(self):
        """(SUITE, its level, SETUP, its level) of L1."""
        config = self.config()
        return tuple(config[key][part] for key in ("job.suite", "job.setup") for part in ("value", "level"))

    def drop_values(self):
        """L1 as an older ork made it: no SUITE and SETUP in its config."""
        config = self.config()
        del config["job.suite"], config["job.setup"]
        self.sql("UPDATE loops SET config=? WHERE id=1", json.dumps(config))

    def changes(self, kind="loop-config"):
        return [d for (d,) in self.sql("SELECT detail FROM events WHERE ref='L1' AND kind=? ORDER BY rowid", kind)]

    def lines(self):
        """The two lines after the dossier line of `ork loop show L1`."""
        out = self.ork("loop", "show", "L1").splitlines()
        [at] = [i for i, line in enumerate(out) if line.startswith("  dossier ")]
        return out[at + 1:at + 3]

    def hint(self, value):
        return f"  (the job has {value!r}: ork loop resume L1 --take-job-suite)"

    def create(self, created=OLD, changed=None, plan=()):
        """L1 created while the job has these values and driven through its start step; changed: the job's values
        from before the start step ran."""
        self.job(*OLD)
        self.preflight()
        self.job(*created)
        for kv in plan:
            self.ork("plan-set", "j", "--loop", kv)
        self.start(1, "start")
        if changed:
            self.job(*changed)
        self.tick()
        self.wait_rc(1, 1)
        self.collect()

    def rest(self, *greens):
        """The rounds of a loop that goes to done."""
        self.scenario("green", list(greens))
        self.scenario("review", [review("pass")])
        self.scenario("acceptance", [{"out": result(MET)}])
        self.scenario("distill", [{"out": result(DISTILLED)}])


class Issue368Loop(Values, test_loop_flow.Flow):
    ONCE = ["setup", "suite", "setup"]

    def words(self, name, times=2):
        return [f"{name}-{kind}" for kind in self.ONCE * times]

    def finish(self):
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))

    def test_a_a_changed_job_reaches_no_step(self):
        self.create()
        self.assertEqual(self.values(), ("echo old-suite", "J", "echo old-setup", "J"))
        self.cover(ONE)
        self.job(*NEW)
        self.rest(test_loop_flow.green(1))
        self.finish()
        self.assertEqual(self.runs(), self.words("old"))
        self.assertEqual(self.changes(), [])
        self.assertEqual(self.lines(), ["  suite 'echo old-suite'", "  setup 'echo old-setup'"])

    def test_b_a_running_loop_takes_the_new_values(self):
        self.create()
        self.cover(ONE)
        self.assertEqual(self.lines(), ["  suite 'echo old-suite'", "  setup 'echo old-setup'"])
        self.job(*NEW)
        self.assertEqual(self.lines(), ["  suite 'echo old-suite'" + self.hint(NEW[0]),
                                        "  setup 'echo old-setup'" + self.hint(NEW[1])])
        self.assertEqual(self.ork(*TAKE), TAKEN)
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))
        self.assertEqual(self.values(), ("echo new-suite", "resume", "echo new-setup", "resume"))
        self.assertEqual(self.changes(), [BOTH_TEXT])
        self.assertEqual(self.lines(), ["  suite 'echo new-suite'", "  setup 'echo new-setup'"])
        before = self.config()
        self.assertEqual(self.ork(*TAKE), TAKEN)
        self.assertEqual((self.config(), self.changes()), (before, [BOTH_TEXT]))
        self.rest(test_loop_flow.green(1))
        self.finish()
        self.assertEqual(self.runs(), self.words("new"))

    def test_c_a_parked_loop_takes_a_repaired_suite(self):
        broken = "echo broken-suite; exit 3"
        self.create((broken, OLD[1]), plan=("loop.max_rounds=1",))
        self.cover(ONE)
        self.rest(test_loop_flow.green(1))
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("verify", "parked", "max-rounds"))
        self.job(NEW[0], OLD[1])
        self.ork("loop", "resume", "L1", "--phase", "verify")
        self.drive()
        self.assertEqual(self.loop_row()[1:3], ("parked", "max-rounds"))
        self.assertEqual(self.runs(), ["old-setup", "broken-suite"] * 2)
        self.assertEqual(self.ork("loop", "resume", "L1", "--phase", "verify", "--take-job-suite", "--add-rounds", "2"),
                         TAKEN + "L1 resumed\n")
        text = f"SUITE {broken!r} -> 'echo new-suite'"
        self.assertTrue(self.changes("resumed")[-1].startswith(f"in verify; {text}; loop.max_rounds 2 -> 4"),
                        self.changes("resumed"))
        self.assertEqual(self.changes(), [])
        self.finish()
        self.assertEqual(self.runs()[4:], ["old-setup", "new-suite", "old-setup"] * 2)

    def test_d_a_loop_without_values_stores_them_at_its_next_step(self):
        self.create()
        self.cover(ONE)
        self.drop_values()
        self.job(*NEW)
        self.assertEqual(self.lines(), ["  suite not stored, read from the job", "  setup not stored, read from the job"])
        self.rest(test_loop_flow.green(1))
        self.drive(4)
        self.assertEqual(self.roles()[1:3], ["contract", "collect"])
        self.assertEqual(self.values()[::2], NEW)
        self.assertEqual(self.changes(), [STORED])
        self.job(*LATER)
        self.finish()
        self.assertEqual(self.runs(), self.words("new"))
        self.assertEqual(self.changes(), [STORED])

    def test_a_paused_loop_takes_them_and_runs_again(self):
        self.create()
        self.ork("loop", "pause", "L1")
        self.job(*NEW)
        self.assertEqual(self.ork(*TAKE), TAKEN + "L1 resumed\n")
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))
        self.assertEqual(self.values(), ("echo new-suite", "resume", "echo new-setup", "resume"))
        self.assertEqual((self.changes("resumed"), self.changes()), ([f"in contract; {BOTH_TEXT}"], []))

    def test_together_with_a_time_limit(self):
        self.create()
        self.job(NEW[0], OLD[1])
        self.assertEqual(self.ork(*TAKE, "--set", "loop.step_timeout_min=90"),
                         "L1 loop.step_timeout_min = 90\n" + TAKEN)
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))
        self.assertEqual(self.values()[::2], (NEW[0], OLD[1]))
        self.assertEqual(self.config()["loop.step_timeout_min"], {"value": "90", "level": "resume"})
        self.assertEqual(self.changes(), [f"loop.step_timeout_min 60 -> 90; {SUITE_TEXT}"])

    def test_job_values(self):
        for suite, setup in itertools.product((None, "", "true", " a  b "), repeat=2):
            self.assertEqual(units.job_values({"suite": suite, "setup": setup}),
                             {"job.suite": {"value": suite or "", "level": "J"},
                              "job.setup": {"value": setup or "", "level": "J"}})


class Issue368Tdd(Values, test_loop_tdd.Tdd):
    def finish(self, *created, changed):
        self.create(*created, changed=changed, plan=(f"loop.suite_junit_cmd={self.suite}",))
        self.scenario("red", [self.red()])
        self.rest(test_loop_tdd.green())
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))

    def test_e_every_step_keeps_the_setup(self):
        self.finish(changed=(NEW[0], "none"))
        self.assertEqual(self.roles().count("setup"), 2)
        self.assertEqual(self.runs(), ["old-setup"] * 6 + ["old-suite"])

    def test_f_a_later_setup_makes_no_setup_step(self):
        self.finish((OLD[0], ""), changed=(OLD[0], NEW[1]))
        roles = self.roles()
        self.assertEqual(roles.count("setup"), 1)
        self.assertGreater(roles.index("setup"), roles.index("red"))
        [detail] = [d for d in self.changes("unit-end") if " step setup " in d]
        self.assertIn("the job has no SETUP", self.setup_verdict())
        self.assertIn("setup ok pass", detail)
        self.assertEqual(self.runs(), ["old-suite"])
        self.assertEqual(self.lines(), ["  suite 'echo old-suite'", "  setup -"])

    def setup_verdict(self):
        [(path,)] = self.sql("SELECT dir FROM loop_units WHERE role='setup'")
        with open(os.path.join(path, "out.json")) as f:
            return json.load(f)["detail"]


class Issue368Land(Values, test_loop_land.SyncBase):
    TRIAL = test_loop_land.Issue340TrialStep

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.state_dir, "pkgcache", "repo"))
        self.scenario("distill", [{"hang": True}])

    def steps(self):
        return self.TRIAL.steps(self)

    def probe(self):
        return self.sql("SELECT merge_probe FROM loops")[0][0]

    def test_g_a_take_asks_for_a_new_trial(self):
        self.job(*OLD)
        self.gh(checks=self.TRIAL.CI)
        self.approved()
        self.drive()
        first = [self.TRIAL.DUE, self.TRIAL.PASSED, ("land", "merge-pending")]
        self.assertEqual(self.steps(), first)
        self.job(*NEW)
        self.advance(10)
        self.drive()
        self.assertEqual(self.steps(), first + [("land", "merge-pending")])
        self.assertIsNotNone(self.probe())
        self.assertEqual(self.ork(*TAKE), TAKEN)
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertIsNone(self.probe())
        self.TRIAL.pass_checks(self)
        self.advance(20)
        self.drive(9)
        self.assertEqual(self.steps()[4:], [self.TRIAL.DUE, self.TRIAL.PASSED, ("land", "merged")])
        self.assertEqual(self.runs(), ["old-setup", "old-suite", "new-setup", "new-suite"])

    def test_h_a_take_during_a_trial(self):
        go = os.path.join(self.d, "go")
        open(go, "w").close()
        self.job(f"while test ! -e {shlex.quote(go)}; do sleep 0.05; done; {OLD[0]}", OLD[1])
        self.approved()
        os.remove(go)
        self.drive(3)
        self.until(lambda: "old-suite" in self.runs(), "the trial suite started")
        self.job(*NEW)
        self.assertEqual(self.ork(*TAKE), TAKEN)
        self.assertEqual((self.loop_row()[:2], self.roles()[-1]), (("land", "running"), ("trial", None)))
        open(go, "w").close()
        self.wait_rc(1, 3)
        self.assertIsNone(self.probe())
        self.drive(7)
        self.assertEqual(self.steps(), [self.TRIAL.DUE, self.TRIAL.PASSED] * 2 + [("land", "merged")])
        self.assertEqual(self.runs(), ["old-setup", "old-suite", "new-setup", "new-suite"])


class Issue368Queue(Values, test_loop_queue.EntryGate, test_loop_queue.Queue):
    def setUp(self):
        super().setUp()
        self.job(*OLD)
        self.brief(2)

    def snapshot(self):
        return (self.sql("SELECT * FROM loops"), self.sql("SELECT * FROM loop_queue"),
                self.sql("SELECT kind, detail FROM events ORDER BY rowid"))

    def refuse(self, *args, code=3):
        """The command changes nothing; returns what it printed."""
        before = self.snapshot()
        out = self.ork("loop", *args, code=code)
        self.assertEqual(self.snapshot(), before, args)
        self.assertNotIn("Traceback", out)
        return out

    def refuse_unseen(self, names):
        self.assertIn("L1 cannot take the job's SUITE and SETUP: the last passing brief-check did not see this "
                      f"{names}; run ork brief-check j 2\n", self.refuse(*TAKE[1:]))

    def test_i_the_brief_check_must_have_seen_the_values(self):
        self.assertEqual(self.enqueue(2, "--prio", "3"), 1)
        self.job(NEW[0], OLD[1])
        self.refuse_unseen("SUITE")
        self.job(OLD[0], NEW[1])
        self.refuse_unseen("SETUP")
        self.job(*NEW)
        self.refuse_unseen("SUITE and SETUP")
        self.ork("brief-check", "j", "2")
        queue = self.sql("SELECT * FROM loop_queue")
        self.assertEqual(self.ork(*TAKE), TAKEN)
        self.assertEqual(self.loop_row()[:2], ("start", "queued"))
        self.assertEqual(self.sql("SELECT * FROM loop_queue"), queue)
        self.assertEqual(self.sql("SELECT job, n, prio FROM loop_queue"), [("j", 2, 3)])
        self.assertEqual(self.values(), ("echo new-suite", "resume", "echo new-setup", "resume"))
        self.assertEqual(self.changes(), [BOTH_TEXT])

    def test_i_without_a_seen_row_both_are_named(self):
        self.enqueue(2)
        self.job(NEW[0], OLD[1])
        self.sql("DELETE FROM checks WHERE kind='brief-seen'")
        self.refuse_unseen("SUITE and SETUP")

    def test_i_only_suite_and_setup_are_compared(self):
        self.enqueue(2)
        self.job(*NEW)
        self.ork("brief-check", "j", "2")
        self.ork("plan-set", "j", "--loop", "loop.tdd=off")
        before = self.config()
        self.ork(*TAKE)
        after = self.config()
        self.assertEqual({k: v for k, v in after.items() if before[k] != v}, units.job_values(
            {"suite": NEW[0], "setup": NEW[1]}, "resume"))

    def test_i_a_loop_without_values_only_stores_them(self):
        self.enqueue(2)
        self.job(*NEW)
        self.drop_values()
        self.assertEqual(self.ork(*TAKE), TAKEN)
        self.assertEqual(self.values()[::2], NEW)
        self.assertEqual(self.changes(), [STORED])

    def test_j_refused_combinations(self):
        self.enqueue(2)
        self.refuse("resume", "L1")
        for args in (("--phase", "start"), ("--set", "loop.step_timeout_min=90"), ("--add-rounds", "1")):
            self.refuse(*TAKE[1:], *args)
        self.sql("UPDATE loops SET state='running' WHERE id=1")
        for args in (("--phase", "start"), ("--add-rounds", "1")):
            self.refuse(*TAKE[1:], *args)
        self.refuse("resume", "L1", "--set", "job.suite=true", code=2)
        self.refuse("enqueue", "j", "1", "--set", "job.suite=true", code=2)
        self.assertEqual([key for key in units.JOB_KEYS if key in LOOP_KEYS], [])
        self.ork("loop", "cancel", "L1")
        self.refuse(*TAKE[1:])
        self.job(*NEW)
        self.assertEqual(self.lines(), ["  suite 'echo old-suite'", "  setup 'echo old-setup'"])

    def test_a_new_loop_stores_the_values(self):
        self.enqueue(1)
        self.job("", "")
        self.assertEqual(self.ork("loop", "start", "j", "3").strip(), "L2")
        for lid, suite, setup in ((1, *OLD), (2, "", "")):
            shown = self.show(lid)
            self.assertEqual({key: shown["config"][key] for key in units.JOB_KEYS},
                             units.job_values({"suite": suite, "setup": setup}))
            self.assertEqual(schema_errors(test_loop_queue.schema("cli-loop-show.json"), shown), [])


if __name__ == "__main__":
    unittest.main()
