#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/phase.py.
Run: python3 -I cli/tests/loop/test_phase.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import phase as phase_mod
from orkloop.state import core


PHASES = ["start", "brief", "challenge", "contract", "red", "green", "verify", "review", "judge", "acceptance", "land",
          "sync", "distill", "done"]
DRAWN = {("start", "started"), ("start", "start-refused"), ("contract", "contract-done"),
         ("brief", "brief-done"), ("brief", "question"), ("brief", "brief-no"),
         ("challenge", "challenge-pass"), ("challenge", "challenge-block"),
         ("contract", "question"), ("red", "red-done"), ("green", "green-done"), ("green", "green-disputes"),
         ("green", "green-blocked"), ("green", "question"), ("verify", "verify-pass"), ("verify", "verify-fail"),
         ("verify", "verify-fail-again"),
         ("review", "review-pass"), ("review", "review-block"), ("acceptance", "acceptance-met"),
         ("acceptance", "acceptance-not-met"), ("acceptance", "acceptance-request-gap"),
         ("acceptance", "acceptance-look-again"), ("acceptance", "acceptance-cannot-tell"), ("judge", "judged"),
         ("land", "merged"), ("land", "merge-pending"), ("land", "trial-due"), ("land", "trial-pass"),
         ("land", "land-conflict"), ("land", "land-suite-red"), ("land", "land-ci-failed"), ("land", "merge-wait-max"), ("land", "land-refused"),
         ("land", "land-ci-missing"), ("land", "land-ci-red"), ("land", "land-ci-went-away"), ("verify", "verify-unchanged"),
         ("sync", "synced"), ("sync", "sync-conflict"), ("distill", "distilled"), ("land", "pr-closed"),
         ("land", "merge-not-counted")}
ANYWHERE = {"max-total-rounds", "loop-usd", "invalid-twice", "lost-twice", "timeout-twice", "budget-hit-twice",
            "policy", "no-sandbox", "git-tamper", "secret-in-diff", "readonly-violation", "provider-wait-max",
            "failed-twice", "worktree-missing"}
EVENTS = sorted({e for _, e in DRAWN} | ANYWHERE | {"resume", "nonsense"} | {f"resume:{p}" for p in PHASES})


class PhaseTable(unittest.TestCase):
    """V-L1: every (phase, event) pair; exactly the edges of design §3 succeed, the rest are Refused
    (exit 3) and leave the loop unchanged."""

    @classmethod
    def setUpClass(cls):
        cls.ork = harness.load_ork()

    def loop(self, phase, **kw):
        d = {"phase": phase, "state": "running", "blocked_rounds": 0, "judged_at_max": 0, "open_blockers": [],
             "reached": PHASES[:PHASES.index(phase) + 1], "tdd": True}
        d.update(kw)
        return d

    def go(self, loop, event, cfg=None):
        import copy
        before = copy.deepcopy(loop)
        try:
            return phase_mod.loop_transition(loop, event, cfg or {})
        finally:
            self.assertEqual(loop, before, f"{loop['phase']} {event}: input changed")

    def test_table_matches_design(self):
        self.assertEqual(set(phase_mod.PHASE_EDGES), DRAWN)
        self.assertEqual(set(phase_mod.LOOP_PARK_ANYWHERE), ANYWHERE)
        self.assertEqual(list(phase_mod.LOOP_PHASES), PHASES)

    def test_every_pair_running(self):
        for state in ("running", "paused", "waiting:merge"):
            for phase in PHASES:
                for event in EVENTS:
                    with self.subTest(state=state, phase=phase, event=event):
                        loop = self.loop(phase, state=state)
                        ok = phase != "done" and ((phase, event) in DRAWN or event in ANYWHERE)
                        if ok:
                            self.go(loop, event)
                        else:
                            with self.assertRaises(core.Refused):
                                self.go(loop, event)

    def test_a_merged_loop_ends_without_its_lessons(self):
        for event in sorted(ANYWHERE):
            with self.subTest(event=event):
                new = self.go(self.loop("distill"), event)
                stays = event in ("provider-wait-max", "lost-twice", "policy", "no-sandbox", "git-tamper", "secret-in-diff",
                                  "readonly-violation")
                self.assertEqual((new["state"], new.get("park_reason"), new.get("lessons_lost")),
                                 ("parked", event, None) if stays else ("done", None, event))

    def test_every_pair_parked_and_finished(self):
        for phase in PHASES[:-1]:
            for event in EVENTS:
                with self.subTest(phase=phase, event=event):
                    loop = self.loop(phase, state="parked", park_reason="x")
                    target = phase if event == "resume" else event[7:] if event.startswith("resume:") else None
                    if target in loop["reached"]:
                        new = self.go(loop, event)
                        self.assertEqual((new["phase"], new["state"], new["park_reason"]),
                                         (target, "running", None))
                    else:
                        with self.assertRaises(core.Refused):
                            self.go(loop, event)
        for state in ("done", "cancelled"):
            for event in EVENTS:
                with self.subTest(state=state, event=event), self.assertRaises(core.Refused):
                    self.go(self.loop("distill" if state == "cancelled" else "done", state=state), event)

    def test_guards(self):
        B = ["F1"]
        cases = [
            ("start", "started", {"state": "queued"}, {}, "contract", "running", 0, 0, None),
            ("start", "started", {"brief": False}, {}, "contract", "running", 0, 0, None),
            ("start", "started", {"brief": True}, {}, "brief", "running", 0, 0, None),
            ("start", "start-refused", {}, {}, "start", "parked", 0, 0, "start-refused"),
            ("brief", "brief-done", {"brief": True}, {}, "contract", "running", 0, 0, None),
            ("brief", "brief-done", {"brief": True, "challenge": True}, {}, "challenge", "running", 0, 0, None),
            ("challenge", "challenge-pass", {"challenges": 5}, {}, "contract", "running", 0, 0, None),
            ("challenge", "challenge-block", {"challenges": 2, "open_blockers": B, "blocked_rounds": 3}, {}, "brief", "running",
             3, 0, None),
            ("challenge", "challenge-block", {"challenges": 3, "open_blockers": B}, {}, "challenge", "parked", 0, 0,
             "max-challenges"),
            ("challenge", "challenge-block", {"challenges": 4, "open_blockers": B}, {}, "challenge", "parked", 0, 0,
             "max-challenges"),
            ("brief", "question", {"brief": True}, {}, "brief", "parked", 0, 0, "question"),
            ("brief", "brief-no", {"brief": True}, {}, "brief", "parked", 0, 0, "not-for-a-loop"),
            ("contract", "contract-done", {"tdd": True}, {"loop.tdd": "auto"}, "red", "running", 0, 0, None),
            ("contract", "contract-done", {"tdd": False}, {"loop.tdd": "auto"}, "green", "running", 0, 0, None),
            ("contract", "contract-done", {"tdd": False}, {"loop.tdd": "on"}, "red", "running", 0, 0, None),
            ("contract", "contract-done", {"tdd": True}, {"loop.tdd": "off"}, "green", "running", 0, 0, None),
            ("contract", "question", {}, {}, "contract", "parked", 0, 0, "question"),
            ("red", "red-done", {}, {}, "green", "running", 0, 0, None),
            ("green", "question", {}, {}, "green", "parked", 0, 0, "question"),
            ("green", "green-done", {}, {}, "verify", "running", 0, 0, None),
            ("green", "green-disputes", {"open_blockers": B}, {}, "judge", "running", 0, 0, None),
            ("green", "green-blocked", {}, {}, "green", "running", 1, 0, None),
            ("verify", "verify-pass", {}, {}, "review", "running", 0, 0, None),
            ("verify", "verify-fail", {"blocked_rounds": 1}, {}, "green", "running", 2, 0, None),
            ("verify", "verify-fail", {"blocked_rounds": 2, "open_blockers": B}, {}, "judge", "running", 3, 0,
             None),
            ("verify", "verify-fail", {"blocked_rounds": 2}, {}, "verify", "parked", 3, 0, "max-rounds"),
            ("verify", "verify-fail", {"blocked_rounds": 3}, {"loop.max_rounds": "5"}, "green", "running", 4, 0,
             None),
            ("verify", "verify-fail-again", {"blocked_rounds": 1}, {}, "verify", "running", 2, 0, None),
            ("verify", "verify-fail-again", {"state": "paused"}, {}, "verify", "paused", 1, 0, None),
            ("verify", "verify-fail-again", {"blocked_rounds": 2, "open_blockers": B}, {}, "judge", "running", 3, 0,
             None),
            ("verify", "verify-fail-again", {"blocked_rounds": 2}, {}, "verify", "parked", 3, 0, "max-rounds"),
            ("review", "review-block", {"blocked_rounds": 2, "open_blockers": B, "judged_at_max": 1}, {},
             "review", "parked", 3, 1, "max-rounds"),
            ("review", "review-block", {"blocked_rounds": 5, "open_blockers": B}, {}, "judge", "running", 6, 0,
             None),
            ("review", "review-pass", {"open_blockers": B}, {"loop.acceptance": "on"}, "acceptance", "running",
             0, 0, None),
            ("review", "review-pass", {}, {"loop.acceptance": "off"}, "land", "running", 0, 0, None),
            ("review", "review-pass", {"from_land": True}, {"loop.acceptance": "on"}, "land", "running", 0, 0, None),
            ("land", "land-ci-went-away", {"from_land": True}, {}, "review", "running", 0, 0, None),
            ("acceptance", "acceptance-met", {}, {}, "land", "running", 0, 0, None),
            ("acceptance", "acceptance-not-met", {}, {}, "green", "running", 1, 0, None),
            ("acceptance", "acceptance-not-met", {"blocked_rounds": 2}, {}, "acceptance", "parked", 3, 0,
             "max-rounds"),
            ("acceptance", "acceptance-look-again", {}, {}, "acceptance", "running", 0, 0, None),
            ("acceptance", "acceptance-cannot-tell", {}, {}, "acceptance", "parked", 0, 0, "cannot-tell"),
            ("acceptance", "acceptance-request-gap", {}, {}, "acceptance", "parked", 0, 0, "request-gap"),
            ("judge", "judged", {}, {}, "verify", "running", 0, 0, None),
            ("judge", "judged", {"blocked_rounds": 1, "open_blockers": B}, {}, "green", "running", 1, 0, None),
            ("judge", "judged", {"blocked_rounds": 3, "open_blockers": B}, {}, "judge", "parked", 3, 1,
             "max-rounds"),
            ("judge", "judged", {"blocked_rounds": 3}, {}, "verify", "running", 3, 1, None),
            ("land", "merged", {}, {}, "distill", "running", 0, 0, None),
            ("land", "merged", {"state": "waiting:merge"}, {}, "distill", "running", 0, 0, None),
            ("land", "merge-pending", {}, {}, "land", "waiting:merge", 0, 0, None),
            ("land", "merge-pending", {"state": "waiting:merge"}, {}, "land", "waiting:merge", 0, 0, None),
            ("land", "trial-due", {}, {}, "land", "running", 0, 0, None),
            ("land", "trial-due", {"state": "paused"}, {}, "land", "paused", 0, 0, None),
            ("land", "trial-pass", {}, {}, "land", "running", 0, 0, None),
            ("land", "land-conflict", {}, {}, "sync", "running", 0, 0, None),
            ("land", "land-conflict", {"syncs": 1}, {}, "sync", "running", 0, 0, None),
            ("land", "land-conflict", {"syncs": 2}, {}, "land", "parked", 0, 0, "conflict"),
            ("land", "land-conflict", {}, {"loop.max_syncs": "0"}, "land", "parked", 0, 0, "conflict"),
            ("land", "land-conflict", {"syncs": 3}, {"loop.max_syncs": "4"}, "sync", "running", 0, 0, None),
            ("land", "land-suite-red", {}, {}, "sync", "running", 0, 0, None),
            ("land", "land-suite-red", {"syncs": 2}, {}, "land", "parked", 0, 0, "red-suite"),
            ("land", "land-suite-red", {}, {"loop.max_syncs": "0"}, "land", "parked", 0, 0, "red-suite"),
            ("sync", "synced", {}, {}, "verify", "running", 0, 0, None),
            ("sync", "sync-conflict", {}, {}, "green", "running", 0, 0, None),
            ("land", "land-ci-failed", {}, {}, "land", "parked", 0, 0, "failed-ci"),
            ("land", "land-ci-red", {}, {}, "green", "running", 1, 0, None),
            ("land", "land-ci-red", {"blocked_rounds": 1}, {}, "green", "running", 2, 0, None),
            ("land", "land-ci-red", {"blocked_rounds": 2}, {}, "land", "parked", 2, 0, "failed-ci"),
            ("land", "land-ci-red", {"blocked_rounds": 2}, {"loop.max_rounds": "4"}, "green", "running", 3, 0, None),
            ("verify", "verify-unchanged", {"blocked_rounds": 1}, {}, "land", "running", 1, 0, None),
            ("land", "land-ci-missing", {}, {}, "land", "parked", 0, 0, "ci-missing"),
            ("land", "merge-wait-max", {}, {}, "land", "parked", 0, 0, "merge-wait-max"),
            ("land", "land-refused", {}, {}, "land", "parked", 0, 0, "refused-5-times"),
            ("land", "pr-closed", {}, {}, "land", "parked", 0, 0, "pr-closed"),
            ("land", "merge-not-counted", {}, {}, "land", "parked", 0, 0, "merge-not-counted"),
            ("distill", "distilled", {}, {}, "done", "done", 0, 0, None),
            ("green", "green-done", {"state": "paused"}, {}, "verify", "paused", 0, 0, None),
        ] + [(p, e, {}, {}, p, "parked", 0, 0, e) for p in PHASES[:-2] for e in sorted(ANYWHERE)]
        for phase, event, kw, cfg, *want in cases:
            with self.subTest(phase=phase, event=event, loop=kw, cfg=cfg):
                new = self.go(self.loop(phase, **kw), event, cfg)
                self.assertEqual([new["phase"], new["state"], new["blocked_rounds"], new["judged_at_max"],
                                  new.get("park_reason")], want)

    def test_review_pass_clears_blockers_and_judge_adds_no_round(self):
        new = self.go(self.loop("review", open_blockers=["F1"]), "review-pass")
        self.assertEqual(new["open_blockers"], [])
        new = self.go(self.loop("judge", blocked_rounds=2, open_blockers=["F1"]), "judged")
        self.assertEqual(new["blocked_rounds"], 2)

    def test_tdd_auto_needs_the_start_step(self):
        loop = self.loop("contract")
        del loop["tdd"]
        with self.assertRaises(core.Usage):
            self.go(loop, "contract-done", {"loop.tdd": "auto"})

    def test_resume_only_to_a_reached_phase(self):
        loop = self.loop("green", state="parked", reached=["start", "contract", "green"])
        self.assertEqual(self.go(loop, "resume:contract")["phase"], "contract")
        for p in ("red", "land", "done", "bogus"):
            with self.subTest(p=p), self.assertRaises(core.Refused):
                self.go(loop, f"resume:{p}")

    def test_resume_around_a_challenge(self):
        """Per park: its phase, its open findings, the phases reached, and where each resume leads (None: refused)."""
        early, B = ["start", "brief", "challenge"], ["F1"]
        cases = [
            ("challenge", B, early, {"": "brief", "brief": "brief", "start": "start", "challenge": None, "contract": None}),
            ("challenge", [], early, {"": "challenge", "brief": "brief", "challenge": "challenge", "contract": None}),
            ("brief", B, early, {"": "brief", "brief": "brief", "challenge": None, "contract": None}),
            ("brief", [], early, {"": "brief", "brief": "brief", "challenge": None, "contract": None}),
            ("start", [], early, {"": "start", "brief": "brief", "challenge": None, "contract": None}),
            ("contract", [], [*early, "contract"], {"": "contract", "brief": "brief", "challenge": "challenge"}),
            ("contract", [], ["start", "contract"], {"": "contract", "start": "start", "brief": None, "challenge": None}),
        ]
        for phase, findings, reached, ways in cases:
            for way, want in ways.items():
                with self.subTest(phase=phase, findings=findings, reached=reached, way=way):
                    loop = self.loop(phase, state="parked", park_reason="x", open_blockers=findings, reached=reached)
                    event = f"resume:{way}" if way else "resume"
                    if want is None:
                        with self.assertRaises(core.Refused):
                            self.go(loop, event)
                        continue
                    new = self.go(loop, event)
                    self.assertEqual((new["phase"], new["state"], new["open_blockers"]), (want, "running", findings))

    def test_a_repaired_brief_and_a_passed_challenge_leave_no_finding_open(self):
        for phase, event in (("brief", "brief-done"), ("challenge", "challenge-pass")):
            with self.subTest(event=event):
                self.assertEqual(self.go(self.loop(phase, open_blockers=["F1"], challenge=True), event)["open_blockers"], [])


if __name__ == "__main__":
    unittest.main()
