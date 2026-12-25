#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/timeline.py.
Run: python3 -I cli/tests/loop/test_timeline.py -v"""
import os
import sys
import time
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import phase, timeline


BASE = int(datetime(2026, 6, 15, 9, 0).timestamp())
STAGE_KINDS = ("plan", "build", "check", "review", "merge")
WAITS = ("queue", "person", "paused", "ci", "place", "provider", "other")
CHECKS = "PR #4 open, waiting for checks: a"


def at(clock):
    """Epoch of "MM" or "MM:SS" minutes after 09:00."""
    minutes, _, seconds = str(clock).partition(":")
    return BASE + 60 * int(minutes) + int(seconds or 0)


def second(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def minute(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def unit(role, phase_, start, stop, outcome="ok", usd=1.0, said=None):
    return ("unit", role, phase_, start, stop, outcome, usd, said)


def step(role, start, stop, **over):
    return unit(role, role, start, stop, **over)


def ev(clock, kind, detail=""):
    return ("event", kind, clock, detail)


class Story(unittest.TestCase):
    def story(self, *items, end=None, created=0, noise=()):
        units, events = [], []
        for item in items:
            if item[0] == "event":
                _, kind, clock, detail = item
                events.append({"kind": kind, "ts": clock if clock == "soon" else minute(at(clock)), "detail": detail})
                continue
            _, role, phase_, start, stop, outcome, usd, said = item
            seq = len(units) + 1
            kind = "step" if role in ("land", "verify", "collect") else "round"
            units.append({"seq": seq, "kind": kind, "role": role, "phase": phase_, "usd": usd,
                          "started": second(at(start)) if start != "x" else "x",
                          "ended": None if stop is None else second(at(stop)),
                          "outcome": None if stop is None else outcome})
            events.append({"kind": "unit-start", "ts": "x", "detail": f"u{seq} {role} m session s"})
            if stop is not None:
                how = {"lost": "unit-lost", "timeout": "timeout"}.get(outcome, "unit-end")
                detail = f"u{seq} step {role} ok merge-pending: {said}" if said else f"u{seq} {role} {outcome}"
                events.append({"kind": how, "ts": minute(at(stop)), "detail": detail})
        events += noise
        out = timeline.spans({"created": minute(at(created))}, units, events,
                             None if end is None else at(end))
        self.check(out, units, at(created), None if end is None else at(end))
        return out

    def check(self, out, units, created, end):
        if not out:
            self.assertEqual(end, created)
            return
        self.assertEqual(out[0]["start"], created)
        self.assertEqual(out[-1]["end"], end)
        for s in out:
            self.assertEqual(set(s), {"kind", "round", "start", "end", "usd", "failed", "why"})
            self.assertIn(s["kind"], STAGE_KINDS + WAITS)
            self.assertEqual(s["round"] is None, s["kind"] in WAITS)
            if s["end"] is not None:
                self.assertGreater(s["end"], s["start"])
        for a, b in zip(out, out[1:]):
            self.assertEqual(a["end"], b["start"])
            self.assertNotEqual(a["kind"], b["kind"])
        readable = sum(u["usd"] or 0 for u in units if u["started"] != "x")
        self.assertAlmostEqual(sum(s["usd"] for s in out), readable)

    def kinds(self, out):
        return [s["kind"] for s in out]

    def failed(self, out):
        return [s["kind"] for s in out if s["failed"]]


class TimelineStages(Story):
    def test_rounds_count_returns_only(self):
        out = self.story(step("red", 0, 1), step("verify", 1, 2), step("green", 2, 3), step("verify", 3, 4), end=4)
        self.assertEqual([(s["kind"], s["round"]) for s in out],
                         [("build", 1), ("check", 1), ("build", 2), ("check", 2)])

    def test_pause_park_and_retry_keep_the_round(self):
        out = self.story(step("review", 0, 1), ev(1, "paused"), ev(5, "resumed"), step("review", 5, 6),
                         ev(6, "parked", "question"), ev(9, "resumed"),
                         step("review", 9, 10, outcome="lost"), step("review", 10, 11), end=11)
        self.assertEqual([(s["kind"], s["round"]) for s in out if s["round"]], [("review", 1)] * 3)
        self.assertEqual(self.failed(out), [])

    def test_red_phase_events(self):
        for source, target in sorted(timeline.RED_EDGES):
            with self.subTest(source=source, target=target):
                out = self.story(step(source, 0, 1), ev(1, "phase", f"{source} -> {target}"),
                                 unit("x", target, 5, 6), end=6)
                self.assertTrue(out[0]["failed"])
                self.assertFalse(out[-1]["failed"])

    def test_red_verify_is_not_red_on_its_repair(self):
        out = self.story(step("verify", 0, 1), ev(1, "phase", "verify -> green"), step("green", 1, 2), end=2)
        self.assertEqual(self.failed(out), ["check"])

    def test_other_edges_and_a_persons_choice_are_not_red(self):
        for source in ("land", "verify"):
            out = self.story(step(source, 0, 1), ev(1, "phase", f"{source} -> review"), step("review", 1, 2), end=2)
            self.assertEqual(self.failed(out), [])
        out = self.story(step("review", 0, 1), ev(1, "parked", "question"), ev(2, "phase", "review -> green"),
                         ev(2, "resumed"), step("green", 3, 4), end=4)
        self.assertEqual(self.failed(out), [])

    def test_parks(self):
        for reason in timeline.RED_PARKS + ("question", "request-gap", "merge-wait-max"):
            for detail in (reason, f"{reason}: text"):
                with self.subTest(detail=detail):
                    out = self.story(step("review", 0, 1), ev(1, "parked", detail), end=5)
                    self.assertEqual(out[0]["failed"], reason in timeline.RED_PARKS)

    def test_bad_last_unit(self):
        for outcome in ("lost", "timeout", "failed", "invalid", "budget-hit"):
            self.assertEqual(self.failed(self.story(step("green", 0, 1, outcome=outcome), end=1)), ["build"])
        for items in ([step("green", 0, 1, outcome="provider-limit")], [step("green", 0, None)],
                      [step("green", 0, 1, outcome="lost"), step("green", 1, 2)]):
            self.assertEqual(self.failed(self.story(*items)), [])

    def test_looks_at_ci(self):
        items = [step("land", n * 10, n * 10 + 1, said=CHECKS) for n in range(10)]
        out = self.story(*items, end=100)
        self.assertEqual(self.kinds(out), ["merge", "ci"])
        self.assertEqual((out[0]["usd"], out[1]["usd"], out[1]["why"]), (1.0, 9.0, CHECKS))

    def test_provider_rounds(self):
        for role, collect in (("review", True), ("green", False)):
            items = []
            for n in range(3):
                start = n * 20
                items.append(step(role, start, start + 1, outcome="provider-limit"))
                if collect:
                    items.append(unit("collect", role, start + 1, start + 2))
                items.append(ev(start + 2 if collect else start + 1, "provider-wait", "u1"))
            with self.subTest(role=role):
                out = self.story(*items, end=60)
                self.assertEqual(self.kinds(out)[1], "provider")
                self.assertEqual(len(out), 2)
                self.assertEqual(out[0]["usd"], 2.0 if collect else 1.0)
                self.assertEqual(self.failed(out), [])

    def test_every_park_reason_is_sorted(self):
        reasons = set(phase.LOOP_PARK_ANYWHERE)
        for edges in [*phase.PHASE_EDGES.values(), phase.BLOCKED_EDGES]:
            reasons |= {target[5:] for _, target in edges if target.startswith("park:")}
        unsorted = reasons - set(timeline.RED_PARKS) - set(timeline.OTHER_PARKS)
        self.assertEqual(unsorted, set(), f"sort into RED_PARKS or OTHER_PARKS of loop/timeline: {sorted(unsorted)}")
        self.assertFalse(set(timeline.RED_PARKS) & set(timeline.OTHER_PARKS))


class TimelineWaits(Story):
    def waits(self, out):
        return [(s["kind"], s["start"], s["end"], s["why"]) for s in out if s["round"] is None]

    def test_no_unit(self):
        self.assertEqual(self.story(end=0), [])
        self.assertEqual(self.waits(self.story()), [("queue", at(0), None, None)])

    def test_queue_and_unknown(self):
        out = self.story(step("brief", 5, 6), step("green", 66, 67), end=67)
        self.assertEqual(self.kinds(out), ["queue", "plan", "other", "build"])

    def test_short_other(self):
        out = self.story(step("brief", 0, 1), step("green", "1:59", 3), end=3)
        self.assertEqual(self.kinds(out), ["plan", "build"])
        self.assertEqual(out[0]["end"], at("1:59"))
        self.assertEqual(self.kinds(self.story(step("brief", 0, 1), step("green", 2, 3), end=3)),
                         ["plan", "other", "build"])

    def test_park_in_the_minute_of_the_end(self):
        for how in ("resumed", "auto-resumed"):
            out = self.story(step("brief", 0, "2:10"), ev(2, "parked", "question: why"), ev(7, how),
                             step("green", 7, 8), end=8)
            self.assertEqual(self.waits(out), [("person", at("2:10"), at(7), "question")])

    def test_pause_and_a_running_unit(self):
        head = {"kind": "unit-start", "ts": "x", "detail": "u1 green m"}
        tail = {"kind": "unit-end", "ts": minute(at(5)), "detail": "u1 green ok"}
        units = [{"seq": 1, "kind": "round", "role": "green", "phase": "green", "usd": 1, "started": second(at(0)),
                  "ended": second(at(5)), "outcome": "ok"}]
        paused = {"kind": "paused", "ts": minute(at(2)), "detail": ""}
        resumed = {"kind": "resumed", "ts": minute(at(3)), "detail": ""}
        for events, want in (([head, paused, tail, {**resumed, "ts": minute(at(9))}], ["build", "paused", "other"]),
                             ([head, paused, resumed, tail], ["build", "other"])):
            out = timeline.spans({"created": minute(at(0))}, units, events, at(12))
            self.check(out, units, at(0), at(12))
            self.assertEqual(self.kinds(out), want)
            self.assertEqual(out[0]["end"], at(5))

    def test_place_and_provider(self):
        for kind, want in (("heavy-wait", "place"), ("admission-wait", "place"), ("provider-wait", "provider"),
                           ("provider-hold", "provider")):
            out = self.story(step("green", 0, 1), ev(1, kind, "said"), step("verify", 9, 10), end=10)
            self.assertEqual(self.waits(out), [(want, at(1), at(9), "said" if want == "place" else None)])

    def test_waits_after_a_refused_round(self):
        for events, want, why in ((("parked", "invalid-twice: x"), "person", "invalid-twice"),
                                  (("heavy-wait", "said"), "place", "said")):
            out = self.story(step("red", 0, 1), unit("redcheck", "red", 1, 6, outcome="failed"),
                             ev(6, "invalid-result", "u1 red invalid: x"), ev(6, *events),
                             ev(40, "resumed"), step("red", 40, 50), end=50)
            self.assertEqual(self.waits(out), [(want, at(6), at(40), why)])

    def test_place_inside_a_pause(self):
        out = self.story(step("green", 0, 1), ev(1, "paused"), ev(3, "heavy-wait", "x"), ev(8, "resumed"), end=9)
        self.assertEqual(self.kinds(out), ["build", "paused", "other"])

    def test_merge_pending(self):
        for said in (CHECKS, "PR #4 CI failed (a); waiting for run 7 to finish before one rerun",
                     "PR #4 rerun not visible yet", "ci-rerun: PR #4 a failed on abc; reran runs 7 once",
                     "waiting for CI: a pending", "PR #4 not merged: waiting for CI: a pending"):
            out = self.story(step("land", 0, 1, said=said), end=9)
            self.assertEqual(self.waits(out), [("ci", at(1), at(9), said)])
        for said in ("PR #4 open, not merged: x", "network: x",
                     "waiting for a review from bob on the verified head"):
            out = self.story(step("land", 0, 1, said=said), end=9)
            self.assertEqual(self.waits(out), [("other", at(1), at(9), said)])

    def test_open_waits(self):
        for kind, want in (("parked", "person"), ("paused", "paused")):
            out = self.story(step("green", 0, 1), ev(2, kind, "question"))
            self.assertEqual((out[-1]["kind"], out[-1]["end"]), (want, None))
        self.assertEqual(self.kinds(self.story(ev(2, "paused"))), ["queue", "paused"])

    def test_claim_rounds_are_not_units(self):
        claim = [{"kind": "unit-start", "ts": minute(at(3)), "detail": "claim 224: claim-verify"},
                 {"kind": "unit-end", "ts": minute(at(4)), "detail": "claim 224: ok"}]
        items = (step("green", 1, 2), ev(2, "parked", "question"))
        self.assertEqual(self.story(*items, end=9, noise=claim), self.story(*items, end=9))

    def test_bad_times(self):
        out = self.story(step("green", "x", 2), step("verify", 3, 6), step("review", 4, 8),
                         ev("soon", "parked", "question"), end=9)
        self.assertEqual(self.kinds(out), ["queue", "check", "review", "other"])
        self.assertEqual(out[2]["start"], at(6))


if __name__ == "__main__":
    unittest.main()
