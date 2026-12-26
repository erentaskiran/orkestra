#!/usr/bin/env python3
"""Further cases of cli/orkloop/loop/live.py: the states that run, silent lines before a deadly one, a secret that changes
while a loop runs, and a reader without a hello. They run a copied checkout with a small stand-in for ork-read.
Run: python3 -I cli/tests/loop/test_live_cases.py -v"""
import contextlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop.control import LIVE_STATES


COLD_STARTS = 1, "ork watch runs on beside the test, from a copied checkout that has a reader of its own"

STARTED, ENDED = "2026-01-02T03:04:05Z", "2026-01-02T03:05:06Z"
SILENT = ['{"type":"summary"}\n', '{"type":"last-prompt"}\n']
DEADLY = '{"die":1}\n'
NOTING = """import json, os, select, sys, time, zlib
with open(LOG, "a") as f:
    f.write(json.dumps({"pid": os.getpid()}) + "\\n")
"""
GOOD = """tails, orders, more = {}, b"", True


def out(e):
    print(json.dumps(e, separators=(",", ":")))


def look(u):
    path, done = tails[u]
    with open(path, "rb") as f:
        data = f.read()
    while (end := data.find(b"\\n", done)) >= 0:
        line, done = data[done:end].decode(), end + 1
        at = "%s:%d:-" % (u, done)
        if "die" in line:
            sys.stdout.flush()
            sys.exit("died")
        if line.startswith(('{"type":"summary"', '{"type":"last-prompt"')):
            continue
        try:
            out({"k": "say", "text": json.loads(line)["say"], "u": u, "at": at})
        except (ValueError, KeyError):
            out({"k": "gap", "why": "unreadable", "u": u, "at": at})
    tails[u] = path, done


poll = select.poll()
poll.register(0, select.POLLIN)
poll.register(1, 0)
while more:
    got = dict(poll.poll(20))
    if 1 in got:
        break
    if 0 in got:
        new = os.read(0, 65536)
        more = bool(new)
        *whole, orders = (orders + new).split(b"\\n")
        for line in whole:
            o = json.loads(line)
            if o["do"] == "rules":
                with open(LOG, "a") as f:
                    f.write(json.dumps({"exact": o["exact"]}) + "\\n")
                if not tails:
                    empty = json.dumps({**o, "exact": []}, separators=(",", ":"))
                    out({"k": "hello", "v": 1, "rules": zlib.crc32(empty.encode())})
            elif o["do"] == "open":
                tails[o["u"]] = o["path"], o["from"]
            elif o["do"] == "close":
                look(o["u"])
                del tails[o["u"]]
            else:
                out(o["e"])
    for u in list(tails):
        look(u)
    sys.stdout.flush()
"""
ENDS = 'sys.stdin.readline()\nsys.stderr.write("not the last words\\nthe rules do not fit\\n")\nsys.exit(1)\n'
HANGS = "sys.stdin.readline()\nwhile True:\n    time.sleep(1)\n"


def said(text):
    return json.dumps({"say": text}) + "\n"


HEAD, SOUND = said("h" * 300), [said("one"), said("two")]


def start(unit):
    return {"unit": unit, "is": "start"}


def end(unit):
    return {"unit": unit, "is": "end"}


def whole(unit, *lines):
    return [start(unit), *((unit, x) for x in lines), end(unit)]


def of(got, unit):
    return [x for x in got if x in (start(unit), end(unit)) or isinstance(x, tuple) and x[0] == unit]


class Cases(harness.LoopJob):
    @classmethod
    def setUpClass(cls):
        cls.top = tempfile.mkdtemp(prefix="ork-live-cases-")
        cls.addClassCleanup(shutil.rmtree, cls.top, True)
        for name in ("cli/orkloop", "cli/references"):
            shutil.copytree(os.path.join(harness.ROOT, name), os.path.join(cls.top, name), copy_function=shutil.copyfile)
        for folder, _, _ in os.walk(cls.top):
            os.chmod(folder, 0o755)
        shutil.copyfile(harness.ORK, os.path.join(cls.top, "cli", "ork.py"))
        os.makedirs(os.path.join(cls.top, "blood", "out"))
        shutil.copyfile(os.path.join(harness.ROOT, "blood", "rules.json"), os.path.join(cls.top, "blood", "rules.json"))

    def setUp(self):
        super().setUp()
        self.log, self.token = os.path.join(self.d, "reader.log"), os.path.join(self.home, ".config", "token")
        self.write(self.token, "tok-9d1f-of-the-agent\n")
        os.chmod(self.token, 0o600)
        for pair in (("loop.auth_token_file", self.token), ("notify.cmd", "notify-me --key 77aa")):
            self.sql("INSERT INTO config VALUES(?,?,'test')", *pair)
        self.env["ORK_SESSIONS"] = os.path.join(self.d, "sess")
        self.reader(GOOD)

    def write(self, path, text, how="w"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, how) as f:
            f.write(text)

    def reader(self, then):
        path = os.path.join(self.top, "blood", "out", "ork-read")
        self.write(path, f"#!{sys.executable} -IS\n" + (NOTING + then).replace("LOG", repr(self.log)))
        os.chmod(path, 0o755)

    def loop(self, lid, state="running"):
        self.sql("INSERT INTO loops(id, job, n, phase, state, seq, created, updated) VALUES(?,'j',1,'green',?,1,?,?)",
                 lid, state, STARTED, STARTED)

    def set_state(self, lid, state):
        self.sql("UPDATE loops SET state=? WHERE id=?", state, lid)

    def add(self, unit, *lines):
        self.write(os.path.join(self.env["ORK_SESSIONS"], *unit.split("/"), "projects", "-work", unit[-1] + ".jsonl"),
                   "".join(lines), "a")

    def unit(self, unit, lines=None, running=False):
        """A round with a session of lines, a step without them."""
        lid, seq = (int(x[1:]) for x in unit.split("/"))
        if lines is not None:
            self.add(unit, *lines)
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c, c:
            c.execute("INSERT INTO loop_units(loop, seq, kind, role, session, started, ended, outcome)"
                      " VALUES(?,?,?,'green',?,?,?,'ok')", (lid, seq, "step" if lines is None else "round", str(seq),
                                                            STARTED, None if running else ENDED))

    def finish(self, unit):
        lid, seq = (int(x[1:]) for x in unit.split("/"))
        self.sql("UPDATE loop_units SET ended=? WHERE loop=? AND seq=?", ENDED, lid, seq)

    def start(self, *args):
        with open(os.path.join(self.d, "stderr"), "w") as err:
            p = subprocess.Popen([sys.executable, os.path.join(self.top, "cli", "ork.py"), *args], env=self.env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err)
        self.addCleanup(self.stop, p)
        os.set_blocking(p.stdout.fileno(), False)
        p.got = b""
        return p

    def stop(self, p):
        p.kill()
        p.wait()
        p.stdout.close()

    def take(self, p):
        """Read what is there; whether stdout is closed."""
        while True:
            new = p.stdout.read(65536)
            if not new:
                return new == b""
            p.got += new

    def events(self, p):
        return [json.loads(x) for x in p.got.decode().split("\n")[:-1]]

    def told(self, p):
        """What came: units as start and end, a text as (unit, line of the session)."""
        return [(e["u"], said(e["text"])) if e["k"] == "say" else {"unit": e["u"], "is": e["is"]}
                for e in self.events(p) if e["k"] in ("say", "unit")]

    def wait_for(self, p, done, what):
        ended = []
        self.until(lambda: ended or ended.extend([1] * self.take(p)) or done(self.told(p)), what)
        self.assertTrue(done(self.told(p)), f"{what}: {p.got!r} {self.err()}")

    def err(self):
        return harness.read_file(os.path.join(self.d, "stderr"))

    def run_live(self, *args):
        p = self.start(*args)
        self.until(lambda: self.take(p), f"the end of ork {' '.join(args)}")
        return p.wait(harness.WAIT), p

    def notes(self, key):
        return [n[key] for n in map(json.loads, harness.read_file(self.log).splitlines()) if key in n]

    def test_past_reaches_a_deadly_line_behind_silent_lines(self):
        lines = [HEAD, *SILENT, DEADLY, SOUND[0]]
        self.loop(1)
        self.unit("L1/u1", lines)
        ends = [sum(map(len, lines[:n])) for n in range(1, len(lines) + 1)]
        past = []
        for run in range(len(SILENT) + 2):
            code, p = self.run_live("replay", "L1", *(("--past", ",".join(past)) if past else ()))
            gaps = [e for e in self.events(p) if e["k"] == "gap"]
            self.assertEqual(len(gaps), len(past), p.got)
            if code == 0:
                break
            past.append([e["at"] for e in self.events(p) if "at" in e][-1])
        self.assertEqual((run, code, self.events(p)[-1]), (len(SILENT) + 1, 0, {"k": "end", "why": "done"}), self.err())
        self.assertEqual([(int(e["at"].split(":")[1]), e["why"]) for e in gaps], [(n, "skipped") for n in ends[1:4]])
        self.assertEqual(self.told(p), whole("L1/u1", HEAD, SOUND[0]))

    def test_every_state_that_runs_is_followed(self):
        for lid, state in enumerate(LIVE_STATES, 1):
            self.loop(lid, state)
            self.unit(f"L{lid}/u1", [HEAD])
        for lid, state in enumerate(("queued", "parked", "paused", "done", "cancelled"), 10):
            self.loop(lid, state)
            self.unit(f"L{lid}/u1", [HEAD])
        p = self.start("watch")
        ran = range(1, len(LIVE_STATES) + 1)
        self.wait_for(p, lambda got: all(end(f"L{n}/u1") in got for n in ran), "the loops that run")
        for n in ran:
            self.unit(f"L{n}/u2", [HEAD])
        self.wait_for(p, lambda got: all(end(f"L{n}/u2") in got for n in ran), "later rounds")
        units = [f"L{n}/u{seq}" for n in ran for seq in (1, 2)]
        for unit in units:
            with self.subTest(unit):
                self.assertEqual(of(self.told(p), unit), whole(unit, HEAD))
        self.assertEqual(len(self.told(p)), 3 * len(units))

    def test_a_loop_that_parks_or_pauses_is_told_to_its_end_and_goes_on(self):
        for lid, state in ((1, "parked"), (2, "paused")):
            with self.subTest(state):
                unit, later = f"L{lid}/u1", f"L{lid}/u2"
                self.loop(lid)
                self.unit(unit, [HEAD], running=True)
                p = self.start("watch", f"L{lid}")
                self.wait_for(p, lambda got: (unit, HEAD) in got, "the running round")
                self.set_state(lid, state)
                self.sql("UPDATE config SET value=? WHERE key='notify.cmd'", f"notify-{state}")
                self.until(lambda state=state: f"notify-{state}" in harness.read_file(self.log), "a look at the new state")
                self.assertIn(f"notify-{state}", harness.read_file(self.log))
                self.add(unit, *SOUND)
                self.finish(unit)
                self.wait_for(p, lambda got: end(unit) in got, "the end of the round")
                self.set_state(lid, "running")
                self.unit(later, [HEAD])
                self.wait_for(p, lambda got: end(later) in got, "the round after the resume")
                self.assertEqual(self.told(p), [*whole(unit, HEAD, *SOUND), *whole(later, HEAD)])
                p.send_signal(signal.SIGTERM)
                self.until(lambda p=p: p.poll() is not None, "the end after SIGTERM")

    def test_two_stop_signals_at_once_leave_no_copy(self):
        self.loop(1)
        self.unit("L1/u1", [HEAD, *SOUND], running=True)
        self.env["TMPDIR"] = tmp = os.path.join(self.d, "copies")
        os.mkdir(tmp)
        for first in (signal.SIGINT, signal.SIGHUP):
            with self.subTest(first.name):
                p = self.start("watch", "--past", f"L1/u1:{len(HEAD)}:-")
                self.wait_for(p, lambda got: ("L1/u1", SOUND[1]) in got, "the copied session")
                self.assertTrue(os.listdir(tmp))
                for s in (signal.SIGSTOP, first, signal.SIGTERM, signal.SIGCONT):
                    p.send_signal(s)
                self.until(lambda p=p: p.poll() is not None, "the end after both signals")
                self.assertEqual((p.returncode, self.err(), os.listdir(tmp)), (0, "", []))

    def test_a_changed_secret_repeats_nothing(self):
        self.loop(1)
        self.unit("L1/u1", [HEAD])
        self.unit("L1/u2")
        self.unit("L1/u3", [HEAD, SOUND[0]], running=True)
        p = self.start("watch")
        self.wait_for(p, lambda got: ("L1/u3", SOUND[0]) in got, "what is there")
        new = "tok-new-of-the-agent", "notify-new --key 88bb"
        self.write(self.token, new[0] + "\n")
        self.sql("UPDATE config SET value=? WHERE key='notify.cmd'", new[1])
        self.until(lambda: all(x in harness.read_file(self.log) for x in new), "the new secrets in the rules")
        self.add("L1/u3", SOUND[1])
        self.wait_for(p, lambda got: ("L1/u3", SOUND[1]) in got, "a line after the change")
        self.assertEqual(self.told(p), [*whole("L1/u1", HEAD), *whole("L1/u2"), *whole("L1/u3", HEAD, *SOUND)[:-1]])
        self.assertEqual(len(self.notes("pid")), 1)

    def test_a_reader_without_a_hello(self):
        self.loop(1)
        self.unit("L1/u1", [HEAD])
        for name, then in (("ends", ENDS), ("hangs", HANGS)):
            with self.subTest(name):
                self.reader(then)
                code, p = self.run_live("setup")
                told = json.loads(p.got)["live"]
                self.assertEqual((code, told["ok"], told["why"], bool(told["text"])), (0, False, "version", True))
                self.until(lambda: all(map(self.gone, self.notes("pid"))), "the end of the reader")
        self.reader(ENDS)
        for args in (("replay", "L1"), ("watch",)):
            with self.subTest(args):
                code, p = self.run_live(*args)
                self.assertEqual((code, p.got, self.err()), (1, b"", "the rules do not fit\n"))


if __name__ == "__main__":
    unittest.main()
