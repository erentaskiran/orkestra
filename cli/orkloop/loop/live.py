"""ork watch and ork replay: the events of the rounds and steps of loops, as one JSON object per line.

One ork-read turns the session files into events and sends on what ork passes to it. Both commands only read the
state: each look at ork.db has its own read-only connection. The only files they make are the copies of the sessions
that --past names, in a folder of their own that is removed at the end."""
import contextlib
import json
import os
import re
import select
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import time

from . import queue, snapshot, store
from .livereader import Copy, WHY, fits, reader, rules_order, session_file, spawn
from .control import LIVE_STATES
from ..round import inputs
from ..state import core


LOOK_S = 0.5
HELLO_S = 10
END_S = 5
CHUNK = 1 << 16
ERR_KEPT = 1 << 14
NAMES_MOST, NAME_MOST = 20, 200
PLACE = re.compile(r"L([0-9]{1,18})/u([0-9]{1,18}):([0-9]{1,18}):(-|[0-9]{1,10})")
class Stopped(BaseException):
    """SIGTERM, SIGINT or SIGHUP."""


class Gone(Exception):
    """Nobody reads stdout any more."""


def args_live(s):
    x = s.add_parser("watch", help="the events of the loops that run, one JSON object per line, until stopped")
    x.add_argument("loops", nargs="*", metavar="L<id>", help="follow only these loops")
    x.add_argument("--from", dest="since", metavar="PLACE[,PLACE...]", help="go on behind the `at` of each unit named")
    x.add_argument("--past", metavar="PLACE[,PLACE...]", help="leave out the line that begins at each place")
    x.set_defaults(f=cmd_watch)
    x = s.add_parser("replay", help="the events of all rounds of one loop, one JSON object per line")
    x.add_argument("loop", help="L<id>")
    x.add_argument("--past", metavar="PLACE[,PLACE...]", help="leave out the line that begins at each place")
    x.set_defaults(f=cmd_replay)


def cmd_watch(a):
    Stream([queue.loop_id(x) for x in a.loops], places(a.since), places(a.past), follow=True).run()


def cmd_replay(a):
    Stream([queue.loop_id(a.loop)], [], places(a.past), follow=False).run()


def places(text):
    """[(loop, seq, bytes, mark or None)] of a list of places."""
    out = []
    for one in [] if text is None else text.split(","):
        m = PLACE.fullmatch(one)
        mark = None if not m or m[4] == "-" else int(m[4])
        if not m or (mark or 0) >= 2 ** 32:
            raise core.Usage(f"expected a place like L1/u2:0:-, got {one!r}")
        out.append((int(m[1]), int(m[2]), int(m[3]), mark))
    return out


def look_up(wanted, only, followed):
    """(profile, {loop: state} of the followed loops, their unit rows) in one read transaction. followed grows by the
    loops that run; wanted are loops that have to exist."""
    path = os.path.abspath(os.path.join(core.STATE, "ork.db"))
    if not os.path.lexists(path):
        raise core.Failed(f"there is no {path}; set ORK_STATE to the state folder of your loops")
    snapshot.refuse_emptied(path)
    c = snapshot.connect()
    try:
        c.execute("BEGIN")
        for lid in wanted:
            if lid >= 2 ** 63 or not c.execute("SELECT 1 FROM loops WHERE id=?", (lid,)).fetchone():
                raise core.Usage(f"no loop L{lid}")
        prof = {k: str(v) for k, v in store.loop_profile(c).items() if v is not None}
        running = c.execute(f"SELECT id FROM loops WHERE state IN ({snapshot.marks(LIVE_STATES)})", LIVE_STATES)
        followed.update(r["id"] for r in running.fetchall() if not only or r["id"] in only)
        states, units = {}, []
        for lid in sorted(followed):
            row = c.execute("SELECT state FROM loops WHERE id=?", (lid,)).fetchone()
            states[lid] = row["state"] if row else None
            units += c.execute("SELECT id, loop, seq, kind, role, model, session, dir, started, ended, outcome, usd"
                               " FROM loop_units WHERE loop=? ORDER BY seq, id", (lid,)).fetchall()
    finally:
        c.close()
    return prof, states, units


class Stream:
    """One run of ork watch (follow) or ork replay."""

    def __init__(self, loops, since, past, follow):
        self.follow = follow
        self.only = set(loops)
        self.wanted = [*loops, *(p[0] for p in (*since, *past))]
        self.since, self.newest = {}, {}
        for lid, seq, at, mark in sorted(since, key=lambda p: p[:3]):
            self.since[lid, seq] = at, mark
            self.newest[lid] = max(seq, self.newest.get(lid, seq))
        self.skip = {}
        for lid, seq, at, _ in past:
            self.skip.setdefault(f"L{lid}/u{seq}", set()).add(at)
        named = set(self.newest) if follow else self.only
        self.followed = {lid for lid in named if not self.only or lid in self.only}
        self.told, self.opened, self.done, self.copies = set(), set(), set(), {}
        self.orders, self.out, self.said, self.err = bytearray(), bytearray(), bytearray(), bytearray()
        self.p, self.tmp, self.hello = None, None, False

    def run(self):
        signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
        stopped = False

        def stop(*_):
            nonlocal stopped
            if not stopped:
                stopped = True
                raise Stopped

        before = [signal.signal(s, stop) for s in signals]
        try:
            try:
                self.stream()
            finally:
                stopped = True
        except (Stopped, Gone):
            pass
        finally:
            self.kill()
            if self.tmp:
                shutil.rmtree(self.tmp, ignore_errors=True)
            for s, handler in zip(signals, before):
                signal.signal(s, handler)

    def kill(self):
        if self.p is None:
            return
        self.p.kill()
        self.p.wait()
        for f in (self.p.stdin, self.p.stdout, self.p.stderr):
            if f and not f.closed:
                with contextlib.suppress(OSError):
                    f.close()
        self.p = None

    def read_state(self):
        try:
            return look_up(self.wanted, self.only, self.followed)
        except sqlite3.OperationalError as e:
            if self.p is not None and ("locked" in str(e) or "busy" in str(e)):
                return None
            raise core.Failed(snapshot.unreadable(os.path.join(core.STATE, "ork.db"), e)) from None
        except (sqlite3.Error, UnicodeDecodeError) as e:
            raise core.Failed(snapshot.unreadable(os.path.join(core.STATE, "ork.db"), e)) from None

    def stream(self):
        version = snapshot.version()
        first = self.read_state()
        self.wanted = []
        found = reader()
        if found is None:
            self.fail("missing")
        self.rules = found[1]
        self.hidden = snapshot.secrets(first[0])
        try:
            order, self.check = rules_order(self.rules, self.hidden)
        except (OSError, ValueError):
            self.fail("version")
        try:
            self.p = spawn(found[0], subprocess.PIPE)
        except OSError:
            self.fail("machine")
        self.orders += order
        self.serve(version, first)

    def serve(self, version, first):
        p = self.p
        stdin, stdout, stderr = p.stdin.fileno(), p.stdout.fileno(), p.stderr.fileno()
        os.set_blocking(stdin, False)
        open_ends = {stdout, stderr}
        deadline, looked, checked = time.monotonic() + HELLO_S, None, None
        while stdout in open_ends:
            now = time.monotonic()
            if checked is None or now - checked >= LOOK_S:
                checked = now
                if snapshot.version() not in (version, None):
                    self.kill()
                    self.end("updated")
                    return
            if self.hello and (looked is None or self.follow and now - looked >= LOOK_S):
                found = first if looked is None else self.read_state()
                looked = now
                if found:
                    self.look(*found)
            if not self.hello and now >= deadline:
                self.fail("version", "silent")
            if not self.follow and looked is not None and not self.orders and not p.stdin.closed:
                p.stdin.close()
            poll = select.poll()
            poll.register(1, select.POLLOUT if self.out else 0)
            if self.orders and not p.stdin.closed:
                poll.register(stdin, select.POLLOUT)
            if stderr in open_ends:
                poll.register(stderr, select.POLLIN)
            if len(self.out) < CHUNK:
                poll.register(stdout, select.POLLIN)
            wait = checked + LOOK_S - now
            if not self.hello:
                wait = min(wait, deadline - now)
            elif self.follow:
                wait = min(wait, looked + LOOK_S - now)
            got = dict(poll.poll(max(0, wait) * 1000 + 1))
            if got.get(1):
                self.write(got[1])
            if got.get(stdin):
                try:
                    del self.orders[:os.write(stdin, self.orders)]
                except BrokenPipeError:
                    self.orders.clear()
            if got.get(stderr):
                new = os.read(stderr, CHUNK)
                if new:
                    self.err = (self.err + new)[-ERR_KEPT:]
                else:
                    open_ends.discard(stderr)
            if got.get(stdout):
                new = os.read(stdout, CHUNK)
                if new:
                    self.take(new)
                else:
                    open_ends.discard(stdout)
        self.finish(stderr if stderr in open_ends else None)

    def finish(self, stderr):
        """The reader closed its stdout: the end of a replay, else it died."""
        all_ordered = self.p.stdin.closed and not self.orders
        try:
            code = self.p.wait(END_S)
        except subprocess.TimeoutExpired:
            self.p.kill()
            code = self.p.wait()
        if stderr is not None:
            os.set_blocking(stderr, False)
            with contextlib.suppress(BlockingIOError):
                while new := os.read(stderr, CHUNK):
                    self.err = (self.err + new)[-ERR_KEPT:]
        self.kill()
        if not self.follow and all_ordered and code == 0:
            self.end("done")
            return
        self.flush()
        lines = self.err.decode("utf-8", "replace").strip().splitlines()
        raise core.Failed(lines[-1] if lines else f"ork: ork-read ended with exit {code}")

    def write(self, got):
        if got & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
            raise Gone
        try:
            del self.out[:os.write(1, self.out[:select.PIPE_BUF])]
        except BlockingIOError:
            pass
        except OSError:
            raise Gone from None

    def flush(self):
        while self.out:
            poll = select.poll()
            poll.register(1, select.POLLOUT)
            for _, got in poll.poll():
                self.write(got)

    def end(self, why):
        self.out += json.dumps({"k": "end", "why": why}, separators=(",", ":")).encode() + b"\n"
        self.flush()

    def fail(self, why, told=None):
        self.kill()
        self.end(why)
        raise core.Failed(f"ork: {WHY[told or why]}")

    def take(self, new):
        """Pass on the whole lines of the reader."""
        self.said += new
        *lines, rest = self.said.split(b"\n")
        self.said = bytearray(rest)
        for line in lines:
            if not self.hello:
                if not fits(line, self.check):
                    self.fail("version")
                self.hello = True
            self.out += self.skipped(line) + b"\n"

    def skipped(self, line):
        """line, or the gap of --past when it is what the reader says of a line that was left out."""
        if not self.copies or b'"gap"' not in line:
            return line
        try:
            e = json.loads(line)
            u, at = e["u"], e["at"]
            end = int(at.rsplit(":", 2)[1])
            if e["k"] == "gap" and e["why"] in ("unreadable", "too long") and end in self.copies[u].ends:
                gap = {"k": "gap", "u": u, "at": at, "why": "skipped"}
                return json.dumps(gap, separators=(",", ":")).encode()
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            pass
        return line

    def order(self, **order):
        self.orders += json.dumps(order, separators=(",", ":")).encode() + b"\n"

    def look(self, prof, states, units):
        """The orders for what is new: first the rules when a secret changed, then the units in their order."""
        hidden = snapshot.secrets(prof)
        if hidden != self.hidden:
            try:
                self.orders += rules_order(self.rules, hidden)[0]
                self.hidden = hidden
            except (OSError, ValueError):
                pass
        busy = set()
        for u in units:
            lid, seq = u["loop"], u["seq"]
            if u["id"] in self.done or seq < self.newest.get(lid, seq) and (lid, seq) not in self.since:
                continue
            self.unit(u)
            if u["ended"] is None:
                busy.add(lid)
        self.followed -= {lid for lid, now in states.items() if now in snapshot.ENDED and lid not in busy}

    def unit(self, u):
        name = f"L{u['loop']}/u{u['seq']}"
        if u["id"] not in self.told:
            self.told.add(u["id"])
            self.order(do="pass", e={"k": "unit", "u": name, "t": store.epoch(u["started"]), "is": "start",
                                     "role": u["role"], "model": u["model"]})
        if u["id"] not in self.opened:
            path = session_file(u)
            if path:
                self.open(u, name, path)
        if name in self.copies:
            self.copies[name].update()
        if u["ended"] is None:
            return
        if u["id"] in self.opened:
            self.order(do="close", u=name)
        self.tests(u, name)
        self.order(do="pass", e={"k": "unit", "u": name, "t": store.epoch(u["ended"]), "is": "end", "role": u["role"],
                                 "outcome": u["outcome"], "usd": snapshot.number(u["usd"])})
        self.done.add(u["id"])

    def open(self, u, name, path):
        at, mark = self.since.get((u["loop"], u["seq"]), (0, None))
        if name in self.skip:
            self.tmp = self.tmp or tempfile.mkdtemp(prefix="ork-live-")
            copy = Copy(path, os.path.join(self.tmp, f"{u['id']}.jsonl"), self.skip[name])
            copy.update()
            self.copies[name] = copy
            path, mark = copy.path, copy.mark(mark)
        self.order(do="open", u=name, path=path, mark=mark, cli="claude", **{"from": at})
        self.opened.add(u["id"])

    def tests(self, u, name):
        """The event test of a verify or trial step whose results per test are recorded."""
        if u["kind"] != "step" or u["role"] not in ("verify", "trial") or not u["dir"]:
            return
        try:
            visible = json.loads(store.loop_read(u["dir"], inputs.VERIFY_FILE) or "{}")["visible"]
            found = sorted(visible.items())
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return
        if not found:
            return
        skip = sum(outcome == "skipped" for _, outcome in found)
        bad = [t for t, outcome in found if outcome in ("failed", "error")]
        self.order(do="pass", e={"k": "test", "u": name, "t": store.epoch(u["ended"]), "by": "ork",
                                 "ran": len(found) - skip, "bad": len(bad), "skip": skip,
                                 "names": [snapshot.hide_text(t, self.hidden)[:NAME_MOST] for t in bad[:NAMES_MOST]]})
