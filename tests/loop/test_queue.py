#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/queue.py.
Run: python3 -I tests/loop/test_queue.py -v"""
import itertools
import json
import os
import shlex
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import queue
from orkloop.plan import tasks
from orkloop.round import prompt
from orkloop.state import briefs, config, core


class Issue364Gate(harness.ProofBase):
    unseen = "the proof of S-1 was not seen failing on the base: run ork brief-check j 1"

    def refused(self, message, n=1):
        for verb in ("enqueue", "start"):
            self.assertIn(message, self.ork("loop", verb, "j", str(n), code=3))
        self.assertEqual(self.q("SELECT * FROM loops"), [])

    def checked(self):
        self.task(("S-1", self.red_proof))
        self.check()

    def add_row(self, ok, key=None):
        self.q("INSERT INTO checks VALUES('j',1,'proof-red',?,?,?,'2026-01-01 00:00')",
               key or self.key("S-1", self.red_proof), ok, self.base())

    def test_covers_without_a_brief(self):
        self.task(("S-1", self.red_proof), brief=False)
        self.refused(f"the brief does not carry this line: {self.line('S-1', self.red_proof)}")

    def test_proof_changed_after_the_brief(self):
        self.checked()
        self.ork("task-add", "j", "1", "--title", "task 1", "--accept", "test -f src/t1.txt", "--covers",
                 "S-1=test -f src/t9.txt")
        self.refused(f"the brief does not carry this line: {self.line('S-1', 'test -f src/t9.txt')}")

    def test_drop_request_after_the_check(self):
        self.checked()
        self.ork("spec", "drop", "S-1", "--why", "r")
        self.refused("S-1: asks to drop")

    def test_no_row(self):
        self.checked()
        self.q("DELETE FROM checks WHERE kind='proof-red'")
        self.refused(self.unseen)

    def test_newest_row_not_ok(self):
        self.checked()
        self.add_row(0)
        self.refused(self.unseen)

    def test_row_of_another_proof(self):
        self.checked()
        self.q("UPDATE checks SET key=? WHERE kind='proof-red'", self.key("S-1", "other"))
        self.refused(self.unseen)

    def test_enters_after_a_brief_check(self):
        self.checked()
        self.ork("loop", "enqueue", "j", "1")
        self.assertEqual(len(self.q("SELECT * FROM loops")), 1)

    def test_a_newer_ok_row_counts(self):
        self.checked()
        self.add_row(0)
        self.add_row(1)
        self.ork("loop", "enqueue", "j", "1")
        self.assertEqual(len(self.q("SELECT * FROM loops")), 1)

    def test_tasks_without_covers(self):
        self.task()
        self.check()
        self.ork("loop", "enqueue", "j", "1")
        self.task(n=2, brief=False)
        self.ork("loop", "enqueue", "j", "2")
        self.task(n=3, lines=[self.line("S-1", "true")])
        self.assertIn("the brief has a PROOF line that no --covers of the task matches",
                      self.ork("loop", "enqueue", "j", "3", code=3))


class Enqueue(harness.Queue):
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
        self.scenario("distill", [{"out": harness.result(harness.DISTILL)}, {"out": harness.result(harness.DISTILL)}])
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


class Issue121QueueAfter(harness.Queue):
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
        self.assertEqual(prompt.schema_errors(harness.schema("cli-loops.json"), self.loops()), [])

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


class Issue371QueueAfter(harness.Queue):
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
        self.assertIs(core.task_merged, core.task_merged)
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


class Issue126EnqueueGates(harness.EntryGate, harness.Queue):
    """Issue #126: enqueue and start refuse a brief with no scope path, over half the context budget or without a
    passing brief-check, and a task with nothing to verify."""

    def test_brief_less_tasks_enter(self):
        self.assertEqual(self.enqueue(1), 1)
        self.assertEqual(self.ork("loop", "start", "j", "2").strip(), "L2")
        self.assertEqual(self.sql("SELECT brief_text FROM tasks WHERE job='j' AND n IN (1, 2)"), [(None,), (None,)])
        self.assertEqual(len(self.rows(1)[0]), 1)
        self.assertEqual(len(self.rows(2)[0]), 1)
        self.assertEqual(self.ork("loop", "start", "j", "3", "--set", "loop.context_budget=1").strip(), "L3")
        self.assertEqual(self.enqueue(4, "--set", "loop.context_budget=1"), 4)

    def test_a_brief_without_a_scope_path_is_refused(self):
        self.brief(5, edit="none")
        self.refused(5, "the brief has no EDIT: or CREATE: path")

    def test_b_brief_over_half_the_budget_is_refused(self):
        self.brief(5)
        self.refused(5, "over half of loop.context_budget 20", sets=["loop.context_budget=20"])
        self.assertEqual(self.enqueue(5), 1)

    def test_b_budget_that_is_not_an_integer_is_refused(self):
        self.brief(5)
        out = self.ork("loop", "enqueue", "j", "5", "--set", "loop.context_budget=abc", code=2)
        self.assertIn("loop.context_budget must be", out)
        self.sql("UPDATE tasks SET loop_config=? WHERE n=5", json.dumps({"loop.context_budget": "abc"}))
        self.refused(5, "loop.context_budget is not an integer: abc")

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


class Issue360AcceptChecked(harness.EntryGate, harness.Queue):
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
                 briefs.brief_hash(self.stored(5)[0]))
        self.refused(5, *self.NEEDLES)

    def test_g_the_key_covers_brief_and_accept(self):
        text = "ROLE: implement\n"
        self.assertEqual(briefs.brief_key(text, None), briefs.brief_key(text, ""))
        self.assertEqual(briefs.brief_key(text, "true"), briefs.brief_hash(text + "\0true"))
        self.assertNotEqual(briefs.brief_key(text, None), briefs.brief_hash(text))
        self.assertNotEqual(briefs.brief_key(text, "true"), briefs.brief_key(text, "false"))
        self.brief(5, check=None)
        self.assertIn(f"hash {briefs.brief_hash(self.stored(5)[0])}", self.ork("brief-check", "j", "5"))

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
                         [(briefs.brief_key(self.stored(5)[0], accept), 1)])
        self.refused(5, *self.NEEDLES)


class Issue368GateSettings(harness.EntryGate, harness.Queue):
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
                self.plan("--loop", f"{key}={'0.9' if key in ('loop.hidden_ratio', 'loop.mutation.min_score') else 'changed'}")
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
        digest = briefs.brief_key(text, "false")
        self.assertEqual(self.sql("SELECT key, ok, detail FROM checks WHERE kind='brief'"), [(digest, 1, "ok")])
        [(key, ok, detail)] = self.seen()
        self.assertEqual((key, ok), (digest, 1))
        cfg = json.loads(self.ork("loop", "config", "j", "5", "--json"))
        self.assertEqual(json.loads(detail),
                         dict({k: cfg[k]["value"] for k in self.KEYS}, SUITE="true", SETUP="true"))

    def test_gate_keys(self):
        self.assertEqual(config.GATE_KEYS, self.KEYS)
        self.assertEqual([k for k in config.GATE_KEYS if k not in config.LOOP_KEYS], [])

    def test_gate_values(self):
        texts = (None, "", "  ", "make test", " \tmake test\n", "a  b ")
        for suite, setup in itertools.product(texts, repeat=2):
            cfg = {k: (f"value {i}", "P") for i, k in enumerate(self.KEYS + ("loop.max_rounds",))}
            values = queue.gate_values({"suite": suite, "setup": setup}, cfg)
            self.assertEqual(list(values), ["SUITE", "SETUP", *self.KEYS])
            self.assertEqual((values["SUITE"], values["SETUP"]), ((suite or "").strip(), (setup or "").strip()))
            self.assertEqual([values[k] for k in self.KEYS], [cfg[k][0] for k in self.KEYS])
            other = {k: (v, "S") for k, (v, _) in cfg.items()}
            self.assertEqual(queue.gate_values({"suite": suite, "setup": setup}, other), values)


class Issue360OpenAttempt(harness.Base):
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
        digest = briefs.brief_hash(self.brief_text())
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
        self.assertIn(f"(hash {briefs.brief_hash(self.brief_text())})", out)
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
                 briefs.brief_key(self.brief_text(), self.ACCEPT))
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
        self.assertIsNone(tasks.live_work(c, "j", 1))
        c.execute("INSERT INTO attempts VALUES('j/T1.1', 'j', 1, 1, 'implement', 'failed')")
        c.execute("INSERT INTO attempts VALUES('j/T1.2', 'j', 1, 2, 'review', 'live')")
        self.assertIsNone(tasks.live_work(c, "j", 1))
        c.execute("INSERT INTO attempts VALUES('j/T1.3', 'j', 1, 3, 'implement', 'live')")
        for state in tasks.OPEN_STATES:
            c.execute("UPDATE attempts SET state=? WHERE id='j/T1.3'", (state,))
            self.assertEqual(tasks.live_work(c, "j", 1), "j/T1.3", state)
        c.execute("INSERT INTO loops VALUES(7, 'j', 1, 'queued')")
        for state in ("queued", "running", "paused", "parked", "waiting:merge"):
            c.execute("UPDATE loops SET state=?", (state,))
            self.assertEqual(tasks.live_work(c, "j", 1), "L7", state)
        for state in ("done", "cancelled"):
            c.execute("UPDATE loops SET state=?", (state,))
            self.assertEqual(tasks.live_work(c, "j", 1), "j/T1.3", state)


if __name__ == "__main__":
    unittest.main()
