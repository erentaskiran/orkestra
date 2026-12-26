#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/control.py: a running loop is stopped now and goes on later.
Run: python3 -I cli/tests/loop/test_control_pause_now.py -v"""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.forge import issues


HANG = {"hang": True}
OFF = "--set", "loop.tdd=off"
ALL_COMES_AFTER_L6 = """import contextlib, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import cli
from orkloop.state import core, schema
real = core.locked


@contextlib.contextmanager
def locked(key="state"):
    with real(key):
        yield
    with contextlib.closing(schema.db()) as c:
        started = c.execute("SELECT 1 FROM loops WHERE id=6 AND state='running'").fetchone()
    if started and core.locked is locked:
        core.locked = real
        cli.main(["loop", "pause", "--all"])


core.locked = locked
"""


class PauseNow(harness.Land):
    landing = "local"

    def said(self, *args):
        return self.lines(self.ork("loop", *args))

    def lines(self, out):
        """{loop id: its line} of what an ork loop command printed, which is one line for each loop."""
        found = [(int(m[1]), line) for line in out.splitlines() if (m := re.match(r"L(\d+)\b", line))]
        self.assertEqual(len(found), len(dict(found)), f"more than one line for a loop:\n{out}")
        return dict(found)

    def snap(self):
        return json.loads(self.ork("snapshot"))

    def step_tick(self):
        """A tick after the time in which a unit without rc counts as just started."""
        self.advance(16)
        return self.tick(post=False)

    def running(self):
        return self.sql("SELECT loop, seq, role FROM loop_units WHERE loop IS NOT NULL AND outcome IS NULL ORDER BY loop, seq")

    def lives(self, lid, seq, command=""):
        return bool(harness.fakelib.tree(self.pgid[lid, seq, command]))

    def began(self, lid, seq, command=""):
        """Wait until unit u<seq> of the loop, or a command scope of it, runs, and keep its process group."""
        unit = f"ork-L{lid}-u{seq}{command}"
        self.active(unit)
        self.pgid[lid, seq, command] = self.state("units.json")[unit]["pgid"]

    def unit(self, lid, seq, role, kind="step", result=None):
        """A unit made by hand: ended ok with result, else running, with a command in a scope of its own."""
        d = self.udir(lid, seq)
        os.makedirs(os.path.join(d, "c1"))
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome)"
                 " SELECT id, ?, ?, ?, phase, ?, ?, ?, ?, ? FROM loops WHERE id=?", seq, kind, role, f"ork-L{lid}-u{seq}", d,
                 harness.iso(harness.T0), harness.iso(harness.T0) if result else None, "ok" if result else None, lid)
        self.sql("UPDATE loops SET seq=? WHERE id=?", seq, lid)
        if result:
            harness.fakelib.write_text(os.path.join(d, "out.json"), json.dumps(result))
            return
        for command in ("", "-c1"):
            self.spawn(self.env["ORK_SYSTEMD_RUN"], "--user", "--scope", f"--unit=ork-L{lid}-u{seq}{command}", "--", "sleep", "600")
            self.began(lid, seq, command)

    def setUp(self):
        super().setUp()
        self.pgid = {}
        self.orks(*(["task-add", "j", str(n), "--title", f"t{n}", "--accept", "true"] for n in range(2, 8)))

    def test_an_ended_round_runs_again_and_is_no_failed_round(self):
        wt = self.started("loop.tdd=off")[1]
        self.sql("UPDATE loops SET phase='green'")
        self.scenario("green", [{"write": {f"src/x{seq}.py": "x = 1\n"}, **HANG} for seq in (2, 3, 4)])
        self.tick(post=False)
        for seq in (2, 3):
            self.began(1, seq)
            left = os.path.join(wt, "src", f"x{seq}.py")
            self.until(lambda: harness.read_file(left), f"the change of u{seq}")
            line = self.said("pause", "L1", "--now").get(1, "")
            self.assertFalse(self.lives(1, seq), f"a process of u{seq} still runs after: {line}")
            for word in ("ended", f"u{seq}", "worktree"):
                self.assertIn(word, line)
            self.step_tick()
            self.tick(post=False)
            self.assertEqual((self.loop_row()[:4], self.running()), (("green", "paused", None, 0), []))
            self.assertEqual(harness.read_file(left), "x = 1\n", "the change of the ended round is gone")
            self.ork("loop", "resume", "L1")
            self.tick(post=False)
            self.assertEqual(self.running(), [(1, seq + 1, "green")], self.loop_row())
        self.assertGreater(self.sql("SELECT SUM(usd) FROM spend")[0][0] or 0, 0, "the ended rounds cost nothing")
        [loop] = self.snap()["loops"]
        self.assertEqual([s for s in loop["spans"] if s["failed"]], [], "an ended round shows as failed")

    def test_a_retry_keeps_its_errors_and_a_finished_round_its_result(self):
        self.start(1, None, *OFF)
        self.scenario("contract", [{"out": harness.result({"status": "done"})}, HANG, {"out": harness.result(harness.CONTRACT)}])
        self.tick(post=False)
        self.round(1, 1, post=False)
        self.began(1, 2)
        self.until(lambda: len(self.calls("claude")) == 2, "the call of u2")
        self.ork("loop", "pause", "L1")
        self.said("pause", "L1", "--now")
        self.ork("loop", "resume", "L1")
        self.step_tick()
        self.wait_rc(1, 3)
        self.assertIn("VALIDATION ERRORS", self.calls("claude")[-1]["prompt"], "the round does not run as the retry it was")
        self.said("pause", "L1", "--now")
        self.step_tick()
        self.assertEqual(self.loop_row()[:4], ("green", "paused", None, 2), "the result of a round that had ended is lost")

    def test_a_stop_that_does_not_go_well(self):
        for n in (1, 2):
            self.start(n, None, *OFF)
        self.scenario("contract", [HANG] * 9)
        real, double = self.env["ORK_SYSTEMCTL"], os.path.join(self.d, "systemctl")
        cost = json.dumps({"type": "result", "is_error": True, "total_cost_usd": 0.25})
        self.tick(post=False)
        self.began(2, 1)
        for seq, (case, stops, args, body) in enumerate((
                ("the round writes its cost and an exit code when it is stopped", True, ("L1",),
                 f"echo '{cost}' >{self.udir(1, 1)}/out.json; echo 143 >{self.udir(1, 1)}/rc; exec {real} \"$@\""),
                ("ork is killed after the stop", True, ("L1",), f"{real} \"$@\"; kill -9 $PPID"),
                ("ork is killed before the stop", False, ("L1",), "kill -9 $PPID"),
                ("systemd refuses", False, ("L1",), "exit 1"),
                ("the stop of L1 hangs", False, ("--all",), "exec sleep 600")), 1):
            self.began(1, seq)
            harness.fakelib.write_text(double, f'#!/bin/sh\ncase " $* " in *" stop "*ork-L1-*) ;; *) exec {real} "$@" ;; esac\n{body}\n')
            os.chmod(double, 0o755)
            self.env["ORK_SYSTEMCTL"] = double
            p = harness.orkfork.run(["loop", "pause", *args, "--now"], self.env)
            self.env["ORK_SYSTEMCTL"] = real
            self.assertEqual(self.lives(1, seq), not stops, (case, p))
            lines = self.lines(p.stdout + p.stderr)
            if not stops:
                self.assertNotIn("ended", lines.get(1, ""), f"{case}: the unit still runs")
            self.step_tick()
            self.assertEqual(self.loop_row()[:4], ("contract", "paused", None, 0), (case, p))
            self.assertGreaterEqual(self.loop_row()[4], 0.25, "the cost that the round wrote is not in the loop's usd")
            self.ork("loop", "resume", "L1")
            self.step_tick()
            runs = seq if self.lives(1, seq) else seq + 1
            self.assertEqual([u for u in self.running() if u[0] == 1], [(1, runs, "contract")], (case, p))
            if runs == seq:
                self.assertIn("ended", self.said("pause", "L1", "--now")[1], f"{case}: a second command does not end the unit")
                self.assertFalse(self.lives(1, seq), case)
                self.ork("loop", "resume", "L1")
                self.step_tick()
        self.assertIn(1, lines, p)
        self.assertIn("ended", lines.get(2, ""), f"L2 is not ended because the stop of L1 hangs: {p}")
        self.assertFalse(self.lives(2, 1), p)

    def test_only_a_unit_that_may_be_cut_is_ended(self):
        self.started("loop.tdd=off")
        for n, phase in ((2, "land"), (3, "sync"), (4, "green")):
            self.start(n, phase)
        self.sql("UPDATE loops SET phase='review' WHERE id=1")
        self.unit(1, 2, "review", "round", harness.review("pass")["out"])
        self.unit(1, 3, "collect", result={"event": "pass", "detail": ""})
        for lid, seq, role in ((1, 4, "proofs"), (2, 1, "land"), (3, 1, "sync"), (4, 1, "commit")):
            self.unit(lid, seq, role)
        self.assertEqual({x["id"]: x["step"].get("can_end") for x in self.snap()["loops"]}, {1: True, 2: False, 3: False, 4: False})
        lines = self.said("pause", "--all", "--now")
        self.assertEqual({lid: [w for w in ("ended", "finishes") if w in line] for lid, line in lines.items()},
                         {1: ["ended"], 2: ["finishes"], 3: ["finishes"], 4: ["finishes"]}, lines)
        self.assertEqual([self.lives(*u) for u in ((1, 4), (1, 4, "-c1"), (2, 1), (3, 1), (4, 1))], [False, False, True, True, True],
                         "a unit, or the command of a step, runs on or was cut")
        self.assertEqual(self.sql("SELECT DISTINCT state FROM loops"), [("paused",)])
        self.said("resume", "--all")
        self.step_tick()
        self.assertEqual(self.running(), [(1, 5, "proofs"), (2, 1, "land"), (3, 1, "sync"), (4, 1, "commit")],
                         "the ended step does not run again by itself, or a second unit runs beside one that was not cut")

    def test_all_holds_every_loop_and_gives_back_only_its_own(self):
        self.scenario("contract", [HANG] * 9)
        for n in (1, 2, 3):
            self.start(n, None, *OFF)
        self.tick(post=False)
        self.start(4, None, *OFF)
        self.sql("UPDATE loops SET state='parked', park_reason='lost-twice', seq=1 WHERE id=4")
        for lid, outcome in ((4, "lost"), (None, "ok")):
            self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome) VALUES"
                     "(?, 1, 'round', 'contract', 'contract', 'gone', ?, ?, ?, ?)", lid, self.udir(lid or 0, 1),
                     *[harness.iso(harness.T0 - 600)] * 2, outcome)
        for lid in (1, 2, 3):
            self.began(lid, 1)
        self.assertEqual(self.ork("loop", "pause", "L1"), "L1 paused\n")
        self.ork("loop", "drain")
        self.sql("UPDATE config SET value='1' WHERE key='loop.max_heavy'")
        for n, suite in (("5", "true"), ("6", "unset"), ("7", "unset")):
            self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd={suite}")
            self.ork("loop", "enqueue", "j", n)
        lines = self.said("pause", "--all")
        for lid in (2, 3):
            self.assertIn("finishes", lines.get(lid, ""), lines)
        snap = self.snap()
        self.assertEqual(snap.get("paused"), {"since": harness.T0, "now": False})
        self.assertEqual([x["step"].get("can_end") for x in snap["loops"][:3]], [True] * 3)
        queued = {5: "queued", 6: "queued", 7: "queued"}
        self.ork("loop", "resume", "L3")
        self.ork("loop", "pause", "L3")
        self.ork("loop", "drain", "--off")
        self.advance(60)
        self.assertEqual([self.lives(lid, 1) for lid in (1, 2, 3)], [True] * 3)
        lines = self.said("pause", "--all", "--now")
        self.assertEqual([self.lives(lid, 1) for lid in (1, 2, 3)], [False] * 3, lines)
        self.assertEqual(self.snap().get("paused"), {"since": harness.T0, "now": True})
        self.tick(post=False)
        states = dict(self.sql("SELECT id, state FROM loops"))
        self.assertEqual((states, self.running()), ({1: "paused", 2: "paused", 3: "paused", 4: "parked", **queued}, []))
        self.ork("loop", "drain")
        self.said("resume", "--all")
        self.tick(post=False)
        states = dict(self.sql("SELECT id, state FROM loops"))
        self.assertEqual(states, {1: "paused", 2: "running", 3: "paused", 4: "parked", **queued})
        snap = self.snap()
        self.assertEqual((snap["paused"], snap["health"]["drain"]), (None, True))
        self.ork("loop", "drain", "--off")
        self.TICK_WITHOUT_POST = ALL_COMES_AFTER_L6 + self.TICK_WITHOUT_POST
        self.tick(post=False)
        states = dict(self.sql("SELECT id, state FROM loops"))
        self.assertEqual(states, {**dict.fromkeys(range(1, 7), "paused"), 7: "queued"},
                         "L4, L5 and L6 do not start after --all, or L7 starts in the tick in which a new --all has paused them")

    def test_an_answer_on_the_issue_waits_for_the_end_of_all(self):
        self.scenario("brief", [{"out": harness.result({"status": "question", "questions": ["Which port?"]})}, HANG])
        self.preflight()
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, 'Set x.', ?, 'now')", issues.digest("No x", "Set x."))
        self.gh(issues={"7": {"title": "No x", "body": "Set x.", "state": "OPEN", "comments": []}})
        self.start(1, "start")
        self.drive()
        self.posts()
        parked = self.loop_row()[:3]
        found = json.loads(harness.read_file(self.gh_state))["issues"]
        found["7"]["comments"].append({"author": "me", "body": "Port 80."})
        self.gh(issues=found)
        self.ork("loop", "pause", "--all")
        self.advance(601)
        self.posts()
        self.assertEqual((parked, self.loop_row()[:3]), (("brief", "parked", "question"),) * 2)
        self.ork("loop", "resume", "--all")
        self.advance(601)
        self.posts()
        self.assertEqual(self.loop_row()[:2], ("brief", "running"), "the answer is lost")

    def test_the_words_of_the_commands(self):
        for args in (("pause",), ("pause", "L1", "--all"), ("resume",), ("resume", "L1", "--all")):
            self.ork("loop", *args, code=2)
        self.ork("loop", "pause", "--all")
        self.assertEqual(self.snap().get("paused"), {"since": harness.T0, "now": False}, "without a loop --all holds nothing")
        self.ork("loop", "resume", "--all")
        self.assertIsNone(self.snap()["paused"])
        text = harness.read_file(os.path.join(harness.ROOT, "docs", "cli.md"))
        for words in ("ork loop pause L<id> --now", "ork loop pause --all", "ork loop resume --all", "`paused`", "`can_end`"):
            self.assertIn(words, text, "docs/cli.md does not describe it")


if __name__ == "__main__":
    unittest.main()
