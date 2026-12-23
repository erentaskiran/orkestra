#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/recheck.py.
Run: python3 -I tests/loop/test_recheck.py -v"""
import json
import os
import shlex
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.guards import proof
from orkloop.loop import places, recheck, start, store, tick
from orkloop.state import core, schema

LOCKS = """import fcntl, glob, os, sys
for path in glob.glob(os.path.join(sys.argv[1], "**", "*.lock"), recursive=True):
    with open(path) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(os.path.basename(path))
"""


class Checks(harness.Proofs, harness.SyncBase):
    """A built promise of another task, written by SQL, and the ticks that check it."""

    def tip(self):
        return harness.run("git", "--git-dir", self.origin, "rev-parse", "main")

    def built(self, pid, command, n, job="j", repo=None):
        """T<n> of the job is merged at the tip of main and has built this promise."""
        repo, tip = os.path.realpath(repo or self.repo), self.tip()
        sid = "S" if repo == os.path.realpath(self.repo) else "Q"
        self.sql("INSERT OR IGNORE INTO specs(id, repo, title, created) VALUES(?, ?, 'spec', '2026-01-01 00:00')", sid, repo)
        self.sql("INSERT INTO promises(id, spec, n, text, state) VALUES(?, ?, ?, 'p', 'active')", pid, sid, n)
        self.sql("INSERT INTO task_promises(job, n, promise, proof) VALUES(?, ?, ?, ?)", job, n, pid, command)
        self.merged(n, job)
        self.sql("UPDATE attempts SET base_sha=?, head=? WHERE id=?", tip, tip, f"{job}/T{n}.1")
        for kind in ("proof-red", "proof-green", "proof-merged"):
            self.sql("INSERT INTO checks VALUES(?, ?, ?, ?, 1, ?, '')", job, n, kind, proof.key(pid, command), tip)

    def merged(self, n, job="j"):
        """The merged event of T<n> at the tip of main."""
        self.sql("INSERT OR IGNORE INTO tasks(job, n, title, role, state, after) VALUES(?, ?, ?, 'implement', 'queued', '')", job, n, f"later {n}")
        self.sql("INSERT OR IGNORE INTO attempts(id, job, n, a, role, state) VALUES(?, ?, ?, 1, 'implement', 'merged')", f"{job}/T{n}.1", job, n)
        self.sql("INSERT INTO events VALUES('2026-01-01 00:00', ?, ?, 'merged', ?)", job, f"{job}/T{n}.1", f"pr #{n} merge {self.tip()}")

    def rechecks(self):
        return self.sql("SELECT seq, outcome, dir FROM loop_units WHERE role='recheck' ORDER BY id")

    def check(self, limit=5):
        """Ticks until no recheck unit is open; how many units were collected."""
        for done in range(limit):
            self.tick(post=False)
            open_ = [d for _, outcome, d in self.rechecks() if outcome is None]
            if not open_:
                return done
            self.until(lambda: harness.read_file(os.path.join(open_[0], "rc")).endswith("\n"), "the rc of the recheck")
        self.fail("the rechecks never end")

    def word(self, pid="S-2", sid="S"):
        lines = self.ork("spec", "show", sid).splitlines()
        return lines[next(i for i, line in enumerate(lines) if line.startswith(f"- {pid} ")) + 1].strip()

    def runs_of(self, command):
        trial = os.path.join(self.state_dir, "trial", "Rp")
        return [b for b in self.calls("bwrap") if b["command"][-1] == command and b["chdir"] == trial
                and ["--unshare-net"] in b["options"] and ["--ro-bind", trial, trial] in b["options"]]

    def assert_one_left(self):
        """One finished recheck row, and its folder alone under loops/R."""
        [(seq, outcome, _)] = self.rechecks()
        self.assertIsNotNone(outcome)
        self.assertEqual(os.listdir(os.path.join(self.state_dir, "loops", "R")), [f"u{seq}"])


class Issue432Runner(Checks):
    def test_a_loop_breaks_a_promise_of_another_task(self):
        self.ork("config-set", "loop.max_heavy", "1")
        seen = os.path.join(self.d, "locks")
        probe = " ".join(map(shlex.quote, [sys.executable, "-I", "-c", LOCKS, self.state_dir]))
        command = f"{{ {probe} >> {shlex.quote(seen)}; }} 2>/dev/null; test ! -e src/land.txt"
        self.approved()
        self.built("S-2", command, 2)
        self.scenario("distill", [{"hang": True}])
        good = self.tip()
        self.drive(5)
        self.assertEqual(self.loop_row()[:2], ("distill", "running"))
        self.assertEqual(self.runs_of(command), [])
        self.assertGreater(self.check(), 0)
        bad = self.tip()
        self.assertEqual(self.word(), f"broken: j T2, failed at {bad[:12]}, last passed at {good[:12]}")
        self.assertEqual(len(self.runs_of(command)), 3)
        self.assertTrue(os.path.exists(seen))
        self.assertEqual(harness.read_file(seen), "")
        self.assertIn("- S-2", self.ork("spec", "gaps", code=1))
        self.assertEqual(self.check(), 0)
        run = lambda *a: harness.run("git", "-C", os.path.join(self.d, "other"), *a)
        self.push_other("src/more.txt", "x\n")
        run("pull", "-q", "--rebase", "origin", "main")
        run("rm", "-q", "src/land.txt")
        self.push_other("src/more.txt", "y\n")
        self.assertEqual(self.check(), 0)
        self.merged(3)
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.word(), "built: j T2")
        self.assertEqual(len(self.runs_of(command)), 4)
        self.assert_one_left()
        self.push_other("src/land.txt", "x\n")
        self.merged(4)
        self.assertEqual(self.check(), 1)
        self.assertTrue(self.word().startswith("broken: "))
        self.sql("INSERT INTO tasks(job, n, title, role, state, after) VALUES('j', 5, 't', 'implement', 'queued', '')")
        self.sql("INSERT INTO task_promises(job, n, promise, proof) VALUES('j', 5, 'S-2', 'false')")
        self.assertEqual(self.word(), "queued: j T5")


class Issue432Units(Checks):
    def setUp(self):
        super().setUp()
        self.ork("config-set", "loop.max_heavy", "1")

    def test_order_and_place(self):
        self.built("S-2", "true", 2)
        self.push_other("src/a.txt", "x\n")
        self.merged(3)
        refused = lambda: self.assertEqual((self.tick(post=False), self.rechecks())[1], [])
        self.ork("loop", "drain")
        refused()
        self.ork("loop", "drain", "--off")
        self.ork("config-set", "admission.min_disk_gb", "99999999")
        refused()
        self.ork("config-set", "admission.min_disk_gb", "0")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started) VALUES(9, 1, 'step', 'verify', 'x', ?, ?)",
                 os.path.join(self.state_dir, "x"), harness.iso(1_000_000))
        refused()
        self.sql("DELETE FROM loop_units")
        self.ork("config-set", "loop.step_timeout_min", "1")
        self.sql("UPDATE jobs SET loop_config=?", json.dumps({"loop.unit_memory_max": "7G"}))
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.word(), "built: j T2")
        calls = [str(c) for c in self.calls("systemd_run")]
        self.assertEqual(len(calls), 2)
        for call, limit in zip(calls, (3660, 660)):
            self.assertIn(f"RuntimeMaxSec={limit}'", call)
            self.assertIn("MemoryMax=7G", call)

    def test_a_loop_goes_first(self):
        self.started()
        self.built("S-2", "true", 2)
        self.push_other("src/a.txt", "x\n")
        self.merged(3)
        self.sql("UPDATE loops SET phase='verify' WHERE id=1")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, outcome) VALUES(1, 2, 'step', 'verify', 'verify', 'x',"
                 " ?, ?, 'lost')", self.udir(1, 2), harness.iso(1_000_000))
        self.sql("UPDATE loops SET seq=2 WHERE id=1")
        self.tick(post=False)
        self.assertEqual(self.sql("SELECT role FROM loop_units WHERE outcome IS NULL"), [("verify",)])
        self.sql("UPDATE loop_units SET outcome='lost'")
        self.sql("UPDATE loops SET state='running', heavy_since=NULL, park_reason=NULL")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started) VALUES(NULL, 1, 'step', 'recheck', 'ork-R-u1', ?, ?)",
                 os.path.join(self.state_dir, "loops", "R", "u1"), harness.iso(1_000_000))
        self.tick(post=False)
        self.assertEqual(self.sql("SELECT role FROM loop_units WHERE outcome IS NULL"), [("recheck",)])
        self.assertEqual(self.events("heavy-wait"), ["verify: waits for R u1 recheck"])

    def test_an_open_unit_is_counted(self):
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started) VALUES(NULL, 1, 'step', 'recheck', 'ork-R-u1', ?, ?)",
                 os.path.join(self.state_dir, "loops", "R", "u1"), harness.iso(1_000_000))
        trial = os.path.join(self.state_dir, "trial", "Rp")
        os.makedirs(trial)
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(core, "STATE", self.state_dir):
            c = schema.db()
            self.addCleanup(c.close)
            prof = store.loop_profile(c)
            self.assertEqual(places.holder(c, prof), "R u1 recheck")
            self.assertEqual([u["started_s_ago"] for u in start.recent_units(c, prof)], [0])
            self.assertEqual(tick.trial_leftovers(c), [])
            c.execute("UPDATE loop_units SET outcome='ok'")
            self.assertEqual(tick.trial_leftovers(c), ["Rp"])
            self.assertIsNone(places.holder(c, prof))
            c.commit()

    def lose(self):
        """One tick starts a unit that never runs; a later one, which may start nothing, finds it lost."""
        spawn = self.env.get("ORK_SYSTEMD_RUN")
        self.env["ORK_SYSTEMD_RUN"] = "true"
        self.tick(post=False)
        self.advance(1000)
        self.env["ORK_SYSTEMD_RUN"] = spawn
        self.sql("UPDATE config SET value='99999999' WHERE key='admission.min_disk_gb'")
        self.tick(post=False)
        self.sql("UPDATE config SET value='0' WHERE key='admission.min_disk_gb'")

    def test_a_broken_promise_stays_broken(self):
        command = "test ! -e src/bad.txt"
        self.built("S-2", command, 2)
        self.push_other("src/bad.txt", "x\n")
        self.assertEqual((self.check(), self.rechecks()), (0, []))
        self.merged(3)
        self.assertEqual(self.check(), 1)
        broken = self.word()
        self.assertTrue(broken.startswith("broken: "))
        self.merged(4)
        self.assertEqual(self.check(), 1)
        self.assertEqual((self.word(), len(self.runs_of(command))), (broken, 3))
        self.merged(5)
        self.lose()
        self.lose()
        self.assertEqual((self.word(), self.check(), len(self.runs_of(command))), (broken, 0, 3))

    def test_a_lost_unit(self):
        self.built("S-2", "true", 2)
        self.built("S-3", "true", 3)
        self.push_other("src/a.txt", "x\n")
        self.merged(4)
        for want in ("not checked", "cannot be checked"):
            self.lose()
            self.assertIn(want, self.word("S-2"))
            self.assertIn("not checked", self.word("S-3"))
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.word("S-3"), "built: j T3")
        self.assertIn("its unit gave no result", self.word("S-2"))
        self.assert_one_left()

    def test_an_origin_without_an_answer(self):
        self.built("S-2", "true", 2)
        repo = os.path.join(self.d, "second")
        origin = repo + ".git"
        harness.run("git", "clone", "-q", "--bare", self.origin, origin)
        harness.run("git", "clone", "-q", origin, repo)
        self.ork("plan-new", "Second", "--id", "k")
        self.ork("plan-set", "k", "--repo", repo, "--landing", "pr")
        self.built("Q-3", "true", 3, "k", repo)
        self.sql("UPDATE jobs SET repo=? WHERE id='j'", os.path.realpath(self.repo))
        self.push_other("src/a.txt", "x\n")
        self.merged(4)
        self.merged(5, "k")
        away = self.origin + ".away"
        os.rename(self.origin, away)
        self.assertEqual(self.check(), 2)
        os.rename(away, self.origin)
        self.assertIn("not checked since", self.word())
        self.assertEqual(self.word("Q-3", "Q"), "built: k T3")
        self.assertEqual(self.check(), 0)
        self.advance(601)
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.word(), "built: j T2")


class Issue432Notice(Checks):
    def notices(self):
        return self.sql("SELECT COUNT(*) FROM outbox WHERE kind='notify'")[0][0]

    def test_one_notification(self):
        log = os.path.join(self.d, "notify.log")
        self.ork("config-set", "notify.cmd", f'echo "$ORK_NOTIFY_REASON" >> {shlex.quote(log)}')
        good = self.tip()
        for n in (2, 3):
            self.built(f"S-{n}", f"test {n} -gt 0 -a ! -e src/bad.txt", n)
        self.push_other("src/out.txt", "x\n")
        self.push_other("src/bad.txt", "x\n")
        self.merged(4)
        bad = self.tip()
        self.assertEqual(self.check(), 2)
        self.posts()
        self.assertEqual(harness.read_file(log), f"promise-broken: S-2 last passed at {good[:12]}, broken at {bad[:12]}, merged between: "
                                                 "j T4 later 4; other src/out.txt; see ork spec gaps\n")
        for pid in ("S-2", "S-3"):
            self.assertTrue(self.word(pid).startswith("broken: "))
        self.push_other("src/next.txt", "x\n")
        self.merged(5)
        self.assertEqual(self.check(), 2)
        self.posts()
        self.assertEqual(len(harness.read_file(log).splitlines()), 1)
        other = os.path.join(self.d, "other")
        harness.run("git", "-C", other, "rm", "-q", "src/bad.txt")
        self.push_other("src/next.txt", "y\n")
        self.merged(6)
        self.assertEqual(self.check(), 2)
        self.assertEqual((self.word(), self.notices()), ("built: j T2", 1))

    def test_unclear_begins(self):
        for n in (2, 3):
            self.built(f"S-{n}", f"test {n} -gt 0", n)
        for k, (setup, want) in enumerate((("false", 1), ("false", 1), ("true", 1), ("false", 2)), 4):
            self.sql("UPDATE jobs SET setup=?", setup)
            self.push_other(f"src/n{k}.txt", "x\n")
            self.merged(k)
            self.assertEqual(self.check(), 2)
            self.assertEqual(self.notices(), want, k)

    def test_by_hand(self):
        self.built("S-2", "test ! -e src/bad.txt", 2)
        self.push_other("src/bad.txt", "x\n")
        self.merged(3)
        self.ork("spec", "recheck", os.path.realpath(self.repo), code=1)
        self.assertTrue(self.word().startswith("broken: "))
        self.assertEqual(self.notices(), 0)

    def test_the_rows(self):
        def tell(change, repo, sha, merge, pid="S-2"):
            result = {"row": {"sha": sha, "merge": merge, "why": "no network"}, "range": "the range"}
            recheck.tell(c, {"repo": repo, "promise": pid}, result, change)

        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(core, "STATE", self.state_dir):
            c = schema.db()
            self.addCleanup(c.close)
            sha = "a" * 40
            tell("promise-unclear", "/r", sha, 7)
            tell("promise-unclear", "/r", "", 7, "S-3")
            tell("promise-broken", "/r", sha, 7)
            tell("promise-broken", "/r", sha, 8, "S-3")
            c.execute("UPDATE outbox SET state='done'")
            tell("promise-broken", "/r", sha, 9, "S-3")
            tell("promise-unclear", "/r", "b" * 40, 7, "S-3")
            tell("promise-unclear", "/q", "", 7)
            tell("promise-broken", "/q", sha, 7)
            for change in ("", None, "promise-restored"):
                tell(change, "/s", sha, 7)
            rows = c.execute("SELECT loop, payload FROM outbox WHERE kind='notify' ORDER BY id").fetchall()
            c.commit()
        self.assertEqual([r["loop"] for r in rows], [None] * 4)
        self.assertEqual([json.loads(r["payload"]) for r in rows], [
            {"reason": f"promise-unclear: S-2 cannot be checked at {sha[:12]}: no network", "recheck": ["/r", 7]},
            {"reason": "promise-broken: S-2 the range; see ork spec gaps", "recheck": ["/r", sha]},
            {"reason": "promise-unclear: S-2 cannot be checked: no network", "recheck": ["/q", 7]},
            {"reason": "promise-broken: S-2 the range; see ork spec gaps", "recheck": ["/q", sha]}])


if __name__ == "__main__":
    unittest.main()
