#!/usr/bin/env python3
"""Tests for the SUITE and SETUP a loop keeps (#368): every step runs the values the job had when the loop was created,
until `ork loop resume <L> --take-job-suite` gives the loop the job's new ones. That also holds for a loop of an older
ork, for a trial that such an ork passed, and for work by hand on the attempt of a loop that still lives (#415).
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
from orkloop import proof, units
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
        self.job(*NEW)
        self.drop_values()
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
        self.assertIn("the loop has no SETUP", self.setup_verdict())
        self.assertIn("setup ok pass", detail)
        self.assertEqual(self.runs(), ["old-suite"])
        self.assertEqual(self.lines(), ["  suite 'echo old-suite'", "  setup -"])

    def setup_verdict(self):
        [(path,)] = self.sql("SELECT dir FROM loop_units WHERE role='setup'")
        with open(os.path.join(path, "out.json")) as f:
            return json.load(f)["detail"]


class LandValues(Values, test_loop_land.SyncBase):
    """L1 in its land phase, with a job that has a SETUP."""
    TRIAL = test_loop_land.Issue340TrialStep

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.state_dir, "pkgcache", "repo"))
        self.scenario("distill", [{"hang": True}])

    def steps(self):
        return self.TRIAL.steps(self)

    def probe(self):
        return self.sql("SELECT merge_probe FROM loops")[0][0]


class Traced(LandValues):
    """SUITE and SETUP commands that append their word to one file, so that work by hand is seen as well."""
    AID = "j/T1.1"
    TAKE_LINE = f"{AID}: SUITE and SETUP of L1, the job has others (ork loop resume L1 --take-job-suite)\n"
    RESUME_LINE = TAKE_LINE.replace(")\n", ", which also resumes the loop)\n")
    LINE_START = "SUITE and SETUP of L1"
    UNTRIED = "no passed trial with the loop's SUITE and SETUP is recorded"

    def setUp(self):
        super().setUp()
        self.trace = os.path.join(self.d, "trace")
        self.old, self.new, self.red = [(self.says(f"{word}-suite"), self.says(f"{word}-setup"))
                                        for word in ("old", "new", "red")]
        self.red = (self.red[0] + "; exit 9", self.red[1])

    def says(self, word):
        return f"echo {word} >> {shlex.quote(self.trace)}"

    def ran(self):
        """The words since the last call, in order."""
        words = test_loop_land.read_file(self.trace).split()
        open(self.trace, "w").close()
        return words

    def landing_loop(self, values=None, **knobs):
        """L1 with these values (default OLD) stored and its attempt approved, before its first land step."""
        self.job(*(values or self.old))
        self.gh(**knobs)
        head = self.approved()[2]
        self.ran()
        return head

    def pending(self):
        """L1 in waiting:merge after a trial with OLD passed."""
        self.landing_loop(checks=self.TRIAL.CI)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.ran(), ["old-setup", "old-suite"])

    def old_probe(self):
        """L1's probe as an older ork writes it."""
        probe = json.loads(self.probe())
        return json.dumps({key: probe[key] for key in ("head", "base", "gates")})

    def write_probe(self, probe):
        self.sql("UPDATE loops SET merge_probe=? WHERE id=1", probe)

    def old_loop(self):
        self.pending()
        self.write_probe(self.old_probe())
        self.drop_values()

    def old_ork_sets(self, suite, setup):
        """The job changed as an older ork does it: nothing is stored in a loop."""
        self.sql("UPDATE jobs SET suite=?, setup=? WHERE id='j'", suite, setup)

    def verdict(self, seq):
        return json.loads(test_loop_land.read_file(os.path.join(self.udir(1, seq), "out.json")))

    def attempt_state(self):
        return self.sql("SELECT state FROM attempts")[0][0]

    def dispatched(self):
        self.sql("INSERT INTO dispatches(attempt, role) VALUES(?, 'implement')", self.AID)

    def finish(self):
        """The loop goes on to done; its pull request is merged."""
        self.scenario("distill", [{"out": result(DISTILLED)}])
        self.advance(60)
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        self.assertEqual(self.prs()["1"]["state"], "MERGED")

    def one_more_trial(self, *words):
        """The next land step does not count the stored probe: these words run before the merge, then nothing."""
        before, last = self.steps(), max(seq for seq, *_ in self.units())
        self.advance(60)
        self.drive()
        self.assertEqual(self.steps(), before + [self.TRIAL.DUE, self.TRIAL.PASSED, ("land", "merge-pending")])
        self.assertEqual(self.verdict(last + 1)["detail"], self.UNTRIED)
        self.assertEqual(self.ran(), list(words))
        self.assertEqual(self.prs()["1"]["state"], "OPEN")
        self.TRIAL.pass_checks(self)
        self.finish()
        self.assertEqual(self.ran(), [])


class Issue368Land(LandValues):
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


class Issue415Old(Traced):
    """A loop that an older ork made and that passed a trial there."""

    def add_loop(self, lid, state, config):
        """A copy of L1 for T<lid>, without an attempt."""
        names = [row[1] for row in self.sql("PRAGMA table_info(loops)")]
        row = dict(zip(names, self.sql("SELECT * FROM loops WHERE id=1")[0]))
        row.update(id=lid, n=lid, state=state, config=config, attempt=None)
        self.sql(f"INSERT INTO loops({', '.join(row)}) VALUES({', '.join('?' * len(row))})", *row.values())

    def configs(self):
        return dict(self.sql("SELECT id, config FROM loops"))

    def stored(self):
        """The loops with the event that says the job's values were stored, once for each event."""
        return [ref for (ref,) in self.sql("SELECT ref FROM events WHERE kind='loop-config' AND detail=? ORDER BY ref",
                                           STORED)]

    def test_a_a_take_after_the_older_ork_changed_the_job(self):
        self.old_loop()
        self.old_ork_sets(*self.new)
        self.assertEqual(self.ork(*TAKE), TAKEN)
        self.assertEqual(self.values()[::2], self.new)
        self.one_more_trial("new-setup", "new-suite")

    def test_b_the_next_step_stores_what_the_job_has(self):
        self.old_loop()
        self.old_ork_sets(*self.new)
        self.one_more_trial("new-setup", "new-suite")
        self.assertEqual(self.values()[::2], self.new)
        self.assertEqual(self.changes(), [STORED])

    def test_c_plan_set_stores_the_old_values_first(self):
        self.old_loop()
        self.ork("loop", "pause", "L1")
        bare = json.dumps(self.config())
        for lid, state, config in ((2, "queued", bare), (3, "parked", bare), (4, "cancelled", bare),
                                   (5, "running", "{"), (6, "paused", '{"loop.tdd": 1}')):
            self.add_loop(lid, state, config)
        before = self.configs()
        self.ork("plan-set", "j", "--goal", "another goal")
        self.ork("plan-set", "j", "--suite", self.old[0], "--setup", self.old[1])
        self.assertEqual((self.configs(), self.stored()), (before, []))
        self.job(*self.red)
        after = self.configs()
        for lid in (1, 2, 3):
            self.assertEqual({key: json.loads(after[lid])[key] for key in units.JOB_KEYS},
                             units.job_values({"suite": self.old[0], "setup": self.old[1]}))
        self.assertEqual([after[lid] for lid in (4, 5, 6)], [before[lid] for lid in (4, 5, 6)])
        self.assertEqual(self.stored(), ["L1", "L2", "L3"])
        self.sql("DELETE FROM loops WHERE id>1")
        self.ork("loop", "resume", "L1")
        self.one_more_trial("old-setup", "old-suite")
        self.assertEqual(self.changes(), [STORED])

    def test_d_the_older_ork_writes_its_probe_after_a_take(self):
        self.pending()
        probe = self.old_probe()
        self.job(*self.new)
        self.assertEqual(self.ork(*TAKE), TAKEN)
        self.write_probe(probe)
        self.one_more_trial("new-setup", "new-suite")


class Issue415Tdd(Values, test_loop_tdd.Tdd):
    def test_g_a_loop_without_values_gets_its_setup_before_red(self):
        self.create(plan=(f"loop.suite_junit_cmd={self.suite}",))
        self.scenario("red", [self.red()])
        self.rest(test_loop_tdd.green())
        self.drive(3)
        self.wait_rc(1, 3)
        self.collect()
        self.assertEqual((self.loop_row()[:2], self.roles()), (("red", "running"), ["start", "contract", "collect"]))
        self.drop_values()
        self.drive()
        self.assertEqual(self.roles()[3:5], ["setup", "red"])
        self.assertEqual(self.changes(), [STORED])
        self.assertEqual(self.values()[::2], OLD)
        self.assertEqual(self.loop_row()[:2], ("done", "done"))


class Issue415Trial(Traced):
    """A trial that ends red with values that the loop no longer has."""

    def red_trial(self, suite, setup, new, kind, *words):
        """One of the commands says its word, waits for a file and fails; meanwhile the loop takes new."""
        go = os.path.join(self.d, "go")
        ends = f"; while test ! -e {shlex.quote(go)}; do sleep 0.05; done; if test -e src/land.txt; then exit 9; fi"
        open(go, "w").close()
        head = self.landing_loop((self.old[0] + ends * suite, self.old[1] + ends * setup))
        os.remove(go)
        self.drive(3)
        self.until(lambda: f"old-{kind}" in test_loop_land.read_file(self.trace), f"the trial's {kind} started")
        self.job(*new)
        self.assertEqual(self.ork(*TAKE), TAKEN)
        open(go, "w").close()
        self.wait_rc(1, 3)
        base = test_loop_land.run("git", "--git-dir", self.origin, "rev-parse", "main")
        self.assertEqual(self.verdict(3), {"event": "trial-pass", "detail": f"trial of {head[:12]} on {base[:12]} "
                                           "failed with a SUITE or SETUP that the loop no longer has"})
        [event] = self.events("merge-probe")
        self.assertTrue(event.endswith(f": {kind}, not stored: the loop took another SUITE or SETUP since"), event)
        self.assertIsNone(self.probe())
        self.assertEqual(self.attempt_state(), "approved")
        self.drive(7)
        self.assertEqual(self.steps(), [self.TRIAL.DUE, self.TRIAL.PASSED] * 2 + [("land", "merged")])
        self.assertEqual(self.ran(), list(words))
        self.assertEqual((self.attempt_state(), self.prs()["1"]["state"]), ("merged", "MERGED"))

    def test_e_a_red_suite(self):
        self.red_trial(True, False, self.new, "suite", "old-setup", "old-suite", "new-setup", "new-suite")

    def test_e_a_failed_setup(self):
        self.red_trial(False, True, (self.old[0], self.new[1]), "setup", "old-setup", "new-setup", "old-suite")

    def test_f_the_hint_on_a_running_and_on_a_paused_loop(self):
        self.create()
        self.job(*NEW)
        self.assertEqual(self.lines(), ["  suite 'echo old-suite'" + self.hint(NEW[0]),
                                        "  setup 'echo old-setup'" + self.hint(NEW[1])])
        for state in ("paused", "parked"):
            self.sql("UPDATE loops SET state=? WHERE id=1", state)
            self.assertEqual(self.lines(), [
                f"  {name} 'echo old-{name}'  (the job has 'echo new-{name}': ork loop resume L1 --take-job-suite, "
                "which also resumes the loop)" for name in ("suite", "setup")])


class Issue415ByHand(Traced):
    """verify, land and reconcile by hand on the attempt of L1, whose SUITE and SETUP are not the job's."""

    def covered(self, head):
        """T1 covers S-1, seen failing on the base and passing at the head."""
        self.cover("test -f src/land.txt")
        self.sql("INSERT INTO checks VALUES('j', 1, 'proof-green', ?, 1, ?, '2026-01-01 00:00')",
                 proof.key("S-1", "test -f src/land.txt"), head)

    def test_h_reconcile_merges_with_the_loops_values(self):
        self.pending()
        self.job(*self.red)
        self.TRIAL.pass_checks(self)
        out = self.ork("reconcile", "j")
        self.assertEqual(out.count(self.LINE_START), 1, out)
        self.assertIn(self.TAKE_LINE, out)
        self.assertIn(f"MERGED {self.AID} as PR #1", out)
        self.assertEqual(self.ran(), ["old-setup", "old-suite"])
        self.assertEqual(self.attempt_state(), "merged")
        self.finish()
        self.assertEqual(self.ran(), [])

    def test_i_land_on_a_paused_loop(self):
        self.landing_loop()
        self.ork("loop", "pause", "L1")
        self.job(*self.red)
        self.dispatched()
        out = self.ork("land", self.AID)
        self.assertEqual(out.count(self.LINE_START), 1, out)
        self.assertIn(self.RESUME_LINE, out)
        self.assertIn(f"MERGED {self.AID} as PR #1", out)
        self.assertEqual(self.ran(), ["old-setup", "old-suite"])
        self.assertEqual((self.attempt_state(), self.prs()["1"]["state"]), ("merged", "MERGED"))

    def verified(self):
        out = self.ork("verify", self.AID)
        self.assertIn(f"VERIFIED {self.AID} ", out)
        return out

    def test_j_verify(self):
        self.landing_loop()
        self.cover("test -f src/land.txt")
        self.sql("UPDATE attempts SET state='live'")
        self.sql("UPDATE tasks SET brief=NULL, brief_text=NULL, accept='true' WHERE n=1")
        self.sql("UPDATE loops SET state='parked' WHERE id=1")
        self.job(*self.red)
        self.assertIn(self.RESUME_LINE, self.verified())
        self.assertEqual(self.ran(), ["old-suite", "old-setup"])
        self.old_ork_sets(*self.old)
        self.drop_values()
        self.assertNotIn(self.LINE_START, self.verified())
        self.assertEqual(self.ran(), ["old-suite", "old-setup"])
        self.job(*self.red)
        self.assertIn(self.RESUME_LINE, self.verified())
        self.assertEqual(self.ran(), ["old-suite", "old-setup"])
        self.job(*self.new)
        self.assertIn(TAKEN, self.ork(*TAKE))
        self.assertNotIn(self.LINE_START, self.verified())
        self.assertEqual(self.ran(), ["new-suite", "new-setup"])

    def test_k_a_cancelled_loop_does_not_count(self):
        self.landing_loop()
        self.ork("loop", "cancel", "L1")
        self.sql("UPDATE attempts SET state='approved'")
        self.job(*self.new)
        self.dispatched()
        out = self.ork("land", self.AID)
        self.assertNotIn(self.LINE_START, out)
        self.assertIn(f"MERGED {self.AID} as PR #1", out)
        self.assertEqual(self.ran(), ["new-setup", "new-suite"])

    def test_l_the_proof_at_the_merge_commit(self):
        self.covered(self.landing_loop(checks=self.TRIAL.CI))
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.ran()
        self.push_other("other.txt", "o\n")
        test_loop_land.run(self.env["ORK_GH"], "complete", "1")
        merge = test_loop_land.run("git", "--git-dir", self.origin, "rev-parse", "main")
        self.job(self.old[0], "exit 3")
        out = self.ork("reconcile", "j")
        self.assertIn(self.TAKE_LINE, out)
        self.assertIn(f"the proof of S-1 passed at the merge commit {merge[:12]} (j T1)", out)
        self.assertEqual(self.ran(), ["old-setup"])

    def test_m_a_corrupt_config(self):
        text = (f"the config of L1, the loop of {self.AID}, cannot be read; cancel the loop to work on its attempt by "
                "hand: ork loop cancel L1")
        self.pending()
        self.TRIAL.pass_checks(self)
        for config in ("{", "[]"):
            with self.subTest(config=config):
                self.sql("UPDATE loops SET config=? WHERE id=1", config)
                out = self.ork("reconcile", "j")
                self.assertIn(text, out)
                self.assertNotIn("Traceback", out)
                self.assertEqual((self.ran(), self.prs()["1"]["state"]), ([], "OPEN"))
        self.sql("UPDATE attempts SET state='approved'")
        self.dispatched()
        for command in ("land", "verify"):
            self.assertIn(text, self.ork(command, self.AID, code=3))
        self.assertEqual((self.ran(), self.prs()["1"]["state"]), ([], "OPEN"))


class Issue415Gitea(Traced, test_loop_land.Gitea):
    test_no_ci_waits_then_merges = test_a_trial_for_each_gate_state = test_failed_ci_parks = None

    def test_land_again_with_green_ci(self):
        head = self.landing_loop()
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.assertEqual(self.ran(), ["old-setup", "old-suite"])
        self.job(*self.red)
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        self.dispatched()
        out = self.ork("land", self.AID)
        self.assertIn(self.TAKE_LINE, out)
        self.assertIn(f"MERGED {self.AID} as PR #1", out)
        self.assertEqual(self.ran(), ["old-setup", "old-suite"])
        self.assertEqual((self.attempt_state(), self.gitea.prs[1]["merged"]), ("merged", True))


if __name__ == "__main__":
    unittest.main()
