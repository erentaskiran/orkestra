#!/usr/bin/env python3
"""Tests for the loop queue and lifecycle (scripts/orkloop/queue.py, runner.py): enqueue and queue priority,
pause, resume, cancel, drain, `ork loops`, `ork loop show --json`, and the runner service (V-Q1, V-Q2, V-Q4,
V-Q6, V-Q9 b/f, V-O1 schema part). Run: python3 -I tests/test_loop_queue.py -v"""
import ast, calendar, glob, itertools, json, os, re, shlex, shutil, socket, sqlite3, subprocess, sys, time, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)
import ork
from orkloop import core
from orkloop.phase import loop_transition
from orkloop.prompt import role_text, schema_errors
import test_loop
from test_loop import result, run
from test_loop_steps import Steps
from test_ork import Base

CONTRACT = {"status": "done", "criteria": [], "deps": []}
DISTILL = {"status": "done", "lessons": [], "reviewer_patterns": []}


def schema(name):
    with open(os.path.join(ROOT, "references", "loop-schemas", name)) as f:
        return json.load(f)


class Queue(test_loop.Rounds):
    def setUp(self):
        super().setUp()
        for n in (2, 3, 4):
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")

    def enqueue(self, n, *args):
        return int(self.ork("loop", "enqueue", "j", str(n), *args).strip()[1:])

    def unit_loops(self):
        return [r[0] for r in self.sql("SELECT loop FROM loop_units WHERE loop IS NOT NULL ORDER BY id")]

    def events(self, kind):
        return self.sql("SELECT ref, detail FROM events WHERE kind=? ORDER BY rowid", kind)

    def loops(self):
        return json.loads(self.ork("loops", "--json"))

    def hold_start_steps(self):
        """A preflight, so a started loop's start step makes its attempt, and a baseline that never ends: every
        start step stays open (a started loop's first unit is its start step)."""
        self.ork("plan-set", "j", "--suite", "true", "--done", "true", "--done-cond", "done", "--landing", "local")
        self.ork("plan-move", "j", "next")
        self.ork("preflight", "j")
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=sleep 600")


class Enqueue(Queue):
    def test_live_task_refused_one_queue_row(self):
        self.assertEqual(self.enqueue(1), 1)
        self.assertEqual(self.loop_row()[:2], ("start", "queued"))
        self.ork("loop", "start", "j", "1", code=3)
        self.ork("loop", "enqueue", "j", "1", code=3)
        self.assertEqual(self.sql("SELECT job, n, prio FROM loop_queue"), [("j", 1, 0)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loops"), [(1,)])
        self.assertEqual(self.events("loop-enqueued"), [("L1", "T1 prio 0")])

    def test_start_comes_before_the_queue(self):
        self.ork("config-set", "loop.parallel", "1")
        self.hold_start_steps()
        self.scenario("distill", [{"out": result(DISTILL)}, {"out": result(DISTILL)}])
        self.start(1, "distill")
        self.assertEqual(self.enqueue(3), 2)
        self.assertEqual(self.enqueue(2), 3)
        self.start(4, "distill")
        self.tick()
        self.assertEqual(self.unit_loops(), [1])
        self.round(1, 1)
        self.assertEqual(self.loop_row(1)[:2], ("done", "done"))
        self.assertEqual(self.unit_loops(), [1, 4])
        self.assertEqual(self.loop_row(2)[:2], ("start", "queued"))
        self.round(4, 1)
        self.assertEqual(self.unit_loops(), [1, 4, 2])
        self.assertEqual(self.loop_row(2)[:2], ("start", "running"))
        self.assertEqual(self.loop_row(3)[:2], ("start", "queued"))
        self.assertEqual(self.sql("SELECT n FROM loop_queue"), [(2,)])
        self.active("ork-L2-u1")
        self.tick()
        self.assertEqual(self.unit_loops(), [1, 4, 2])
        self.ork("loop", "cancel", "L2")
        stops = [c["args"] for c in self.calls("systemctl") if c["command"] == ["stop"]]
        self.assertEqual(stops, [["ork-L2-u1.scope", "ork-L2-u1"]])
        self.assertEqual(self.state("units.json")["ork-L2-u1"]["ActiveState"], "inactive")
        self.advance(16)
        self.tick()
        self.assertEqual(self.unit_loops(), [1, 4, 2, 3])
        self.assertEqual(self.loop_row(2)[:2], ("start", "cancelled"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=2"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_queue"), [(0,)])

    def test_higher_prio_starts_first(self):
        self.ork("config-set", "loop.parallel", "1")
        self.scenario("contract", [{"hang": True}])
        self.enqueue(2)
        self.enqueue(3, "--prio", "5")
        self.enqueue(4, "--prio", "-1")
        self.tick()
        self.assertEqual(self.unit_loops(), [2])
        self.assertEqual([r[0] for r in self.sql("SELECT state FROM loops ORDER BY id")],
                         ["queued", "running", "queued"])
        self.assertEqual(self.events("loop-started"), [("L2", "T3")])

    def test_enqueue_freezes_start_values(self):
        self.enqueue(1, "--set", "loop.max_rounds=7")
        self.ork("task-set", "j", "1", "--loop", "loop.max_rounds=2")
        self.assertEqual(self.show()["config"]["loop.max_rounds"], {"value": "7", "level": "S"})

    def test_parallel_two_of_four(self):
        self.ork("config-set", "loop.parallel", "2")
        self.hold_start_steps()
        for n in (1, 2, 3, 4):
            self.enqueue(n)
        for _ in range(3):
            self.tick()
            self.assertEqual(self.unit_loops(), [1, 2], self.sql(
                "SELECT ref, kind, detail FROM events WHERE kind IN ('unit-end','unit-lost','timeout') ORDER BY rowid"))
        self.assertEqual([r[0] for r in self.sql("SELECT state FROM loops ORDER BY id")],
                         ["running", "running", "queued", "queued"])

    def test_parallel_none_starts_all(self):
        self.scenario("contract", [{"hang": True}] * 4)
        for n in (1, 2, 3, 4):
            self.enqueue(n)
        self.tick()
        self.assertEqual(sorted(self.unit_loops()), [1, 2, 3, 4])


class Lifecycle(Queue):
    def test_pause_finishes_the_unit_then_resume(self):
        self.start(1, None, "--set", "loop.tdd=off")
        self.scenario("contract", [{"sleep": 30, "out": result(CONTRACT)}])
        self.scenario("green", [{"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        self.ork("loop", "pause", "L1")
        self.assertEqual(self.loop_row()[:2], ("contract", "paused"))
        self.advance(30)
        self.round(1, 1)
        self.assertEqual(self.loop_row()[:2], ("green", "paused"))
        self.assertEqual(self.show()["units"][0]["outcome"], "ok")
        for _ in range(3):
            self.tick()
        self.assertEqual(self.unit_loops(), [1])
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.tick()
        self.assertEqual([(u["role"], u["outcome"]) for u in self.show()["units"]], [("contract", "ok"),
                                                                                     ("green", None)])
        self.assertEqual([r[0] for r in self.events("paused") + self.events("resumed")], ["L1", "L1"])

    def test_pause_holds_through_a_provider_limit(self):
        self.start(1, None, "--set", "loop.tdd=off")
        self.scenario("contract", [{"sleep": 30, "out": {"type": "result", "is_error": True,
                                                         "api_error_status": 429}}])
        self.tick()
        self.active("ork-L1-u1")
        self.ork("loop", "pause", "L1")
        self.advance(30)
        self.round(1, 1)
        self.assertEqual(self.show()["units"][0]["outcome"], "provider-limit")
        self.assertEqual(self.loop_row()[:2], ("contract", "paused"))
        self.assertEqual(self.sql("SELECT wait_kind FROM loops"), [("provider",)])
        self.assertEqual(self.events("provider-wait"), [("L1", "u1")])
        self.tick()
        self.assertEqual(self.unit_loops(), [1])

    def test_failed_runner_check_tick_says_why(self):
        self.start(1, None, "--set", "loop.tdd=off")
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json"), "w") as f:
            json.dump({"ok": False, "failed": ["bwrap"], "cli": {}}, f)
        self.env["ORK_SYSTEMD_RUN"] = "true"
        self.tick()
        self.env["ORK_SYSTEMD_RUN"] = self.bin("fake_systemd_run.py")
        out = self.tick()
        self.assertIn("runner: the last `ork loop runner --check` did not pass (re-check after an agent CLI "
                      "change did not finish); no unit starts this tick", out)
        self.assertEqual(self.unit_loops(), [])

    def test_pause_and_resume_refusals(self):
        self.enqueue(1)
        self.ork("loop", "pause", "L1", code=3)
        self.ork("loop", "resume", "L1", code=3)
        self.ork("loop", "pause", "L9", code=2)
        self.ork("loop", "cancel", "L1")
        self.ork("loop", "cancel", "L1", code=3)
        self.ork("loop", "resume", "L1", code=3)

    def test_drain(self):
        self.scenario("distill", [{"out": result(DISTILL)}])
        self.start(1, "distill")
        self.enqueue(2)
        self.enqueue(3)
        self.ork("loop", "drain")
        self.assertEqual(self.events("drained"), [("loops", "2 queued stay queued; 1 running go on")])
        self.tick()
        self.round(1, 1)
        for _ in range(2):
            self.tick()
        self.assertEqual(self.loop_row(1)[:2], ("done", "done"))
        self.assertEqual([r[0] for r in self.sql("SELECT state FROM loops WHERE id>1")], ["queued", "queued"])
        self.assertEqual(self.unit_loops(), [1])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_queue"), [(2,)])

    def test_drain_off(self):
        self.scenario("contract", [{"hang": True}])
        self.enqueue(1)
        self.ork("loop", "drain")
        for _ in range(2):
            self.tick()
        self.assertEqual(self.unit_loops(), [])
        self.assertEqual(self.loop_row()[:2], ("start", "queued"))
        self.assertEqual(self.ork("loop", "drain", "--off").strip(), "drain off: 1 queued start again")
        self.assertEqual(self.events("drained"), [("loops", "1 queued stay queued; 0 running go on"),
                                                  ("loops", "off: 1 queued start again")])
        self.tick()
        self.assertEqual(self.unit_loops(), [1])
        self.assertEqual(self.sql("SELECT state FROM loops"), [("running",)])
        self.ork("loop", "drain", "--off")
        self.assertEqual(len(self.events("drained")), 2)

    def test_cancel_keeps_attempt_worktree_and_dossier(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}])
        wt = os.path.join(self.d, "wts", "j-T1")
        test_loop.run("git", "-C", self.repo, "worktree", "add", "-q", "-b", "ork/j/T1", wt)
        self.sql("INSERT INTO attempts(id, job, n, a, wt, state) VALUES('j-T1-a1', 'j', 1, 1, ?, 'live')", wt)
        self.sql("UPDATE loops SET attempt='j-T1-a1'")
        dossier = self.show()["dossier_path"]
        self.assertEqual(dossier, os.path.join(self.memory_root(), "repo", "ork", "tasks", "j T1 t.md"))
        os.makedirs(os.path.dirname(dossier))
        with open(dossier, "w") as f:
            f.write("# j T1 t\n")
        self.tick()
        self.active("ork-L1-u1")
        self.ork("loop", "cancel", "L1")
        self.assertIn(["stop"], [c["command"] for c in self.calls("systemctl")])
        self.assertEqual(self.loop_row()[:2], ("green", "cancelled"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("kept",)])
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(os.path.isfile(dossier))
        self.advance(16)
        self.tick()
        self.assertEqual([u["outcome"] for u in self.show()["units"]], ["lost"])
        self.assertEqual(len(self.calls("systemd_run")), 1)

    def test_cancel_leaves_a_merged_attempt(self):
        self.start(1, "distill")
        self.sql("INSERT INTO attempts(id, job, n, a, state) VALUES('j-T1-a1', 'j', 1, 1, 'merged')")
        self.sql("UPDATE loops SET attempt='j-T1-a1'")
        self.ork("loop", "cancel", "L1")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.loop_row()[:2], ("distill", "cancelled"))

    def park(self, phase, blocked):
        self.start(1, phase, "--set", "loop.tdd=off")
        self.sql("UPDATE loops SET state='parked', park_reason='max-rounds', blocked_rounds=?, total_rounds=? "
                 "WHERE id=1", blocked, blocked)

    def test_resume_add_rounds(self):
        self.park("green", 3)
        self.ork("loop", "resume", "L1", "--add-rounds", "2")
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        cfg = self.show()["config"]
        self.assertEqual((cfg["loop.max_rounds"], cfg["loop.max_total_rounds"]),
                         ({"value": "5", "level": "resume"}, {"value": "14", "level": "resume"}))
        values = {k: v["value"] for k, v in cfg.items()}
        loop = {"phase": "green", "state": "running", "blocked_rounds": 3, "open_blockers": [], "tdd": False,
                "reached": ["start", "contract", "green"]}
        loop = loop_transition(loop, "green-blocked", values)
        self.assertEqual((loop["phase"], loop["state"]), ("green", "running"))
        loop = loop_transition(loop, "green-blocked", values)
        self.assertEqual((loop["state"], loop["park_reason"]), ("parked", "max-rounds"))
        self.assertIn("loop.max_rounds 3 -> 5", self.events("resumed")[0][1])

    def test_resume_default_allows_one_more_round(self):
        self.park("review", 3)
        self.sql("UPDATE loops SET total_rounds=12 WHERE id=1")
        self.ork("loop", "resume", "L1")
        cfg = self.show()["config"]
        self.assertEqual((cfg["loop.max_rounds"]["value"], cfg["loop.max_total_rounds"]["value"]), ("4", "13"))

    def test_resume_phase_not_reached(self):
        self.park("green", 3)
        self.ork("loop", "resume", "L1", "--phase", "land", code=3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "max-rounds"))
        self.ork("loop", "resume", "L1", "--phase", "contract")
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))
        self.ork("loop", "resume", "L1", code=3)


class Issue117Timeouts(Queue):
    """Issue #117: the default time limits are 120 and 60 minutes, and `ork loop resume --set` raises them."""

    def raw_config(self):
        return self.sql("SELECT config FROM loops WHERE id=1")

    def units(self):
        return self.sql("SELECT * FROM loop_units ORDER BY id")

    def snapshot(self):
        return (self.raw_config(), self.sql("SELECT * FROM loops WHERE id=1"), self.units())

    def test_defaults(self):
        self.start(1, "green")
        cfg = json.loads(self.ork("loop", "config", "j", "1", "--json"))
        self.assertEqual(cfg["loop.round_timeout_min"]["value"], "120")
        self.assertEqual(cfg["loop.round_timeout_min"]["level"], "default")
        self.assertEqual(cfg["loop.step_timeout_min"]["value"], "60")
        self.assertEqual(cfg["loop.step_timeout_min"]["level"], "default")

    def test_parked_loop_resumes_with_a_new_limit(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.sql("UPDATE loops SET state='parked', park_reason='max-rounds', blocked_rounds=3, total_rounds=3 "
                 "WHERE id=1")
        out = self.ork("loop", "resume", "L1", "--set", "loop.step_timeout_min=90")
        self.assertIn("L1 loop.step_timeout_min = 90", out)
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.show()["config"]["loop.step_timeout_min"], {"value": "90", "level": "resume"})
        [(ref, detail)] = self.events("resumed")
        self.assertIn("loop.step_timeout_min 60 -> 90", detail)

    def test_paused_loop_resumes_with_a_new_limit(self):
        self.start(1, "green")
        self.ork("loop", "pause", "L1")
        self.assertEqual(self.loop_row()[1], "paused")
        self.ork("loop", "resume", "L1", "--set", "loop.round_timeout_min=150")
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.assertEqual(self.show()["config"]["loop.round_timeout_min"], {"value": "150", "level": "resume"})

    def test_running_loop_changes_only_its_limit(self):
        self.start(1, "green")
        before = self.sql("SELECT phase, state, park_reason, blocked_rounds, total_rounds FROM loops")
        units = self.units()
        out = self.ork("loop", "resume", "L1", "--set", "loop.round_timeout_min=200")
        self.assertIn("L1 loop.round_timeout_min = 200", out)
        self.assertEqual(self.sql("SELECT phase, state, park_reason, blocked_rounds, total_rounds "
                                  "FROM loops"), before)
        self.assertEqual(self.units(), units)
        self.assertEqual(self.show()["config"]["loop.round_timeout_min"], {"value": "200", "level": "resume"})
        [(ref, detail)] = self.events("loop-config")
        self.assertIn("loop.round_timeout_min 120 -> 200", detail)
        self.assertEqual(self.events("resumed"), [])

    def test_waiting_loop_changes_only_its_limit(self):
        self.start(1, "green")
        self.sql("UPDATE loops SET state='waiting:merge' WHERE id=1")
        before = self.sql("SELECT phase, state, park_reason, blocked_rounds, total_rounds FROM loops")
        self.ork("loop", "resume", "L1", "--set", "loop.step_timeout_min=75")
        self.assertEqual(self.sql("SELECT phase, state, park_reason, blocked_rounds, total_rounds FROM loops"),
                         before)
        self.assertEqual(self.loop_row()[:2], ("green", "waiting:merge"))
        self.assertEqual(self.show()["config"]["loop.step_timeout_min"], {"value": "75", "level": "resume"})

    def test_next_round_uses_the_new_limit(self):
        self.start(1, "contract")
        self.scenario("contract", [{"hang": True}])
        self.ork("loop", "resume", "L1", "--set", "loop.round_timeout_min=200")
        self.tick()
        self.active("ork-L1-u1")
        [s] = self.calls("systemd_run")
        self.assertEqual(s["argv"][5], f"RuntimeMaxSec={200 * 60 + 60}")
        _, rest = self.wrapper_env(s)
        self.assertEqual(rest[7], str(200 * 60))

    def test_two_sets_in_one_call(self):
        self.start(1, "green")
        out = self.ork("loop", "resume", "L1", "--set", "loop.round_timeout_min=200", "--set",
                       "loop.step_timeout_min=90")
        self.assertIn("L1 loop.round_timeout_min = 200", out)
        self.assertIn("L1 loop.step_timeout_min = 90", out)
        cfg = self.show()["config"]
        self.assertEqual((cfg["loop.round_timeout_min"], cfg["loop.step_timeout_min"]),
                         ({"value": "200", "level": "resume"}, {"value": "90", "level": "resume"}))

    def test_bad_pairs_write_nothing(self):
        self.start(1, "green")
        before = self.snapshot()
        for args, code in ((["loop.max_rounds=9"], 3), (["nope=1"], 2), (["loop.step_timeout_min=0"], 2),
                           (["loop.step_timeout_min=-5"], 2), (["loop.step_timeout_min=abc"], 2),
                           (["loop.step_timeout_min="], 2), (["loop.step_timeout_min=nan"], 2),
                           (["loop.step_timeout_min"], 2),
                           (["loop.round_timeout_min=200", "loop.step_timeout_min=0"], 2),
                           (["loop.round_timeout_min=200", "loop.max_rounds=9"], 3)):
            argv = []
            for pair in args:
                argv += ["--set", pair]
            self.ork("loop", "resume", "L1", *argv, code=code)
            self.assertEqual(self.snapshot(), before, args)
        self.ork("loop", "resume", "L1", "--set", "loop.step_timeout_min=90", "--set",
                 "loop.step_timeout_min=0", code=2)
        self.assertEqual(self.snapshot(), before)

    def test_running_loop_needs_set_alone(self):
        self.start(1, "green")
        before = self.snapshot()
        self.ork("loop", "resume", "L1", code=3)
        self.ork("loop", "resume", "L1", "--add-rounds", "2", code=3)
        self.ork("loop", "resume", "L1", "--phase", "contract", "--set", "loop.step_timeout_min=90", code=3)
        self.assertEqual(self.snapshot(), before)

    def test_queued_done_and_cancelled_loops_are_refused(self):
        self.enqueue(1)
        self.assertEqual(self.loop_row()[1], "queued")
        for state in ("queued", "done", "cancelled"):
            self.sql("UPDATE loops SET state=? WHERE id=1", state)
            before = self.raw_config()
            self.ork("loop", "resume", "L1", "--set", "loop.step_timeout_min=90", code=3)
            self.assertEqual(self.raw_config(), before, state)

    def test_help_names_the_keys(self):
        out = self.ork("loop", "resume", "--help")
        self.assertIn("--set K=V", out)
        self.assertIn("loop.round_timeout_min", out)
        self.assertIn("loop.step_timeout_min", out)


class Issue261RepeatedSet(Queue):
    """Issue #261: `ork loop resume --set` refuses a time-limit key given in more than one pair."""

    def snapshot(self):
        return (self.sql("SELECT * FROM loops WHERE id=1"),
                self.sql("SELECT * FROM loop_units ORDER BY id"),
                self.sql("SELECT kind, detail FROM events WHERE ref='L1' ORDER BY rowid"))

    def resume(self, *pairs, code=0):
        args = []
        for pair in pairs:
            args += ["--set", pair]
        return self.ork("loop", "resume", "L1", *args, code=code)

    def test_running_loop_refuses_a_repeated_key(self):
        self.start(1, "green")
        before = self.snapshot()
        cases = (
            ("loop.round_timeout_min", ("loop.round_timeout_min=200", "loop.round_timeout_min=150")),
            ("loop.step_timeout_min", ("loop.step_timeout_min=90", "loop.step_timeout_min=90")),
            ("loop.round_timeout_min", ("loop.round_timeout_min=200", "loop.step_timeout_min=90",
                                        "loop.round_timeout_min=150")),
        )
        for key, pairs in cases:
            out = self.resume(*pairs, code=2)
            self.assertIn(key, out)
            self.assertIn("more than once", out)
            self.assertEqual(self.snapshot(), before, pairs)
        self.resume("loop.max_rounds=9", "loop.max_rounds=9", code=3)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.events("loop-config"), [])

    def test_parked_paused_and_waiting_loops_stay_as_they_are(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.sql("UPDATE loops SET state='parked', park_reason='max-rounds', blocked_rounds=3, total_rounds=3 "
                 "WHERE id=1")
        before = self.snapshot()
        out = self.resume("loop.step_timeout_min=90", "loop.step_timeout_min=75", code=2)
        self.assertIn("more than once", out)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "max-rounds"))
        self.assertEqual(self.events("resumed"), [])
        for state in ("paused", "waiting:merge"):
            self.sql("UPDATE loops SET state=?, park_reason=NULL WHERE id=1", state)
            before = self.snapshot()
            self.resume("loop.round_timeout_min=150", "loop.round_timeout_min=150", code=2)
            self.assertEqual(self.snapshot(), before, state)
            self.assertEqual(self.loop_row()[1], state)
        self.assertEqual(self.events("resumed"), [])
        self.assertEqual(self.events("loop-config"), [])

    def test_distinct_keys_still_apply(self):
        self.start(1, "green")
        out = self.resume("loop.round_timeout_min=200", "loop.step_timeout_min=90")
        self.assertIn("L1 loop.round_timeout_min = 200", out)
        self.assertIn("L1 loop.step_timeout_min = 90", out)
        config = self.show()["config"]
        self.assertEqual(config["loop.round_timeout_min"], {"value": "200", "level": "resume"})
        self.assertEqual(config["loop.step_timeout_min"], {"value": "90", "level": "resume"})


class Issue262TinyTimeout(Queue):
    """Issue #262: `ork loop resume --set` refuses a time limit that is above 0 but under 1 second."""

    TINY = ("0.001", "0.01", "0.0166", "1e-9", "1e-320")

    def snapshot(self):
        return (self.sql("SELECT * FROM loops WHERE id=1"),
                self.sql("SELECT * FROM loop_units ORDER BY id"),
                self.sql("SELECT kind, detail FROM events WHERE ref='L1' ORDER BY rowid"))

    def test_running_loop_refuses_a_tiny_limit(self):
        self.start(1, "green")
        before = self.snapshot()
        for key in ("loop.round_timeout_min", "loop.step_timeout_min"):
            for value in self.TINY:
                out = self.ork("loop", "resume", "L1", "--set", f"{key}={value}", code=2)
                self.assertIn(key, out)
                self.assertIn("needs at least 1 second", out)
                self.assertEqual(self.snapshot(), before, (key, value))
        self.ork("loop", "resume", "L1", "--set", "loop.round_timeout_min=200", "--set",
                 "loop.step_timeout_min=0.001", code=2)
        self.assertEqual(self.snapshot(), before)

    def test_parked_paused_and_waiting_loops_stay_as_they_are(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.sql("UPDATE loops SET state='parked', park_reason='max-rounds', blocked_rounds=3, total_rounds=3 "
                 "WHERE id=1")
        before = self.snapshot()
        self.ork("loop", "resume", "L1", "--set", "loop.step_timeout_min=0.01", code=2)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "max-rounds"))
        for state in ("paused", "waiting:merge"):
            self.sql("UPDATE loops SET state=?, park_reason=NULL WHERE id=1", state)
            before = self.snapshot()
            self.ork("loop", "resume", "L1", "--set", "loop.round_timeout_min=0.001", code=2)
            self.assertEqual(self.snapshot(), before, state)
            self.assertEqual(self.loop_row()[1], state)

    def test_one_second_and_more_are_kept(self):
        self.start(1, "green")
        for value in ("0.0167", "0.5", "1e308"):
            out = self.ork("loop", "resume", "L1", "--set", f"loop.step_timeout_min={value}")
            self.assertIn(f"L1 loop.step_timeout_min = {value}", out)
            self.assertEqual(self.show()["config"]["loop.step_timeout_min"], {"value": value, "level": "resume"})


class Issue91GateClosedWithoutCheck(Queue):
    """Issue #91 (design §7.5): with no runner check recorded the tick starts no unit and says why."""

    def tick_unseeded(self):
        return self.ork("loop", "runner", "--once")

    def check_path(self):
        return os.path.join(self.env["ORK_STATE"], "runner-check.json")

    def assert_closed(self, out):
        self.assertIn("ork loop runner --check", out)
        self.assertIn("no unit starts this tick", out)
        self.assertNotIn("did not pass", out)
        self.assertEqual(self.unit_loops(), [])
        self.assertEqual(self.calls("systemd_run"), [])
        self.assertFalse(os.path.exists(self.check_path()))
        self.assertEqual(self.loop_row()[1], "queued")

    def test_missing_check_starts_no_unit_then_passing_check_starts_it(self):
        self.enqueue(1)
        self.assertFalse(os.path.exists(self.check_path()))
        self.assert_closed(self.tick_unseeded())
        with open(self.check_path(), "w") as f:
            json.dump({"ok": True, "failed": [], "cli": self.cli_identity(), "enableWeakerNestedSandbox": False}, f)
        self.tick_unseeded()
        self.assertEqual(self.unit_loops(), [1])

    def test_malformed_check_starts_no_unit(self):
        self.enqueue(1)
        os.makedirs(os.path.dirname(self.check_path()), exist_ok=True)
        with open(self.check_path(), "w") as f:
            f.write("{not json")
        out = self.tick_unseeded()
        self.assertIn("ork loop runner --check", out)
        self.assertIn("no unit starts this tick", out)
        self.assertNotIn("did not pass", out)
        self.assertEqual(self.unit_loops(), [])
        self.assertEqual(self.calls("systemd_run"), [])
        with open(self.check_path()) as f:
            self.assertEqual(f.read(), "{not json")


class Issue121QueueAfter(Queue):
    """Issue #121: a queued loop waits for the --after tasks of its task to merge."""

    def after(self, n, deps="1"):
        self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true", "--after", deps)

    def merge(self, n, role="implement", state="merged", head="abc123"):
        self.sql("DELETE FROM attempts WHERE job='j' AND n=?", n)
        self.sql("INSERT INTO attempts(id, job, n, a, role, state, head) VALUES(?, 'j', ?, 1, ?, ?, ?)",
                 f"j/T{n}.1", n, role, state, head)

    def flags(self, lid):
        return [x["flags"] for x in self.loops()["loops"] if x["id"] == lid][0]

    def blocked_scenario(self):
        self.ork("config-set", "loop.parallel", "1")
        self.scenario("contract", [{"hang": True}])
        self.after(2)
        t2 = self.enqueue(2, "--prio", "5")
        t4 = self.enqueue(4)
        self.tick()
        return t2, t4

    def test_blocked_loop_is_skipped_and_the_next_one_starts(self):
        t2, t4 = self.blocked_scenario()
        self.assertEqual(self.unit_loops(), [t4])
        self.assertEqual(self.events("loop-started"), [(f"L{t4}", "T4")])
        self.assertEqual(self.loop_row(t4)[1], "running")
        self.assertEqual(self.loop_row(t2)[:2], ("start", "queued"))
        self.assertIn(2, [r[0] for r in self.sql("SELECT n FROM loop_queue")])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=?", t2), [(0,)])
        self.assertEqual(self.sql("SELECT n, prio FROM loop_queue WHERE n=2"), [(2, 5)])

    def test_flag_waiting_deps(self):
        t2, t4 = self.blocked_scenario()
        t3 = self.enqueue(3)
        self.tick()
        self.assertIn("waiting:deps", self.flags(t2))
        self.assertNotIn("waiting:deps", self.flags(t3))
        self.assertNotIn("waiting:deps", self.flags(t4))
        self.assertTrue([line for line in self.ork("loops").splitlines() if f"L{t2} " in line
                         and "waiting:deps" in line])
        self.assertEqual(schema_errors(schema("cli-loops.json"), self.loops()), [])

    def test_start_refuses_unmerged_after(self):
        self.after(3)
        out = self.ork("loop", "start", "j", "3", code=3)
        self.assertIn("j T3 comes after T1, not merged yet", out)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loops WHERE n=3"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_queue WHERE n=3"), [(0,)])

    def test_start_names_every_unmerged_task(self):
        self.after(3, "1,2")
        self.merge(1)
        out = self.ork("loop", "start", "j", "3", code=3)
        self.assertIn("j T3 comes after T2, not merged yet", out)
        self.assertNotIn("T1,", out)

    def test_start_after_merge_and_without_after(self):
        self.after(3)
        self.merge(1)
        self.assertTrue(self.ork("loop", "start", "j", "3").startswith("L"))
        self.assertTrue(self.ork("loop", "start", "j", "4").startswith("L"))
        self.assertEqual(self.sql("SELECT state FROM loops ORDER BY id"), [("running",), ("running",)])

    def test_enqueue_accepts_unmerged_after(self):
        self.after(2)
        lid = self.enqueue(2, "--prio", "5")
        self.assertEqual(self.loop_row(lid)[1], "queued")
        self.assertEqual(self.sql("SELECT n, prio FROM loop_queue WHERE n=2"), [(2, 5)])
        self.assertEqual(self.events("loop-enqueued"), [(f"L{lid}", "T2 prio 5")])

    def test_next_tick_starts_the_loop_once_merged(self):
        t2, t4 = self.blocked_scenario()
        self.scenario("contract", [{"hang": True}])
        self.ork("loop", "cancel", f"L{t4}")
        self.advance(16)
        self.merge(1)
        self.tick()
        self.assertIn(t2, self.unit_loops())
        self.assertEqual(self.loop_row(t2)[1], "running")
        self.assertIn((f"L{t2}", "T2"), self.events("loop-started"))
        self.assertNotIn("waiting:deps", self.flags(t2))

    def test_merged_matches_task_merged(self):
        self.after(2)
        for role, state, head, event, waits in (("implement", "merged", "abc", False, False),
                                                ("implement", "cleaned", "abc", False, True),
                                                ("implement", "cleaned", "abc", True, False),
                                                ("implement", "merged", None, False, True),
                                                ("other", "merged", "abc", False, True),
                                                ("implement", "open", "abc", False, True),
                                                ("implement", "cancelled", "abc", False, True)):
            self.merge(1, role, state, head)
            if event:
                self.sql("INSERT INTO events VALUES('2026-01-01 00:00', 'j', 'j/T1.1', 'merged', '')")
            lid = self.enqueue(2)
            self.assertEqual("waiting:deps" in self.flags(lid), waits, (role, state, head, event))
            self.ork("loop", "cancel", f"L{lid}")
        self.sql("DELETE FROM attempts WHERE job='j' AND n=1")
        lid = self.enqueue(2)
        self.assertIn("waiting:deps", self.flags(lid))
        self.ork("loop", "cancel", f"L{lid}")
        self.after(2, "1,3")
        self.merge(1)
        self.assertIn("waiting:deps", self.flags(self.enqueue(2)))

    def test_drain_counts_include_blocked_loops(self):
        self.after(2)
        self.enqueue(2)
        self.enqueue(3)
        self.assertEqual(self.ork("loop", "drain").strip(), "draining: 2 queued stay queued, 0 running go on")
        self.assertEqual(self.ork("loop", "drain", "--off").strip(), "drain off: 2 queued start again")


class Issue371QueueAfter(Queue):
    """Issue #371: a cleaned attempt counts as merged only with a merged event."""

    after = Issue121QueueAfter.after
    merge = Issue121QueueAfter.merge
    flags = Issue121QueueAfter.flags

    def happened(self, kind):
        self.sql("INSERT INTO events VALUES('2026-01-01 00:00', 'j', 'j/T1.1', ?, '')", kind)

    def test_cleaned_attempt_needs_a_merged_event(self):
        self.after(2)
        self.merge(1, state="cleaned")
        self.happened("discarded")
        self.happened("cleaned")
        lid = self.enqueue(2)
        self.assertIn("waiting:deps", self.flags(lid))
        self.happened("merged")
        self.assertNotIn("waiting:deps", self.flags(lid))

    def test_state_merged_is_enough(self):
        self.after(2)
        self.merge(1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE ref='j/T1.1'"), [(0,)])
        self.assertNotIn("waiting:deps", self.flags(self.enqueue(2)))

    def test_task_merged_rule(self):
        self.assertIs(ork.task_merged, core.task_merged)
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute("CREATE TABLE attempts(id TEXT, job TEXT, n INTEGER, role TEXT, state TEXT, head TEXT)")
        c.execute("CREATE TABLE events(job TEXT, ref TEXT, kind TEXT)")
        states = ("merged", "cleaned", "discarded", "superseded", "verified", "open")
        for role, state, head, ref in itertools.product(("implement", "review"), states, ("abc", None),
                                                        ("j/T1.1", "j/T1.2", "k/T1.1", None)):
            c.execute("DELETE FROM attempts")
            c.execute("DELETE FROM events")
            c.execute("INSERT INTO attempts VALUES('j/T1.1', 'j', 1, ?, ?, ?)", (role, state, head))
            if ref:
                c.execute("INSERT INTO events VALUES(?, ?, 'merged')", (ref.split("/")[0], ref))
            merged = role == "implement" and head is not None and (
                state == "merged" or (state == "cleaned" and ref == "j/T1.1"))
            self.assertIs(core.task_merged(c, "j", 1), merged, (role, state, head, ref))


class EntryGate:
    def brief(self, n, edit="a.txt", create="none", task="change a", accept="false", check=0, add_accept=None):
        path = os.path.join(self.d, f"brief-{n}.md")
        with open(path, "w") as f:
            f.write(f"ROLE: implement\nTASK: {task}\nEDIT: {edit}\nCREATE: {create}\nACCEPT: {accept}\n")
        self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept",
                 accept if add_accept is None else add_accept, "--brief", path)
        if check is not None:
            self.ork("brief-check", "j", str(n), code=check)

    def rows(self, n):
        return (self.sql("SELECT id FROM loops WHERE job='j' AND n=?", n),
                self.sql("SELECT n FROM loop_queue WHERE job='j' AND n=?", n))

    def refused(self, n, *needles, sets=()):
        args = [x for kv in sets for x in ("--set", kv)]
        for cmd in ("enqueue", "start"):
            out = self.ork("loop", cmd, "j", str(n), *args, code=3)
            for needle in needles:
                self.assertIn(needle, out, cmd)
            self.assertNotIn("Traceback", out)
            self.assertEqual(self.rows(n), ([], []), cmd)


class Issue126EnqueueGates(EntryGate, Queue):
    """Issue #126: enqueue and start refuse a brief with no scope path, over half the context budget or without a
    passing brief-check, and a task with nothing to verify."""

    def test_brief_less_tasks_enter(self):
        self.assertEqual(self.enqueue(1), 1)
        self.assertEqual(self.ork("loop", "start", "j", "2").strip(), "L2")
        self.assertEqual(self.sql("SELECT brief_text FROM tasks WHERE job='j' AND n IN (1, 2)"), [(None,), (None,)])
        self.assertEqual(len(self.rows(1)[0]), 1)
        self.assertEqual(len(self.rows(2)[0]), 1)
        self.assertEqual(self.ork("loop", "start", "j", "3", "--set", "loop.context_budget=abc").strip(), "L3")
        self.assertEqual(self.enqueue(4, "--set", "loop.context_budget=abc"), 4)

    def test_a_brief_without_a_scope_path_is_refused(self):
        self.brief(5, edit="none")
        self.refused(5, "the brief has no EDIT: or CREATE: path")

    def test_b_brief_over_half_the_budget_is_refused(self):
        self.brief(5)
        self.refused(5, "over half of loop.context_budget 20", sets=["loop.context_budget=20"])
        self.assertEqual(self.enqueue(5), 1)

    def test_b_budget_that_is_not_an_integer_is_refused(self):
        self.brief(5)
        self.refused(5, "loop.context_budget is not an integer: abc", sets=["loop.context_budget=abc"])

    def test_c_unchecked_brief_is_refused(self):
        self.brief(5, check=None)
        self.refused(5, "has no passing brief-check: run ork brief-check j 5")

    def test_c_failed_brief_check_is_refused(self):
        self.brief(5, accept="true", check=1)
        self.refused(5, "has no passing brief-check")

    def test_c_changed_brief_needs_a_new_brief_check(self):
        self.brief(5)
        self.brief(5, task="change a again", check=None)
        self.refused(5, "has no passing brief-check: run ork brief-check j 5")
        self.ork("brief-check", "j", "5")
        self.assertEqual(self.ork("loop", "start", "j", "5").strip(), "L1")
        self.assertEqual(len(self.rows(5)[0]), 1)

    def test_every_problem_is_listed_once(self):
        self.brief(5, edit="none", check=None, add_accept=" ")
        self.refused(5, "the brief has no EDIT: or CREATE: path", "has no passing brief-check",
                     "nothing to verify: the task has no ACCEPT and the job no SUITE")

    def test_d_nothing_to_verify_is_refused(self):
        self.ork("task-add", "j", "5", "--title", "t5", "--accept", " ")
        self.refused(5, "nothing to verify: the task has no ACCEPT and the job no SUITE")
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=true")
        self.assertEqual(self.enqueue(5), 1)

    def test_d_a_job_suite_counts(self):
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=unset")
        self.ork("plan-set", "j", "--suite", "true")
        self.ork("task-add", "j", "5", "--title", "t5", "--accept", "")
        self.assertEqual(self.ork("loop", "start", "j", "5").strip(), "L1")

    def test_missing_task_is_a_usage_error(self):
        self.ork("loop", "enqueue", "j", "99", code=2)
        self.ork("loop", "start", "j", "99", code=2)

    def test_entry_gate_api(self):
        from orkloop import queue
        self.assertEqual(queue.BOUND, ("brief_paths", "brief_key", "check_passed"))
        with self.assertRaises(TypeError):
            queue.bind(brief_paths=len)
        with self.assertRaises(TypeError):
            queue.bind(brief_paths=len, brief_key=len, check_passed=len, extra=len)


class Issue360AcceptChecked(EntryGate, Queue):
    """Issue #360: a passed brief-check counts only for the brief and the ACCEPT it ran."""

    NEEDLES = ("has no passing brief-check: run ork brief-check j 5", "ACCEPT")

    def row(self, n):
        return self.sql("SELECT * FROM tasks WHERE job='j' AND n=?", n)

    def stored(self, n):
        return self.sql("SELECT brief_text, brief FROM tasks WHERE job='j' AND n=?", n)[0]

    def file(self, name, text):
        path = os.path.join(self.d, name)
        with open(path, "w") as f:
            f.write(text)
        return path

    def add(self, n, accept, *args, code=0):
        return self.ork("task-add", "j", str(n), "--title", "new title", "--accept", accept, *args, code=code)

    def test_a_changed_accept_needs_a_new_check(self):
        self.brief(5)
        self.brief(5, add_accept="test -f nope", check=None)
        self.refused(5, *self.NEEDLES)
        self.ork("brief-check", "j", "5")
        self.assertEqual(self.enqueue(5), 1)

    def test_b_the_checked_accept_restored_still_counts(self):
        self.brief(5)
        self.brief(5, add_accept="test -f nope", check=None)
        self.brief(5, check=None)
        self.assertEqual(self.enqueue(5), 1)

    def test_c_a_failed_check_of_the_new_accept_keeps_the_gate_closed(self):
        self.brief(5)
        self.brief(5, add_accept="true", check=1)
        self.refused(5, *self.NEEDLES)

    def test_d_task_add_without_brief_keeps_the_stored_brief(self):
        self.brief(5)
        before = self.stored(5)
        self.add(5, "test -f nope")
        self.assertEqual(self.stored(5), before)
        self.refused(5, *self.NEEDLES)

    def test_d_an_empty_brief_is_a_usage_error(self):
        self.brief(5)
        before = self.row(5)
        for path in ("", self.file("empty.md", ""), self.file("blank.md", " \n\t\n")):
            out = self.add(5, "false", "--brief", path, code=2)
            self.assertNotIn("Traceback", out, path)
            self.assertEqual(self.row(5), before, path)

    def test_e_a_live_loop_keeps_the_accept(self):
        self.brief(5)
        self.assertEqual(self.enqueue(5), 1)
        path = self.stored(5)[1]
        with open(path) as f:
            content = f.read()
        before = self.row(5)
        other = self.file("other.md", "ROLE: implement\nTASK: other\nEDIT: a.txt\nCREATE: none\nACCEPT: true\n")
        for state in ("queued", "paused", "parked"):
            self.sql("UPDATE loops SET state=? WHERE id=1", state)
            out = self.add(5, "true", "--brief", other, code=3)
            for needle in ("j T5", "L1", "ork loop cancel L1"):
                self.assertIn(needle, out, state)
            self.assertEqual(self.row(5), before, state)
            with open(path) as f:
                self.assertEqual(f.read(), content, state)
        self.sql("UPDATE loops SET state='queued' WHERE id=1")
        self.brief(5, task="change a again", check=None)
        self.assertIn("change a again", self.stored(5)[0])
        self.ork("loop", "cancel", "L1")
        self.add(5, "true")
        self.assertEqual(self.sql("SELECT accept FROM tasks WHERE job='j' AND n=5"), [("true",)])

    def test_e_a_null_accept_equals_an_empty_one(self):
        self.assertEqual(self.enqueue(1), 1)
        self.sql("UPDATE tasks SET accept=NULL WHERE job='j' AND n=1")
        self.add(1, "")

    def test_f_a_check_under_the_old_key_does_not_count(self):
        self.brief(5, check=None)
        self.sql("INSERT INTO checks VALUES('j', 5, 'brief', ?, 1, 'ok', '2100-01-01 00:00')",
                 ork.brief_hash(self.stored(5)[0]))
        self.refused(5, *self.NEEDLES)

    def test_g_the_key_covers_brief_and_accept(self):
        text = "ROLE: implement\n"
        self.assertEqual(ork.brief_key(text, None), ork.brief_key(text, ""))
        self.assertEqual(ork.brief_key(text, "true"), ork.brief_hash(text + "\0true"))
        self.assertNotEqual(ork.brief_key(text, None), ork.brief_hash(text))
        self.assertNotEqual(ork.brief_key(text, "true"), ork.brief_key(text, "false"))
        self.brief(5, check=None)
        self.assertIn(f"hash {ork.brief_hash(self.stored(5)[0])}", self.ork("brief-check", "j", "5"))

    def test_the_check_records_the_accept_it_ran(self):
        script = self.file("swap.py", "import sqlite3, sys\n"
                                      "c = sqlite3.connect(sys.argv[1])\n"
                                      "c.execute(\"UPDATE tasks SET accept='false' WHERE job='j' AND n=5\")\n"
                                      "c.commit()\n"
                                      "sys.exit(1)\n")
        db = os.path.join(self.env["ORK_STATE"], "ork.db")
        accept = shlex.join([sys.executable, script, db])
        self.brief(5, add_accept=accept)
        self.assertEqual(self.sql("SELECT accept FROM tasks WHERE job='j' AND n=5"), [("false",)])
        self.assertEqual(self.sql("SELECT key, ok FROM checks WHERE kind='brief' ORDER BY rowid DESC LIMIT 1"),
                         [(ork.brief_key(self.stored(5)[0], accept), 1)])
        self.refused(5, *self.NEEDLES)


class Issue368GateSettings(EntryGate, Queue):
    """Issue #368: enqueue and start refuse a task whose brief, ACCEPT, SUITE, SETUP or a gate setting is not what
    its last passing brief-check saw."""

    KEYS = ("loop.tdd", "loop.hidden_ratio", "loop.property_tests", "loop.property_lib", "loop.acceptance",
            "loop.mutation.cmd", "loop.mutation.min_score", "loop.mutation.score_regex", "loop.suite_junit_cmd",
            "loop.canary_template", "loop.test_globs", "loop.protected_globs", "loop.review.cmd",
            "loop.acceptance.cmd", "loop.judge.cmd")
    UNCHECKED = "has no passing brief-check: run ork brief-check j 5"

    def setUp(self):
        super().setUp()
        self.plan("--suite", "true")
        self.plan("--setup", "true")

    def plan(self, *args):
        self.ork("plan-set", "j", *args)

    def line(self, names, given=""):
        hint = (f" (brief-check does not see --set: leave out {given} or set it with ork task-set j 5 --loop first)"
                if given else "")
        return f"- changed since the last passing brief-check: {names}; run ork brief-check j 5{hint}\n"

    def check(self):
        self.ork("brief-check", "j", "5")

    def enters(self, *args, n=5, cmd="enqueue"):
        lid = int(self.ork("loop", cmd, "j", str(n), *args).strip()[1:])
        self.assertEqual(len(self.rows(n)[0]), 1)
        self.ork("loop", "cancel", f"L{lid}")
        self.sql("DELETE FROM loops WHERE id=?", lid)

    def seen(self):
        return self.sql("SELECT key, ok, detail FROM checks WHERE job='j' AND n=5 AND kind='brief-seen'"
                        " ORDER BY rowid")

    def test_a_suite_and_setup(self):
        self.brief(5)
        for names, changes in (("SUITE", (("--suite", "test -d ."),)), ("SETUP", (("--setup", "touch .pwned"),)),
                               ("SUITE, SETUP", (("--suite", "test -d ."), ("--setup", "touch .pwned")))):
            with self.subTest(names=names):
                for change in changes:
                    self.plan(*change)
                self.refused(5, self.line(names))
                self.plan("--suite", "true")
                self.plan("--setup", "true")
                self.enters()
        self.plan("--suite", "test -d .")
        self.plan("--setup", "touch .pwned")
        self.check()
        self.enters()
        self.enters(cmd="start")

    def test_b_every_gate_setting(self):
        self.brief(5)
        for key in self.KEYS:
            with self.subTest(key=key):
                self.plan("--loop", f"{key}=changed")
                self.refused(5, self.line(key))
                self.check()
                self.enters()

    def test_b_the_effective_value_counts(self):
        self.brief(5)
        self.ork("config-set", "loop.tdd", "on")
        self.refused(5, self.line("loop.tdd"))
        self.ork("task-set", "j", "5", "--loop", "loop.tdd=auto")
        self.enters()
        self.ork("config-set", "loop.tdd", "auto")
        self.ork("task-set", "j", "5", "--loop", "loop.tdd=off")
        self.refused(5, self.line("loop.tdd"))

    def test_c_set_of_a_gate_setting(self):
        self.brief(5)
        for key, value in (("loop.tdd", "off"), ("loop.hidden_ratio", "0.9"), ("loop.property_tests", "off"),
                           ("loop.property_lib", "other"), ("loop.acceptance", "off")):
            with self.subTest(key=key):
                self.refused(5, self.line(key, key), sets=[f"{key}={value}"])
        for cmd in ("enqueue", "start"):
            self.enters("--set", "loop.tdd=auto", "--set", "loop.max_rounds=2", cmd=cmd)
        self.plan("--suite", "test -d .")
        self.refused(5, self.line("SUITE, loop.tdd, loop.acceptance", "loop.tdd, loop.acceptance"),
                     sets=["loop.acceptance=off", "loop.tdd=off"])

    def test_d_what_is_not_compared(self):
        self.brief(5)
        self.plan("--loop", "loop.max_rounds=7")
        self.enters()
        self.plan("--suite", "test -d .")
        self.enters("--set", "loop.tdd=off", n=1)

    def test_e_the_last_passing_check_counts(self):
        self.brief(5)
        self.brief(5, task="change a again")
        self.brief(5, check=None)
        self.refused(5, self.line("the brief or ACCEPT"))

    def test_e_a_failed_check_is_not_seen(self):
        self.brief(5)
        self.plan("--suite", "test -d .")
        before = self.seen()
        self.brief(5, accept="true", check=1)
        self.assertEqual(self.seen(), before)
        self.brief(5, check=None)
        self.refused(5, self.line("SUITE"))

    def test_e_a_changed_brief_or_accept_is_unchecked(self):
        self.brief(5)
        self.brief(5, task="change a again", check=None)
        self.refused(5, self.UNCHECKED)
        self.brief(5, add_accept="test -f nope", check=None)
        self.refused(5, self.UNCHECKED)

    def test_f_a_check_without_a_seen_row(self):
        self.brief(5)
        self.sql("DELETE FROM checks WHERE kind='brief-seen'")
        self.refused(5, "- the last passing brief-check did not record SUITE, SETUP and the gate settings: run ork "
                        "brief-check j 5\n")
        self.check()
        self.enters()

    def test_g_the_check_records_the_values_from_its_start(self):
        script = os.path.join(self.d, "swap.py")
        with open(script, "w") as f:
            f.write("import sqlite3, sys\n"
                    "c = sqlite3.connect(sys.argv[1])\n"
                    "c.execute(\"UPDATE jobs SET suite='false' WHERE id='j'\")\n"
                    "c.execute(\"UPDATE tasks SET loop_config=? WHERE job='j' AND n=5\", ('{\"loop.tdd\": \"on\"}',))\n"
                    "c.commit()\n"
                    "sys.exit(1)\n")
        db = os.path.join(self.env["ORK_STATE"], "ork.db")
        self.brief(5, add_accept=shlex.join([sys.executable, script, db]))
        self.assertEqual(self.sql("SELECT suite FROM jobs WHERE id='j'"), [("false",)])
        self.refused(5, self.line("SUITE, loop.tdd"))

    def test_the_seen_row(self):
        self.plan("--suite", "  true  ")
        self.brief(5, check=None)
        events = self.sql("SELECT kind, detail FROM events ORDER BY rowid")
        self.check()
        self.assertEqual(self.sql("SELECT kind, detail FROM events ORDER BY rowid")[len(events):],
                         [("brief-passed", "ok")])
        text = self.sql("SELECT brief_text FROM tasks WHERE job='j' AND n=5")[0][0]
        digest = ork.brief_key(text, "false")
        self.assertEqual(self.sql("SELECT key, ok, detail FROM checks WHERE kind='brief'"), [(digest, 1, "ok")])
        [(key, ok, detail)] = self.seen()
        self.assertEqual((key, ok), (digest, 1))
        cfg = json.loads(self.ork("loop", "config", "j", "5", "--json"))
        self.assertEqual(json.loads(detail),
                         dict({k: cfg[k]["value"] for k in self.KEYS}, SUITE="true", SETUP="true"))

    def test_gate_keys(self):
        from orkloop.config import GATE_KEYS, LOOP_KEYS
        self.assertEqual(GATE_KEYS, self.KEYS)
        self.assertEqual([k for k in GATE_KEYS if k not in LOOP_KEYS], [])

    def test_gate_values(self):
        from orkloop import queue
        texts = (None, "", "  ", "make test", " \tmake test\n", "a  b ")
        for suite, setup in itertools.product(texts, repeat=2):
            cfg = {k: (f"value {i}", "P") for i, k in enumerate(self.KEYS + ("loop.max_rounds",))}
            values = queue.gate_values({"suite": suite, "setup": setup}, cfg)
            self.assertEqual(list(values), ["SUITE", "SETUP", *self.KEYS])
            self.assertEqual((values["SUITE"], values["SETUP"]), ((suite or "").strip(), (setup or "").strip()))
            self.assertEqual([values[k] for k in self.KEYS], [cfg[k][0] for k in self.KEYS])
            other = {k: (v, "S") for k, (v, _) in cfg.items()}
            self.assertEqual(queue.gate_values({"suite": suite, "setup": setup}, other), values)


class Issue360OpenAttempt(Base):
    """Issue #360: a task's ACCEPT cannot change under an open attempt, and a kept attempt needs a passed check."""

    landing = "local"
    ACCEPT = "test -f src/t1.txt"

    def sql(self, q, *args):
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        try:
            rows = c.execute(q, args).fetchall()
            c.commit()
            return rows
        finally:
            c.close()

    def add(self, accept=ACCEPT, code=0):
        return self.ork("task-add", "j", "1", "--title", "task 1", "--accept", accept, "--brief", self.brief,
                        code=code)

    def row(self):
        return self.sql("SELECT * FROM tasks WHERE job='j' AND n=1")

    def state(self, aid):
        return self.sql("SELECT state FROM attempts WHERE id=?", aid)[0][0]

    def brief_text(self):
        with open(self.brief) as f:
            return f.read()

    def set_state(self, aid, state):
        self.ork("attempt-set", aid, "--state", state)

    def assert_verifies_the_first_accept(self, aid):
        out = self.ork("verify", aid)
        self.assertIn(f"$ {self.ACCEPT}", out)
        self.assertIn("VERIFIED", out)
        self.assertNotIn("$ true", out)

    def assert_verify_refused(self, aid):
        out = self.ork("verify", aid, code=3)
        self.assertIn("ork brief-check j 1", out)
        self.assertNotIn("$ true", out)
        self.assertNotIn("VERIFY FAILED", out)
        self.assertEqual(self.state(aid), "kept")

    def worked(self):
        self.task(1)
        at = self.start(1)
        self.work(at["wt"], "src/t1.txt")
        return at

    def test_h_an_attempt_before_dispatch_keeps_the_accept(self):
        self.task(1)
        self.ork("brief-check", "j", "1")
        aid = json.loads(self.ork("attempt-new", "j", "1"))["attempt"]
        before = self.row()
        out = self.add("true", code=3)
        self.assertIn(f"ork attempt-set {aid} --state failed", out)
        self.assertEqual(self.row(), before)
        self.ork("dispatch", aid)
        digest = ork.brief_hash(self.brief_text())
        self.assertEqual(self.sql("SELECT hash FROM dispatches"), [(digest,)])
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='dispatch'")
        self.assertIn(digest, detail)

    def test_work_by_hand_reads_no_gate_setting(self):
        self.task(1)
        self.ork("brief-check", "j", "1")
        at = json.loads(self.ork("attempt-new", "j", "1"))
        self.ork("plan-set", "j", "--suite", "test -d src")
        self.ork("plan-set", "j", "--setup", "true")
        self.ork("plan-set", "j", "--loop", "loop.tdd=off")
        self.ork("dispatch", at["attempt"])
        self.work(at["wt"], "src/t1.txt")
        self.set_state(at["attempt"], "kept")
        out = self.ork("verify", at["attempt"])
        self.assertIn("$ test -d src", out)
        self.assertIn("VERIFIED", out)

    def test_i_dispatch_needs_a_check_of_the_current_accept(self):
        self.task(1)
        self.ork("brief-check", "j", "1")
        self.add("true")
        aid = json.loads(self.ork("attempt-new", "j", "1"))["attempt"]
        out = self.ork("dispatch", aid, code=3)
        self.assertIn("has not passed a brief-check with its current ACCEPT", out)
        self.assertIn(f"(hash {ork.brief_hash(self.brief_text())})", out)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM dispatches"), [(0,)])

    def test_j_dispatched_and_approved_attempts_keep_the_accept(self):
        at = self.worked()
        aid = at["attempt"]
        before = self.row()
        self.assertIn(aid, self.add("true", code=3))
        self.assertEqual(self.row(), before)
        self.assert_verifies_the_first_accept(aid)
        self.review(aid, "--round", "1", "--verdict", "pass")
        self.assertEqual(self.state(aid), "approved")
        self.assertIn(aid, self.add("true", code=3))
        self.set_state(aid, "failed")
        self.add("true")

    def test_k_accept_changed_before_the_attempt_is_kept(self):
        at = self.worked()
        aid = at["attempt"]
        self.set_state(aid, "failed")
        self.add("true")
        self.set_state(aid, "kept")
        self.assert_verify_refused(aid)
        dirty = os.path.join(at["wt"], "left.txt")
        with open(dirty, "w") as f:
            f.write("x\n")
        self.assert_verify_refused(aid)
        os.remove(dirty)
        self.add()
        self.sql("INSERT INTO checks VALUES('j', 1, 'brief', ?, 0, 'no', '2100-01-01 00:00')",
                 ork.brief_key(self.brief_text(), self.ACCEPT))
        self.assert_verify_refused(aid)
        self.sql("DELETE FROM checks WHERE ok=0")
        self.assert_verifies_the_first_accept(aid)

    def test_k_accept_changed_after_the_attempt_is_kept(self):
        aid = self.worked()["attempt"]
        self.set_state(aid, "kept")
        self.add("true")
        self.assert_verify_refused(aid)
        self.add()
        self.assert_verifies_the_first_accept(aid)

    def test_k_a_kept_attempt_of_a_never_checked_task_verifies(self):
        self.task(1)
        at = json.loads(self.ork("attempt-new", "j", "1"))
        self.work(at["wt"], "src/t1.txt")
        self.set_state(at["attempt"], "kept")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM checks WHERE kind='brief'"), [(0,)])
        self.assert_verifies_the_first_accept(at["attempt"])

    def test_a_live_attempt_with_a_changed_brief_verifies(self):
        aid = self.worked()["attempt"]
        with open(self.brief, "a") as f:
            f.write("NOTE: more\n")
        self.add()
        self.assert_verifies_the_first_accept(aid)

    def test_live_work(self):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE loops(id INTEGER PRIMARY KEY, job TEXT, n INTEGER, state TEXT)")
        c.execute("CREATE TABLE attempts(id TEXT, job TEXT, n INTEGER, a INTEGER, role TEXT, state TEXT)")
        self.assertIsNone(ork.live_work(c, "j", 1))
        c.execute("INSERT INTO attempts VALUES('j/T1.1', 'j', 1, 1, 'implement', 'failed')")
        c.execute("INSERT INTO attempts VALUES('j/T1.2', 'j', 1, 2, 'review', 'live')")
        self.assertIsNone(ork.live_work(c, "j", 1))
        c.execute("INSERT INTO attempts VALUES('j/T1.3', 'j', 1, 3, 'implement', 'live')")
        for state in ork.OPEN_STATES:
            c.execute("UPDATE attempts SET state=? WHERE id='j/T1.3'", (state,))
            self.assertEqual(ork.live_work(c, "j", 1), "j/T1.3", state)
        c.execute("INSERT INTO loops VALUES(7, 'j', 1, 'queued')")
        for state in ("queued", "running", "paused", "parked", "waiting:merge"):
            c.execute("UPDATE loops SET state=?", (state,))
            self.assertEqual(ork.live_work(c, "j", 1), "L7", state)
        for state in ("done", "cancelled"):
            c.execute("UPDATE loops SET state=?", (state,))
            self.assertEqual(ork.live_work(c, "j", 1), "j/T1.3", state)


class Listing(Queue):
    def test_json_matches_the_schemas(self):
        proc = self.env["ORK_PROC_ROOT"]
        for pid, comm, cg in (("101", "claude", "0::/user.slice/user-1000.slice/app.slice/term.scope\n"),
                              ("102", "claude", "0::/user.slice/user-1000.slice/user@1000.service/ork.slice/"
                                                "ork-L1-u1.scope\n"),
                              ("103", "bash", "0::/user.slice/x.scope\n")):
            os.makedirs(os.path.join(proc, pid))
            for name, text in (("comm", comm + "\n"), ("cgroup", cg)):
                with open(os.path.join(proc, pid, name), "w") as f:
                    f.write(text)
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.enqueue(2)
        self.start(3, "green")
        self.sql("UPDATE loops SET state='parked', park_reason='question' WHERE id=3")
        self.tick()
        out = self.loops()
        self.assertEqual(schema_errors(schema("cli-loops.json"), out), [])
        self.assertEqual(out["unmanaged_claude"], 1)
        self.assertEqual([(x["id"], x["state"]) for x in out["loops"]], [(1, "running"), (2, "running"),
                                                                          (3, "parked")])
        x = out["loops"][0]
        self.assertEqual(x["flags"], ["mutation:off", "tdd:off"])
        self.assertEqual((x["models"]["green"], x["models"]["review"]), ("sonnet", "opus"))
        self.assertEqual(x["last_event"]["kind"], "unit-start")
        for lid in (1, 2, 3):
            show = self.show(lid)
            self.assertEqual(schema_errors(schema("cli-loop-show.json"), show), [], lid)
        self.assertIn("L1 j T1  contract/running", self.ork("loops"))
        self.assertIn("unmanaged claude processes: 1", self.ork("loops"))

    def test_tdd_flag_follows_the_baseline(self):
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=pytest --junitxml={junit}")
        self.start(1)
        self.assertEqual(self.loops()["loops"][0]["flags"], ["mutation:off", "tdd:off"])
        self.sql("INSERT INTO baseline(loop, base, test_ids, failing, count) VALUES(1, 'b', '[]', '[]', 0)")
        self.assertEqual(self.loops()["loops"][0]["flags"], ["mutation:off"])

    def test_corrupt_config_still_lists(self):
        self.start(1)
        self.sql("UPDATE loops SET config='{not json' WHERE id=1")
        out = self.loops()
        self.assertEqual(schema_errors(schema("cli-loops.json"), out), [])
        self.assertEqual((out["loops"][0]["models"], out["loops"][0]["flags"]), ({}, []))


class Issue108ShowFlags(Queue):
    BASELINE = "INSERT INTO baseline(loop, base, test_ids, failing, count) VALUES(1, 'b', '[]', '[]', 0)"

    def head(self):
        return self.ork("loop", "show", "L1").splitlines()[0]

    def test_flags_end_the_header(self):
        self.start(1)
        self.assertEqual(self.show(1)["flags"], ["mutation:off", "tdd:off"])
        self.assertTrue(self.head().endswith("  [mutation:off tdd:off]"))

    def test_tdd_flag_follows_the_baseline(self):
        self.start(1)
        self.sql(self.BASELINE)
        self.assertNotIn("tdd:off", self.ork("loop", "show", "L1"))
        self.assertTrue(self.head().endswith("  [mutation:off]"))

    def test_suffix_equals_the_loops_listing(self):
        self.start(1)
        suffix = re.search(r"  \[[^\]]*\]$", self.head()).group()
        [line] = [ln for ln in self.ork("loops").splitlines() if ln.startswith("L1 ")]
        self.assertTrue(line.endswith(suffix))
        self.sql("UPDATE loops SET state='waiting:admission' WHERE id=1")
        self.assertTrue(self.head().endswith("  [mutation:off tdd:off waiting:admission]"))

    def test_no_flags_no_suffix(self):
        self.ork("plan-set", "j", "--loop", "loop.mutation.cmd=true")
        self.start(1)
        self.sql(self.BASELINE)
        self.assertEqual(self.show(1)["flags"], [])
        head = self.head()
        self.assertNotIn("[", head)
        self.assertRegex(head, r"updated \S+ \S+$")

    def test_only_the_header_carries_the_flags(self):
        self.start(1)
        lines = self.ork("loop", "show", "L1").splitlines()
        self.assertEqual(lines[1], "  dossier " + self.show(1)["dossier_path"])
        self.assertEqual([ln for ln in lines if "mutation:off" in ln], [lines[0]])

    def test_red_role_wording(self):
        text = " ".join(role_text("red").split())
        self.assertIn("Every criterion whose proof is not manual (test, cmd and output alike) needs at least one "
                      "test; ork's redcheck refuses red otherwise (T4).", text)
        self.assertNotIn("unless its `proof`", text)


class Service(Queue):
    def test_units(self):
        self.ork("config-set", "notify.cmd", "notify-send ork \"$ORK_NOTIFY_REASON\" 100%")
        out = self.ork("loop", "runner", "--units")
        runner, notify = out.split("# ~/.config/systemd/user/ork-notify@.service\n")
        self.assertTrue(runner.startswith("# ~/.config/systemd/user/ork-loop-runner.service\n"))
        for line in ("Type=notify", "WatchdogSec=300", "Restart=on-failure", "OnFailure=ork-notify@%n.service",
                     f"Environment=PATH={self.env['PATH'].replace('%', '%%')}", "Environment=XDG_RUNTIME_DIR="):
            self.assertIn("\n" + line, runner)
        self.assertIn(" loop runner\n", runner)
        self.assertNotIn("Slice=", out)
        self.assertNotIn("--once", out)
        self.assertIn("\nType=oneshot\n", notify)
        self.assertIn("\nEnvironment=PATH=", notify)
        self.assertIn("\nEnvironment=XDG_RUNTIME_DIR=", notify)
        self.assertIn("\nExecStart=/bin/sh -c 'notify-send ork \"$$ORK_NOTIFY_REASON\" 100%%'\n", notify)

    def test_environment_keeps_dollar(self):
        self.env["ORK_STATE"] = os.path.join(self.d, "st$te%")
        out = self.ork("loop", "runner", "--units")
        self.assertIn(f"\nEnvironment=ORK_STATE='{self.d}/st$te%%'\n", out)

    def notify_socket(self):
        path = os.path.join(self.d, "notify.sock")
        s = test_loop.unix_socket(self, socket.SOCK_DGRAM)
        self.addCleanup(s.close)
        s.bind(path)
        s.settimeout(test_loop.WAIT)
        self.env["NOTIFY_SOCKET"] = path
        return s

    def test_forever_runner_notifies(self):
        s = self.notify_socket()
        self.ork("config-set", "loop.tick_s", "0.05")
        self.hold_start_steps()
        self.enqueue(1)
        self.seed_check()
        p = self.spawn(sys.executable, test_loop.ORK, "loop", "runner")
        self.assertEqual(s.recv(256), b"READY=1")
        self.assertEqual(s.recv(256), b"WATCHDOG=1")
        self.assertEqual(s.recv(256), b"WATCHDOG=1")
        self.assertIsNone(p.poll())
        self.assertEqual(self.loop_row()[:2], ("start", "running"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-start'"), [(1,)])


class Issue97ShowAndStatus(Steps):
    OFFSET = 5 * 3600 + 1800
    UTC_TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
    LOCAL_TS = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d")

    def setUp(self):
        super().setUp()
        self.env["TZ"] = "IST-5:30"

    def local(self, ts):
        t = calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")) + self.OFFSET
        return time.strftime("%Y-%m-%d %H:%M", time.gmtime(t))

    def step_and_round(self):
        aid = self.started()[0]
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.tick()
        self.round(1, 2)
        return aid

    def status_lines(self):
        return self.ork("status", "j").splitlines()

    def test_text_has_no_none_and_step_lines_omit_session_and_config_dir(self):
        self.step_and_round()
        text = self.ork("loop", "show", "L1")
        self.assertNotIn("None", text)
        lines = text.splitlines()
        [step] = [ln for ln in lines if ln.startswith("  u1 ")]
        self.assertNotIn("session ", step)
        self.assertNotIn("config dir", lines[lines.index(step) + 1])
        units = {u["seq"]: u for u in self.show()["units"]}
        [rnd] = [ln for ln in lines if ln.startswith("  u2 ")]
        self.assertIn(f"u2 round contract {units[2]['model']} ", rnd)
        self.assertIn(f"session {units[2]['session']}", rnd)
        self.assertIn(f"config dir {units[2]['config_dir']}", lines[lines.index(rnd) + 1])

    def test_times_are_local_in_the_loop_line_format(self):
        self.step_and_round()
        text = self.ork("loop", "show", "L1")
        self.assertIsNone(self.UTC_TS.search(text))
        first = text.splitlines()[0]
        for word in ("started", "updated"):
            self.assertRegex(first, rf"{word} \d{{4}}-\d\d-\d\d \d\d:\d\d(\s|$)")
        for u in self.show()["units"]:
            ended = self.local(u["ended"]) if u["ended"] else "-"
            self.assertIn(f"{self.local(u['started'])} -> {ended}", text)
            self.assertNotEqual(self.local(u["started"]), u["started"])
            self.assertRegex(self.local(u["started"]), self.LOCAL_TS)

    def test_json_keeps_stored_utc_and_keys(self):
        self.step_and_round()
        keys = {"seq", "kind", "role", "model", "session", "config_dir", "outcome", "usd", "tokens", "peak_bytes",
                "started", "ended", "compacted", "runner_build"}
        data = self.show()
        for u in data["units"]:
            self.assertEqual(set(u), keys)
            self.assertRegex(u["started"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        step = data["units"][0]
        self.assertEqual((step["model"], step["session"], step["config_dir"]), (None, None, None))

    def test_parked_loop_waits_on_you_and_running_loop_is_running(self):
        aid = self.step_and_round()
        running = [ln for ln in self.status_lines() if ln.startswith("Running: ")]
        phase, state = self.loop_row()[:2]
        self.assertEqual(state, "running")
        self.assertEqual(running, [f"Running: L1 j T1 {phase}/running"])
        self.assertFalse([ln for ln in self.status_lines() if aid in ln])
        self.sql("UPDATE loops SET state='parked', park_reason='blocked-max'")
        lines = self.status_lines()
        self.assertIn(f"Waiting on you: L1 j T1 {phase}/parked (blocked-max)", lines)
        self.assertFalse([ln for ln in lines if ln.startswith("Running:")])
        self.assertFalse([ln for ln in lines if aid in ln])

    def test_done_and_cancelled_loops_print_no_loop_line(self):
        aid = self.step_and_round()
        for phase, state in (("done", "done"), ("red", "cancelled")):
            self.sql("UPDATE loops SET phase=?, state=?", phase, state)
            lines = self.status_lines()
            self.assertFalse([ln for ln in lines if " L1 " in f" {ln} " or ln.startswith("L1 ")])
            self.assertIn(f"Running: {aid} | {self.sql('SELECT note FROM attempts')[0][0] or ''} [live]", lines)


class Issue234RunnerBuild(Steps):
    copy_ork = False
    GIT = ("git", "-c", "user.name=t", "-c", "user.email=t@t")

    def setUp(self):
        super().setUp()
        self.outer = os.path.join(self.d, "outer")
        os.makedirs(self.outer)
        run(*self.GIT, "init", "-q", "-b", "main", self.outer)
        with open(os.path.join(self.outer, "o.txt"), "w") as f:
            f.write("o\n")
        run(*self.GIT, "-C", self.outer, "add", "o.txt")
        run(*self.GIT, "-C", self.outer, "commit", "-qm", "outer")
        self.checkout = os.path.join(self.outer, "checkout")
        os.makedirs(self.checkout)
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        for name in ("scripts", "references"):
            shutil.copytree(os.path.join(ROOT, name), os.path.join(self.checkout, name), ignore=ignore)
        with open(os.path.join(self.checkout, "stamp.txt"), "w") as f:
            f.write("one\n")
        self.copy_script = os.path.join(self.checkout, "scripts", "ork.py")
        self.copy_ork = True

    def ork(self, *a, code=0):
        if not self.copy_ork:
            return super().ork(*a, code=code)
        p = subprocess.run([sys.executable, self.copy_script, *a], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, f"ork {' '.join(a)}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def commit_copy(self):
        run(*self.GIT, "init", "-q", "-b", "main", self.checkout)
        run(*self.GIT, "-C", self.checkout, "add", "-A")
        run(*self.GIT, "-C", self.checkout, "commit", "-qm", "copy")
        return run(*self.GIT, "-C", self.checkout, "rev-parse", "HEAD")

    def launch_round(self, n):
        if n > 1:
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
        lid = self.start(n)
        self.tick()
        return lid

    def builds(self, lid):
        return {u["seq"]: u["runner_build"] for u in self.show(lid)["units"]}

    def hang(self):
        self.ork("config-set", "loop.parallel", "2")
        self.scenario("contract", [{"hang": True}, {"hang": True}])

    def test_clean_checkout_records_the_sha_on_every_unit(self):
        sha = self.commit_copy()
        self.started()
        self.scenario("contract", [{"hang": True}])
        self.tick()
        self.assertEqual(self.sql("SELECT seq, kind, runner_build FROM loop_units WHERE loop=1 ORDER BY seq"),
                         [(1, "step", sha), (2, "round", sha)])
        show = self.show()
        self.assertEqual(schema_errors(schema("cli-loop-show.json"), show), [])
        self.assertEqual([u["runner_build"] for u in show["units"]], [sha, sha])
        self.assertNotIn("runner_build", json.dumps(show["claim_rounds"]))
        lines = self.ork("loop", "show", "L1").splitlines()
        for seq in (1, 2):
            [head] = [ln for ln in lines if ln.startswith(f"  u{seq} ")]
            self.assertTrue(head.endswith(f"  build {sha}"), head)

    def test_untracked_is_clean_and_a_tracked_change_is_dirty(self):
        sha = self.commit_copy()
        with open(os.path.join(self.checkout, "untracked.txt"), "w") as f:
            f.write("u\n")
        self.hang()
        self.launch_round(1)
        self.assertEqual(self.builds(1), {1: sha})
        with open(os.path.join(self.checkout, "stamp.txt"), "w") as f:
            f.write("two\n")
        self.launch_round(2)
        self.assertEqual(self.builds(2), {1: f"{sha}+dirty"})

    def test_a_checkout_inside_another_work_tree_or_none_is_unknown(self):
        self.hang()
        self.launch_round(1)
        self.assertEqual(self.builds(1), {1: "unknown"})
        self.env["GIT_CEILING_DIRECTORIES"] = self.outer
        self.launch_round(2)
        self.assertEqual(self.builds(2), {1: "unknown"})

    def test_post_unit_records_the_build(self):
        sha = self.commit_copy()
        self.start(1)
        self.ork("loop", "pause", "L1")
        self.ork("loop", "say", "L1", "a note")
        self.tick()
        self.assertEqual(self.sql("SELECT role, runner_build FROM loop_units WHERE loop IS NULL"), [("post", sha)])

    def test_an_older_row_without_a_build_shows_a_dash(self):
        self.commit_copy()
        self.start(1)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started) VALUES(1, 1, 'step',"
                 " 'start', 'start', 'ork-L1-u1', ?, '2100-01-01T00:00:00Z')", self.udir(1, 1))
        show = self.show()
        self.assertEqual(schema_errors(schema("cli-loop-show.json"), show), [])
        self.assertEqual([u["runner_build"] for u in show["units"]], [None])
        text = self.ork("loop", "show", "L1")
        self.assertNotIn("None", text)
        [head] = [ln for ln in text.splitlines() if ln.startswith("  u1 ")]
        self.assertTrue(head.endswith("  build -"), head)

    def test_runner_start_event_names_the_build(self):
        sha = self.commit_copy()
        self.seed_check()
        self.spawn(sys.executable, self.copy_script, "loop", "runner")
        [(_, detail)] = self.until(lambda: self.sql("SELECT ref, detail FROM events WHERE kind='runner-start'"),
                                     "runner start")
        self.assertTrue(detail.startswith(f"build {sha}; pid "), detail)

    def test_every_insert_site_names_the_build(self):
        found = {}
        for path in sorted(glob.glob(os.path.join(ROOT, "scripts", "orkloop", "*.py"))):
            with open(path) as f:
                tree = ast.parse(f.read())
            hits = [n.value for n in ast.walk(tree)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and "INSERT INTO loop_units(" in n.value]
            if hits:
                found[os.path.basename(path)] = hits
        self.assertEqual(sorted(found), ["claimflow.py", "post.py", "steps.py", "units.py"])
        for name, hits in found.items():
            self.assertEqual(len(hits), 1, name)
            self.assertIn("runner_build", hits[0].split(")")[0], name)


if __name__ == "__main__":
    unittest.main()
