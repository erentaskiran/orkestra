#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/tick.py: what the runner does while the git server cannot be reached (RELIABILITY-3).
Run: python3 -I cli/tests/loop/test_tick_network.py -v"""
import contextlib
import fcntl
import json
import os
import socket
import sqlite3
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import alive, post, queue, resume, store, tick, waits
from orkloop.state import core, schema


T = harness.T0
HOUR = 3600
DEAD = "git://127.0.0.1:1/o/r.git"
CUT = "exit 1; fatal: unable to access 'https://github.com/x/y/': Could not resolve host: github.com"
NET = ("auto-resumed", "in start after failed-twice: 1 of 5, waited 10 min")
LOST = ("auto-resumed", "in green after lost-twice: 1 of 5, waited 10 min")
START_OK = ("unit-end", "u3 step start ok started: attempt j-T1.1")
SYNC_OK = ("unit-end", "u7 step sync ok synced: no conflict")
AWAY = "network: fatal: unable to access 'https://github.com/x/y/': Could not resolve host: github.com"
CHECKS = "PR #1 open, waiting for checks: CI"
LOGIN = "network: fatal: Authentication failed for 'https://github.com/x/y/'"
PUSH = "network: git push gave no answer in 3000 s"


class Cut(harness.SyncBase):
    def origin_is(self, url):
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", url)

    def in_process(self):
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        self.c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.c.row_factory = sqlite3.Row
        self.addCleanup(self.c.close)

    def count(self, kind, ref="L1"):
        return self.sql("SELECT COUNT(*) FROM events WHERE kind=? AND ref=?", kind, ref)[0][0]

    def told(self, reason):
        rows = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return [r["text"] for r in rows if r["reason"] == reason]


class StartCut(Cut):
    def parked(self, ended=T, role="start", reason="failed-twice", loops=1):
        """L1, and copies of it that parked a minute apart, after a step that ended at ended with a network error."""
        self.start(1, role)
        self.in_process()
        self.origin_is(DEAD)
        for _ in range(1, loops):
            self.sql("INSERT INTO loops(job, n, phase, config) SELECT job, n, phase, config FROM loops WHERE id=1")
        self.sql("UPDATE loops SET state='parked', park_reason=?", reason)
        for i in range(loops):
            self.unit(i + 1, 1, role, ended + 60 * i, error=CUT)

    def unit(self, lid, seq, role, ended, outcome="failed", error=None):
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome, error)"
                 " VALUES(?,?,'step',?,?,?,?,?,?,?,?)", lid, seq, role, role, f"ork-L{lid or 0}-u{seq}",
                 self.udir(lid or 0, seq), store.loop_ts(ended), store.loop_ts(ended), outcome, error)

    def event(self, kind, detail="", ref="L1"):
        self.sql("INSERT INTO events VALUES(?,?,?,?,?)", store.loop_ts(T), "j", ref, kind, detail)

    def answer(self, at, how="answered"):
        self.event(f"remote-{how}", store.loop_ts(at), resume.ask_ref((self.repo, "main")))

    def questions(self):
        return [store.loop_epoch(d) for (d,) in self.sql(
            "SELECT detail FROM events WHERE kind IN ('remote-answered', 'remote-silent') ORDER BY rowid")]

    def due_at(self, t):
        self.set_clock(t)
        return resume.due(self.c)

    def launch(self, cfg, lid, seq, kind, record):
        """In place of steps.unit_launch: the whole post step runs now, in this process."""
        D = self.udir(0, seq)
        os.makedirs(D)
        record(D, f"ork-L0-u{seq}")
        with open(os.path.join(D, "out.json"), "w"):
            pass
        with contextlib.closing(schema.db()) as c:
            u = c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND seq=?", (seq,)).fetchone()
            self.said = post.step_post(c, {"unit": u, "cfg": cfg})
        with open(os.path.join(D, "rc"), "w") as f:
            f.write("0\n")

    def posts_at(self, t, row=False):
        """What a tick does for post steps at t, with a row to send or without one."""
        self.set_clock(t)
        with mock.patch.object(post.steps, "unit_launch", self.launch):
            if row:
                post.outbox_add(self.c, "notify", None, {"reason": "hello"})
            for step in (post.post_collect, post.post_start, resume.probe, post.post_collect):
                step(self.c, {})
                self.c.commit()

    def posts(self):
        return self.sql("SELECT started, outcome FROM loop_units WHERE loop IS NULL ORDER BY seq")

    def test_a_loop_waits_for_the_server_and_goes_on_once(self):
        self.preflight()
        self.origin_is(DEAD)
        self.start(1, "start")
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("start", "parked", "failed-twice"))

        def runner(until, step):
            while self.at < until:
                self.at += step
                self.set_clock(self.at)
                self.tick()
                for (seq,) in self.sql("SELECT seq FROM loop_units WHERE loop IS NULL AND outcome IS NULL"):
                    self.wait_rc(0, seq)
        self.at = T
        for hours in (8, 26):
            runner(T + hours * HOUR, 2000)
            with self.subTest(hours=hours):
                self.assertEqual(self.loop_row()[:3], ("start", "parked", "failed-twice"))
                self.assertEqual(self.count("auto-resumed"), 0)
                self.assertEqual(len(self.sql("SELECT 1 FROM loop_units WHERE loop=1")), 2)
        asked = self.questions()
        empty = [store.loop_epoch(at) for (at,) in self.sql(
            "SELECT started FROM loop_units u WHERE loop IS NULL AND EXISTS(SELECT 1 FROM events WHERE ref='post' AND"
            " detail='u' || u.seq || ' step post: outbox -') ORDER BY seq")]
        self.assertGreater(len(empty), 40)
        self.assertGreaterEqual(len(asked), len(empty))
        for times in (asked, empty):
            self.assertGreaterEqual(min(b - a for a, b in zip(times, times[1:])), 1800)

        self.origin_is(self.origin)
        repaired = self.at
        while self.count("auto-resumed") == 0 and self.at < repaired + 2400:
            runner(self.at + 1, 400)
        self.wait_rc(1, 3)
        self.collect()
        self.assertEqual(self.count("auto-resumed"), 1)
        self.assertEqual(len(self.told("auto-resumed")), 1)
        self.assertEqual(self.sql("SELECT role, outcome FROM loop_units WHERE loop=1 AND seq=3"), [("start", "ok")])

    def test_sync_waits_for_an_answer_too(self):
        self.parked(role="sync")
        self.unit(None, 1, "post", T + 60, "ok")
        self.assertEqual(self.due_at(T + 26 * HOUR), [])
        self.answer(T + 25 * HOUR, "silent")
        self.assertEqual(resume.due(self.c), [])
        self.answer(T + 26 * HOUR)
        self.assertEqual(resume.due(self.c), [1])
        for _ in range(2):
            resume.run(self.c, 1)
            self.c.commit()
        self.assertEqual(self.loop_row()[:3], ("sync", "running", None))
        self.assertEqual(self.count("auto-resumed"), 1)
        self.assertEqual(len(self.told("auto-resumed")), 1)

    def test_which_resumes_count(self):
        self.parked()
        failed = ("unit-end", "u3 step start failed: exit 1; u2 step start ok")
        for landing, reason, events, used in (
                ("pr", "failed-twice", [], 0),
                ("pr", "failed-twice", [LOST] * 5, 0),
                ("pr", "failed-twice", [NET], 1),
                ("pr", "failed-twice", [NET] * 2 + [LOST] * 3, 2),
                ("pr", "failed-twice", [NET] * 3, 3),
                ("pr", "failed-twice", [NET] * 4, 4),
                ("pr", "failed-twice", [NET] * 5, None),
                ("pr", "failed-twice", [NET] * 5 + [failed], None),
                ("pr", "failed-twice", [NET] * 5 + [START_OK], 0),
                ("pr", "failed-twice", [NET] * 5 + [SYNC_OK, NET], 1),
                ("pr", "failed-twice", [START_OK] + [NET] * 5, None),
                ("pr", "lost-twice", [NET] * 5, 0),
                ("pr", "lost-twice", [NET] * 5 + [LOST], 1),
                ("pr", "lost-twice", [LOST] * 5 + [START_OK], None),
                ("gitea", "failed-twice", [LOST] * 5, 0),
                ("gitea", "failed-twice", [NET] * 5, None),
                ("local", "failed-twice", [], 0),
                ("local", "failed-twice", [LOST] * 2 + [NET], 3),
                ("local", "failed-twice", [LOST] * 5, None),
                ("local", "failed-twice", [NET] * 5 + [START_OK], None),
                ("local", "lost-twice", [NET] * 5, None)):
            with self.subTest(landing=landing, reason=reason, events=[d for _, d in events]):
                self.sql("DELETE FROM events")
                self.sql("DELETE FROM loop_units WHERE loop IS NULL")
                self.sql("UPDATE jobs SET landing=?", landing)
                self.sql("UPDATE loops SET park_reason=?", reason)
                for event in events:
                    self.event(*event)
                if landing != "local" and reason == "failed-twice":
                    self.answer(T + 1)
                else:
                    self.unit(None, 1, "post", T + 1, "ok")
                if used is None:
                    self.assertEqual(self.due_at(T + 30 * 86400), [])
                else:
                    wait = (600, 1200, 2400, 4800, 9600)[used]
                    self.assertEqual((self.due_at(T + wait - 1), self.due_at(T + wait)), ([], [1]))

    def test_a_local_job_asks_nobody(self):
        self.parked()
        self.sql("UPDATE jobs SET landing='local'")
        with mock.patch.object(resume, "answers") as asked:
            self.posts_at(T + 600)
        asked.assert_not_called()
        self.assertEqual(self.posts(), [(store.loop_ts(T + 600), "ok")])
        self.assertEqual((self.questions(), resume.due(self.c)), ([], [1]))

    def test_only_a_question_after_the_park_counts(self):
        self.parked(T - 1000)
        self.sql("INSERT INTO loops(job, n, phase, state, config) SELECT job, n, phase, 'running', config FROM loops")

        def parks_meanwhile(key):
            self.unit(2, 1, "start", T, error=CUT)
            self.sql("UPDATE loops SET state='parked', park_reason='failed-twice' WHERE id=2")
            self.set_clock(T + 10)
            return True
        with mock.patch.object(resume, "answers", parks_meanwhile):
            self.posts_at(T - 5)
        self.assertEqual(self.questions(), [T - 5])
        self.assertEqual(self.due_at(T + 600), [1])
        with mock.patch.object(resume, "answers", return_value=True) as asked:
            self.posts_at(T + 1700)
            asked.assert_not_called()
            self.posts_at(T + 1795)
        self.assertEqual(self.questions(), [T - 5, T + 1795])
        self.assertEqual(resume.due(self.c), [1, 2])
        self.sql("DELETE FROM events")
        self.answer(T)
        self.assertEqual(resume.due(self.c), [1])

    def test_twenty_loops_share_one_question(self):
        self.parked(loops=20)
        with mock.patch.object(resume, "answers", wraps=resume.answers) as asked:
            for minute in range(61):
                self.posts_at(T + 60 * minute, row=True)
            self.assertIn(asked.call_count, (2, 3))
        self.assertEqual(len(self.posts()), 61)
        self.assertEqual(len(self.questions()), asked.call_count)
        self.assertEqual(resume.due(self.c), [])
        self.origin_is(self.origin)
        self.posts_at(T + 71 * 60)
        self.assertEqual(resume.due(self.c), list(range(1, 21)))

    def snapshot(self):
        files = sorted(os.path.join(d, f) for d, _, names in os.walk(os.path.join(self.repo, ".git", "objects")) for f in names)
        return (harness.run("git", "-C", self.repo, "for-each-ref"), files,
                harness.read_file(os.path.join(self.repo, ".git", "FETCH_HEAD")))

    def test_a_silent_server_is_given_up_and_nothing_changes(self):
        self.parked()
        self.push_other("src/other.txt", "o\n")
        harness.run("git", "-C", self.repo, "config", "http.proxy", "")
        before = self.snapshot()
        held, server = [], socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def accept():
            with contextlib.suppress(OSError):
                while True:
                    held.append(server.accept()[0])
        threading.Thread(target=accept, daemon=True).start()
        url = f"http://127.0.0.1:{server.getsockname()[1]}/o/r.git"
        self.assertEqual(resume.ASK_LIMIT_S, 60)
        for at, origin, limit in ((T + 600, url, 2), (T + 2400, DEAD, 60)):
            self.origin_is(origin)
            with (self.subTest(origin=origin), mock.patch.object(resume, "ASK_LIMIT_S", limit),
                  mock.patch.object(core, "sh", wraps=core.sh) as sh):
                self.posts_at(at)
                self.assertEqual([call.kwargs["limit"] for call in sh.call_args_list if "ls-remote" in call.args[0]], [limit])
                self.assertIn("silent", self.said["detail"])
                self.assertEqual((self.questions()[-1], self.posts()[-1][1], resume.due(self.c)), (at, "ok", []))
        self.assertTrue(held)
        for sock in held:
            sock.settimeout(10)
            while sock.recv(65536):
                pass
            sock.close()
        self.assertEqual(self.count("remote-answered", resume.ask_ref((self.repo, "main"))), 0)
        self.assertEqual(self.snapshot(), before)
        self.origin_is(self.origin)
        self.posts_at(T + 4200)
        self.assertEqual(resume.due(self.c), [1])
        self.assertEqual(self.snapshot(), before)

    def test_a_question_holds_no_lock_and_comes_after_the_messages(self):
        self.parked()
        seen = []

        def look(key):
            for name in ("state", key[0]):
                with open(os.path.join(core.STATE, core.lock_name(name)), "w") as f:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append(self.sql("SELECT state FROM outbox"))
            return False
        with mock.patch.object(resume, "answers", look):
            self.posts_at(T + 600, row=True)
        self.assertEqual(seen, [[("done",)]])
        self.seed_check()
        self.set_clock(T + 2400)
        with (mock.patch.object(resume, "answers") as asked, mock.patch.object(post, "post_launch") as launched):
            tick.loop_tick()
        asked.assert_not_called()
        launched.assert_called_once_with(mock.ANY, [])

    def test_a_pause_and_a_drain_ask_nothing(self):
        self.parked()
        flag = queue.drain_flag()

        def drain():
            os.makedirs(os.path.dirname(flag), exist_ok=True)
            with open(flag, "w"):
                pass
        for i, (begin, end) in enumerate(((lambda: self.event("paused"), lambda: self.event("resumed")),
                                          (drain, lambda: os.remove(flag)))):
            at = T + 4000 * (i + 1)
            with self.subTest(i=i), mock.patch.object(resume, "answers", return_value=False) as asked:
                begin()
                self.posts_at(at, row=True)
                posts = len(self.posts())
                self.posts_at(at + 1900)
                asked.assert_not_called()
                self.assertEqual(len(self.posts()), posts)
                self.answer(at)
                self.assertEqual(resume.due(self.c), [])
                self.sql("DELETE FROM events WHERE kind='remote-answered'")
                end()
                self.posts_at(at + 1900)
                asked.assert_called_once()


class MergeWaitCut(Cut):
    def wait(self, *steps):
        """L1 waits for its merge since the first of steps, (start, detail) each, that took a minute; the clock is its end."""
        if not hasattr(self, "c"):
            self.start(1, "land")
            self.in_process()
        self.c.execute("DELETE FROM loop_units")
        self.c.execute("DELETE FROM events")
        for seq, (start, detail) in enumerate(steps, 1):
            self.land(seq, start, start + 60, detail, role="land" if seq % 2 else "trial")
        self.c.execute("UPDATE loops SET state='waiting:merge', park_reason=NULL, wait_kind='merge', backoff_s=10, wait_since=?",
                       (store.loop_ts(steps[0][0] + 60),))
        self.c.commit()

    def land(self, seq, start, end, detail, outcome="ok", role="land"):
        self.c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, ended, outcome, error)"
                       " VALUES(1,?,'step',?,'land',?,?,?,?,?,?)", (seq, role, f"ork-L1-u{seq}", self.udir(1, seq),
                                                                    store.loop_ts(start), store.loop_ts(end), outcome, detail))

    def loop(self):
        return self.c.execute("SELECT * FROM loops WHERE id=1").fetchone()

    def expired(self, at):
        self.set_clock(at)
        found = waits.merge_expired(self.c, self.loop())
        self.assertEqual(self.loop()["park_reason"], "merge-wait-max" if found else None)
        self.c.rollback()
        return found

    def test_a_merge_waits_for_the_server_and_lands(self):
        self.approved()
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.origin_is(DEAD)
        self.drive()
        since = self.waiting()[0]
        self.sql("INSERT OR REPLACE INTO config VALUES('loop.tick_s','86400','test')")
        at = since
        for hours in (8, 26):
            while at < since + hours * HOUR:
                at += 2400
                self.set_clock(at)
                self.drive()
            with self.subTest(hours=hours):
                self.assertEqual(self.loop_row()[:3], ("land", "waiting:merge", None))
                self.assertEqual((self.events("parked"), self.waiting()[0]), ([], since))
        [(detail,)] = self.sql("SELECT error FROM loop_units ORDER BY id DESC LIMIT 1")
        self.assertTrue(detail.startswith("network: "), detail)
        self.assertIn("Connection refused", detail)
        [text] = self.told("wait-long")
        self.assertTrue(text.endswith(f": {detail}"), text)
        self.assertLess(len(self.units()), 60)
        self.origin_is(self.origin)
        self.set_clock(at + 1800)
        self.drive()
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.prs()["1"]["state"], "MERGED")
        self.assertEqual((self.count("wait-long"), len(self.told("wait-long"))), (1, 1))

    def test_what_counts_towards_the_limit(self):
        def steps(start, end, detail):
            return [(at, detail) for at in range(int(start * HOUR) + T, int(end * HOUR) + T, 1800)]

        outage = steps(0, 26, AWAY)
        back = T + 26 * HOUR
        for name, rows, end, last in (
                ("26 h away, then a check", outage + steps(26, 50, CHECKS), back, 24),
                ("a check, a short cut, a check", steps(0, 12, CHECKS) + steps(12, 12.5, AWAY) + steps(12.5, 25, CHECKS),
                 T + 60 + 1800, 24),
                ("a check, 26 h away, a check", steps(0, 12, CHECKS) + steps(12, 38, AWAY) + steps(38, 50, CHECKS),
                 back + 60, 24),
                ("an ended login", steps(0, 24, LOGIN), T + 60, 24),
                ("a cut push", steps(0, 24, PUSH), T + 60, 24)):
            with self.subTest(name=name):
                self.wait(*rows)
                self.assertEqual((self.expired(end + last * HOUR), self.expired(end + last * HOUR + 1)), (False, True))
        self.wait(*outage, *steps(26, 50, CHECKS))
        self.assertEqual((self.expired(back + 23 * HOUR), self.expired(back + 25 * HOUR)), (False, True))
        self.wait(*steps(0, 20, CHECKS), *steps(20, 168, AWAY))
        self.assertFalse(self.expired(T + 168 * HOUR))
        self.assertFalse(self.expired(T + 400 * HOUR))
        self.c.execute("UPDATE loop_units SET outcome='failed'")
        self.c.commit()
        self.assertTrue(self.expired(T + 25 * HOUR))

    def test_a_pause_of_the_runner_is_left_out_once(self):
        self.wait((T, AWAY), (T + HOUR, AWAY), (T + 12 * HOUR, AWAY), (T + 26 * HOUR, CHECKS))
        for start, stop in ((2, 12), (30, 33)):
            core.event(self.c, None, "runner", "host-gap", f"{store.loop_ts(T + start * HOUR)} {store.loop_ts(T + stop * HOUR)}")
        self.c.commit()
        end = T + (26 + 24 + 3) * HOUR
        alive.store(end + 1)
        self.assertTrue(self.expired(end + 1))
        alive.store(end)
        self.assertFalse(self.expired(end))

    def test_the_verdicts_are_read_only_past_the_limit(self):
        self.wait((T, AWAY), (T + HOUR, CHECKS))
        with mock.patch.object(waits, "outage_s", wraps=waits.outage_s) as read:
            self.assertFalse(self.expired(T + 20 * HOUR))
            read.assert_not_called()
            self.assertTrue(self.expired(T + 26 * HOUR))
            read.assert_called_once()

    def test_which_faults_mean_no_server(self):
        url = "fatal: unable to access 'https://github.com/x/y/': "
        for text in (url + "Could not resolve host: github.com", "ssh: Could not resolve hostname github.com: x",
                     "Temporary failure in name resolution", "Name or service not known",
                     "dial tcp: lookup api.github.com: no such host",
                     url + "Failed to connect to github.com port 443 after 3 ms: Couldn't connect to server",
                     "error connecting to api.github.com", "fatal: unable to connect to h: errno=Connection refused",
                     "ssh: connect to host github.com port 22: Connection timed out", "dial tcp 192.0.2.1:443: i/o timeout",
                     "No route to host", "Network is unreachable", "HTTP 502", "HTTP 503", "HTTP 504",
                     "PR #4 not merged: PR head ? (HTTP 502) is not the verified head 0123456789ab",
                     url + "The requested URL returned error: 503", "502 Bad Gateway",
                     "Gitea GET /pulls/1: <urlopen error timed out>", "Gitea GET /pulls/1: timed out",
                     "Gitea GET /pulls/1: <urlopen error [Errno 111] Connection refused>",
                     "git fetch gave no answer in 1200 s", "git ls-remote gave no answer in 1200 s",
                     "gh pr view gave no answer in 60 s"):
            with self.subTest(away=text):
                self.assertTrue(waits.UNREACHED.match(f"network: {text}"))
                self.assertFalse(waits.UNREACHED.match(text))
                self.assertFalse(waits.UNREACHED.match(f"merge refused (1/5): network: {text}"))
        for text in (url[:-2] + ": Authentication failed for 'https://github.com/x/y/'",
                     "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
                     "HTTP 401: Bad credentials", "To get started with GitHub CLI, please run:  gh auth login",
                     "API rate limit exceeded for user", "HTTP 429", "HTTP 500", "HTTP 5030",
                     url + "The requested URL returned error: 500", url + "The requested URL returned error: 429",
                     "error: RPC failed; curl 18 end of response with 65 bytes missing",
                     "error: RPC failed; HTTP 504 curl 22 The requested URL returned error: 504",
                     "send-pack: unexpected disconnect while reading sideband packet",
                     "fatal: the remote end hung up unexpectedly", "git push gave no answer in 3000 s"):
            with self.subTest(counts=text):
                self.assertFalse(waits.UNREACHED.match(f"network: {text}"))

    def test_the_time_between_two_tries(self):
        def gap():
            """The seconds from the end of the last step until the loop runs again."""
            [ended] = self.c.execute("SELECT MAX(ended) FROM loop_units").fetchone()
            for s in (*range(10, 70, 10), 120, 240, 480, 960, 1800):
                for wait, state in ((s - 1, "waiting:merge"), (s, "running")):
                    self.set_clock(store.loop_epoch(ended) + wait)
                    waits.merge_wait(self.c, self.loop(), {})
                    if self.loop()["state"] == "running":
                        self.assertEqual(state, "running")
                        return s
            return self.fail("no try within 1800 s")

        def tried(detail):
            """The next step ends with detail, 5 s after the loop ran again; the wait before the step after it."""
            now = store.loop_clock()
            self.land(self.c.execute("SELECT MAX(seq) + 1 FROM loop_units").fetchone()[0], now, now + 5, detail)
            self.c.execute("UPDATE loops SET state='waiting:merge'")
            return gap()

        self.wait((T, CHECKS), *((T + 600 * i, CHECKS) for i in range(1, 12)))
        first, gaps = T + 6600, [gap()]
        while store.loop_clock() < first + 26 * HOUR:
            at = store.loop_clock()
            gaps.append(tried(AWAY))
            if at < first + HOUR:
                self.assertLessEqual(gaps[-1], 60)
        late = [s for s in gaps if s > 60]
        self.assertEqual(late[:4], [120, 240, 480, 960])
        self.assertEqual(set(late[4:]), {1800})
        self.assertLess(len(late), 55)
        self.assertEqual([tried(CHECKS), tried(CHECKS), tried(AWAY), tried(AWAY)], [60] * 4)
        self.assertEqual(self.loop()["park_reason"], None)


if __name__ == "__main__":
    unittest.main()
