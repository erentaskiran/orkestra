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


HANG = {"hang": True}
OFF = "--set", "loop.tdd=off"


class PauseNow(harness.Steps):
    def said(self, *args):
        """{loop id: its line} of an ork loop command, which prints one line for each loop."""
        out = self.ork("loop", *args)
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

    def lives(self, lid, seq):
        return bool(harness.fakelib.tree(self.active_pgid[lid, seq]))

    def began(self, lid, seq):
        """Wait until unit u<seq> of the loop runs, and keep its process group."""
        self.active(f"ork-L{lid}-u{seq}")
        self.active_pgid[lid, seq] = self.state("units.json")[f"ork-L{lid}-u{seq}"]["pgid"]

    def unit(self, lid, seq, role, kind="step", result=None):
        """A unit made by hand: ended ok with result, else running."""
        d = self.udir(lid, seq)
        os.makedirs(d)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome)"
                 " SELECT id, ?, ?, ?, phase, ?, ?, ?, ?, ? FROM loops WHERE id=?", seq, kind, role, f"ork-L{lid}-u{seq}", d,
                 harness.iso(harness.T0), harness.iso(harness.T0) if result else None, "ok" if result else None, lid)
        self.sql("UPDATE loops SET seq=? WHERE id=?", seq, lid)
        if result:
            harness.fakelib.write_text(os.path.join(d, "out.json"), json.dumps(result))
            return
        self.spawn(self.env["ORK_SYSTEMD_RUN"], "--user", "--scope", f"--unit=ork-L{lid}-u{seq}", "--", "sleep", "600")
        self.began(lid, seq)

    def setUp(self):
        super().setUp()
        self.active_pgid = {}
        self.orks(*(["task-add", "j", str(n), "--title", f"t{n}", "--accept", "true"] for n in range(2, 6)))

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
        self.start(1, None, *OFF)
        self.scenario("contract", [HANG] * 4)
        real, double = self.env["ORK_SYSTEMCTL"], os.path.join(self.d, "systemctl")
        cost = json.dumps({"type": "result", "is_error": True, "total_cost_usd": 0.25})
        self.tick(post=False)
        for seq, (case, body) in enumerate((
                ("the round writes its cost and an exit code when it is stopped",
                 f"echo '{cost}' >{self.udir(1, 1)}/out.json; echo 143 >{self.udir(1, 1)}/rc; exec {real} \"$@\""),
                ("ork is killed after the stop", f"{real} \"$@\"; kill -9 $PPID"),
                ("systemd refuses", "exit 1")), 1):
            self.began(1, seq)
            harness.fakelib.write_text(double, f'#!/bin/sh\ncase " $* " in *" stop "*) ;; *) exec {real} "$@" ;; esac\n{body}\n')
            os.chmod(double, 0o755)
            self.env["ORK_SYSTEMCTL"] = double
            p = harness.orkfork.run(["loop", "pause", "L1", "--now"], self.env)
            self.env["ORK_SYSTEMCTL"] = real
            self.assertEqual(self.lives(1, seq), seq == 3, (case, p))
            self.step_tick()
            self.assertEqual(self.loop_row()[:4], ("contract", "paused", None, 0), (case, p))
            self.assertGreaterEqual(self.loop_row()[4], 0.25, "the cost that the round wrote is not in the loop's usd")
            self.ork("loop", "resume", "L1")
            self.step_tick()
            self.assertEqual(self.running(), [(1, min(seq + 1, 3), "contract")], (case, p))
        self.assertNotIn("ended", p.stdout, "the command says that a unit has ended which still runs")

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
        self.assertEqual([self.lives(*u) for u in ((1, 4), (2, 1), (3, 1), (4, 1))], [False, True, True, True])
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
        self.ork("loop", "enqueue", "j", "5")
        lines = self.said("pause", "--all")
        for lid in (2, 3):
            self.assertIn("finishes", lines.get(lid, ""), lines)
        snap = self.snap()
        self.assertEqual(snap.get("paused"), {"since": harness.T0, "now": False})
        self.assertEqual([x["step"].get("can_end") for x in snap["loops"][:3]], [True] * 3)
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
        self.assertEqual((states, self.running()), ({1: "paused", 2: "paused", 3: "paused", 4: "parked", 5: "queued"}, []))
        self.ork("loop", "drain")
        self.said("resume", "--all")
        self.tick(post=False)
        states = dict(self.sql("SELECT id, state FROM loops"))
        self.assertEqual(states, {1: "paused", 2: "running", 3: "paused", 4: "parked", 5: "queued"})
        snap = self.snap()
        self.assertEqual((snap["paused"], snap["health"]["drain"]), (None, True))
        self.ork("loop", "drain", "--off")
        self.tick(post=False)
        states = dict(self.sql("SELECT id, state FROM loops"))
        self.assertEqual(states, {1: "paused", 2: "running", 3: "paused", 4: "running", 5: "running"})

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
