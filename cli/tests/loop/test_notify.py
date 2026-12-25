#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/notify.py: notifications while notify.cmd fails.
Run: python3 -I cli/tests/loop/test_notify.py -v"""
import contextlib
import json
import os
import re
import shlex
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import notify, post, store
from orkloop.round import prompt
from orkloop.state import schema

START = 1_000_000
MINUTE, HOUR, DAY = 60, 3600, 86400
NOTIFY = """printf '%s\\0' "$ORK_NOTIFY_REASON" >> "$1/calls"
if [ -e "$1/refuse" ]; then
  case "$ORK_NOTIFY_REASON" in *"$(cat "$1/refuse")"*) echo "bad message"; exit 1;; esac
fi
if [ -e "$1/down" ]; then echo "first line"; echo "no route to host"; exit 7; fi
printf '%s\\0' "$ORK_NOTIFY_REASON" >> "$1/sent"
"""
HANG = """echo call >> "$1/calls"
sleep 300 &
echo $! > "$1/child"
wait
"""


class Notify(harness.Rounds):
    """Post steps run in this process, on the fake clock; only notify.cmd is a real process."""

    def setUp(self):
        super().setUp()
        self.script(NOTIFY)
        self.command(f"sh {shlex.quote(os.path.join(self.d, 'notify.sh'))} {shlex.quote(self.d)}")
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        self.t, self.dies = 0, False

    def script(self, text):
        with open(os.path.join(self.d, "notify.sh"), "w") as f:
            f.write(text)

    def command(self, cmd):
        self.sql("INSERT OR REPLACE INTO config VALUES('notify.cmd',?,'sim')", cmd)

    def flag(self, name, text=""):
        with open(os.path.join(self.d, name), "w") as f:
            f.write(text)

    def repair(self):
        os.remove(os.path.join(self.d, "down"))

    def add(self, *texts, kind="notify"):
        for text in texts:
            self.sql("INSERT INTO outbox(kind, payload, state, attempts, next_at, ts) VALUES(?, ?, 'pending', 0, ?, ?)", kind,
                     json.dumps({"reason": "parked", "text": text}), store.loop_ts(START + self.t), self.written(self.t))

    def written(self, t):
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(START + t))

    def launch(self, cfg, lid, seq, kind, record):
        """In place of steps.unit_launch: the whole step runs now; one that dies leaves out.json and a bad rc."""
        D = self.udir(0, seq)
        os.makedirs(D)
        record(D, f"ork-L0-u{seq}")
        with open(os.path.join(D, "out.json"), "w"):
            pass
        if not self.dies:
            with contextlib.closing(schema.db()) as c:
                u = c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND seq=?", (seq,)).fetchone()
                post.step_post(c, {"unit": u, "cfg": cfg})
        with open(os.path.join(D, "rc"), "w") as f:
            f.write("1\n" if self.dies else "0\n")

    def step(self, t=None):
        """Collect the last post step and start one if a row is due, t seconds after the start."""
        self.t = self.t if t is None else t
        self.set_clock(START + self.t)
        with contextlib.closing(schema.db()) as c, mock.patch.object(post.steps, "unit_launch", self.launch):
            post.post_collect(c, None)
            c.commit()
            post.post_start(c, None)
            c.commit()

    def steps(self, t=None):
        """step() until nothing is due at this time."""
        self.step(t)
        while self.due():
            self.step()

    def due(self):
        return self.sql("SELECT id FROM outbox WHERE state='pending' AND next_at<=?", store.loop_ts(START + self.t))

    def next_t(self):
        [(at,)] = self.sql("SELECT MIN(next_at) FROM outbox WHERE state='pending'")
        return store.loop_epoch(at) - START

    def calls_of(self, name="calls"):
        return harness.read_file(os.path.join(self.d, name)).split("\0")[:-1] if os.path.exists(os.path.join(self.d, name)) else []

    def states(self, kind="notify"):
        return [r[0] for r in self.sql("SELECT state FROM outbox WHERE kind=? ORDER BY id", kind)]

    def notices(self):
        """(id of the row given up, text) of each outbox-failed notification."""
        found = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return [(p["outbox_failed"], p["reason"]) for p in found if "outbox_failed" in p]


class NotifyOutage(Notify):
    def test_a_night_without_the_command_then_one_message(self):
        self.flag("down")
        self.add("first")
        self.step()
        t = 0
        for n, wait in enumerate([1, 2, 4, 8, 16, 30, 30, 30, 30], 1):
            t += wait * MINUTE
            self.step(t - 1)
            self.assertEqual(len(self.calls_of()), n, f"a try before {t} s")
            self.step(t)
            self.assertEqual(len(self.calls_of()), n + 1, f"no try at {t} s")
            self.assertEqual(self.states(), ["pending"])
        self.add("second")
        self.step(t + 1)
        self.add("third")
        self.step(t + 2)
        self.step(t + 8 * HOUR)
        self.assertEqual(self.states(), ["pending"] * 3)
        self.repair()
        self.steps(t + 9 * HOUR)
        self.assertEqual(self.states(), ["done"] * 3)
        [text] = self.calls_of("sent")
        times = [self.written(0), self.written(t), self.written(t + 1)]
        self.assertEqual(text.splitlines()[1:], [f"{at} {x}" for at, x in zip(times, ("first", "second", "third"))])

    def test_a_message_that_goes_out_takes_along_what_failed_before(self):
        self.flag("down")
        texts = [f"message {i}" for i in range(4)]
        for i, text in enumerate(texts):
            self.add(text)
            self.step(i * 7 * MINUTE)
        self.repair()
        self.steps(self.next_t())
        sent = self.calls_of("sent")
        self.assertLessEqual(len(sent), 2)
        self.assertEqual([sum(text in x for x in sent) for text in texts], [1] * 4)
        self.assertEqual(self.states(), ["done"] * 4)

    def test_a_second_outage_after_one_message_got_through_ends_in_one_message_too(self):
        for tries in range(1, 5):
            with self.subTest(tries):
                self.sql("DELETE FROM outbox")
                self.flag("down")
                self.flag("sent")
                texts = [f"message {i}" for i in range(5)]
                began = self.t
                for text, minutes in zip(texts, (0, 40, 80, 95, 100)):
                    self.add(text)
                    self.step(began + minutes * MINUTE)
                self.repair()
                self.step(self.next_t())
                [first] = self.calls_of("sent")
                self.flag("down")
                self.steps()
                for _ in range(tries - 1):
                    self.steps(self.next_t())
                self.assertEqual(self.calls_of("sent"), [first])
                self.repair()
                self.steps(self.next_t())
                sent = self.calls_of("sent")[1:]
                self.assertLessEqual(len(sent), 2, sent)
                self.assertEqual([sum(text in x for x in [first, *sent]) for text in texts], [1] * 5)
                self.assertEqual(self.states(), ["done"] * 5)

    def test_beside_a_refused_message_the_others_still_go_out_together(self):
        self.flag("refuse", "bad")
        self.add("bad")
        self.step()
        self.add("good")
        self.steps(self.next_t())
        self.steps(self.next_t())
        self.assertEqual(self.calls_of("sent"), ["good"])
        self.flag("down")
        texts = [f"message {i}" for i in range(6)]
        self.add(*texts)
        self.step()
        self.repair()
        for _ in range(3):
            self.steps(self.next_t())
        sent = self.calls_of("sent")[1:]
        self.assertLessEqual(len(sent), 2, sent)
        self.assertEqual([sum(text in x for x in sent) for text in texts], [1] * 6)
        self.assertEqual(self.states()[1:8], ["done"] * 7)

    def test_after_150_tries_once_a_day_without_an_end(self):
        self.flag("down")
        self.add("still here")
        self.step()
        for attempts, wait in ((100, 30 * MINUTE), (200, DAY), (5000, DAY)):
            self.sql("UPDATE outbox SET attempts=?", attempts)
            self.step(self.next_t())
            calls, t = len(self.calls_of()), self.t
            self.step(t + wait - HOUR // 4)
            self.assertEqual(len(self.calls_of()), calls, attempts)
            self.step(t + wait)
            self.assertEqual(len(self.calls_of()), calls + 1, attempts)
            self.assertEqual(self.states(), ["pending"])
        self.repair()
        self.step(self.t + DAY)
        self.assertEqual((self.calls_of("sent"), self.states()), (["still here"], ["done"]))

    def test_forty_messages_cost_two_calls_and_none_is_left_out_without_a_number(self):
        self.flag("down")
        self.add(*(f"<{i}> " + "x" * 400 for i in range(40)))
        self.step()
        self.step()
        self.assertEqual(len(self.calls_of()), 2)
        self.assertEqual(self.states(), ["pending"] * 40)
        self.step(MINUTE)
        self.assertEqual(len(self.calls_of()), 4)
        self.repair()
        self.steps(self.next_t())
        self.assertEqual(self.states(), ["done"] * 40)
        [text] = self.calls_of("sent")
        self.assertLessEqual(len(text), 3000)
        shown = [int(i) for i in re.findall(r"<(\d+)>", text)]
        self.assertEqual(shown, list(range(len(shown))))
        self.assertGreater(len(shown), 5)
        self.assertEqual(max(map(len, re.findall(r"<\d+> x+", text))), 300)
        self.assertEqual(text.splitlines()[-1], f"not shown: {40 - len(shown)}")

    def test_a_single_message_keeps_its_own_text(self):
        self.flag("down")
        text = "one\ntwo " + "y" * 500
        self.add(text)
        self.step()
        self.repair()
        self.steps(MINUTE)
        self.assertEqual(self.calls_of("sent"), [text])

    def test_a_command_that_hangs_costs_one_call_and_its_child_ends(self):
        self.assertEqual(notify.NOTIFY_S, 60)
        self.script(HANG)
        self.add("a", "b", "c")
        began = time.monotonic()
        with mock.patch.object(notify, "NOTIFY_S", 0.5):
            self.step()
        self.assertLess(time.monotonic() - began, 20)
        self.assertEqual(harness.read_file(os.path.join(self.d, "calls")), "call\n")
        child = int(harness.read_file(os.path.join(self.d, "child")))
        self.until(lambda: self.gone(child), "the end of the child")
        self.assertEqual(self.states(), ["pending"] * 3)
        self.assertEqual(self.next_t(), MINUTE)
        self.assertIn("time limit", self.ork("loops").splitlines()[-1])

    def test_a_refused_message_holds_back_no_other(self):
        texts = ["alpha", "beta", "gamma"]
        for refused in texts:
            with self.subTest(refused):
                self.sql("DELETE FROM outbox")
                self.flag("sent")
                self.flag("down")
                self.add(*texts)
                self.step()
                self.repair()
                self.flag("refuse", refused)
                for _ in range(3):
                    self.steps(self.next_t())
                self.assertEqual(self.states(), ["pending" if x == refused else "done" for x in texts])
                self.assertEqual(sorted(self.calls_of("sent")), [x for x in texts if x != refused])

    def test_two_refused_messages_hold_back_no_other(self):
        self.flag("refuse", "bad")
        self.add("bad 1", "bad 2")
        self.step()
        self.add("good")
        for _ in range(3):
            self.steps(self.next_t())
        self.assertEqual(self.calls_of("sent"), ["good"])

    def test_a_refused_message_is_given_up_after_five_failures_since_a_later_one(self):
        self.flag("refuse", "bad")
        text = "bad " + "z" * 400
        self.add(text)
        for _ in range(8):
            self.steps(self.next_t())
        self.add("later")
        self.flag("calls")
        self.steps()
        self.assertEqual(self.calls_of("sent"), ["later"])
        while len(self.calls_of()) < 1 + 4:
            self.step(self.next_t())
        self.assertEqual((self.states(), self.notices()), (["pending", "done"], []))
        self.step(self.next_t())
        self.assertEqual(self.states()[:2], ["failed", "done"])
        [(row, notice)] = self.notices()
        self.assertEqual(row, 1)
        self.assertIn(text[:300], notice)
        self.assertNotIn(text[:301], notice)
        self.steps()
        self.add("later still")
        for _ in range(6):
            if "pending" in self.states():
                self.steps(self.next_t())
        self.assertEqual(self.states(), ["failed", "done", "failed", "done"])
        self.assertEqual(len(self.notices()), 1)

    def test_a_dead_step_counts_apart_from_the_failures_of_the_command(self):
        self.flag("down")
        text = "news " + "n" * 400
        self.add(text)
        self.step()
        for _ in range(8):
            self.step(self.next_t())
        self.assertEqual(len(self.calls_of()), 9)
        self.dies = True
        for _ in range(5):
            self.assertEqual(self.states(), ["pending"])
            self.step(self.next_t())
        self.assertEqual((self.states(), self.notices()), (["pending"], []))
        self.dies = False
        self.step()
        self.assertEqual(self.states()[0], "failed")
        [(row, notice)] = self.notices()
        self.assertEqual(row, 1)
        self.assertIn(text[:300], notice)
        self.assertNotIn(text[:301], notice)


class NotifyShown(Notify):
    """What `ork loops` says meanwhile."""

    def shown(self):
        """The line about notifications, the same in both outputs, or None."""
        out = json.loads(self.ork("loops", "--json"))
        self.assertEqual(prompt.schema_errors(harness.schema("cli-loops.json"), out), [])
        last = self.ork("loops").splitlines()[-1]
        if out["notifications"] is None:
            self.assertTrue(last.startswith("unmanaged claude processes: "), last)
        else:
            self.assertEqual(last, out["notifications"])
        return out["notifications"]

    def test_the_line_is_there_while_a_message_waits_after_a_failure(self):
        self.add("bad news", "other news")
        self.assertIsNone(self.shown())
        self.flag("down")
        self.step()
        self.assertEqual(self.shown(), f"notifications do not work: 2 waiting since {self.written(0)}; last failure: "
                                       "notify.cmd exit 7; no route to host")
        self.start()
        self.step(MINUTE)
        self.assertIn(f"2 waiting since {self.written(0)}", self.shown())
        self.repair()
        self.flag("refuse", "bad")
        for _ in range(3):
            self.steps(self.next_t())
        self.assertEqual(self.states(), ["pending", "done"])
        self.assertIn("1 waiting since", self.shown())
        os.remove(os.path.join(self.d, "refuse"))
        self.steps(self.next_t())
        self.assertIsNone(self.shown())

    def test_the_schema_needs_the_key(self):
        out = json.loads(self.ork("loops", "--json"))
        del out["notifications"]
        self.assertTrue(prompt.schema_errors(harness.schema("cli-loops.json"), out))

    def test_the_command_is_not_shown(self):
        mark = "topic-with-secret-name"
        for cmd in (f": {mark}; exit 3", f"echo {mark}; (", f"echo a\necho {mark}; (", f"echo 'denied for {mark}'; exit 3",
                    f"sh -x -c ': {mark}; exit 3'"):
            with self.subTest(cmd):
                self.sql("DELETE FROM outbox")
                self.command(cmd)
                self.add("news")
                self.step()
                text = self.shown()
                self.assertIn("notifications do not work: 1 waiting", text)
                self.assertNotIn(mark, text)
                self.assertNotIn(cmd, text)

    def test_without_a_command_nothing_waits(self):
        self.flag("down")
        self.add("a")
        self.step()
        self.add("b")
        self.command("unset")
        self.assertIsNone(self.shown())
        self.steps(MINUTE)
        self.assertEqual(self.states(), ["done"] * 2)
        self.assertEqual(len(self.calls_of()), 1)
        self.assertIsNone(self.shown())


class OtherKinds(Notify):
    def test_render_and_forge_rows_keep_their_five_tries(self):
        def broken(*args):
            raise ValueError("boom")
        for kind in ("render", "forge"):
            with self.subTest(kind), mock.patch.object(post, "render_loop", broken), \
                    mock.patch.dict(post.OUTBOX_KINDS, forge=broken), \
                    mock.patch.dict(post.OUTBOX_FAILED, forge=mock.Mock()) as hooks:
                self.sql("DELETE FROM outbox")
                self.add("x", kind=kind)
                for n, dies in enumerate((False, True, False, True, False), 1):
                    self.assertEqual(self.states(kind), ["pending"], n)
                    self.dies = dies
                    self.step(self.next_t())
                self.assertEqual(self.states(kind), ["failed"])
                self.assertEqual(len(self.notices()), 1)
                self.assertEqual(hooks["forge"].call_count, kind == "forge")


if __name__ == "__main__":
    unittest.main()
