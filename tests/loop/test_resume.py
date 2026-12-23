#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/resume.py.
Run: python3 -I tests/loop/test_resume.py -v"""
import json
import os
import shlex
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import phase, queue, resume, store, tick, waits
from orkloop.round import collect


T = 1_000_000
NETWORK = "fatal: unable to access 'https://github.com/x/y/': Could not resolve host: github.com"
SYSTEMCTL = "TimeoutExpired: Command '['systemctl', '--user', 'show']' timed out after 10 seconds"
LOCKED = "OperationalError: database is locked"


class Issue119Rule(unittest.TestCase):
    def test_waits(self):
        for reason, role, error, want in (("provider-wait-max", "green", "", 3600),
                                          ("lost-twice", "green", "", 600),
                                          ("loop-error", None, SYSTEMCTL, 600),
                                          ("loop-error", None, LOCKED, 600),
                                          ("loop-error", None, "OperationalError: database is busy", 600),
                                          ("failed-twice", "start", NETWORK, 600),
                                          ("failed-twice", "sync", NETWORK, 600)):
            with self.subTest(reason=reason, role=role, error=error):
                self.assertEqual(resume.wait_s(reason, role, error, 0), want)
        self.assertEqual(resume.wait_s("provider-wait-max", "green", "", 4), 57600)
        self.assertEqual(resume.MAX, 5)
        self.assertEqual([resume.wait_s("lost-twice", "green", "", n) for n in range(7)],
                         [600, 1200, 2400, 4800, 9600, None, None])

    def test_other_errors_and_roles_wait_for_a_person(self):
        for error in ("ValueError: x", "OperationalError: no such table: loops",
                      "TimeoutExpired: Command '['git', 'fetch']' timed out after 10 seconds", None):
            with self.subTest(error=error):
                self.assertIsNone(resume.wait_s("loop-error", None, error, 0))
        for role in ("verify", "green", "land", "review"):
            with self.subTest(role=role):
                self.assertIsNone(resume.wait_s("failed-twice", role, NETWORK, 0))
        for role in ("start", "sync"):
            with self.subTest(role=role):
                self.assertIsNone(resume.wait_s("failed-twice", role, "exit 1; boom", 0))

    def test_every_other_park_waits_for_a_person(self):
        reasons = {t[5:] for edges in (*phase.PHASE_EDGES.values(), phase.BLOCKED_EDGES) for _, t in edges
                   if t.startswith("park:")} | set(phase.LOOP_PARK_ANYWHERE)
        rest = reasons - {"provider-wait-max", "lost-twice", "loop-error", "failed-twice"}
        self.assertLessEqual({"failed-ci", "max-rounds", "timeout-twice", "worktree-missing"}, rest)
        for reason in sorted(rest):
            with self.subTest(reason=reason):
                self.assertIsNone(resume.wait_s(reason, "start", NETWORK, 0))

    def test_outage_rounds_are_provider_limit(self):
        def outcome(status, error):
            out = {"type": "result", "subtype": "success", "is_error": True, "terminal_reason": "api_error",
                   "api_error_status": status, "api_error": error, "total_cost_usd": 0}
            return collect.classify_round(json.dumps(out), "", 1)[0]
        for status, error in ((None, "connection_failed"), (500, None), (503, None), (599, None), (429, None),
                              (529, None), (401, None), (403, "token_revoked")):
            with self.subTest(status=status, error=error):
                self.assertEqual(outcome(status, error), "provider-limit")
        for status, error in ((400, None), (404, None), (499, None), (600, None), (None, "other"),
                              (403, None), (403, "request_forbidden"), (None, "token_revoked")):
            with self.subTest(status=status, error=error):
                self.assertEqual(outcome(status, error), "failed")

    def test_a_refused_token_names_its_config_key(self):
        def classify(**kv):
            out = {"type": "result", "subtype": "success", "is_error": True, "terminal_reason": "api_error"}
            return collect.classify_round(json.dumps(dict(out, **kv)), "", 1)
        why = "loop.auth_token_file needs a new token, the provider refuses this one"
        self.assertEqual(collect.TOKEN_REFUSED, why)
        for status, error in ((401, None), (403, "token_revoked")):
            for text, want in (("API Error: x", "API Error: x"), ("first\nlast\n", "last"), ("y" * 400, "y" * 300)):
                with self.subTest(status=status, text=text):
                    got = classify(api_error_status=status, api_error=error, result=text)
                    self.assertEqual((got[0], got[2]), ("provider-limit", f"{why} ({status}): {want}"))
            with self.subTest(status=status, refusal=True):
                self.assertEqual(classify(api_error_status=status, api_error=error, stop_reason="refusal")[0], "policy")
        self.assertEqual(classify(api_error_status=None, result="API Error: 401")[0], "failed")


class Issue119AutoResume(harness.Rounds):
    def in_process(self):
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        return c

    def ts(self, t):
        return store.loop_ts(t)

    def unit(self, lid, seq, started, ended, outcome, role="green", kind="round"):
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?)", lid, seq, kind, role, role, f"ork-L{lid or 0}-u{seq}",
                 self.udir(lid or 0, seq), self.ts(started), None if ended is None else self.ts(ended), outcome)

    def proof(self, started, outcome="ok", seq=1):
        self.unit(None, seq, started, started, outcome, role="post", kind="step")

    def parked(self, reason="lost-twice"):
        lid = self.start(1, "green", "--set", "loop.tdd=off")
        self.sql("UPDATE loops SET state='parked', park_reason=? WHERE id=?", reason, lid)
        self.unit(lid, 1, T - 60, T - 30, "lost")
        self.unit(lid, 2, T - 30, T, "lost")
        return lid

    def event(self, ref, kind, detail=""):
        self.sql("INSERT INTO events VALUES(?,?,?,?,?)", self.ts(T), "j", ref, kind, detail)

    def due_at(self, c, t):
        self.set_clock(t)
        return resume.due(c)

    def notify_rows(self):
        return [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def test_due_needs_the_wait_and_a_later_ok_unit(self):
        lid = self.parked()
        c = self.in_process()
        self.assertEqual(self.due_at(c, T + 600), [])
        self.proof(T, outcome="lost", seq=1)
        self.proof(T - 1, seq=2)
        self.assertEqual(self.due_at(c, T + 600), [])
        self.proof(T, seq=3)
        self.assertEqual(self.due_at(c, T + 599), [])
        self.assertEqual(self.due_at(c, T + 600), [lid])

    def test_drain_pause_and_open_units_hold_it(self):
        lid = self.parked()
        self.proof(T)
        c = self.in_process()
        self.assertEqual(self.due_at(c, T + 600), [lid])
        os.makedirs(os.path.dirname(queue.drain_flag()), exist_ok=True)
        with open(queue.drain_flag(), "w"):
            pass
        self.assertEqual(resume.due(c), [])
        os.remove(queue.drain_flag())
        self.assertEqual(resume.due(c), [lid])
        self.event(f"L{lid}", "paused")
        self.assertEqual(resume.due(c), [])
        self.event(f"L{lid}", "resumed")
        self.assertEqual(resume.due(c), [lid])
        self.sql("UPDATE loops SET state='running'")
        self.assertEqual(resume.due(c), [])
        self.sql("UPDATE loops SET state='parked'")
        self.sql("UPDATE loop_units SET ended=NULL WHERE loop=? AND seq=2", lid)
        self.assertEqual(resume.due(c), [])
        self.sql("DELETE FROM loop_units WHERE loop=?", lid)
        self.assertEqual(resume.due(c), [])

    def test_loop_error_waits_from_the_park(self):
        lid = self.parked("loop-error")
        parked = T + 6 * 3600
        self.event(f"L{lid}", "loop-error", LOCKED)
        self.sql("INSERT INTO outbox(kind, loop, payload, state) VALUES('notify',?,?,'done')", lid,
                 json.dumps({"loop": lid, "reason": "loop-error", "at": self.ts(parked)}))
        self.proof(parked - 1, seq=1)
        c = self.in_process()
        self.assertEqual(self.due_at(c, parked + 599), [])
        self.assertEqual(self.due_at(c, parked + 600), [])
        self.proof(parked, seq=2)
        self.assertEqual(self.due_at(c, parked + 599), [])
        self.assertEqual(self.due_at(c, parked + 600), [lid])
        self.sql("DELETE FROM outbox")
        self.assertEqual(resume.due(c), [])

    def test_at_most_five_times(self):
        lid = self.parked()
        self.proof(T)
        for _ in range(4):
            self.event(f"L{lid}", "auto-resumed")
        self.event("L99", "auto-resumed")
        c = self.in_process()
        self.assertEqual(self.due_at(c, T + 9599), [])
        self.assertEqual(self.due_at(c, T + 9600), [lid])
        self.event(f"L{lid}", "auto-resumed")
        self.assertEqual(self.due_at(c, T + 30 * 86400), [])

    def test_run_resumes_in_the_parked_phase(self):
        lid = self.parked()
        self.proof(T)
        c = self.in_process()
        row = "SELECT phase, state, park_reason, config FROM loops"
        [(_, _, _, config)] = before = self.sql(row)
        self.set_clock(T + 599)
        resume.run(c, lid)
        c.commit()
        self.event(f"L{lid}", "paused")
        self.set_clock(T + 600)
        resume.run(c, lid)
        c.commit()
        self.assertEqual(self.sql(row), before)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='auto-resumed'"), [(0,)])
        self.assertEqual(self.notify_rows(), [])
        self.event(f"L{lid}", "resumed")
        resume.run(c, lid)
        c.commit()
        self.assertEqual(self.sql(row), [("green", "running", None, config)])
        detail = "in green after lost-twice: 1 of 5, waited 10 min"
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='auto-resumed'"), [("L1", detail)])
        self.assertEqual([p["text"] for p in self.notify_rows()], [f"L1 j T1 resumed by itself {detail}"])

    def test_loop_error_park_notifies(self):
        lid = self.start(1)
        c = self.in_process()
        store.loop_park(c, lid, "loop-error", "ValueError: first\nlast line")
        c.commit()
        self.assertEqual(self.notify_rows(), [{"loop": lid, "reason": "loop-error", "at": self.ts(T),
                                               "text": "L1 j T1 parked: loop-error: last line"}])
        self.assertEqual(self.sql("SELECT kind FROM events WHERE kind IN ('loop-error', 'parked') ORDER BY rowid"),
                         [("loop-error",), ("parked",)])

    def test_loop_error_park_notifies_once_while_the_loop_stays_parked(self):
        lid = self.start(1)
        c = self.in_process()
        store.loop_park(c, lid, "loop-error", LOCKED)
        self.set_clock(T + 10)
        store.loop_park(c, lid, "loop-error", LOCKED)
        c.commit()
        self.assertEqual([p["at"] for p in self.notify_rows()], [self.ts(T)])
        self.sql("UPDATE loops SET state='running', park_reason=NULL")
        store.loop_park(c, lid, "loop-error", LOCKED)
        c.commit()
        self.assertEqual([p["at"] for p in self.notify_rows()], [self.ts(T), self.ts(T + 10)])

    def test_tick_resumes_only_while_new_work_may_start(self):
        lid = self.parked()
        self.in_process()
        self.seed_check()
        calls = []

        def patched(target, name, **kw):
            return mock.patch.object(target, name, **kw)
        with patched(resume, "due", return_value=[lid]):
            with patched(resume, "run", side_effect=lambda c, i: calls.append(i)):
                tick.loop_tick()
                self.assertEqual(calls, [lid])
                for name, closed in (("budget_check", mock.patch.object(waits, "budget_check", return_value=True)),
                                     ("provider_waiting", mock.patch.object(waits, "provider_waiting", return_value=True))):
                    with self.subTest(name=name), closed:
                        tick.loop_tick()
                        self.assertEqual(calls, [lid])
            with patched(resume, "run", side_effect=ValueError("boom")) as run:
                tick.loop_tick()
                run.assert_called_once()
            self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='loop-error'"), [(0,)])
            path = os.path.join(self.env["ORK_STATE"], "runner-check.json")
            with open(path) as f:
                check = json.load(f)
            with open(path, "w") as f:
                json.dump(dict(check, ok=False), f)
            with patched(resume, "run", side_effect=lambda c, i: calls.append(i)):
                tick.loop_tick()
            self.assertEqual(calls, [lid])

    def test_whole_loop_lost_twice_resumes_by_itself(self):
        log = os.path.join(self.d, "notify.log")
        self.sql("INSERT INTO config VALUES('notify.cmd',?,'sim')",
                 f'echo "$ORK_NOTIFY_REASON" >> {shlex.quote(log)}')
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}, {"hang": True}, {"hang": True}])
        self.tick()
        for unit in ("ork-L1-u1", "ork-L1-u2"):
            self.active(unit)
            self.assertEqual(self.sh(self.bin("fake_systemctl.py"), "--user", "stop", unit).returncode, 0)
            self.advance(16)
            self.tick()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        [(ended,)] = self.sql("SELECT ended FROM loop_units WHERE loop=1 AND seq=2")
        lost = store.loop_epoch(ended)
        config = self.sql("SELECT config FROM loops")
        self.wait_rc(0, 1)
        self.set_clock(lost + 599)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "lost-twice"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=1"), [(2,)])
        self.set_clock(lost + 600)
        self.tick()
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        self.assertEqual(self.sql("SELECT seq, phase, outcome FROM loop_units WHERE loop=1 AND seq>2"),
                         [(3, "green", None)])
        self.assertEqual(self.sql("SELECT config FROM loops"), config)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='auto-resumed'"), [(1,)])
        self.active("ork-L1-u3")
        self.tick()
        [(seq,)] = self.sql("SELECT MAX(seq) FROM loop_units WHERE loop IS NULL")
        self.wait_rc(0, seq)
        self.assertEqual(harness.read_file(log).splitlines(),
                         ["L1 j T1 parked in green: lost-twice: u2 green: no rc and the scope is gone",
                          "L1 j T1 resumed by itself in green after lost-twice: 1 of 5, waited 10 min"])


class LongOutage(harness.Rounds):
    """systemd starts nothing for two days and every loop is parked: only a try shows that it works again."""

    def setUp(self):
        super().setUp()
        self.start(1, "green", "--set", "loop.tdd=off")
        self.sql("UPDATE loops SET state='parked', park_reason='lost-twice'")
        for seq in (1, 2):
            self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome)"
                     " VALUES(1,?,'round','green','green',?,?,?,?,'lost')", seq, f"ork-L1-u{seq}", self.udir(1, seq),
                     store.loop_ts(T - 1), store.loop_ts(T))
        self.seed_check()
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()

    def tick_at(self, t):
        self.set_clock(t)
        tick.loop_tick()

    def posts(self):
        return self.sql("SELECT seq, outcome FROM loop_units WHERE loop IS NULL ORDER BY seq")

    def resumed(self):
        return self.sql("SELECT phase, state FROM loops"), self.sql("SELECT COUNT(*) FROM events WHERE kind='auto-resumed'")

    def test_the_loop_resumes_after_two_days(self):
        end = T + 48 * 3600
        with mock.patch.dict(os.environ, ORK_SYSTEMD_RUN="/bin/false"):
            for t, tries in ((T + 599, 0), (T + 600, 1), (T + 620, 1), (T + 2399, 1), (T + 2400, 2), (T + 9000, 3),
                             (T + 20000, 4), (T + 40000, 5), (T + 80000, 6), (T + 160000, 7), (end - 1800, 8), (end - 1, 8)):
                self.tick_at(t)
                self.assertEqual(len(self.posts()), tries, t - T)
        self.assertEqual({outcome for _, outcome in self.posts()}, {"lost"})
        self.assertEqual(self.resumed(), ([("green", "parked")], [(0,)]))
        self.tick_at(end)
        [*_, (seq, outcome)] = self.posts()
        self.assertIsNone(outcome)
        self.wait_rc(0, seq)
        self.scenario("green", [{"hang": True}])
        self.tick_at(end + 10)
        self.assertEqual(self.posts()[-1], (seq, "ok"))
        self.assertEqual(self.resumed(), ([("green", "running")], [(1,)]))

    def test_no_try_for_a_loop_that_waits_for_a_person_or_while_nothing_may_start(self):
        with mock.patch.object(waits, "budget_check", return_value=True):
            self.tick_at(T + 600)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started) VALUES(NULL,1,'step','post','p',?,?)",
                 self.udir(0, 1), store.loop_ts(T - 7200))
        with mock.patch("orkloop.round.collect.loop_unit_gone", return_value=None):
            self.tick_at(T + 600)
        self.assertEqual(self.posts(), [(1, None)])
        self.sql("DELETE FROM loop_units WHERE loop IS NULL")
        for reason in ("max-rounds", "question", "failed-twice"):
            self.sql("UPDATE loops SET park_reason=?", reason)
            self.tick_at(T + 7200)
        self.assertEqual(self.posts(), [])


class Issue119StuckNotice(harness.Rounds):
    """#119: the runner sends the start-jobs-waiting notification itself, because a post step may not start."""

    def stuck(self):
        lid = self.start(1, "green", "--set", "loop.tdd=off")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started)"
                 " VALUES(?,1,'round','green','green','ork-L1-u1',?,?)", lid, self.udir(lid, 1),
                 store.loop_ts(T - 3600))
        self.put("jobs.json", {"7": {"unit": "ork-L1-u1.scope", "type": "start", "state": "waiting"}})
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        return c

    def notice(self, c):
        tick.start_jobs_notice(c, store.loop_profile(c))

    def told(self):
        events = self.sql("SELECT detail FROM events WHERE kind='start-jobs-waiting'")
        rows = [(json.loads(p)["reason"], s) for p, s in
                self.sql("SELECT payload, state FROM outbox WHERE kind='notify'")]
        return [d for d, in events], [(r, s) for r, s in rows if r.startswith("start-jobs-waiting")]

    def test_runner_sends_it_once_without_a_post_step(self):
        log = os.path.join(self.d, "notified")
        self.ork("config-set", "notify.cmd", f'echo "$ORK_NOTIFY_REASON" >> {shlex.quote(log)}')
        c = self.stuck()
        with mock.patch.object(tick, "notify_now", wraps=tick.notify_now) as sent:
            self.notice(c)
            self.until(lambda: os.path.exists(log) and harness.read_file(log).endswith("\n"),
                       "notify.cmd writes the text")
            self.notice(c)
        self.assertEqual(sent.call_count, 1)
        [line] = harness.read_file(log).splitlines()
        self.assertIn("ork-L1-u1", line)
        self.assertEqual(self.told(), ([line], [(line, "pending")]))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop IS NULL"), [(0,)])

    def test_nothing_is_started_without_notify_cmd(self):
        c = self.stuck()
        with mock.patch.object(sys.modules[tick.notify_now.__module__], "subprocess") as started:
            self.notice(c)
        self.assertEqual(started.mock_calls, [])
        events, rows = self.told()
        self.assertEqual((len(events), [s for _, s in rows]), (1, ["pending"]))


class Issue198SshOrigin(harness.Rounds):
    """#198: git over ssh ends its error with three lines of advice, and the unit row keeps no other line. The loop
    still resumes by itself when err.log names the network."""

    ADVICE = ("fatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\n"
              "and the repository exists.\n")
    OUTAGES = ("ssh: Could not resolve hostname github.com: Temporary failure in name resolution",
               "ssh: connect to host github.com port 22: Connection refused",
               "ssh: connect to host github.com port 22: Connection timed out")
    REFUSALS = ("git@github.com: Permission denied (publickey).", "ERROR: Repository not found.", "")

    def err_log(self, text):
        with open(os.path.join(self.udir(1, 2), "err.log"), "w") as f:
            f.write(text)

    def ssh_log(self, first):
        self.err_log(f"command failed (128): git -C /r fetch -q origin main\n{first}\n{self.ADVICE}" if first else "")

    def due_at(self, t):
        self.set_clock(t)
        return resume.due(self.c)

    def assert_due_after_the_wait(self):
        self.assertEqual(self.due_at(T + 599), [])
        self.assertEqual(self.due_at(T + 600), [1])

    def test_an_outage_resumes_and_a_refused_key_does_not(self):
        self.start(1, "green", "--set", "loop.tdd=off")
        self.sql("UPDATE loops SET state='parked', phase='sync', park_reason='failed-twice'")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome, error)"
                 " VALUES(1, 2, 'step', 'sync', 'sync', 'ork-L1-u2', ?, ?, ?, 'failed', ?)", self.udir(1, 2),
                 store.loop_ts(T - 1), store.loop_ts(T), "exit 1; " + "\n".join(self.ADVICE.splitlines()[-3:]))
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started, ended, outcome)"
                 " VALUES(NULL, 1, 'step', 'post', 'ork-L0-u1', 'x', ?, ?, 'ok')", *[store.loop_ts(T)] * 2)
        os.makedirs(self.udir(1, 2))
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        self.c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.c.row_factory = sqlite3.Row
        self.addCleanup(self.c.close)

        for role in ("sync", "start"):
            self.sql("UPDATE loops SET phase=?", role)
            self.sql("UPDATE loop_units SET role=?, phase=? WHERE loop=1", role, role)
            for first in self.OUTAGES:
                with self.subTest(role=role, first=first):
                    self.ssh_log(first)
                    self.assert_due_after_the_wait()
            for first in self.REFUSALS:
                with self.subTest(role=role, first=first):
                    self.ssh_log(first)
                    self.assertEqual(self.due_at(T + 600), [])

        self.ssh_log(self.OUTAGES[0])
        loop = self.c.execute("SELECT * FROM loops WHERE id=1").fetchone()
        changes = self.c.total_changes
        self.set_clock(T + 599)
        self.assertIsNone(resume.ready(self.c, loop))
        self.set_clock(T + 600)
        self.assertEqual(resume.ready(self.c, loop), (0, T))
        self.assertEqual(self.c.total_changes, changes)

        self.sql("UPDATE loop_units SET role='verify' WHERE loop=1")
        self.assertEqual(self.due_at(T + 600), [])

        self.sql("UPDATE loop_units SET role='sync', error=? WHERE loop=1", f"exit 1; {NETWORK}")
        os.remove(os.path.join(self.udir(1, 2), "err.log"))
        with self.subTest(err_log="missing"):
            self.assert_due_after_the_wait()
        self.err_log("")
        with self.subTest(err_log="empty"):
            self.assert_due_after_the_wait()

        self.sql("UPDATE loops SET park_reason='loop-error'")
        self.sql("INSERT INTO outbox(kind, loop, payload, state) VALUES('notify',1,?,'done')",
                 json.dumps({"loop": 1, "reason": "loop-error", "at": store.loop_ts(T)}))
        self.sql("INSERT INTO events VALUES(?,?,?,?,?)", store.loop_ts(T), "j", "L1", "loop-error", "ValueError: x")
        self.err_log(LOCKED)
        self.assertEqual(self.due_at(T + 600), [])
        self.sql("INSERT INTO events VALUES(?,?,?,?,?)", store.loop_ts(T), "j", "L1", "loop-error", LOCKED)
        self.err_log("ValueError: x")
        self.assert_due_after_the_wait()


if __name__ == "__main__":
    unittest.main()
