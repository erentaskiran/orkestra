#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/live.py: ork watch and ork replay, and the part `live` of ork setup.
They run a copied checkout, which has a stand-in for ork-read beside it. The stand-in does what blood/reader/main.blood does with
the orders of docs/events.md: it opens no link, begins again when a file is another one, and reads the lines before `from` too.
Run: python3 -I cli/tests/loop/test_live.py -v"""
import contextlib
import fcntl
import json
import os
import re
import resource
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import termios
import unittest
import uuid
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


COLD_STARTS = 1, "ork watch runs on beside the test, from a copied checkout that has a reader of its own"

REAL = os.path.join(harness.ROOT, "blood", "out", "ork-read")
SESSIONS = os.path.join(harness.ROOT, "blood", "tests", "sessions")
FIRST, BESIDE = "cli/bin/ork-read", "cli/bin/ork-read.rules.json"
SECOND, RULES = "blood/out/ork-read", "blood/rules.json"
SAY = '{"k":"say" ,"t":null, "text":%s,"u":"%s","at":"%s"}'
SECRETS = "tok-9d1f-of-the-agent", "notify-me --key 77aa-of-the-owner"
STARTED, ENDED = "2026-01-02T03:04:05Z", "2026-01-02T03:05:06Z"
T = 1767323045
READER = r'''import datetime, json, os, select, sys, zlib
SAY, LOG, V, ADD = @
SILENT = tuple('{"type":"%s"' % x for x in ("attachment", "api-request-blob", "api-request-route", "atis-latch", "api-request",
    "last-prompt", "call-started", "tools-used", "queue-operation", "api-request-shape", "cost-state", "pr-link", "summary"))
mode, tails, ready = sys.argv[1], [], False


def note(what):
    with open(LOG, "a") as f:
        f.write(json.dumps(what) + "\n")


def out(text):
    sys.stdout.write(text + "\n")


def stop(why):
    sys.stdout.flush()
    sys.stderr.write("stand-in: not the last words\nstand-in: " + why + "\n")
    sys.exit(1)


class Tail:
    def __init__(self, o):
        self.u, self.path, self.upto, self.want, self.cli = o["u"], o["path"], o["from"], o["mark"], o["cli"]
        self.at, self.inode, self.head = 0, None, b""

    def reset(self, mark):
        self.at = self.upto = 0
        out('{"k":"gap","why":"file changed","u":"%s","at":"%s:0:%s"}' % (self.u, self.u, mark))

    def look(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return
        with open(fd, "rb") as f:
            inode, data = os.fstat(fd).st_ino, f.read()
        mark = str(zlib.crc32(data[:256])) if len(data) >= 256 else "-"
        if self.inode not in (None, inode) or len(data) < self.at or not data.startswith(self.head):
            self.reset(mark)
        elif not self.at and self.upto and data:
            if self.want is not None and str(self.want) != mark or data[self.upto - 1:self.upto] != b"\n":
                self.reset(mark)
        self.inode, self.head = inode, data[:256]
        while (end := data.find(b"\n", self.at)) >= 0:
            line, self.at = data[self.at:end].decode(), end + 1
            if '"die"' in line:
                stop("died on a line")
            if self.at <= self.upto or line.startswith(SILENT):
                continue
            at = "%s:%d:%s" % (self.u, self.at, mark)
            try:
                o = json.loads(line)
                if "message" in o:
                    t = datetime.datetime.fromisoformat(o["timestamp"].replace("Z", "+00:00")).timestamp()
                    e = {"k": "say", "t": t, "text": o["message"]["content"][0]["text"], "u": self.u, "at": at}
                    out(json.dumps(e, separators=(",", ":")))
                else:
                    out(SAY % (json.dumps(o["say"], ensure_ascii=False), self.u, at))
            except (ValueError, KeyError):
                out('{"k":"gap","why":"unreadable","u":"%s","at":"%s"}' % (self.u, at))


def obey(line):
    global ready
    o = json.loads(line)
    if o["do"] == "rules":
        note({"rules": o})
        begin = line.index("[", line.index('"exact"'))
        end = json.JSONDecoder().raw_decode(line, begin)[1]
        if not ready:
            out('{"k":"hello","v":%d,"reader":"stand-in","rules":%d}' % (V, ADD + zlib.crc32((line[:begin + 1] + line[end - 1:]).encode())))
        ready = True
    elif not ready:
        stop("the first order must be the rules")
    elif o["do"] == "open":
        tails.append(Tail(o))
    elif o["do"] == "close":
        for t in [t for t in tails if t.u == o["u"]]:
            tails.remove(t)
            t.look()
    elif o["do"] == "pass":
        out(json.dumps(o["e"], separators=(",", ":")))
    else:
        stop("an unknown order")


def main():
    note({"pid": os.getpid(), "argv": sys.argv, "env": dict(os.environ)})
    poll, orders, more = select.poll(), b"", True
    poll.register(0, select.POLLIN)
    poll.register(1, 0)
    while more:
        got = dict(poll.poll(20 if mode == "follow" and tails else None))
        if 1 in got:
            return
        if 0 in got:
            new = os.read(0, 65536)
            more = bool(new)
            *whole, orders = (orders + new).split(b"\n")
            for line in whole:
                obey(line.decode())
        for t in tails if mode == "follow" else ():
            t.look()
        sys.stdout.flush()
    if mode != "follow":
        for t in tails:
            t.look()
        out('{"k":"end"}')
        sys.stdout.flush()


try:
    main()
except BrokenPipeError:
    os._exit(1)
'''


def line(text):
    return json.dumps({"type": "assistant", "say": text}, ensure_ascii=False) + "\n"


HEAD, SOUND, DEADLY = line("h" * 300), [line(f"caf\u00e9 {n}") for n in range(4)], '{"type":"assistant","die":1}\n'


def places(unit, lines):
    """The place behind each of lines."""
    data, out = b"", []
    for text in lines:
        data += text.encode()
        out.append(len(data))
    return [f"{unit}:{n}:{zlib.crc32(data[:256]) if n >= 256 else '-'}" for n in out]


def said(unit, lines, first=0):
    """What the reader says of lines[first:], letter for letter."""
    return [SAY % (json.dumps(json.loads(text)["say"], ensure_ascii=False), unit, at) for text, at in zip(lines, places(unit, lines))][first:]


def start(unit, role="green", model="opus"):
    return {"k": "unit", "u": unit, "t": T, "is": "start", "role": role, "model": model}


def end(unit, role="green", outcome="ok", usd=0.5):
    return {"k": "unit", "u": unit, "t": T + 61, "is": "end", "role": role, "outcome": outcome, "usd": usd}


def seen(text):
    """The whole lines of text, those of a session as they are and the others parsed; without hello and the reader's own end."""
    parsed = [(x, json.loads(x)) for x in text.decode().split("\n")[:-1]]
    return [x if e["k"] == "say" else e for x, e in parsed if e["k"] != "hello" and e != {"k": "end"}]


class Live(harness.LoopJob):
    @classmethod
    def setUpClass(cls):
        cls.top = tempfile.mkdtemp(prefix="ork-live-test-")
        cls.addClassCleanup(shutil.rmtree, cls.top, True)
        for name in ("cli/orkloop", "cli/references"):
            shutil.copytree(os.path.join(harness.ROOT, name), os.path.join(cls.top, name), copy_function=shutil.copyfile)
        for folder, _, _ in os.walk(cls.top):
            os.chmod(folder, 0o755)
        shutil.copyfile(harness.ORK, os.path.join(cls.top, "cli", "ork.py"))

    def setUp(self):
        super().setUp()
        self.tmp, self.log = os.path.join(self.d, "tmp"), os.path.join(self.d, "reader.log")
        os.mkdir(self.tmp)
        token = os.path.join(self.home, ".config", "token")
        self.write(token, SECRETS[0] + "\n")
        os.chmod(token, 0o600)
        for pair in (("loop.auth_token_file", token), ("notify.cmd", SECRETS[1])):
            self.sql("INSERT INTO config VALUES(?,?,'test')", *pair)
        self.env.update(ORK_SESSIONS=os.path.join(self.d, "sess"), TMPDIR=self.tmp)
        self.write(os.path.join(self.top, "VERSION"), "1.0.0\n")
        for name in ("cli/bin", "blood"):
            shutil.rmtree(os.path.join(self.top, name), ignore_errors=True)
        self.reader()

    def write(self, path, text, how="w"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, how) as f:
            f.write(text)

    def reader(self, place=SECOND, beside=RULES, v=1, add=0, text=None, **more):
        """Put a stand-in at place, or a file with text, and its rules."""
        path = os.path.join(self.top, place)
        self.write(path, text or f"#!{sys.executable} -IS\n" + READER.replace("@", repr((SAY, self.log, v, add)), 1))
        os.chmod(path, 0o755)
        rules = {**json.loads(harness.read_file(os.path.join(harness.ROOT, RULES))), "note": place, **more}
        self.write(os.path.join(self.top, beside), json.dumps(rules, indent=1))
        return rules

    def loop(self, lid, state="running"):
        self.sql("INSERT INTO loops(id, job, n, phase, state, seq, created, updated) VALUES(?,'j',1,'green',?,1,?,?)", lid, state, STARTED, STARTED)

    def unit(self, name, lines=None, kind="round", role="green", model="opus", outcome="ok", usd=0.5, last=False):
        """A row of loop_units, running when outcome is None, with a session file when there are lines, which is there first, as in
        ork. A last one ends the running units and the loop in the same step."""
        lid, seq = (int(x[1:]) for x in name.split("/"))
        folder = os.path.join(self.env["ORK_STATE"], "loops", f"L{lid}", f"u{seq}")
        os.makedirs(folder)
        if lines is not None:
            self.add(name, *lines)
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c, c:
            c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, model, session, dir, started, ended, outcome, usd)"
                      " VALUES(?,?,?,?,'green',?,?,?,?,?,?,?)", (lid, seq, kind, role, model, self.session(name) if kind == "round" else None,
                                                                 folder, STARTED, ENDED if outcome else None, outcome, usd))
            if last:
                c.execute("UPDATE loop_units SET ended=?, outcome='ok' WHERE loop=? AND ended IS NULL", (ENDED, lid))
                c.execute("UPDATE loops SET state='done' WHERE id=?", (lid,))
        return folder

    def session(self, name):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, name))

    def add(self, name, *lines):
        folder = os.path.join(self.env["ORK_SESSIONS"], *name.split("/"), "projects", "-work-app")
        self.write(os.path.join(folder, self.session(name) + ".jsonl"), "".join(lines), "a")

    def finish(self, name):
        lid, seq = (int(x[1:]) for x in name.split("/"))
        self.sql("UPDATE loop_units SET ended=?, outcome='ok' WHERE loop=? AND seq=?", ENDED, lid, seq)

    def start(self, *args):
        """ork as a process; its output so far is in .got."""
        with open(os.path.join(self.d, "stderr"), "w") as err:
            p = subprocess.Popen([sys.executable, os.path.join(self.top, "cli", "ork.py"), *args], env=self.env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=err)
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

    def wait_for(self, p, done, what):
        """Read stdout of p until done(events) or its end."""
        ended = []
        self.until(lambda: ended or ended.extend([1] * self.take(p)) or done(seen(p.got)), f"{what}, saw {p.got[-1500:]!r}")
        self.assertTrue(done(seen(p.got)), f"{what}, but ork ended: {seen(p.got)}, stderr: {self.err()}")

    def err(self):
        return harness.read_file(os.path.join(self.d, "stderr"))

    def run_live(self, *args):
        """(exit code, events) of a command that ends."""
        p = self.start(*args)
        self.until(lambda: self.take(p), f"the end of ork {' '.join(args)}")
        return p.wait(harness.WAIT), seen(p.got)

    def notes(self, key):
        return [n[key] for n in map(json.loads, harness.read_file(self.log).splitlines()) if key in n]

    def assert_gone(self, p, what):
        """ork ends, and so does every reader that was started."""
        self.until(lambda: p.poll() is not None, f"the end of ork after {what}")
        pids = self.notes("pid")
        self.assertTrue(pids, "no reader was started")
        self.until(lambda: all(map(self.gone, pids)), f"the end of the readers after {what}")

    def files(self):
        """The files of the state folder with a checksum of each; not the two that SQLite makes beside ork.db."""
        paths = [os.path.join(top, n) for top, _, names in os.walk(self.env["ORK_STATE"]) for n in names if not n.startswith("ork.db-")]
        return subprocess.run(["sha256sum", *sorted(paths)], capture_output=True, text=True, check=True).stdout

    def test_replay_tells_all_rounds_in_their_order(self):
        self.loop(1)
        self.loop(2)
        self.unit("L2/u1", [HEAD])
        self.unit("L1/u1", kind="step", role="start", model=None, usd=None)
        self.unit("L1/u2", [HEAD, *SOUND])
        self.unit("L1/u3", role="review", outcome="lost", usd=None)
        tests = {**{f"t.bad{n:02}": "failed" for n in range(24)}, "t.err": "error", "t.a": "passed", "t.b": "passed", "t.skip": "skipped"}
        for name, visible in (("L1/u4", tests), ("L1/u5", {})):
            folder = self.unit(name, kind="step", role="verify", model=None, usd=None)
            self.write(os.path.join(folder, "verify.json"), json.dumps({"head": "a", "visible": visible, "problems": []}))
        self.unit("L1/u6", kind="step", role="trial", model=None, usd=None)
        self.unit("L1/u10", [HEAD, SOUND[0], '{"half'], outcome=None)
        self.sql("PRAGMA wal_checkpoint(TRUNCATE)")
        before = self.files()
        code, got = self.run_live("replay", "L1")
        steps = {n: [start(f"L1/u{n}", role, None), end(f"L1/u{n}", role, usd=None)] for n, role in ((1, "start"), (4, "verify"), (5, "verify"), (6, "trial"))}
        counted = [e for e in got if isinstance(e, dict) and e["k"] == "test"]
        self.assertEqual([x for x in got if x not in counted],
                         [*steps[1], start("L1/u2"), *said("L1/u2", [HEAD, *SOUND]), end("L1/u2"), start("L1/u3", "review"),
                          end("L1/u3", "review", "lost", None), *steps[4], *steps[5], *steps[6], start("L1/u10"), *said("L1/u10", [HEAD, SOUND[0]]),
                          {"k": "end", "why": "done"}], self.err())
        self.assertEqual(code, 0)
        [test] = counted
        self.assertEqual({**test, "t": None, "names": len(set(test["names"]))},
                         {"k": "test", "u": "L1/u4", "t": None, "by": "ork", "ran": 27, "bad": 25, "skip": 1, "names": 20})
        self.assertIsInstance(test["t"], (int, float))
        self.assertEqual([n for n in test["names"] if tests[n] not in ("failed", "error")], [])
        self.assertEqual([got.index(x) for x in steps[4]], [got.index(test) - 1, got.index(test) + 1], "the test event stands in its step")
        self.assertEqual(self.files(), before, "the state folder changed")
        [rules], [argv], [env] = self.notes("rules"), self.notes("argv"), self.notes("env")
        self.assertEqual({k: v for k, v in rules.items() if k not in ("do", "exact")}, self.reader())
        self.assertEqual([s for s in SECRETS if s not in rules["exact"]], [], "secrets that the reader does not know")
        shown = json.dumps([argv, env])
        self.assertEqual([x for x in (*SECRETS, ".jsonl", "no_output_words") if x in shown], [])

    def test_past_leaves_out_the_line_on_which_the_reader_dies(self):
        lines = [HEAD, SOUND[0], DEADLY, DEADLY, SOUND[1], DEADLY, SOUND[2]]
        self.loop(1)
        self.unit("L1/u1", lines, outcome=None)
        whole = [HEAD, SOUND[0], DEADLY.replace("die", "say"), DEADLY.replace("die", "say"), SOUND[1], DEADLY.replace("die", "say"), SOUND[2], SOUND[3]]
        at, sound = places("L1/u1", whole), said("L1/u1", whole)
        code, got = self.run_live("replay", "L1")
        self.assertEqual((code, got), (1, [start("L1/u1"), *sound[:2]]), self.err())
        self.assertRegex(self.err(), r"died on a line\s*\Z")
        self.assertNotIn("not the last words", self.err())
        gaps = [{"k": "gap", "u": "L1/u1", "at": x, "why": "skipped"} for x in at]
        past = ",".join([at[1], at[4], at[2]])
        code, got = self.run_live("replay", "L1", "--past", past)
        self.assertEqual((code, got), (0, [start("L1/u1"), *sound[:2], *gaps[2:4], sound[4], gaps[5], sound[6], {"k": "end", "why": "done"}]), self.err())
        p = self.start("watch", "--from", at[3], "--past", past)
        self.wait_for(p, lambda got: sound[6] in got, "the line behind the last gap")
        self.add("L1/u1", SOUND[3])
        self.wait_for(p, lambda got: sound[7] in got, "a new line of a session with gaps")
        self.finish("L1/u1")
        self.wait_for(p, lambda got: end("L1/u1") in got, "the end of the round")
        self.assertEqual([x for x in seen(p.got) if x != start("L1/u1")], [sound[4], gaps[5], sound[6], sound[7], end("L1/u1")])
        p.send_signal(signal.SIGTERM)
        self.assert_gone(p, "SIGTERM")
        self.assertEqual(os.listdir(self.tmp), [], "files that stay behind")

    def test_watch_follows_what_runs_and_goes_on_from_a_place(self):
        text = [HEAD, *SOUND]
        self.loop(1, "done")
        self.unit("L1/u1", kind="step", role="start")
        for n in (2, 3, 4):
            self.unit(f"L1/u{n}", text)
        self.loop(2)
        self.unit("L2/u1", text)
        self.unit("L2/u2", outcome=None)
        self.loop(3, "cancelled")
        self.unit("L3/u1", text)
        self.loop(4)
        self.unit("L4/u1", text, outcome=None)
        p = self.start("watch", "--from", ",".join([places("L1/u2", text)[1], places("L1/u3", text)[2], "L4/u1:0:-"]))
        self.wait_for(p, lambda got: start("L2/u2") in got and said("L4/u1", text)[-1] in got, "the rounds that are there")
        self.add("L2/u2", HEAD, SOUND[0][:9])
        self.wait_for(p, lambda got: said("L2/u2", [HEAD])[0] in got, "a session file that came later")
        self.add("L2/u2", SOUND[0][9:], SOUND[1])
        self.finish("L2/u2")
        self.wait_for(p, lambda got: end("L2/u2") in got, "the end of a round")
        self.unit("L2/u3", text, outcome=None)
        self.loop(5)
        self.unit("L5/u1", text)
        self.wait_for(p, lambda got: said("L2/u3", text)[-1] in got and end("L5/u1") in got, "a round and a loop that started later")
        self.unit("L2/u4", kind="step", last=True)
        self.wait_for(p, lambda got: end("L2/u4") in got, "the last units of a loop that ended")
        got = [x for x in seen(p.got) if x not in (start("L1/u2"), start("L1/u3"), start("L4/u1"))]
        whole = lambda unit, lines=text: [start(unit), *said(unit, lines), end(unit)]
        for name, want in (("L1", [*said("L1/u2", text, 2), end("L1/u2"), *said("L1/u3", text, 3), end("L1/u3"), *whole("L1/u4")]),
                           ("L2", [*whole("L2/u1"), *whole("L2/u2", [HEAD, *SOUND[:2]]), *whole("L2/u3"), *whole("L2/u4", [])]), ("L3", []),
                           ("L4", said("L4/u1", text)), ("L5", whole("L5/u1"))):
            with self.subTest(loop=name):
                units = {u: [x for x in got if (x if isinstance(x, dict) else json.loads(x))["u"] == u] for u in (f"{name}/u{n}" for n in range(1, 5))}
                self.assertEqual(units, {u: [x for x in want if (x if isinstance(x, dict) else json.loads(x))["u"] == u] for u in units})
        p.send_signal(signal.SIGINT)
        self.assert_gone(p, "SIGINT")
        self.assertEqual([e for e in seen(p.got) if isinstance(e, dict) and e["k"] == "end"], [])
        p = self.start("watch", "L5")
        self.wait_for(p, lambda got: end("L5/u1") in got, "the loop that was asked for")
        self.unit("L5/u2", kind="step")
        self.wait_for(p, lambda got: end("L5/u2") in got, "a later step of the loop that was asked for")
        self.assertEqual(seen(p.got), [*whole("L5/u1"), *whole("L5/u2", [])])

    def test_a_caller_that_does_not_read_blocks_nobody_else(self):
        self.loop(1)
        self.unit("L1/u1", [HEAD, *(line("x" * 1000) for _ in range(600))], outcome=None)
        self.loop(2, "done")
        self.unit("L2/u1", [HEAD])
        full = []
        for _ in range(2):
            p = self.start("watch")
            half = fcntl.fcntl(p.stdout, fcntl.F_GETPIPE_SZ) // 2
            size = lambda p=p: struct.unpack("i", fcntl.ioctl(p.stdout, termios.FIONREAD, b"\0" * 4))[0]
            self.until(lambda size=size, half=half, p=p: size() > half or p.poll() is not None, "a stdout that fills up")
            self.assertIsNone(p.poll(), self.err())
            full.append(p)
        self.sql("UPDATE loops SET updated=?", ENDED)
        self.assertEqual(self.sql("PRAGMA wal_checkpoint(TRUNCATE)")[0][0], 0, "a watch holds ork.db")
        self.assertEqual(self.run_live("replay", "L2")[1][-1], {"k": "end", "why": "done"})
        full[0].kill()
        full[1].stdout.close()
        for p in full:
            self.assert_gone(p, "a kill of ork or of its caller")

    def test_an_idle_watch_costs_nothing_and_ends_with_its_caller(self):
        self.loop(1, "done")
        self.unit("L1/u1", [HEAD])
        p = self.start("watch")
        self.wait_for(p, lambda got: b"hello" in p.got, "hello")
        ticks = lambda: sum(map(int, harness.read_file(f"/proc/{p.pid}/stat").rsplit(")", 1)[1].split()[11:13])) / os.sysconf("SC_CLK_TCK")
        spent = lambda: sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])
        idle, busy = ticks(), spent()
        for _ in range(5):
            self.assertEqual(self.run_live("replay", "L1")[0], 0)
        idle, busy = ticks() - idle, spent() - busy
        self.assertLess(idle * 4, busy, "seconds of processor time: an idle watch, and what five replays used beside it")
        self.take(p)
        self.assertEqual(seen(p.got), [])
        new = "tok-new-of-the-agent", "notify-new --key 88bb-of-the-owner"
        self.write(os.path.join(self.home, ".config", "token"), new[0] + "\n")
        self.sql("UPDATE config SET value=? WHERE key='notify.cmd'", new[1])
        self.until(lambda: all(x in harness.read_file(self.log) for x in new), "the new secrets in the rules of a watch that runs")
        p.stdout.close()
        self.assert_gone(p, "the end of its caller")

    def test_the_last_line_says_why_ork_ended(self):
        self.loop(1)
        self.unit("L1/u1", [HEAD])
        for why, place in ((None, {}), ("version", {"v": 2}), ("version", {"add": 1}), ("machine", {"text": "\x7fELF of another machine"}),
                           ("missing", None)):
            with self.subTest(why=why, place=place):
                if place is None:
                    path = os.path.join(self.top, SECOND)
                    os.rename(path, path + "-kept")
                    self.reader(SECOND + "-kept")
                    os.symlink(path + "-kept", path)
                else:
                    self.reader(**place)
                got = self.run_live("replay", "L1")[1]
                self.assertEqual(got[-1:], [{"k": "end", "why": why or "done"}], self.err())
                self.assertEqual(len(got), 1 if why else 4, got)
                told = json.loads(self.ork_of_copy("setup"))
                self.assertEqual({**told["live"], "text": 0}, {"ok": why is None, "why": why, "text": 0})
                self.assertNotIn("live", [n["id"] for n in told["needs"]])
        first = self.reader(FIRST, BESIDE, value_min=9)
        p = self.start("watch")
        self.wait_for(p, lambda got: end("L1/u1") in got, "the round")
        self.assertEqual(self.notes("argv")[-1][0], os.path.join(self.top, FIRST))
        self.assertEqual({k: v for k, v in self.notes("rules")[-1].items() if k not in ("do", "exact")}, first)
        self.write(os.path.join(self.top, "VERSION"), "1.0.1\n")
        self.wait_for(p, lambda got: got[-1:] == [{"k": "end", "why": "updated"}], "the end after an update")
        self.assert_gone(p, "an update")

    def ork_of_copy(self, *args):
        p = self.start(*args)
        self.until(lambda: self.take(p), f"the end of ork {' '.join(args)}")
        self.assertEqual(p.wait(harness.WAIT), 0, self.err())
        return p.got

    def test_a_wrong_place_is_exit_2(self):
        self.loop(1)
        self.unit("L1/u2", [HEAD])
        for args in (("watch", "--from", "L1/u2:0:-,L1/u2:x:-"), ("watch", "--from", "L9/u1:0:-"), ("replay", "L1", "--past", "L1/u2:0"),
                     ("replay", "L1", "--past", "L9/u1:0:-")):
            with self.subTest(args):
                p = self.start(*args)
                self.until(lambda p=p: self.take(p), "the end of ork")
                self.assertEqual((p.wait(harness.WAIT), p.got), (2, b""), self.err())
                self.assertNotIn("invalid choice", self.err())

    def test_a_recorded_session_comes_as_the_reader_answers_it(self):
        self.loop(1)
        self.unit("L1/u2", [harness.read_file(os.path.join(SESSIONS, "time-order", "session.jsonl"))])
        want = harness.read_file(os.path.join(SESSIONS, "time-order", "events.jsonl")).splitlines()
        for name in ("stand-in", "blood/out/ork-read")[:1 + os.path.isfile(REAL)]:
            with self.subTest(reader=name):
                if name != "stand-in":
                    shutil.copyfile(REAL, os.path.join(self.top, SECOND))
                    shutil.copyfile(os.path.join(harness.ROOT, RULES), os.path.join(self.top, RULES))
                code, got = self.run_live("replay", "L1")
                self.assertEqual((code, got), (0, [start("L1/u2"), *(x for x in want if '"k":"say"' in x), end("L1/u2"),
                                                   {"k": "end", "why": "done"}]), self.err())

    def test_the_page_describes_the_events_of_ork(self):
        page = harness.read_file(os.path.join(harness.ROOT, "docs", "events.md"))
        last = re.search(r"^### `end`\n(.*?)(?=^##)", page, re.M | re.S)[1]
        self.assertEqual([w for w in ("why", "done", "missing", "machine", "version", "updated") if f"`{w}`" not in last], [], last)
        self.assertEqual([w for w in ("### `unit`", "`skipped`", "`outcome`", "`usd`", "ork watch", "ork replay") if w not in page], [])


if __name__ == "__main__":
    unittest.main()
