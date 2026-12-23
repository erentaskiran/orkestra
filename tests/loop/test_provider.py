#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/provider.py.
Run: python3 -I tests/loop/test_provider.py -v"""
import calendar
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import alive, provider, waits
from orkloop.round import collect, launch
from orkloop.state import core, schema


NOON = 12 * 86400 + 12 * 3600
IST = " (Europe/Istanbul)"


def utc(y, mo, d, h=0, mi=0):
    return calendar.timegm((y, mo, d, h, mi, 0))


def limit(text):
    return {"out": dict(harness.PROVIDER, terminal_reason="api_error", result=text)}


def says(when):
    return limit(f"You've hit your weekly limit · resets {when}")


class Issue246ProviderReset(harness.Admit):
    """#246: a provider limit that names its reset time holds the limited loop, and every other loop's next
    model round, until that time."""

    def test_reset_at(self):
        base = utc(2026, 12, 14, 6, 37)
        cases = [
            ("3am" + IST, base, utc(2026, 12, 15)),
            ("3am" + IST, utc(2026, 12, 14, 22, 3), utc(2026, 12, 15)),
            ("3am" + IST, utc(2026, 12, 15), utc(2026, 12, 15)),
            ("3am" + IST, utc(2026, 12, 15, 0, 59), utc(2026, 12, 15)),
            ("3am" + IST, utc(2026, 12, 15, 1, 1), utc(2026, 12, 16)),
            ("11:50pm" + IST, utc(2026, 12, 14, 18), utc(2026, 12, 14, 20, 50)),
            ("11:50pm" + IST, utc(2026, 12, 14, 21, 10), utc(2026, 12, 14, 20, 50)),
            ("Dec 18, 3am" + IST, base, utc(2026, 12, 18)),
            ("Dec 18 at 3:30am" + IST, base, utc(2026, 12, 18, 0, 30)),
            ("Jan 2, 3am" + IST, utc(2026, 12, 30, 6, 37), utc(2027, 1, 2)),
            ("Jan 2, 2027, 3am" + IST, utc(2026, 12, 30, 6, 37), utc(2027, 1, 2)),
            ("12am (UTC)", utc(2026, 12, 14, 18), utc(2026, 12, 15)),
            ("12pm (UTC)", utc(2026, 12, 14, 6), utc(2026, 12, 14, 12)),
            ("3am (America/New_York)", utc(2026, 10, 31, 20), utc(2026, 11, 1, 8)),
            ("2026-12-15T00:00:00Z", base, utc(2026, 12, 15)),
            ("at 2026-12-15T03:00:00.000+03:00", base, utc(2026, 12, 15)),
        ]
        for text, b, want in cases:
            with self.subTest(text=text, base=b):
                self.assertEqual(provider.reset_at("You've hit your weekly limit · resets " + text, b), want)
        for text in ("Dec 10, 3am" + IST, "Dec 30, 3am" + IST, "Feb 30, 3am" + IST, "3am (Mars/Base)",
                     "3am (../etc)", "13am (UTC)", "soon", ""):
            with self.subTest(none=text):
                got = provider.reset_at("You've hit your weekly limit · resets " + text if text else "", base)
                self.assertIsNone(got)

    def test_no_zone_is_local_time(self):
        old = os.environ.get("TZ")

        def restore():
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.addCleanup(restore)
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        self.assertEqual(provider.reset_at("You've hit your weekly limit · resets 3am", 1797206400),
                         1797271200)

    def waits(self, first, *more, role="distill", n=1):
        self.set_clock(NOON)
        self.scenario(role, [says(first), *more])
        self.start(n, role)
        self.tick()
        self.round(n, 1)
        self.assertEqual(self.loop_row(n)[:2], (role, "waiting:provider"))
        self.assertEqual(len(self.units(n)), 1)

    def at(self, h):
        self.set_clock(NOON + round(h * 3600))
        self.tick()

    def holds(self, lid):
        return [d for r, d in self.events("provider-hold") if r == f"L{lid}"]

    def test_every_loop_holds_until_the_reset_then_runs(self):
        self.waits("3am (UTC)", {"out": harness.result(harness.DISTILL)})
        self.scenario("contract", [{"hang": True}])
        self.start(2)
        self.enqueue(3)
        for h in (0.02, 1, 5, 7, 14.99):
            self.at(h)
            self.assertEqual(len(self.units(1)), 1, h)
            self.assertEqual(self.loop_row(1)[1], "waiting:provider", h)
            self.assertEqual(self.units(2), [], h)
            self.assertEqual(self.loop_row(2)[1], "running", h)
            self.assertEqual(self.units(3), [], h)
        until = f"until {self.ts(NOON + 15 * 3600)}"
        self.assertEqual(self.holds(1), [until])
        self.assertEqual(self.holds(2), [until])
        self.at(15)
        self.assertEqual(len(self.units(1)), 2)
        self.assertEqual(len(self.units(2)), 1)
        self.round(1, 2)
        self.assertEqual(self.loop_row(1)[:2], ("done", "done"))

    def test_reset_days_away(self):
        self.waits("Jan 17, 3am (UTC)", {"out": harness.result(harness.DISTILL)})
        self.at(84)
        self.assertEqual(self.loop_row(1)[:3], ("distill", "waiting:provider", None))
        self.assertEqual(len(self.units(1)), 1)
        self.at(87)
        self.assertEqual(len(self.units(1)), 2)

    def test_reset_passed_while_the_runner_was_down(self):
        self.waits("3am (UTC)", {"out": harness.result(harness.DISTILL)})
        self.at(23)
        self.assertEqual(len(self.units(1)), 2)
        self.assertNotEqual(self.loop_row(1)[1], "parked")

    def test_cap_and_backoff_count_from_the_first_limit_after_the_reset(self):
        self.waits("3am (UTC)", says("3am (UTC)"), says("3am (UTC)"))
        self.prof(loop_tick_s=86400)
        self.at(15)
        self.assertEqual(len(self.units(1)), 2)
        self.round(1, 2)
        self.set_clock(NOON + 15 * 3600 + 59)
        self.tick()
        self.assertEqual(len(self.units(1)), 2)
        self.set_clock(NOON + 15 * 3600 + 60)
        self.tick()
        self.assertEqual(len(self.units(1)), 3)
        self.round(1, 3)
        self.assertEqual(self.loop_row(1)[1], "waiting:provider")
        self.set_clock(NOON + 21 * 3600 + 1)
        self.tick()
        self.assertEqual(self.loop_row(1)[:3], ("distill", "parked", "provider-wait-max"))
        self.assertEqual(len(self.units(1)), 3)

    def test_a_new_reset_time_holds_again(self):
        self.waits("3am (UTC)", says("8am (UTC)"), {"out": harness.result(harness.DISTILL)})
        self.at(15)
        self.assertEqual(len(self.units(1)), 2)
        self.round(1, 2)
        self.at(19.9)
        self.assertEqual(len(self.units(1)), 2)
        self.assertEqual(self.loop_row(1)[1], "waiting:provider")
        self.at(20)
        self.assertEqual(len(self.units(1)), 3)

    def test_a_late_collect_reads_the_time_from_the_start(self):
        self.set_clock(NOON)
        self.scenario("distill", [says("3am (UTC)"), {"hang": True}])
        self.start(1, "distill")
        self.tick()
        self.wait_rc(1, 1)
        self.at(17)
        self.set_clock(NOON + 17 * 3600 + 5)
        self.tick()
        self.assertEqual(len(self.units(1)), 2)
        self.assertEqual(self.loop_row(1)[1], "running")

    def test_the_latest_reset_holds_the_others(self):
        self.set_clock(NOON)
        self.scenario("distill", [says("3am (UTC)"), {"hang": True}])
        self.scenario("acceptance", [says("8am (UTC)"), {"hang": True}])
        self.scenario("contract", [{"hang": True}])
        self.start(1, "distill")
        self.start(2, "acceptance")
        self.tick()
        self.round(1, 1)
        self.round(2, 1)
        self.assertEqual(self.loop_row(1)[1], "waiting:provider")
        self.assertEqual(self.loop_row(2)[1], "waiting:provider")
        self.start(3)
        self.at(1)
        self.assertEqual(self.holds(3), [f"until {self.ts(NOON + 20 * 3600)}"])
        self.at(15)
        self.assertEqual([len(self.units(n)) for n in (1, 2, 3)], [2, 1, 0])
        self.at(20)
        self.assertEqual(len(self.units(2)), 2)
        self.assertEqual(len(self.units(3)), 1)

    def test_steps_and_a_resumed_loop_are_not_held(self):
        self.waits("3am (UTC)", {"out": harness.result(harness.DISTILL)})
        self.start(2, "start")
        self.at(1)
        self.assertEqual(self.units(2), [(2, 1)])
        self.assertEqual(self.sql("SELECT kind FROM loop_units WHERE loop=2"), [("step",)])
        self.assertEqual(len(self.units(1)), 1)
        self.ork("loop", "pause", "L1")
        self.ork("loop", "resume", "L1")
        self.tick()
        self.tick()
        self.assertEqual(len(self.units(1)), 2)


class RefusedAgentToken(harness.Admit):
    REFUSED = "Failed to authenticate. API Error: 401 OAuth token has expired."

    def notified(self):
        return [json.loads(r)["text"] for (r,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]

    def test_the_loop_waits_and_goes_on_with_a_new_token(self):
        refused = {"out": dict(harness.PROVIDER, subtype="success", api_error_status=401, terminal_reason="api_error",
                               result=self.REFUSED, total_cost_usd=0)}
        self.set_clock(NOON)
        self.scenario("distill", [refused] * 4 + [{"out": harness.result(harness.DISTILL)}])
        self.start(1, "distill")
        self.tick()
        self.round(1, 1)
        self.enqueue(2)
        self.assertEqual(self.loop_row(1)[:2], ("distill", "waiting:provider"))
        self.assertEqual(self.sql("SELECT total_rounds FROM loops WHERE id=1"), [(0,)])
        self.set_clock(NOON + 3 * 3600)
        self.tick()
        self.round(1, 2)
        self.assertEqual((self.loop_row(1)[1], self.loop_row(2)[:2]), ("waiting:provider", ("start", "queued")))
        [text] = self.notified()
        self.assertIn("L1 provider wait over 2 h", text)
        self.assertTrue(text.endswith("): loop.auth_token_file needs a new token, the provider refuses this one (401): "
                                      + self.REFUSED), text)
        for seq, hours in ((3, 9), (4, 60)):
            self.set_clock(NOON + hours * 3600)
            with open(os.path.join(self.env["ORK_STATE"], "loops", "runner-tick"), "w") as f:
                f.write(str(NOON + hours * 3600 - 1))
            self.tick()
            self.assertEqual(self.loop_row(1)[1], "running")
            self.round(1, seq)
            self.assertEqual((self.loop_row(1)[1], self.loop_row(2)[1]), ("waiting:provider", "queued"))
        self.assertEqual(self.notified(), [text])
        self.assertEqual(self.sql("SELECT total_rounds FROM loops WHERE id=1"), [(0,)])
        self.set_clock(NOON + 62 * 3600)
        self.tick()
        self.round(1, 5)
        self.assertEqual(self.loop_row(1)[:2], ("done", "done"))
        self.tick()
        self.assertNotEqual(self.loop_row(2)[1], "queued")

    def test_the_notification_of_another_provider_wait_names_its_error(self):
        self.set_clock(NOON)
        self.scenario("distill", [{"out": dict(harness.PROVIDER, terminal_reason="api_error")}, {"hang": True}])
        self.start(1, "distill")
        self.tick()
        self.round(1, 1)
        self.set_clock(NOON + 3 * 3600)
        self.tick()
        [text] = self.notified()
        self.assertIn("L1 provider wait over 2 h", text)
        self.assertTrue(text.endswith("): api_error_status 429; api_error"), text)


class Issue535TwoCauses(harness.Admit):
    """#535: a refused token and an outage in one wait: each has its own start, its own notification and its own limit."""
    REFUSED = dict(harness.PROVIDER, api_error_status=401, terminal_reason="api_error", result="401 OAuth token has expired")
    DOWN = dict(harness.PROVIDER, api_error_status=503, terminal_reason="api_error", result="down")
    TOLD = {"park": "provider-wait-max: api_error_status 503", "token": "loop.auth_token_file needs a new token",
            "outage": "api_error_status 503", "file": "loop.auth_token_file is empty or cannot be read"}
    BAD = ("", "ork: the agent token file is empty\n", 125)

    def told(self, since=0):
        """The cause that each notification after outbox row since names."""
        rows = self.sql("SELECT payload FROM outbox WHERE kind='notify' AND id>? ORDER BY id", since)
        return [next(k for k, text in self.TOLD.items() if text in json.loads(p)["text"]) for (p,) in rows]

    def test_a_long_outage_then_a_refused_token_with_a_queue(self):
        self.set_clock(NOON)
        self.scenario("distill", [{"out": self.DOWN}] * 2 + [{"out": self.REFUSED}] * 2 + [{"hang": True}])
        self.start(1, "distill")
        self.tick()
        self.round(1, 1)
        self.enqueue(2)
        for seq, hours, told in ((2, 3, ["outage"]), (3, 4, ["outage"]), (4, 6.5, ["outage", "token"])):
            self.set_clock(NOON + int(hours * 3600))
            self.tick()
            self.round(1, seq)
            self.assertEqual((self.loop_row(1)[1], self.loop_row(2)[1]), ("waiting:provider", "queued"), hours)
            self.assertEqual(self.told(), told, hours)

    def play(self, c, end, *causes, mark=None, back=None):
        """Loop 1 for end hours with a tick each half hour, in this process; causes are (hour, the answer to each round
        from then on: a CLI result, BAD, None for a good round); at each such hour after the first a person starts a round.
        mark is a wait-long event that an older version left, back the hour at which the clock is set back 2 hours.
        Returns [(hour, cause)] of what the user is told."""
        c.execute("DELETE FROM loop_units")
        c.execute("DELETE FROM events")
        if mark:
            core.event(c, "j", "L1", "wait-long", mark)
        c.execute("UPDATE loops SET state='running', park_reason=NULL WHERE id=1")
        [[row]] = self.sql("SELECT COALESCE(MAX(id), 0) FROM outbox")
        out, seen, seq = [], 0, 0
        for half in range(end * 2 + 1):
            now, (since, answer) = NOON + half * 1800, [x for x in causes if x[0] <= half / 2][-1]
            now -= 7200 if back is not None and half / 2 >= back else 0
            self.set_clock(now)
            alive.tick(c, {"loop.tick_s": "1800"})
            waits.loop_wait(c, 1, {})
            if since == half / 2 and causes.index((since, answer)):
                c.execute("UPDATE loops SET state='running' WHERE id=1 AND state='waiting:provider'")
            if c.execute("SELECT state FROM loops WHERE id=1").fetchone()[0] == "running":
                seq += 1
                d = os.path.join(self.d, f"round{seq}")
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, "out.json"), "w") as f:
                    json.dump(answer, f)
                said = answer if answer is self.BAD else (json.dumps(answer), "", 1)
                outcome, _, error = collect.classify_round(*said) if answer else ("ok", None, "")
                c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, ended, outcome, error)"
                          " VALUES(1, ?, 'round', 'distill', 'distill', ?, ?, ?, ?, ?)",
                          (seq, d, self.ts(now), self.ts(now), outcome, error))
                if answer:
                    c.execute("UPDATE loops SET state='waiting:provider' WHERE id=1")
            c.commit()
            told = self.told(row)
            out += [(half / 2, cause) for cause in told[seen:]]
            seen = len(told)
        return out

    def test_the_orders(self):
        self.start(1, "distill")
        token, down = self.REFUSED, self.DOWN
        limit = dict(harness.PROVIDER, result=f"resets {self.ts(NOON + 15 * 3600)}")
        turns = [(h, (token, down)[h % 2]) for h in range(12)]
        self.check({
            "outage, token": ((60, (0, down), (4, token)), [(2.5, "outage"), (6.5, "token")]),
            "token, outage": ((14, (0, token), (9, down)), [(2.5, "token"), (11.5, "outage")]),
            "token, outage without end": ((20, (0, token), (9, down)), [(2.5, "token"), (11.5, "outage"), (15.5, "park")]),
            "outage, token, outage": ((14, (0, down), (1, token), (9, down)), [(3.5, "token"), (11.5, "outage")]),
            "token, short outage, token": ((60, (0, token), (4, down), (5, token)), [(2.5, "token")]),
            "one after the other": ((30, *turns, (12, token)), [(2.5, "token")]),
            "a good round between": ((12, (0, token), (4, None), (5, token)), [(2.5, "token"), (7.5, "token")]),
            "a limit, resumed by a person, token": ((14, (0, limit), (1, token)), [(3.5, "token")]),
            "a limit, resumed by a person, outage": ((14, (0, limit), (1, down)), []),
            "a limit that ended, token": ((24, (0, limit), (15, token)), [(17.5, "token")]),
        })
        self.check({
            "cd877a6 told of the outage": ((9, (0, token), (1, down), (6, token)), [(3.5, "outage"), (6.5, "token")]),
            "0.7.0 told of the outage": ((9, (0, down)), [(6.5, "park")]),
        }, mark=f"provider wait since {self.ts(NOON)}")

    def test_a_clock_that_is_set_back_stops_no_wait(self):
        """#559: the rounds after it have earlier times than those before it."""
        self.start(1, "distill")
        token, down = self.REFUSED, self.DOWN
        self.check({
            "token, outage": ((8, (0, token), (1, down)), [(3.5, "outage"), (7.5, "park")]),
            "token, short outage, token": ((8, (0, token), (1, down), (2, token)), [(4.5, "token")]),
            "outage": ((8, (0, down)), [(3.5, "outage"), (7.5, "park")]),
        }, back=1)
        self.assertEqual(self.sql("SELECT ended FROM loop_units WHERE seq=3"), [(self.ts(NOON - 3600),)])

    def check(self, orders, mark=None, back=None):
        """Play each order; what the user is told is the hour and the cause that it names."""
        env = {k: self.env[k] for k in ("ORK_CLOCK", "HOME")}
        with mock.patch.dict(os.environ, env), mock.patch.object(core, "STATE", self.env["ORK_STATE"]):
            c = schema.db()
            self.addCleanup(c.close)
            for name, (args, want) in orders.items():
                with self.subTest(order=name):
                    self.assertEqual(self.play(c, *args, mark=mark, back=back), want)


class UnreadAgentToken(harness.Admit):
    """An agent token file that is empty, gone or not readable makes loops wait, as a refused token does."""
    REFUSED, DOWN, BAD, TOLD = (getattr(Issue535TwoCauses, k) for k in ("REFUSED", "DOWN", "BAD", "TOLD"))
    told, play, check = Issue535TwoCauses.told, Issue535TwoCauses.play, Issue535TwoCauses.check

    def test_the_loop_waits_for_days_and_goes_on_with_a_good_file(self):
        self.set_clock(NOON)
        self.scenario("distill", [{"out": harness.result(harness.DISTILL)}])
        self.start(1, "distill")
        good, moved = harness.read_file(self.token), self.token + ".old"

        def empty():
            with open(self.token, "w") as f:
                f.write("\n")

        for seq, (hours, spoil) in enumerate(((0, empty), (30, lambda: os.rename(self.token, moved)),
                                             (60, lambda: os.mkdir(self.token))), 1):
            spoil()
            self.set_clock(NOON + hours * 3600)
            os.makedirs(os.path.join(self.env["ORK_STATE"], "loops"), exist_ok=True)
            with open(os.path.join(self.env["ORK_STATE"], "loops", "runner-tick"), "w") as f:
                f.write(str(NOON + hours * 3600 - 1))
            self.tick()
            self.assertEqual(self.loop_row(1)[1], "running", seq)
            self.round(1, seq)
            if seq == 1:
                self.enqueue(2)
            self.assertEqual((self.loop_row(1)[1], self.loop_row(2)[1]), ("waiting:provider", "queued"), seq)
        self.assertEqual(self.sql("SELECT DISTINCT outcome, error FROM loop_units WHERE loop=1"),
                         [("provider-limit", "loop.auth_token_file is empty or cannot be read")])
        self.assertEqual(self.calls("claude"), [])
        [text] = [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]
        self.assertRegex(text, r"^L1 provider wait over 2 h .*: loop.auth_token_file is empty or cannot be read$")
        os.rmdir(self.token)
        with open(self.token, "w") as f:
            f.write(good)
        self.set_clock(NOON + 62 * 3600)
        self.tick()
        self.round(1, 4)
        self.assertEqual(self.loop_row(1)[:2], ("done", "done"))

    def test_the_tries_back_off_to_an_hour_and_count_no_round(self):
        self.set_clock(NOON)
        self.start(1, "distill")
        with open(self.token, "w"):
            pass
        self.tick()
        now = NOON
        for seq, delay in enumerate((60, 120, 240, 480, 960, 1920, 3600, 3600), 1):
            self.round(1, seq)
            self.set_clock(now + delay - 1)
            self.tick()
            self.assertEqual((self.loop_row(1)[1], len(self.units(1))), ("waiting:provider", seq), delay)
            now += delay
            self.set_clock(now)
            self.tick()
            self.assertEqual((self.loop_row(1)[1], len(self.units(1))), ("running", seq + 1), delay)
        self.assertEqual(self.sql("SELECT total_rounds FROM loops WHERE id=1"), [(0,)])

    def test_the_start_script_names_a_file_that_it_cannot_open(self):
        with tempfile.TemporaryDirectory() as d:
            good, locked, ran = (os.path.join(d, n) for n in ("good", "locked", "ran"))
            for path in (good, locked):
                with open(path, "w") as f:
                    f.write("secret\n")
            os.chmod(locked, 0)

            def start(path, posix, command):
                env = dict(os.environ)
                env.pop("POSIXLY_CORRECT", None)
                if posix:
                    env["POSIXLY_CORRECT"] = "1"
                return subprocess.run(["sh", "-c", launch.ROUND_TOKEN_FD, "sh", path, "sh", "-c", command, "sh", ran],
                                      env=env, capture_output=True, text=True)

            bad = [os.path.join(d, "gone"), d] + ([] if os.access(locked, os.R_OK) else [locked])
            for path in bad:
                for posix in (False, True):
                    with self.subTest(path=path, posix=posix):
                        r = start(path, posix, ': >"$1"')
                        self.assertEqual((r.returncode, r.stderr), (125, "ork: cannot open the agent token file\n"))
                        self.assertFalse(os.path.exists(ran))
            r = start(good, False, "cat <&3")
            self.assertEqual((r.returncode, r.stdout), (0, "secret\n"))

    def test_a_claim_round_is_not_started(self):
        with mock.patch.dict(os.environ, HOME=self.env["HOME"]), self.assertRaisesRegex(core.Refused, "is not readable"):
            launch.loop_round_command([], c=None, loop=None, cfg={"loop.auth_token_file": self.token + ".gone"},
                                      role="claim_verify", wt=None, tmp=None, C=None, env=None)

    def test_only_a_round_without_output_is_read_so(self):
        said = "ork: the agent token file is empty\n"
        for out, err, rc, want in (("", said, 125, "provider-limit"), ("", "bwrap: x\n" + said, 125, "provider-limit"),
                                   ("", said, 1, "failed"), ('{"type": "result"}', said, 125, "failed"),
                                   ("", "timeout: failed to run command", 125, "failed"), ("", "cat: " + said, 125, "failed")):
            with self.subTest(out=out, err=err, rc=rc):
                self.assertEqual(collect.classify_round(out, err, rc)[0], want)

    def test_the_orders_of_a_bad_file_a_refused_token_and_an_outage(self):
        self.start(1, "distill")
        bad, token, down = self.BAD, self.REFUSED, self.DOWN
        limit = dict(harness.PROVIDER, result=f"resets {self.ts(NOON + 15 * 3600)}")
        self.check({
            "file, token": ((14, (0, bad), (4, token)), [(2.5, "file"), (6.5, "token")]),
            "token, file, token": ((14, (0, token), (4, bad), (8, token)), [(2.5, "token"), (6.5, "file")]),
            "file, outage without end": ((20, (0, bad), (9, down)), [(2.5, "file"), (11.5, "outage"), (15.5, "park")]),
            "outage, file, outage": ((20, (0, down), (3, bad), (9, down)), [(2.5, "outage"), (5.5, "file"), (15.5, "park")]),
            "file, short outage, file": ((60, (0, bad), (4, down), (5, bad)), [(2.5, "file")]),
            "file and outage in turn": ((30, *((h, (bad, down)[h % 2]) for h in range(30))), [(2.5, "file"), (3.5, "outage")]),
            "file and token in turn": ((30, *((h, (bad, token)[h % 2]) for h in range(30))), [(2.5, "file"), (3.5, "token")]),
            "a limit, resumed by a person, file": ((14, (0, limit), (1, bad)), [(3.5, "file")]),
        })


if __name__ == "__main__":
    unittest.main()
