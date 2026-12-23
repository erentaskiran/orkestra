#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/tick.py: while there is no agent token no loop parks, and loops go on once it is back.
Run: python3 -I tests/loop/test_tick_token.py -v"""
import contextlib
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.claims import claimflow
from orkloop.loop import provider, store
from orkloop.round import collect, launch
from orkloop.sandbox import isolation
from orkloop.state import core, schema
from orkloop.step import after, commit, pullrequest, steps


NOON = 12 * 86400 + 12 * 3600
KEY = "loop.auth_token_file"
UNREAD = "loop.auth_token_file is empty or cannot be read"
WAIT = {"event": "provider-limit", "detail": UNREAD}
OLD_TOKEN = "sk-ant-" + "oat01-" + "a1B2" * 8
READ_TOKEN = """import sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.round import launch
from orkloop.state import core
try:
    print(launch.loop_auth_token({"loop.auth_token_file": sys.argv[2]}))
except core.Refused:
    print("refused")
"""


class TokenGone(harness.Steps):
    def write_token(self, data, path=None):
        with open(path or self.token, "wb") as f:
            f.write(data)

    def at(self, t):
        """Move the clock to t, with a runner that made ticks all the time, and tick."""
        self.set_clock(t)
        with open(os.path.join(self.state_dir, "loops", "runner-tick"), "w") as f:
            f.write(str(int(t) - 1))
        self.tick(post=False)

    def head(self):
        return harness.run("git", "-C", self.wt, "rev-parse", "HEAD")

    def rounds_of(self, role):
        return [u for u in self.units() if u[1:3] == ("round", role)]

    def recorded(self):
        return self.sql("SELECT (SELECT COUNT(*) FROM loop_commits), (SELECT COUNT(*) FROM dispatches)")[0]

    def assert_waits(self, seq, role="commit"):
        self.assertEqual(self.loop_row()[1:3], ("waiting:provider", None), seq)
        self.assertEqual(self.sql("SELECT role, outcome, error FROM loop_units ORDER BY seq DESC LIMIT 1"),
                         [(role, "provider-limit", UNREAD)], seq)
        self.assertEqual(self.sql("SELECT MAX(seq) FROM loop_units"), [(seq,)])


class CommitWaits(TokenGone):
    def green(self, text, spoil):
        """A green round u2 that writes text; spoil() runs after it ended and before its commit step u3 starts."""
        _, self.wt, self.base = self.started()[:3]
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.scenario("green", [{"write": {"src/x.py": text}, "out": harness.result(harness.STEPS_GREEN)}])
        self.at(NOON)
        self.wait_rc(1, 2)
        spoil()
        self.tick(post=False)
        self.collected(3)

    def collected(self, seq):
        self.wait_rc(1, seq)
        self.tick(post=False)
        self.assert_waits(seq)
        self.assertEqual((self.head(), self.recorded()), (self.base, (0, 0)))

    def assert_committed(self, seq):
        self.step(1, seq)
        [(sha, role)] = self.sql("SELECT sha, role FROM loop_commits")
        self.assertEqual((role, self.head()), ("green", sha))
        self.assertNotEqual(sha, self.base)
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(self.rounds_of("green"), [(2, "round", "green", "ok")])
        self.assertEqual([c["role"] for c in self.calls("claude")], ["green"])

    def test_the_file_is_gone_for_twelve_hours(self):
        away = self.token + ".away"
        self.green("x = 1\n", lambda: os.rename(self.token, away))
        now, seq, rounds = NOON, 3, self.loop_row()[3]
        for delay in (60, 120, 240, 480, 960, 1920) + (3600,) * 11:
            if delay < 3600 or seq < 11:
                self.at(now + delay - 1)
                self.assert_waits(seq)
            now, seq = now + delay, seq + 1
            self.at(now)
            self.assertEqual(self.units()[-1], (seq, "step", "commit", None))
            self.collected(seq)
            self.assertEqual(self.loop_row()[3], rounds)
        self.assertGreater(now - NOON, 12 * 3600)
        told = [json.loads(p)["text"] for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]
        self.assertEqual(len(told), 1, told)
        self.assertRegex(told[0], f"^L1 provider wait over 2 h .*: {UNREAD}$")
        os.rename(away, self.token)
        self.at(now + 3600)
        self.assert_committed(seq + 1)

    def test_an_empty_file_and_the_token_in_the_diff(self):
        self.green("T = 'tok-123'\n", lambda: self.write_token(b""))
        self.write_token(b"tok-123\n")
        self.at(NOON + 60)
        self.step(1, 4)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "secret-in-diff"))
        self.assertEqual((self.head(), self.recorded()), (self.base, (0, 0)))
        self.assertEqual(len(self.rounds_of("green")), 1)

    def test_the_key_is_unset_and_then_names_another_file(self):
        self.green("x = 1\n", lambda: self.ork("config-set", KEY, "unset"))
        other = self.token + "-new"
        self.write_token(b"tok-456\n", other)
        os.remove(self.token)
        self.ork("config-set", KEY, other)
        self.at(NOON + 60)
        self.assert_committed(4)

    @contextlib.contextmanager
    def by_hand(self, role, files, **result):
        """A loop whose round u1 of role ended ok and wrote files; its commit step is due. No tick is made. Gives the
        database connection of this process."""
        self.preflight()
        self.start(1, role)
        self.ork("attempt-new", "j", "1")
        [(aid, self.wt, self.base)] = self.sql("SELECT id, wt, base_sha FROM attempts")
        d = self.udir(1, 1)
        os.makedirs(d)
        with open(os.path.join(d, "githash"), "w") as f:
            f.write(isolation.git_config_hash(os.path.join(self.repo, ".git")) + "\n")
        with open(os.path.join(d, "out.json"), "w") as f:
            json.dump(harness.result(dict(harness.STEPS_GREEN, **result)), f)
        self.sql("UPDATE loops SET attempt=?, seq=1 WHERE id=1", aid)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, ended, outcome)"
                 " VALUES(1, 1, 'round', ?, ?, ?, ?, ?, 'ok')", role, role, d, *[harness.iso(NOON)] * 2)
        for name, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(self.wt, name)), exist_ok=True)
            with open(os.path.join(self.wt, name), "w") as f:
                f.write(text)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.state_dir):
            c = schema.db()
            try:
                yield c
            finally:
                c.close()

    def loop(self, c):
        return c.execute("SELECT * FROM loops WHERE id=1").fetchone()

    def ctx(self, c, u=None):
        loop = store.loop_pin(c, self.loop(c))
        return {"loop": loop, "unit": u or {"loop": 1, "seq": 2}, "cfg": store.loop_cfg(c, loop), "wt": self.wt,
                "common": steps.loop_common(c, loop)}

    def due(self, c):
        """Run the step that is due now, a commit step, and collect it as the runner does; the state of the loop."""
        c.execute("UPDATE loops SET state='running' WHERE id=1")
        kind, retry = steps.step_due(c, self.loop(c))
        self.assertEqual(kind, "commit")
        seq = self.loop(c)["seq"] + 1
        d = self.udir(1, seq)
        os.makedirs(d)
        c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, retry_of)"
                  " VALUES(1, ?, 'step', 'commit', ?, ?, ?, ?)",
                  (seq, self.loop(c)["phase"], d, harness.iso(NOON), retry and retry["id"]))
        c.execute("UPDATE loops SET seq=? WHERE id=1", (seq,))
        c.commit()
        u = c.execute("SELECT * FROM loop_units WHERE seq=?", (seq,)).fetchone()
        rc, name, text = 0, "out.json", ""
        try:
            text = json.dumps(commit.step_commit(c, self.ctx(c, u)))
        except core.Failed as e:
            rc, name, text = 1, "err.log", str(e)
        for path, data in ((name, text), ("rc", f"{rc}\n")):
            with open(os.path.join(d, path), "w") as f:
                f.write(data)
        after.step_collect_unit(c, 1, u, {})
        c.commit()
        return self.loop(c)["state"], self.loop(c)["park_reason"]

    def tree(self):
        git = lambda *a: harness.run("git", "-C", self.wt, *a)
        return (git("rev-parse", "HEAD"), git("diff", "--cached", "--name-only"), git("status", "--porcelain", "-uall"),
                harness.read_file(os.path.join(self.wt, "src", "x.py")), self.recorded())

    def spoilers(self):
        """name -> (the value of the key, None to remove it; the token file: its bytes or what makes it)."""
        outside = os.path.join(self.d, "outside")
        self.write_token(b"tok-123\n", outside)
        good, bad = b"tok-123\n", b"tok-123\n\xff\xfe\x80\n"
        out = {"no key": (None, good), "unset": ("unset", good), "empty key": ("", good), "outside": (outside, good),
               "gone": (self.token, lambda: None), "a directory": (self.token, lambda: os.mkdir(self.token)),
               "no text": (self.token, bad),
               "empty": (self.token, b""), "white space": (self.token, b" \t \n"),
               "an empty first line": (self.token, b"\ntok-123\n"), "a blank first line": (self.token, b"  \ntok-123\n")}
        if os.geteuid():
            out["not readable"] = self.token, lambda: os.close(os.open(self.token, os.O_CREAT, 0))
        return out

    def spoil(self, key, data):
        if os.path.isdir(self.token):
            os.rmdir(self.token)
        elif os.path.lexists(self.token):
            os.remove(self.token)
        if callable(data):
            data()
        else:
            self.write_token(data)
        self.sql("DELETE FROM config WHERE key=?", KEY)
        if key is not None:
            self.sql("INSERT INTO config VALUES(?,?,'t')", KEY, key)

    def test_what_counts_as_no_token(self):
        with self.by_hand("green", {"src/x.py": "T = 'tok-123'\n"}) as c:
            before = self.tree()
            self.assertEqual((before[0], before[2]), (self.base, "?? src/x.py"))
            for name, args in self.spoilers().items():
                with self.subTest(name):
                    self.spoil(*args)
                    self.assertEqual(commit.step_commit(c, self.ctx(c)), WAIT)
                    self.assertEqual(self.tree(), before)
                    self.assert_round_waits(c)
                    self.assertNotIn(self.home, pullrequest._redacted(self.ctx(c)["cfg"], f"see {self.home}/x"))
                    redact = claimflow.redactor(c, self.loop(c), self.ctx(c)["cfg"])
                    self.assertNotIn(self.home, redact(f"see {self.home}/x"))
            self.assertEqual(self.calls("bwrap"), [])

    def assert_round_waits(self, c):
        """The start script of a round gives no agent CLI a start; a file with an empty first line reaches the second part of
        the script, which runs inside the sandbox."""
        cfg = self.ctx(c)["cfg"]
        argv = launch.loop_round_command([self.bin("claude")], c=c, loop=self.loop(c), cfg=cfg, role="contract", wt=self.wt,
                                         tmp=self.d, C=self.d, env={"PATH": self.env["PATH"]})
        end = argv.index("--")
        r = subprocess.run(argv[:5] + argv[end + 1:], env=self.env, capture_output=True, text=True)
        self.assertEqual(collect.classify_round(r.stdout, r.stderr, r.returncode), ("provider-limit", None, UNREAD))
        self.assertEqual(self.calls("claude"), [])

    def test_a_pipe_does_not_block_the_reader(self):
        os.remove(self.token)
        os.mkfifo(self.token)
        p = subprocess.run([sys.executable, "-I", "-c", READ_TOKEN, harness.SCRIPTS, self.token], env=self.env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual((p.returncode, p.stdout), (0, "refused\n"), p.stderr)

    def test_only_the_first_line_is_the_token(self):
        with self.by_hand("green", {"src/x.py": "T = 'tok-123'\n"}) as c:
            self.write_token(b"  tok-123 \nthe token of the test\n")
            self.assertEqual(commit.step_commit(c, self.ctx(c))["event"], "secret-in-diff")
            self.assertEqual((self.head(), self.recorded()), (self.base, (0, 0)))
            with open(os.path.join(self.wt, "src", "x.py"), "w") as f:
                f.write("T = 'the token of the test'\n")
            self.assertEqual(self.due(c), ("running", None))
            self.assertEqual(self.recorded(), (1, 1))

    def test_the_old_token_in_the_diff_and_a_new_one_in_the_file(self):
        with self.by_hand("green", {"src/x.py": f"T = '{OLD_TOKEN}'\n"}) as c:
            self.write_token(b"")
            self.assertEqual(self.due(c), ("waiting:provider", None))
            self.write_token(b"tok-456\n")
            self.assertEqual(self.due(c), ("parked", "secret-in-diff"))
            self.assertEqual((self.head(), self.recorded()), (self.base, (0, 0)))

    def test_after_a_red_round(self):
        test = dict(harness.TESTS[0])
        with self.by_hand("red", {"tests/test_k1.py": harness.VISIBLE}, tests=[test], run_cmd="true {paths}") as c:
            self.write_token(b"")
            before = self.tree()
            self.assertEqual(self.due(c), ("waiting:provider", None))
            self.assertEqual(self.tree(), before)
            self.assertEqual(before[1:3], ("", "?? tests/test_k1.py"))
            self.write_token(b"tok-123\n")
            self.assertEqual(self.due(c), ("running", None))
            self.assertEqual(self.sql("SELECT sha, role FROM loop_commits"), [(self.head(), "red")])
            self.assertNotEqual(self.head(), self.base)
            self.assertEqual(len(self.rounds_of("red")), 1)

    def test_another_failure_parks_after_one_retry(self):
        with self.by_hand("green", {"src/x.py": "x = 1\n"}) as c:
            lock = os.path.join(harness.run("git", "-C", self.wt, "rev-parse", "--absolute-git-dir"), "index.lock")
            open(lock, "w").close()
            self.assertEqual(self.due(c), ("running", None))
            self.assertEqual(self.due(c), ("parked", "failed-twice"))
            self.assertEqual((self.head(), self.recorded()), (self.base, (0, 0)))

    def test_a_commit_without_its_row_is_recorded_after_the_wait(self):
        with self.by_hand("green", {"src/x.py": "x = 1\n"}) as c:
            self.assertEqual(self.due(c), ("running", None))
            sha = self.head()
            self.assertNotEqual(sha, self.base)
            self.sql("DELETE FROM loop_commits")
            self.sql("DELETE FROM dispatches")
            self.sql("UPDATE loop_units SET outcome='lost' WHERE seq=2")
            self.sql("UPDATE loops SET phase='green' WHERE id=1")
            self.write_token(b"")
            self.assertEqual(self.due(c), ("waiting:provider", None))
            self.assertEqual((self.head(), self.recorded()), (sha, (0, 0)))
            self.write_token(b"tok-123\n")
            self.assertEqual(self.due(c), ("running", None))
            self.assertEqual(self.sql("SELECT sha FROM loop_commits"), [(sha,)])
            self.assertEqual(self.head(), sha)

    def test_the_wait_ends_with_the_commit_and_not_with_a_lost_step(self):
        with self.by_hand("green", {"src/x.py": "x = 1\n"}) as c:
            for seq, outcome in ((2, "provider-limit"), (3, "lost"), (4, "failed"), (5, "provider-limit")):
                self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, ended, outcome, error)"
                         " VALUES(1, ?, 'step', 'commit', 'green', '', ?, ?, ?, ?)", seq, harness.iso(NOON + seq),
                         harness.iso(NOON + seq), outcome, UNREAD)
            self.assertEqual([r[0] for r in provider.streak(c, 1)[0]], [NOON + 2, NOON + 5])
            for seq, kind, role, outcome in ((6, "step", "commit", "ok"), (7, "round", "review", "provider-limit")):
                self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, ended, outcome, error)"
                         " VALUES(1, ?, ?, ?, 'review', '', ?, ?, ?, 'api_error_status 503')", seq, kind, role,
                         harness.iso(NOON + seq), harness.iso(NOON + seq), outcome)
            self.assertEqual(provider.streak(c, 1)[0], [(NOON + 7, NOON + 7, "api_error_status 503", "")])


class NewLoopWaits(TokenGone):
    def test_a_new_loop_without_a_usable_key(self):
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.ork("config-set", KEY, "unset")
        self.started()
        outside = os.path.join(self.d, "outside")
        self.write_token(b"tok-123\n", outside)
        now, rounds = NOON, self.loop_row()[3]
        for seq, (key, delay) in enumerate((("unset", 0), (outside, 60), ("", 120)), 1):
            self.ork("config-set", KEY, key)
            now += delay
            self.at(now)
            self.wait_rc(1, 2 * seq)
            self.tick(post=False)
            self.wait_rc(1, 2 * seq + 1)
            self.tick(post=False)
            self.assertEqual(self.loop_row()[:4], ("contract", "waiting:provider", None, rounds), key)
            self.assertEqual(self.sql("SELECT role, outcome, error FROM loop_units WHERE seq=?", 2 * seq),
                             [("contract", "provider-limit", UNREAD)], key)
            self.assertEqual(self.calls("claude"), [], key)
        self.ork("config-set", KEY, self.token)
        self.at(now + 240)
        self.round(1, 8)
        self.step(1, 9)
        self.assertEqual([c["role"] for c in self.calls("claude")][:1], ["contract"])
        self.assertEqual(self.units()[7], (8, "round", "contract", "ok"))
        self.assertEqual(self.loop_row()[:2], ("green", "running"))


if __name__ == "__main__":
    unittest.main()
