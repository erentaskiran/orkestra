#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/control.py.
Run: python3 -I tests/loop/test_control.py -v"""
import argparse
import contextlib
import fcntl
import io
import itertools
import json
import os
import re
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.attempt import states
from orkloop.loop import control, phase as phase_mod, store
from orkloop.round import inputs
from orkloop.state import core
from orkloop.step import land


class Lifecycle(harness.Queue):
    def test_pause_finishes_the_unit_then_resume(self):
        self.start(1, None, "--set", "loop.tdd=off")
        self.scenario("contract", [{"sleep": 30, "out": harness.result(harness.CONTRACT)}])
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
        self.scenario("distill", [{"out": harness.result(harness.DISTILL)}])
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
        harness.run("git", "-C", self.repo, "worktree", "add", "-q", "-b", "ork/j/T1", wt)
        self.sql("INSERT INTO attempts(id, job, n, a, wt, state) VALUES('j-T1-a1', 'j', 1, 1, ?, 'live')", wt)
        self.sql("UPDATE loops SET attempt='j-T1-a1'")
        dossier = self.show()["dossier_path"]
        self.assertEqual(dossier, os.path.join(self.memory_root(), "repo", "ork", "tasks", "j T1 t.md"))
        os.makedirs(os.path.dirname(dossier))
        with open(dossier, "w") as f:
            f.write("# j T1 t\n")
        self.tick()
        self.active("ork-L1-u1")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, unit, dir) VALUES(1, 9, 'step', 'verify', 'ork-L1-u9', ?)", self.d)
        with open(os.path.join(self.d, "rc"), "w") as f:
            f.write("0\n")
        self.assertEqual(self.ork("loop", "cancel", "L1"), "L1 cancelled; stopped ork-L1-u1; "
                         "systemd does not know ork-L1-u9, which ended or did not start in time\n")
        self.sql("DELETE FROM loop_units WHERE seq=9")
        self.assertIn(["stop"], [c["command"] for c in self.calls("systemctl")])
        self.assertEqual(self.loop_row()[:2], ("green", "cancelled"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("kept",)])
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(os.path.isfile(dossier))
        self.advance(16)
        self.tick()
        self.assertEqual([u["outcome"] for u in self.show()["units"]], ["lost"])
        self.assertEqual(len(self.calls("systemd_run")), 1)

    def test_cancel_holds_no_lock_while_it_asks_systemd(self):
        self.start(1, "green")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, unit, dir) VALUES(1, 9, 'step', 'verify', 'ork-L1-u9', ?)", self.d)
        free = []

        def stop(*_):
            with open(os.path.join(core.STATE, core.lock_name())) as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            free.append(self.loop_row()[1])
            return True
        with mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.env["ORK_STATE"]), \
                mock.patch.object(control.systemd, "loop_stop", stop), contextlib.redirect_stdout(io.StringIO()):
            control.cmd_loop_cancel(argparse.Namespace(loop="L1", move=states.move))
        self.assertEqual(free, ["cancelled"])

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
        loop = phase_mod.loop_transition(loop, "green-blocked", values)
        self.assertEqual((loop["phase"], loop["state"]), ("green", "running"))
        loop = phase_mod.loop_transition(loop, "green-blocked", values)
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


class Issue117Timeouts(harness.Queue):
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


class Issue261RepeatedSet(harness.Queue):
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


class Issue262TinyTimeout(harness.Queue):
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
                self.assertIn("at least 1 second", out)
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
        for value in ("0.0167", "0.5", "525600"):
            out = self.ork("loop", "resume", "L1", "--set", f"loop.step_timeout_min={value}")
            self.assertIn(f"L1 loop.step_timeout_min = {value}", out)
            self.assertEqual(self.show()["config"]["loop.step_timeout_min"], {"value": value, "level": "resume"})


class Issue494BlockedHead(harness.RepairRedCI):
    """#494: a head whose newest review blocked goes on to land only by a person's `--phase land`, and that is recorded."""

    def test_acceptance_is_refused_and_land_is_recorded(self):
        aid = self.red_ci_after_real_rounds()
        [(head,)] = self.sql("SELECT head FROM attempts")
        seen = [{"criterion": "K1", "manual": "m"}]
        self.scenario("review", [harness.review("pass", coverage=seen),
                                 harness.review("block", harness.finding("F1"), coverage=seen)])
        self.set_checks(harness.GREEN)
        self.sql("UPDATE loops SET blocked_rounds=9, judged_at_max=1")
        self.ork("loop", "resume", "L1", "--phase", "review")
        self.drive()
        parked, reviews = ("review", "parked", "max-rounds"), self.sql("SELECT * FROM reviews")
        config = self.sql("SELECT config FROM loops")
        seq = max(seq for seq, _, role, _ in self.units() if role == "review")
        block = f"the block of review L1 u{seq} at {head[:12]} (open blockers: F1)"
        self.assertEqual(self.loop_row()[:3], parked)
        self.assertIn(f"L1 cannot resume in acceptance past {block}; --phase green repairs it, --phase review reviews it "
                      "again, --phase land merges it all the same",
                      self.ork("loop", "resume", "L1", "--phase", "acceptance", "--add-rounds", "3", code=3))
        self.assertEqual((self.loop_row()[:3], self.state_of_attempt()), (parked, "verified"))
        self.assertEqual((self.sql("SELECT * FROM reviews"), self.sql("SELECT config FROM loops")), (reviews, config))
        said = f"ork loop resume L1 --phase land overrides {block}"
        self.assertEqual(self.ork("loop", "resume", "L1", "--phase", "land"),
                         f"{said}; ork status lists it as a skipped review\nL1 resumed\n")
        self.assertIn(f"Decided for you: {aid} review skipped: {said}\n", self.ork("status"))
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='review-skipped'"), [(aid, said)])
        self.drive()
        self.assert_merged()

    def test_what_a_resume_overrides(self):
        """Only an open block of the verified head, or a last block before a head that no review saw."""
        aid, _, head = self.approved()
        blocker, block, other = [{"id": "F1"}], ("block", head), harness.OTHER_HEAD
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            loop = c.execute("SELECT * FROM loops").fetchone()
            for name, reviews, blockers, past in (
                    ("block", [("pass", head), block], blocker, True),
                    ("a pass after it", [block, ("pass", head)], blocker, False),
                    ("overridden before", [block, ("skipped", head)], blocker, False),
                    ("overruled by the judge", [block], [], False),
                    ("a repair that no review saw", [("pass", other), ("block", other)], blocker, True),
                    ("an override of the head before the repair", [("block", other), ("skipped", other)], blocker, True),
                    ("a repair after a judge overruled the block", [("pass", other), ("block", other)], [], True),
                    ("back at a head that passed", [("pass", head), ("block", other)], blocker, False)):
                for phase in ("acceptance", "land", "review", "green"):
                    with self.subTest(name, phase=phase):
                        c.execute("DELETE FROM reviews")
                        c.executemany("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, ?, 'L1 u4', ?)",
                                      [(aid, *r) for r in reviews])
                        new = {"phase": phase, "open_blockers": blockers, "reached": ["review", "acceptance"]}
                        if past and phase == "acceptance":
                            with self.assertRaisesRegex(core.Refused, "reviews it again$"):
                                control.past_block(c, loop, new)
                        else:
                            self.assertEqual(bool(control.past_block(c, loop, new)), past and phase == "land")
                        added = c.execute("SELECT verdict, head FROM reviews ORDER BY rowid").fetchall()[len(reviews):]
                        self.assertEqual([tuple(r) for r in added], [("skipped", head)] * (past and phase == "land"))

class Issue537UnseenHead(harness.RepairRedCI):
    """#537: a head that no review saw goes on to land only by a person's `--phase land`, and that is recorded."""

    def test_acceptance_is_refused_and_land_is_recorded(self):
        """A red CI is repaired by a green round, and both reviews of the new head give no answer."""
        aid = self.red_ci_after_real_rounds()
        [(old,)] = self.sql("SELECT head FROM attempts")
        self.scenario("review", [harness.review("pass", coverage=[{"criterion": "K1", "manual": "m"}])]
                      + [{"out": harness.result({"status": "done"})}] * 2)
        self.ork("loop", "resume", "L1", "--phase", "green")
        self.drive()
        [(head,)] = self.sql("SELECT verified_head FROM loops")
        parked, reviews = ("review", "parked", "invalid-twice"), self.sql("SELECT * FROM reviews")
        self.assertEqual((self.loop_row()[:3], head != old), (parked, True))
        [(thread,)] = self.sql("SELECT thread FROM reviews")
        missing = f"the missing review of {head[:12]} (last review: {thread} at {old[:12]})"
        self.assertIn(f"L1 cannot resume in acceptance past {missing}; --phase review reviews it, --phase land merges it all the same",
                      self.ork("loop", "resume", "L1", "--phase", "acceptance", code=3))
        self.assertEqual((self.loop_row()[:3], self.state_of_attempt()), (parked, "verified"))
        self.assertEqual(self.sql("SELECT * FROM reviews"), reviews)
        said = f"ork loop resume L1 --phase land overrides {missing}"
        self.assertEqual(self.ork("loop", "resume", "L1", "--phase", "land"),
                         f"{said}; ork status lists it as a skipped review\nL1 resumed\n")
        self.assertIn(f"Decided for you: {aid} review skipped: {said}\n", self.ork("status"))
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='review-skipped'"), [(aid, said)])
        self.set_checks(harness.GREEN)
        self.drive()
        self.assert_merged()

    def test_what_a_resume_overrides(self):
        """Only the missing review of the head that the land would merge."""
        aid, _, head = self.approved()
        other = harness.OTHER_HEAD
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            for name, reviews, state, now, past in (
                    ("no review", [], "verified", head, "none)"),
                    ("a new head after a pass", [("block", other), ("pass", other)], "verified", head, "L1 u4 at bbbbbbbbbbbb)"),
                    ("a new head after an override", [("skipped", other)], "verified", head, "none)"),
                    ("approved by an older ork", [("pass", other)], "approved", head, "L1 u4 at bbbbbbbbbbbb)"),
                    ("a head that failed its verify since", [], "live", other, ""),
                    ("a pass", [("pass", head)], "verified", head, ""), ("a hand review", [("skipped", head)], "approved", head, ""),
                    ("back at a head that passed", [("pass", head), ("pass", other)], "verified", head, ""),
                    ("another head approved by hand", [("pass", other)], "approved", other, ""),
                    ("its pull request is open", [("skipped", other)], "pr_open", other, ""),
                    ("another head verified by hand", [("pass", other)], "verified", other, "L1 u4 at bbbbbbbbbbbb)"),
                    ("merged by a person", [("pass", other)], "merged", head, ""), ("cleaned", [], "cleaned", head, "")):
                c.execute("UPDATE attempts SET state=?, head=?", (state, now))
                loop = c.execute("SELECT * FROM loops").fetchone()
                for phase in ("acceptance", "land", "review", "green"):
                    with self.subTest(name, phase=phase):
                        c.execute("DELETE FROM reviews")
                        c.executemany("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, ?, 'L1 u4', ?)",
                                      [(aid, *r) for r in reviews])
                        new = {"phase": phase, "open_blockers": [], "reached": ["review", "acceptance"]}
                        if past and phase == "acceptance":
                            with self.assertRaisesRegex(core.Refused, "--phase review reviews it$"):
                                control.past_block(c, loop, new)
                        else:
                            want = f"ork loop resume L1 --phase land overrides the missing review of {head[:12]} (last review: {past}"
                            self.assertEqual(control.past_block(c, loop, new), want if past and phase == "land" else "")
                        added = c.execute("SELECT verdict, head FROM reviews ORDER BY rowid").fetchall()[len(reviews):]
                        self.assertEqual([tuple(r) for r in added], [("skipped", head)] * (past != "" and phase == "land"))


class Issue564RerunReview(harness.RepairRedCI):
    """#564: the review of checks that failed and passed on the rerun (#484), once a land step has asked for it, is skipped
    only by a person's `--phase land`, and that is recorded."""

    def setUp(self):
        super().setUp()
        self.aid, _, self.head = self.approved()
        self.sql("UPDATE attempts SET state='pr_open'")
        self.sql("UPDATE loops SET phase='review', state='parked', park_reason='invalid-twice'")
        self.sql("INSERT INTO events(ts, job, ref, kind, detail) VALUES('t', 'j', 'L1', 'ci-rerun', ?)",
                 f"{self.head} test (3.14): runs 77 jobs 1")
        self.sql("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, 'pass', 'L1 u1', ?)", self.aid, self.head)
        with open(os.path.join(self.d, "out.json"), "w") as f:
            json.dump({"event": "land-ci-went-away", "head": self.head}, f)
        self.what = f"the review of the checks that failed and passed on the rerun (test (3.14)) at {self.head[:12]}"
        self.said = f"ork loop resume L1 --phase land overrides {self.what}"

    def unit(self, seq, role, outcome):
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, outcome, dir) VALUES(1, ?, 'step', ?, ?, ?, ?)",
                 seq, role, role, outcome, self.d)

    def test_acceptance_is_refused_and_land_is_recorded_once(self):
        for seq, role, outcome in ((91, "acceptance", "ok"), (92, "land", "ok"), (93, "review", "invalid"), (94, "review", "invalid")):
            self.unit(seq, role, outcome)
        self.assertIn(f"L1 cannot resume in acceptance past {self.what}; --phase review reviews it, --phase land merges it all the same",
                      self.ork("loop", "resume", "L1", "--phase", "acceptance", code=3))
        self.assertEqual(self.loop_row()[:3], ("review", "parked", "invalid-twice"))
        self.assertEqual(self.ork("loop", "resume", "L1", "--phase", "land"),
                         f"{self.said}; ork status lists it as a skipped review\nL1 resumed\n")
        self.assertIn(f"Decided for you: {self.aid} review skipped: {self.said}\n", self.ork("status"))
        self.sql("UPDATE loops SET state='parked', park_reason='merge-wait-max'")
        self.assertEqual(self.ork("loop", "resume", "L1"), "L1 resumed\n")
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='review-skipped'"), [(self.aid, self.said)])

    def test_what_a_resume_overrides(self):
        """Only a review that a land step asked for and whose verdict is not recorded, of the head that the land merges."""
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            asked, lost, held = ("land", "ok"), ("review", "lost"), ("review", "ok")
            for name, units, change, past in (
                    ("no land step has asked yet", [], "", False),
                    ("asked", [asked], "", True), ("the review was lost", [asked, lost], "", True),
                    ("its verdict is not recorded", [asked, held], "", True),
                    ("verified again", [asked], "UPDATE attempts SET state='verified'", True),
                    ("approved", [asked], "UPDATE attempts SET state='approved'", True),
                    ("reviewed", [asked, lost, held], "INSERT INTO reviews(attempt, verdict, thread, head)"
                     " SELECT id, 'pass', 'L1 u3', head FROM attempts", False),
                    ("no rerun", [asked], "DELETE FROM events WHERE kind='ci-rerun'", False),
                    ("the attempt has another head", [asked], f"UPDATE attempts SET head='{harness.OTHER_HEAD}'", False),
                    ("merged by a person", [asked], "UPDATE attempts SET state='merged'", False)):
                for phase in ("acceptance", "land", "review", "green"):
                    with self.subTest(name, phase=phase):
                        c.execute("DELETE FROM loop_units")
                        c.executemany("INSERT INTO loop_units(loop, seq, kind, role, outcome, dir) VALUES(1, ?, 'step', ?, ?, ?)",
                                      [(n, *u, self.d) for n, u in enumerate(units, 1)])
                        c.execute(change)
                        loop = c.execute("SELECT * FROM loops").fetchone()
                        new = {"phase": phase, "open_blockers": [], "reached": ["review", "acceptance"]}
                        if past and phase == "acceptance":
                            with self.assertRaisesRegex(core.Refused, "--phase review reviews it$"):
                                control.past_block(c, loop, new)
                        else:
                            self.assertEqual(control.past_block(c, loop, new), self.said if past and phase == "land" else "")
                        skipped = c.execute("SELECT head FROM reviews WHERE verdict='skipped'").fetchall()
                        self.assertEqual([tuple(r) for r in skipped], [(self.head,)] * (past and phase == "land"))
                        c.rollback()

    def test_what_else_the_land_overrides(self):
        """A block or a missing review of the same head is said with it; an override settles only what it names."""
        self.unit(91, "land", "ok")
        blocked = f"the block of review L1 u4 at {self.head[:12]} (open blockers: F1)"
        missing = f"the missing review of {self.head[:12]} (last review: none)"
        over = "ork loop resume L1 --phase land overrides "
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            loop = c.execute("SELECT * FROM loops").fetchone()
            block = ("block", "L1 u4")
            for name, reviews, blockers, want in (
                    ("a missing review", [], [], f"{missing} and {self.what}"), ("a block", [block], ["F1"], f"{blocked} and {self.what}"),
                    ("a block overridden before the checks failed", [block, ("skipped", over + blocked)], ["F1"], self.what),
                    ("a block that a judge overruled", [block], [], self.what),
                    ("both overridden", [block, ("skipped", f"{over}{blocked} and {self.what}")], ["F1"], ""),
                    ("blocked again after the override", [("skipped", self.said), block], ["F1"], blocked)):
                with self.subTest(name):
                    c.execute("DELETE FROM reviews")
                    c.executemany("INSERT INTO reviews(attempt, verdict, thread, head) VALUES(?, ?, ?, ?)",
                                  [(self.aid, *r, self.head) for r in reviews])
                    new = {"phase": "acceptance", "open_blockers": [{"id": b} for b in blockers], "reached": ["land"]}
                    if want:
                        ways = "--phase green repairs it, --phase review reviews it again" if blocked in want else "--phase review reviews it"
                        with self.assertRaisesRegex(core.Refused, re.escape(f"past {want}; {ways}, --phase land merges")):
                            control.past_block(c, loop, new)
                    self.assertEqual(control.past_block(c, loop, dict(new, phase="land")), want and over + want)
                    self.assertEqual(control.past_block(c, loop, new), "")


class Issue576BlockByHand(harness.RepairRedCI):
    """#576: a resume goes past a block that a person recorded with `ork review` only by `--phase land`, and that is recorded."""

    def test_a_block_recorded_with_ork_review(self):
        """The loop's review passed the head and its acceptance could not tell; a person blocks the head and verifies it again."""
        aid, _, head = self.approved()
        self.sql("UPDATE attempts SET state='verified'")
        self.sql("UPDATE loops SET phase='acceptance', state='parked', park_reason='cannot-tell'")
        self.sql("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, 'pass', 'L1 u1', ?)", aid, head)
        self.sql("INSERT INTO dispatches(attempt, role, round, head) VALUES(?, 'review', 1, ?)", aid, head)
        self.ork("review", aid, "--verdict", "block", "--blockers", "2")
        self.ork("verify", aid)
        past = f"the block of a review by hand at {head[:12]} (open blockers: 2)"
        for command in (("--phase", "acceptance"), ()):
            self.assertIn(f"L1 cannot resume in acceptance past {past}; --phase review reviews it again\n",
                          self.ork("loop", "resume", "L1", *command, code=3))
        self.assertEqual((self.loop_row()[:3], self.state_of_attempt()), (("acceptance", "parked", "cannot-tell"), "verified"))
        self.sql("UPDATE loops SET phase='land'")
        said = f"ork loop resume L1 --phase land overrides {past}"
        self.assertEqual(self.ork("loop", "resume", "L1", "--phase", "land"),
                         f"{said}; ork status lists it as a skipped review\nL1 resumed\n")
        self.assertEqual(self.state_of_attempt(), "approved")
        self.assertIn(f"Decided for you: {aid} review skipped: {said}\n", self.ork("status"))
        self.sql("UPDATE loops SET state='parked', park_reason='merge-wait-max'")
        self.assertEqual(self.ork("loop", "resume", "L1"), "L1 resumed\n")
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='review-skipped'"), [(aid, said)])

    def test_a_loop_that_runs_does_not_land_past_a_block(self):
        """The block came while the acceptance round ran or the loop was paused, and the head was verified again."""
        aid, _, head = self.approved()
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            for state in ("running", "paused"):
                for last, want in ((("block", None), "verified"), (("block", "L1 u4"), "approved"), (("pass", None), "approved")):
                    with self.subTest(state, last=last):
                        c.execute("UPDATE attempts SET state='verified'")
                        c.execute("UPDATE loops SET phase='acceptance', state=?", (state,))
                        c.execute("DELETE FROM reviews")
                        c.executemany("INSERT INTO reviews(attempt, verdict, thread, head) VALUES(?, ?, ?, ?)",
                                      [(aid, "pass", "L1 u3", head), (aid, *last, head)])
                        loop = c.execute("SELECT * FROM loops").fetchone()
                        cfg = store.loop_cfg(c, loop)
                        store.loop_apply(c, loop, phase_mod.loop_transition(store.loop_state(c, loop, cfg), "acceptance-met", cfg))
                        self.assertEqual(c.execute("SELECT state FROM attempts").fetchone()[0], want)
                        if want == "verified":
                            with self.assertRaisesRegex(core.Refused, f"a review by hand blocked {head[:12]}; ork loop resume L1 --phase"):
                                land._land(c, {"loop": loop, "unit": None})
            c.execute("UPDATE attempts SET state='verified'")
            c.execute("UPDATE loops SET phase='land', state='running'")
            loop = c.execute("SELECT * FROM loops").fetchone()
            store.loop_apply(c, loop, phase_mod.loop_transition(store.loop_state(c, loop, cfg), "trial-pass", cfg))
            self.assertEqual(c.execute("SELECT state FROM attempts").fetchone()[0], "verified")

    def test_a_review_that_began_before_the_block_does_not_end_it(self):
        """One whole loop: the block comes while the review round runs, whose pass is recorded after it. The next review ends it."""
        seen = [{"criterion": "K1", "manual": "m"}]
        aid = self.review_runs([harness.review("pass", coverage=seen)] * 2)
        self.ork("verify", aid)
        self.drive()
        self.assertEqual((self.loop_row()[:3], self.state_of_attempt()), (("land", "parked", "failed-twice"), "verified"))
        self.assertEqual(self.sql("SELECT verdict FROM reviews ORDER BY rowid"), [("pass",), ("block",)])
        self.ork("loop", "resume", "L1", "--phase", "review")
        self.drive()
        self.assert_merged()
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='review-skipped'"), [])

    def review_runs(self, reviews):
        """The attempt of a loop whose first review round runs, blocked by a person since the round began."""
        k1 = {"id": "K1", "text": "x is set", "proof": "manual", "how": "read src/x.py", "generatable": False}
        met = {"out": harness.result({"status": "done", "per_criterion": [{"id": "K1", "result": "met", "evidence": "e"}],
                                      "request_met": "met", "evidence": "all met"})}
        self.scenario("contract", [{"out": harness.result({"status": "done", "criteria": [k1], "deps": []})}])
        self.scenario("green", [{"write": {"src/x.py": "x = 1\n"},
                                 "out": harness.result({"status": "done", "summary": "g", "disputes": []})}])
        self.scenario("review", reviews)
        self.scenario("acceptance", [met] * 2)
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.gh(checks=harness.GREEN)
        aid = self.started()[0]
        self.tick(post=False)
        while not (seq := self.sql("SELECT seq FROM loop_units WHERE role='review'")):
            self.round(1, self.sql("SELECT MAX(seq) FROM loop_units WHERE loop=1")[0][0], post=False)
        self.wait_rc(1, seq[0][0])
        self.sql("INSERT INTO dispatches(attempt, role, round, head) SELECT id, 'review', 1, head FROM attempts")
        self.ork("review", aid, "--verdict", "block", "--blockers", "2")
        return aid

    def test_which_review_is_the_newest(self):
        """A block by hand since the round began stays behind the row of the round; the kind of its event is the attempt's state."""
        aid, _, head = self.approved()
        start, unit = ("L1", "unit-start", "u4 review m session s"), {"id": 1, "seq": 4, "role": "review", "dir": self.d, "model": "m"}
        first, second = (aid, "review_block", ""), (aid, "kept", "")
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            loop = c.execute("SELECT * FROM loops").fetchone()
            for name, events, thread, want in (
                    ("the first block", [start, first], None, "block"), ("the second one", [start, second], None, "block"),
                    ("no start is known", [first], None, "block"), ("before the round", [first, start], None, "pass"),
                    ("of the loop", [start, first], "L1 u3", "pass")):
                with self.subTest(name):
                    c.execute("DELETE FROM reviews")
                    c.execute("DELETE FROM events")
                    c.executemany("INSERT INTO events(ref, kind, detail) VALUES(?, ?, ?)", events)
                    c.execute("INSERT INTO reviews(attempt, verdict, thread, head) VALUES(?, 'block', ?, ?)", (aid, thread, head))
                    inputs._review_rows(c, loop, unit, {"verdict": "pass", "findings": []}, "review-pass")
                    self.assertEqual([r[0] for r in c.execute("SELECT verdict FROM reviews ORDER BY rowid")],
                                     ["pass", "block"] if want == "block" else ["block", "pass"])

    def test_which_blocks_stand(self):
        """A block that is not of a review of this loop stands until a later review of the head."""
        aid, _, head = self.approved()
        own, other = "L1 u4", harness.OTHER_HEAD
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row
            loop = c.execute("SELECT * FROM loops").fetchone()
            for name, reviews, past in (
                    ("without --thread", [("pass", own, head), ("block", None, head)], True),
                    ("with --thread", [("pass", own, head), ("block", "a-session", head)], True),
                    ("of another loop", [("pass", own, head), ("block", "L10 u4", head)], True),
                    ("the loop reviewed it again", [("block", None, head), ("pass", own, head)], False),
                    ("a person passed it since", [("block", None, head), ("pass", None, head)], False),
                    ("a person skipped the review since", [("block", None, head), ("skipped", "why", head)], False),
                    ("a judge overruled the block of the loop", [("pass", own, head), ("block", own, head)], False),
                    ("of another head than the one that lands", [("pass", own, head), ("block", None, other)], False),
                    ("a repair that no review saw", [("block", None, other)], True)):
                for state, phase in itertools.product(("verified", "approved"), ("acceptance", "land", "review", "green")):
                    with self.subTest(name, state=state, phase=phase):
                        c.execute("UPDATE attempts SET state=?", (state,))
                        c.execute("DELETE FROM reviews")
                        c.executemany("INSERT INTO reviews(attempt, round, verdict, thread, head) VALUES(?, 1, ?, ?, ?)",
                                      [(aid, *r) for r in reviews])
                        new = {"phase": phase, "open_blockers": [], "reached": ["review", "acceptance", "land"]}
                        if past and phase == "acceptance":
                            with self.assertRaisesRegex(core.Refused, "by hand at .*; --phase review reviews it again, --phase land"):
                                control.past_block(c, loop, new)
                        else:
                            self.assertEqual("by hand" in control.past_block(c, loop, new), past and phase == "land")
            c.execute("DELETE FROM reviews")
            c.execute("INSERT INTO reviews(attempt, verdict, blockers, head) VALUES(?, 'block', 2, ?)", (aid, head))
            with self.assertRaisesRegex(core.Refused, r"by hand at .* \(open blockers: F1\); --phase green repairs it, --phase review"):
                control.past_block(c, loop, dict(new, phase="acceptance", open_blockers=[{"id": "F1"}]))
            for verdict, at, past in (("pass", other, False), ("skipped", other, False), ("pass", head, True)):
                with self.subTest("a repair by hand", verdict=verdict, at=at):
                    c.execute("UPDATE attempts SET state='approved', head=?", (other,))
                    c.execute("DELETE FROM reviews")
                    rows = [(aid, "block", head), (aid, verdict, at)]
                    c.executemany("INSERT INTO reviews(attempt, verdict, head) VALUES(?, ?, ?)", rows[::-1] if past else rows)
                    self.assertEqual("by hand" in control.past_block(c, loop, dict(new, phase="land")), past)


if __name__ == "__main__":
    unittest.main()
