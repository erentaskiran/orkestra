#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/post.py.
Run: python3 -I tests/loop/test_post.py -v"""
import glob
import hashlib
import json
import os
import shlex
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.loop import post as post_mod
from orkloop.round import dossier


class Issue75LandAndMemoryNotify(harness.Land):
    def payloads(self):
        return [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]

    def test_landed_and_memory_proposed_rows(self):
        self.approved()
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.posts()
        landed, memory = self.payloads()
        self.assertEqual(set(landed), {"loop", "reason", "text"})
        self.assertEqual((landed["loop"], landed["reason"], landed["text"]),
                         (1, "landed", "L1 j T1 landed: PR #1 merged"))
        self.assertEqual(set(memory), {"loop", "reason", "text"})
        [(project,)] = self.sql("SELECT DISTINCT project FROM memory_entries")
        self.assertEqual((memory["loop"], memory["reason"], memory["text"]),
                         (1, "memory-proposed", f"L1 j T1: 2 memory entries proposed for {project} (ork memory list)"))
        self.assertEqual(self.sql("SELECT loop FROM outbox WHERE kind='notify'"), [(1,), (1,)])

    def test_auto_accepted_entries_send_no_memory_row(self):
        self.ork("config-set", "memory.auto_accept", "on")
        self.approved()
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": ["pin the venv"],
                                                  "reviewer_patterns": []})}])
        self.drive()
        self.assertEqual(self.sql("SELECT state FROM memory_entries"), [("accepted",)])
        self.assertEqual(self.notifies(), ["landed"])

    def test_killed_land_rerun_writes_one_landed_row(self):
        self.gh(hang_after_merge=True)
        self.approved()
        self.scenario("distill", [{"hang": True}])
        self.drive(4)
        self.until(lambda: self.prs().get("1", {}).get("state") == "MERGED", "the fake forge merged")
        self.active("ork-L1-u4")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u4"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u4", {}).get("ActiveState") != "active",
                   "step scope ended")
        self.gh(hang_after_merge=False)
        self.advance(20)
        self.drive(6)
        self.assertEqual(self.verdicts(), ["merged"])
        self.assertEqual(self.notifies(), ["landed"])


class Issue303ArchivePerLoop(harness.Land):
    def setUp(self):
        super().setUp()
        self.tasks = os.path.join(self.mem, "tasks", "j T1 t.md")
        self.first = os.path.join(self.mem, "archive", "j T1 L1 t.md")
        self.second = os.path.join(self.mem, "archive", "j T1 L2 t.md")
        self.legacy = os.path.join(self.mem, "archive", "j T1 t.md")

    def done(self, posts=True):
        self.approved()
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))
        if posts:
            self.posts()

    def distilled(self):
        return [tuple(r) for r in self.sql("SELECT ref, detail FROM events WHERE kind='distilled' ORDER BY rowid")]

    def edited(self):
        return glob.glob(os.path.join(self.mem, "*", "*.edited-*.md"))

    def test_first_loop_archive_name_has_the_loop_id(self):
        self.done()
        self.assertIn("# j T1 t", harness.read_file(self.first))
        self.assertFalse(os.path.exists(self.tasks))
        self.assertFalse(os.path.exists(self.legacy))
        self.assertEqual(self.distilled(), [("L1", f"dossier archived to {self.first}")])
        self.assertEqual(self.show()["dossier_path"], self.first)

    def test_second_loop_on_the_same_task_keeps_both_archives(self):
        self.done()
        self.sql("INSERT INTO loops(id, job, n, phase, state, seq, blocked_rounds, total_rounds, usd, tokens, depth,"
                 " config, open_blockers, judged_at_max, created, updated)"
                 " SELECT 2, job, n, 'land', 'cancelled', 0, 0, 0, 0, 0, 0, config, '[]', 0, created, updated"
                 " FROM loops WHERE id=1")
        self.ork("loop", "say", "L2", "second run note")
        self.posts()
        self.assertIn("second run note", harness.read_file(self.tasks))
        self.ork("loop", "say", "L1", "late note while L2 runs")
        self.posts()
        self.assertIn("second run note", harness.read_file(self.tasks))
        self.assertIn("late note while L2 runs", harness.read_file(self.first))
        self.assertNotIn("second run", harness.read_file(self.first))
        self.sql("UPDATE loops SET phase='done', state='done' WHERE id=2")
        self.ork("loop", "say", "L2", "second run done")
        self.posts()
        self.assertFalse(os.path.exists(self.tasks))
        self.assertNotIn("second run", harness.read_file(self.first))
        text = harness.read_file(self.second)
        self.assertIn("second run note", text)
        self.assertIn("second run done", text)
        self.assertTrue(text.splitlines()[1].startswith("State: done/done"))
        self.assertEqual(self.distilled(), [("L1", f"dossier archived to {self.first}"),
                                            ("L2", f"dossier archived to {self.second}")])
        self.assertEqual(self.show(1)["dossier_path"], self.first)
        self.assertEqual(self.show(2)["dossier_path"], self.second)
        self.ork("loop", "say", "L1", "late note for L1")
        self.posts()
        self.assertIn("late note for L1", harness.read_file(self.first))
        self.assertNotIn("late note for L1", harness.read_file(self.second))
        self.assertEqual(len(self.distilled()), 2)
        self.assertEqual(self.edited(), [])

    def test_distilled_dedupe_is_per_loop(self):
        self.done(posts=False)
        self.sql("INSERT INTO events VALUES('2026-01-01T00:00:00Z', 'j', 'L9', 'distilled', ?)",
                 f"dossier archived to {self.first}")
        self.posts()
        self.assertIn("# j T1 t", harness.read_file(self.first))
        expected = [("L9", f"dossier archived to {self.first}"), ("L1", f"dossier archived to {self.first}")]
        self.assertEqual(self.distilled(), expected)
        self.ork("loop", "say", "L1", "late note")
        self.posts()
        self.assertEqual(self.distilled(), expected)

    def test_older_archive_path_from_the_distilled_event_is_kept(self):
        self.done()
        os.replace(self.first, self.legacy)
        self.sql("UPDATE events SET detail=? WHERE kind='distilled'", f"dossier archived to {self.legacy}")
        self.sql("UPDATE renders SET path=? WHERE path=?", self.legacy, self.first)
        self.assertEqual(self.show()["dossier_path"], self.legacy)
        self.ork("loop", "say", "L1", "late note")
        self.posts()
        self.assertIn("late note", harness.read_file(self.legacy))
        self.assertFalse(os.path.exists(self.first))
        self.assertEqual(len(self.distilled()), 1)
        self.assertEqual(self.edited(), [])


SECTIONS = ["Request", "Contract", "Decisions", "Rounds", "Ruled out", "Open questions", "Claims", "Follow-ups"]
SYNC = """d="$1"
echo start >> "$d/sync.log"
mkdir "$d/sync.running" 2>/dev/null || echo overlap >> "$d/sync.log"
while [ -e "$d/sync.hold" ]; do sleep 0.02; done
rmdir "$d/sync.running"
echo end >> "$d/sync.log"
exit "$(cat "$d/sync.rc" 2>/dev/null || echo 0)"
"""
NOTIFY = """printf '%s\\n' "$ORK_NOTIFY_REASON" >> "$1/notify.log"
exit "$(cat "$1/notify.rc" 2>/dev/null || echo 0)"
"""
HOOK = ("python3 -c 'import json, os, subprocess; s = json.load(open(os.environ[\"CLAUDE_CONFIG_DIR\"] + "
        "\"/settings.json\")); subprocess.run(s[\"hooks\"][\"PreCompact\"][0][\"hooks\"][0][\"command\"], "
        "shell=True, check=True)'")


class Post(harness.Rounds):
    def setUp(self):
        super().setUp()
        self.mem = os.path.join(self.memory_root(), "repo", "ork")
        for name, body in (("sync.sh", SYNC), ("notify.sh", NOTIFY)):
            with open(os.path.join(self.d, name), "w") as f:
                f.write(body)
        self.sync_cmd = f"sh {shlex.quote(os.path.join(self.d, 'sync.sh'))} {shlex.quote(self.d)}"
        self.notify_cmd = f"sh {shlex.quote(os.path.join(self.d, 'notify.sh'))} {shlex.quote(self.d)}"

    def paused(self):
        """L1 in contract, paused: no round starts, so only post steps run."""
        self.start()
        self.ork("loop", "pause", "L1")

    def dossier(self):
        return os.path.join(self.mem, "tasks", "j T1 t.md")

    def flag(self, name, value):
        with open(os.path.join(self.d, name), "w") as f:
            f.write(value)

    def lines(self, name):
        return harness.read_file(os.path.join(self.d, name)).splitlines()

    def open_posts(self):
        return [r[0] for r in self.sql("SELECT seq FROM loop_units WHERE loop IS NULL AND outcome IS NULL")]

    def posts(self):
        """Tick, then wait for and collect every post step that starts, until none is open."""
        self.tick()
        while self.open_posts():
            self.wait_rc(0, self.open_posts()[0])
            self.tick()

    def outbox(self):
        return self.sql("SELECT id, kind, loop, state, attempts, next_at FROM outbox ORDER BY id")

    def events(self, kind):
        return [r[0] for r in self.sql("SELECT detail FROM events WHERE kind=? ORDER BY rowid", kind)]

    def ts(self, t):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Dossier(Post):
    def test_say_renders_and_post_is_exempt_from_parallel(self):
        self.ork("config-set", "loop.parallel", "1")
        self.start()
        self.scenario("contract", [{"hang": True}])
        self.tick()
        self.assertEqual(self.ork("loop", "say", "L1", "use the v2 API").strip(), "L1 note 1")
        self.tick()
        post = self.until(lambda: {c["unit"]: c for c in self.calls("systemd_run")}.get("ork-L0-u1"), "the post launch")
        self.assertEqual(post["slice"], "orksteps.slice")
        self.assertEqual(post["command"][-6:], ["loop", "step", "L0", "post", "--unit", "1"])
        self.wait_rc(0, 1)
        self.tick()
        text = harness.read_file(self.dossier())
        lines = text.split("\n")
        self.assertTrue(lines[0].startswith("# j T1 t  (L1, generated by ork"), lines[0])
        self.assertTrue(lines[1].startswith("State: contract/running"), lines[1])
        self.assertEqual([ln for ln in lines if ln.startswith("## ")], [f"## {s}" for s in SECTIONS])
        self.assertIn("## Decisions\n\n> [orkestra]\n> use the v2 API\n> (entry 1)\n", text)
        self.assertEqual(self.sql("SELECT section, author, external FROM dossier"), [("Decisions", "orkestra", 0)])
        self.assertEqual([r[1:5] for r in self.outbox()], [("render", 1, "done", 1)])
        [(h,)] = self.sql("SELECT hash FROM renders WHERE path=?", self.dossier())
        self.assertEqual(h, hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(self.sql("SELECT loop, kind, role, outcome FROM loop_units ORDER BY id"),
                         [(1, "round", "contract", None), (None, "step", "post", "ok")])
        self.assertEqual(self.events("render"), [self.dossier()])
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))

    def test_say_unknown_loop_and_empty_note(self):
        self.paused()
        self.ork("loop", "say", "L9", "x", code=2)
        self.ork("loop", "say", "L1", "  ", code=2)
        self.assertEqual(self.outbox(), [])

    def test_hand_edit_kept_and_imported_as_external(self):
        self.paused()
        self.ork("loop", "say", "L1", "first")
        self.posts()
        with open(self.dossier(), "a") as f:
            f.write("my own line\n")
        self.ork("loop", "say", "L1", "second")
        self.posts()
        [copy] = glob.glob(os.path.join(self.mem, "tasks", "j T1 t.edited-*.md"))
        self.assertTrue(harness.read_file(copy).endswith("## Follow-ups\nmy own line\n"))
        [(eid, text)] = self.sql("SELECT id, text FROM dossier WHERE external=1 AND author='user'")
        self.assertEqual(text, f"hand edit kept as {os.path.basename(copy)}:\nmy own line")
        now = harness.read_file(self.dossier())
        self.assertIn(f"> [user external]\n> hand edit kept as {os.path.basename(copy)}:\n> my own line\n"
                      f"> (entry {eid})", now)
        self.assertNotIn("\nmy own line\n", now)
        [(h,)] = self.sql("SELECT hash FROM renders")
        self.assertEqual(h, hashlib.sha256(now.encode()).hexdigest())
        self.assertEqual(len(self.events("render-conflict")), 1)
        self.posts()
        self.assertEqual(len(glob.glob(os.path.join(self.mem, "tasks", "*.edited-*"))), 1)


class LoopFlow(harness.Steps):
    def test_post_step_leaves_a_held_round_and_its_commit_alone(self):
        wt = self.started()[1]
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.scenario("green", [{"write": {"src/x.py": "x = 1\n"}, "out": harness.result(harness.STEPS_GREEN)}])
        self.tick()
        self.ork("loop", "say", "L1", "keep it small")
        self.wait_rc(1, 2)
        self.tick()
        self.assertEqual(self.units()[1:], [(2, "round", "green", "ok"), (3, "step", "commit", None)])
        self.wait_rc(0, 1)
        self.step(1, 3)
        self.assertEqual(self.units()[1:], [(2, "round", "green", "ok"), (3, "step", "commit", "ok"), (4, "step", "verify", None)])
        self.assertEqual(self.loop_row()[:2], ("verify", "running"))
        self.assertEqual(harness.run("git", "-C", wt, "log", "-1", "--format=%b"), "L1 u2 green")
        self.assertEqual(self.sql("SELECT loop, seq, outcome FROM loop_units WHERE role='post'"), [(None, 1, "ok")])
        self.assertEqual(self.sql("SELECT state FROM outbox"), [("done",)])


class Sync(Post):
    def setUp(self):
        super().setUp()
        self.ork("config-set", "memory.sync_cmd", self.sync_cmd)
        self.paused()

    def test_failure_recorded_and_retried_on_next_write(self):
        self.flag("sync.rc", "1")
        self.ork("loop", "say", "L1", "a")
        self.posts()
        self.assertEqual(self.lines("sync.log"), ["start", "end"])
        self.assertEqual([r[1:6] for r in self.outbox()],
                         [("render", 1, "done", 1, self.ts(1_000_000 + 60)),
                          ("sync", None, "pending", 1, self.ts(1_000_000 + 60))])
        self.assertEqual(len(self.events("sync-failed")), 1)
        self.assertEqual(self.loop_row()[:3], ("contract", "paused", None))
        self.flag("sync.rc", "0")
        self.ork("loop", "say", "L1", "b")
        self.posts()
        self.assertEqual(self.lines("sync.log"), ["start", "end", "start", "end"])
        self.assertEqual([r[1:5] for r in self.outbox()][1:], [("sync", None, "done", 2), ("render", 1, "done", 1)])

    def test_five_failures_in_a_row_notify_once(self):
        self.ork("config-set", "notify.cmd", self.notify_cmd)
        self.flag("sync.rc", "1")
        for i in range(10):
            self.ork("loop", "say", "L1", f"note {i}")
            self.posts()
        self.assertEqual(self.lines("sync.log").count("start"), 10)
        self.assertEqual(len(self.events("sync-failed")), 10)
        [reason] = self.lines("notify.log")
        self.assertTrue(reason.startswith("memory.sync_cmd failed 5 times in a row"), reason)
        self.assertEqual([r[3:5] for r in self.outbox() if r[1] == "sync"], [("failed", 5), ("failed", 5)])
        self.flag("sync.rc", "0")
        self.ork("loop", "say", "L1", "ok")
        self.posts()
        self.flag("sync.rc", "1")
        for i in range(5):
            self.ork("loop", "say", "L1", f"again {i}")
            self.posts()
        self.assertEqual(len(self.lines("notify.log")), 2)

    def test_backoff_kept_when_a_write_meets_a_due_retry(self):
        self.flag("sync.rc", "1")
        self.ork("loop", "say", "L1", "a")
        self.posts()
        self.advance(60)
        self.ork("loop", "say", "L1", "b")
        self.posts()
        self.assertEqual(self.lines("sync.log").count("start"), 2)
        [(state, attempts, next_at)] = self.sql("SELECT state, attempts, next_at FROM outbox WHERE kind='sync'")
        self.assertEqual((state, attempts, next_at), ("pending", 2, self.ts(1_000_060 + 120)))
        self.tick()
        self.assertEqual(self.open_posts(), [])

    def test_writes_during_a_slow_sync_make_one_more_run(self):
        self.flag("sync.hold", "")
        self.ork("loop", "say", "L1", "first")
        self.tick()
        self.until(lambda: "start" in self.lines("sync.log"), "the first sync to start")
        for i in range(5):
            self.ork("loop", "say", "L1", f"while syncing {i}")
            self.tick()
        self.assertEqual(self.open_posts(), [1])
        os.remove(os.path.join(self.d, "sync.hold"))
        self.wait_rc(0, 1)
        self.posts()
        self.assertEqual(self.lines("sync.log"), ["start", "end", "start", "end"])
        self.assertEqual(self.sql("SELECT seq, outcome FROM loop_units WHERE loop IS NULL ORDER BY seq"),
                         [(1, "ok"), (2, "ok")])
        self.assertEqual({r[3] for r in self.outbox()}, {"done"})
        self.assertIn("> while syncing 4\n", harness.read_file(self.dossier()))

    def test_hanging_sync_is_killed_by_the_step_timeout(self):
        self.ork("config-set", "loop.step_timeout_min", "1")
        self.flag("sync.hold", "")
        self.ork("loop", "say", "L1", "a")
        self.tick()
        self.until(lambda: "start" in self.lines("sync.log"), "the sync to start")
        t0 = time.time()
        self.tick()
        self.assertLess(time.time() - t0, 5)
        self.advance(61)
        self.wait_rc(0, 1)
        self.tick()
        self.assertEqual(self.sql("SELECT seq, outcome FROM loop_units WHERE loop IS NULL ORDER BY seq"),
                         [(1, "timeout"), (2, None)])
        evs = self.events("sync-failed")
        self.assertEqual(len(evs), 1, evs)
        [ev] = evs
        self.assertIn("attempt 1: post step u1 timeout", ev)
        self.assertEqual([r[1:5] for r in self.outbox()], [("render", 1, "done", 1), ("sync", None, "pending", 2)])
        os.remove(os.path.join(self.d, "sync.hold"))
        self.wait_rc(0, 2)
        self.tick()
        self.assertEqual([r[1:5] for r in self.outbox()], [("render", 1, "done", 1), ("sync", None, "done", 2)])
        self.assertEqual(self.lines("sync.log")[0], "start")
        self.assertEqual(self.lines("sync.log")[-1], "end")


class NotifyRetry(Post):
    def test_backoff_then_failed_with_one_notice(self):
        self.ork("config-set", "notify.cmd", self.notify_cmd)
        self.flag("notify.rc", "1")
        self.paused()
        self.sql("INSERT INTO outbox(kind, loop, payload, state, attempts, next_at, ts)"
                 " VALUES('notify', 1, ?, 'pending', 0, ?, 'x')", json.dumps({"reason": "L1 parked"}),
                 self.ts(1_000_000))
        self.posts()
        for wait in (60, 120, 240, 480):
            self.advance(wait - 1)
            self.tick()
            self.assertEqual(self.open_posts(), [], f"retry before {wait} s")
            self.advance(1)
            self.posts()
        log = self.lines("notify.log")
        self.assertEqual(log[:5], ["L1 parked"] * 5)
        self.assertEqual(len(log), 6)
        self.assertTrue(log[5].startswith("outbox-failed: row 1 (notify) failed 5 times"), log[5])
        rows = self.sql("SELECT id, state, attempts, payload FROM outbox ORDER BY id")
        self.assertEqual([r[1:3] for r in rows], [("failed", 5), ("pending", 1)])
        self.assertEqual(json.loads(rows[1][3])["outbox_failed"], 1)


class Issue81PostGate(Post):
    """Issue #81: while the last `ork loop runner --check` failed or none is recorded, a post step handles only
    due notify rows, runs no sync row, and one deduplicated runner-gate-closed event and notify row says renders
    and syncs are paused. Accepted limitation: the dedup is keyed by the mark, so the constant marks
    (`no check recorded`, `check error`) notify once per database lifetime, and the `check <ts>` mark has the
    check's ts resolution (one minute)."""

    PAUSED = "renders and syncs paused until ork loop runner --check passes"

    def setUp(self):
        super().setUp()
        self.ork("config-set", "memory.sync_cmd", self.sync_cmd)
        self.ork("config-set", "notify.cmd", self.notify_cmd)
        self.paused()
        self.seed_check()

    def check_path(self):
        return os.path.join(self.env["ORK_STATE"], "runner-check.json")

    def write_check(self, ok, ts="2026-01-01T00:00:00Z"):
        with open(self.check_path(), "w") as f:
            json.dump({"ok": ok, "failed": [] if ok else ["probe"], "ts": ts, "cli": self.cli_identity(),
                       "enableWeakerNestedSandbox": False}, f)

    def due(self, kind, reason=None):
        self.sql("INSERT INTO outbox(kind, loop, payload, state, attempts, next_at, ts)"
                 " VALUES(?, NULL, ?, 'pending', 0, ?, 'x')", kind, json.dumps({"reason": reason} if reason else {}),
                 self.ts(1_000_000))

    def rows(self, kind):
        return self.sql("SELECT state, attempts FROM outbox WHERE kind=? ORDER BY id", kind)

    def gate_notices(self):
        return [json.loads(r[0])["reason"] for r in self.sql("SELECT payload FROM outbox WHERE kind='notify'")
                if json.loads(r[0]).get("reason", "").startswith("runner-gate-closed: ")]

    def posts_started(self):
        return self.sql("SELECT seq FROM loop_units WHERE loop IS NULL")

    def test_render_waits_and_one_notice_is_sent(self):
        self.write_check(False)
        self.ork("loop", "say", "L1", "a")
        self.tick()
        self.assertEqual(self.posts_started(), [])
        self.assertEqual(self.rows("render"), [("pending", 0)])
        self.assertFalse(os.path.exists(self.dossier()))
        self.posts()
        self.assertEqual(len(self.posts_started()), 1)
        [line] = self.lines("notify.log")
        self.assertTrue(line.startswith("runner-gate-closed: "), line)
        self.assertIn(self.PAUSED, line)
        self.assertEqual(self.rows("render"), [("pending", 0)])
        for _ in range(3):
            self.posts()
        self.assertEqual(self.rows("render"), [("pending", 0)])
        self.assertEqual(len(self.gate_notices()), 1)
        self.assertEqual(self.lines("notify.log"), [line])
        self.assertEqual(self.events("runner-gate-closed"), ["check 2026-01-01T00:00:00Z"])
        self.assertEqual(self.sql("SELECT ref FROM events WHERE kind='runner-gate-closed'"), [("runner",)])

    def test_notify_goes_out_and_sync_waits(self):
        self.write_check(False)
        self.due("sync")
        self.due("notify", "L1 parked")
        self.posts()
        self.assertEqual(self.lines("notify.log")[0], "L1 parked")
        self.assertEqual(self.rows("sync"), [("pending", 0)])
        self.assertFalse(os.path.exists(os.path.join(self.d, "sync.log")))

    def test_passing_check_runs_render_and_sync(self):
        self.write_check(False)
        self.ork("loop", "say", "L1", "a")
        self.due("sync")
        self.tick()
        self.assertEqual(self.rows("render"), [("pending", 0)])
        self.write_check(True)
        self.posts()
        self.assertEqual(self.lines("sync.log"), ["start", "end"])
        self.assertEqual(self.rows("render"), [("done", 1)])
        self.assertTrue(os.path.exists(self.dossier()))

    def test_no_check_notices_once_and_a_new_failing_check_again(self):
        os.remove(self.check_path())
        self.ork("loop", "runner", "--once")
        self.ork("loop", "runner", "--once")
        self.assertEqual(self.events("runner-gate-closed"), ["no check recorded"])
        self.write_check(False, "2026-02-02T00:00:00Z")
        self.posts()
        self.posts()
        self.assertEqual(self.events("runner-gate-closed"), ["no check recorded", "check 2026-02-02T00:00:00Z"])
        self.assertEqual(len(self.gate_notices()), 2)


class Results(Post):
    def test_green_notes_to_the_dossier(self):
        self.start()
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.scenario("green", [{"out": harness.result(dict(harness.STEPS_GREEN, notes=[{"section": "Ruled out", "text": "tried a cache"},
                                                                   {"section": "Open questions", "text": "v2?"}]))}])
        self.tick()
        self.round(1, 1)
        [(uid, model)] = self.sql("SELECT id, model FROM loop_units WHERE loop=1 AND seq=1")
        self.assertEqual(self.sql("SELECT section, author, text, unit, external FROM dossier ORDER BY id"),
                         [("Ruled out", f"green@{model}", "tried a cache", uid, 0),
                          ("Open questions", f"green@{model}", "v2?", uid, 0)])
        self.ork("loop", "pause", "L1")
        self.posts()
        text = harness.read_file(self.dossier())
        self.assertIn(f"## Ruled out\n\n> [green@{model} u1]\n> tried a cache\n> (entry 1)\n", text)
        self.assertIn(f"## Open questions\n\n> [green@{model} u1]\n> v2?\n> (entry 2)\n", text)

    def test_distill_proposes_memory_entries(self):
        self.ork("config-set", "memory.auto_accept", "on")
        self.start()
        self.sql("UPDATE loops SET phase='distill' WHERE id=1")
        self.scenario("distill", [{"out": harness.result({"status": "done", "lessons": ["pin the venv"],
                                                  "reviewer_patterns": ["look for retries"]})}])
        self.tick()
        self.round(1, 1)
        self.assertEqual(self.sql("SELECT project, file, loop, text, state FROM memory_entries ORDER BY id"),
                         [("repo", "lessons", 1, "pin the venv", "accepted"),
                          ("repo", "reviewer", 1, "look for retries", "proposed")])
        self.assertEqual(len(self.events("memory-proposed")), 1)
        self.posts()
        self.assertEqual(harness.read_file(os.path.join(self.mem, "lessons.md")),
                         "## Proposed\n\n## Accepted\n\n- [L1] pin the venv\n")
        self.assertEqual(harness.read_file(os.path.join(self.mem, "reviewer.md")),
                         "## Proposed\n\n- [L1] look for retries\n\n## Accepted\n")


class Issue75DisallowedNotesDropped(Post):
    def test_disallowed_note_is_dropped_and_round_stays_ok(self):
        self.start()
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        notes = [{"section": "Decisions", "text": "x"}, {"section": "Ruled out", "text": "y"}]
        self.scenario("green", [{"out": harness.result(dict(harness.STEPS_GREEN, notes=notes))}])
        self.tick()
        self.round(1, 1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=1 AND role='green'"), [(1,)])
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE loop=1 AND seq=1"), [("ok",)])
        self.assertEqual(self.sql("SELECT section, text FROM dossier"), [("Ruled out", "y")])


class Paths(Post):
    def files(self, root):
        return sorted(os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root) for f in fs)

    def run_paths(self):
        self.paused()
        self.ork("loop", "say", "L1", "x")
        self.sql("INSERT INTO memory_entries(project, file, loop, text, state, ts) VALUES('repo','lessons',1,'l',"
                 "'proposed','x')")
        self.ork("memory", "accept", "1")
        self.posts()

    def test_mapped_project(self):
        mapped = os.path.join(self.d, "vault", "proj")
        os.makedirs(mapped)
        with open(os.path.join(mapped, "Kurallar.md"), "w") as f:
            f.write("rules\n")
        self.ork("config-set", "memory.project.repo", mapped)
        self.run_paths()
        self.assertEqual(self.files(mapped), ["Kurallar.md", "ork/.lock", "ork/lessons.md", "ork/reviewer.md",
                                              "ork/tasks/j T1 t.md"])
        self.assertEqual(harness.read_file(os.path.join(mapped, "Kurallar.md")), "rules\n")
        self.assertFalse(os.path.exists(self.mem))

    def test_root_without_mapping(self):
        root = os.path.join(self.d, "vault")
        self.ork("config-set", "memory.root", root)
        self.run_paths()
        self.assertEqual(self.files(root), [f"ork-unmapped/repo/ork/{p}" for p in
                                            (".lock", "lessons.md", "reviewer.md", "tasks/j T1 t.md")])


class Memory(Post):
    def setUp(self):
        super().setUp()
        self.paused()
        for file, text in (("lessons", "prefer small diffs"), ("lessons", "run the suite first"),
                           ("reviewer", "check imports")):
            self.sql("INSERT INTO memory_entries(project, file, loop, text, state, ts) VALUES('repo',?,1,?,"
                     "'proposed','x')", file, text)
        os.makedirs(self.mem)
        with open(os.path.join(self.mem, "lessons.md"), "w") as f:
            f.write("# Lessons\nhuman line\n")

    def test_list_accept_reject_render_and_cap(self):
        out = self.ork("memory", "list")
        self.assertIn("1 repo lessons L1 proposed: prefer small diffs", out)
        self.assertIn("3 repo reviewer L1 proposed: check imports", out)
        self.assertEqual(self.ork("memory", "list", "--project", "other").strip(), "no memory entries")
        self.ork("memory", "accept", "1")
        self.ork("memory", "reject", "3")
        self.ork("memory", "accept", "1", code=3)
        self.ork("memory", "accept", "99", code=2)
        self.ork("memory", "reject", "2", "3", code=3)
        self.assertEqual(self.sql("SELECT state FROM memory_entries ORDER BY id"),
                         [("accepted",), ("proposed",), ("rejected",)])
        self.assertEqual(len(self.events("memory-accepted")), 1)
        self.posts()
        self.assertEqual(harness.read_file(os.path.join(self.mem, "lessons.md")),
                         "# Lessons\nhuman line\n\n## Proposed\n\n- [L1] run the suite first\n\n"
                         "## Accepted\n\n- [L1] prefer small diffs\n")
        self.assertNotIn("check imports", harness.read_file(os.path.join(self.mem, "reviewer.md")))
        self.ork("config-set", "memory.max_lines", "8")
        self.ork("memory", "accept", "2")
        self.posts()
        self.assertEqual(harness.read_file(os.path.join(self.mem, "lessons.md")),
                         "# Lessons\nhuman line\n\n## Proposed\n\n## Accepted\n\n"
                         "- (ork: 2 more accepted entries not shown; ork memory list)\n")
        self.assertFalse(os.path.exists(os.path.join(self.mem, "archive", "lessons.md")))
        self.assertEqual(self.sql("SELECT state FROM memory_entries ORDER BY id"),
                         [("accepted",), ("accepted",), ("rejected",)])


class Compacted(Post):
    def test_hook_with_its_token_marks_the_round(self):
        self.start()
        self.scenario("contract", [{"sh": HOOK, "out": harness.result({"status": "done", "criteria": [], "deps": []})}])
        self.tick()
        self.wait_rc(1, 1)
        self.assertEqual(self.sql("SELECT compacted FROM loop_units WHERE seq=1"), [(1,)])
        self.assertEqual(self.events("compacted"), ["u1 contract"])
        self.tick()
        self.assertEqual(self.show()["units"][0]["compacted"], 1)

    def test_wrong_token_or_unit_exits_3(self):
        self.start()
        self.scenario("contract", [{"hang": True}])
        self.tick()
        self.ork("loop", "event", "ork-L1-u1", "compacted", "--token", "nope", code=3)
        [(tok,)] = self.sql("SELECT token FROM loop_units WHERE seq=1")
        self.ork("loop", "event", "ork-L1-u9", "compacted", "--token", tok, code=3)
        self.assertEqual(self.sql("SELECT compacted FROM loop_units"), [(0,)])
        self.ork("loop", "event", "ork-L1-u1", "compacted", "--token", tok)
        self.assertEqual(self.sql("SELECT compacted FROM loop_units"), [(1,)])


class Issue168MemoryCapKeepsState(Post):
    def setUp(self):
        super().setUp()
        self.paused()

    def add(self, text, state):
        self.sql("INSERT INTO memory_entries(project, file, loop, text, state, ts) VALUES('repo','lessons',7,?,?,'x')",
                 text, state)
        return self.sql("SELECT MAX(id) FROM memory_entries")[0][0]

    def test_cap_never_changes_state_or_archives(self):
        self.ork("config-set", "memory.max_lines", "9")
        for t in ("a1", "a2"):
            self.add(t, "accepted")
        ids = [self.add(t, "proposed") for t in ("p1", "p2", "p3", "p4")]
        self.ork("memory", "accept", str(ids[0]))
        self.posts()
        self.assertEqual(self.sql("SELECT text, state FROM memory_entries ORDER BY id"),
                         [("a1", "accepted"), ("a2", "accepted"), ("p1", "accepted"), ("p2", "proposed"),
                          ("p3", "proposed"), ("p4", "proposed")])
        self.assertFalse(os.path.exists(os.path.join(self.mem, "archive", "lessons.md")))
        self.assertEqual(harness.read_file(os.path.join(self.mem, "lessons.md")),
                         "## Proposed\n\n- (ork: 3 more proposed entries not shown; ork memory list)\n\n"
                         "## Accepted\n\n- [L7] a1\n- [L7] a2\n- [L7] p1\n")

    def test_update_memory_file_writes_a_view(self):

        def run(n, proposed, accepted, max_lines, seed=None):
            d = os.path.join(self.d, f"b{n}")
            path = os.path.join(d, "ork", "lessons.md")
            if seed is not None:
                os.makedirs(os.path.dirname(path))
                with open(path, "wb") as f:
                    f.write(seed)
            dossier.update_memory_file(path, proposed, accepted, max_lines=max_lines,
                                       lock_path=os.path.join(d, "ork", ".lock"))
            with open(path, "rb") as f:
                return d, f.read()

        seed = (b"# H\r\nbefore\n\n## Proposed\n\n- stale\n\n## Mid\nbetween \xe9\n\n## Accepted\n\n- stale\n\n"
                b"## Tail\nafter no newline")
        _, got = run(1, [f"p{i}" for i in range(5)], ["a0", "a1", "a2"], 20, seed)
        self.assertEqual(got, b"# H\r\nbefore\n\n## Proposed\n\n- p3\n- p4\n- (ork: 3 more proposed entries not shown; "
                              b"ork memory list)\n\n## Mid\nbetween \xe9\n\n## Accepted\n\n- a0\n- a1\n- a2\n\n"
                              b"## Tail\nafter no newline")
        _, got = run(2, [f"p{i}" for i in range(6)], [], 8)
        self.assertEqual(got, b"## Proposed\n\n- p3\n- p4\n- p5\n- (ork: 3 more proposed entries not shown; "
                              b"ork memory list)\n\n## Accepted\n")
        _, got = run(3, ["p"], ["a"], 3)
        self.assertEqual(got, b"## Proposed\n\n- p\n\n## Accepted\n\n- a\n")
        self.assertNotIn(b"1 more", got)
        d, got = run(4, [f"p{i}" for i in range(4)], ["a"], 6)
        self.assertEqual(got, b"## Proposed\n\n- (ork: 4 more proposed entries not shown; ork memory list)\n\n"
                              b"## Accepted\n\n- a\n")
        self.assertEqual(sorted(os.path.relpath(os.path.join(r, f), d) for r, _, fs in os.walk(d) for f in fs),
                         ["ork/.lock", "ork/lessons.md"])

    def test_render_memory_makes_no_write_on_memory_entries(self):
        import sqlite3
        from unittest import mock
        for t in ("a1", "a2", "a3"):
            self.add(t, "accepted")
        for t in ("p1", "p2", "p3"):
            self.add(t, "proposed")
        self.ork("config-set", "memory.max_lines", "4")
        before = self.sql("SELECT id, state FROM memory_entries ORDER BY id")

        def deny(action, table, *_):
            if table == "memory_entries" and action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE,
                                                        sqlite3.SQLITE_DELETE):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        with mock.patch.dict(os.environ, self.env, clear=True):
            harness.load_ork()
            c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
            self.addCleanup(c.close)
            c.row_factory = sqlite3.Row
            cfg = post_mod.profile_cfg(c)
            c.set_authorizer(deny)
            self.assertEqual(post_mod.render_memory(c, "repo", cfg), self.mem)
        self.assertEqual(self.sql("SELECT id, state FROM memory_entries ORDER BY id"), before)
        self.assertIn("3 more accepted entries not shown", harness.read_file(os.path.join(self.mem, "lessons.md")))

    def test_rendered_items_are_cleaned(self):
        self.add("a\N{ZERO WIDTH SPACE}b", "accepted")
        cid = self.add("c", "proposed")
        self.ork("memory", "accept", str(cid))
        self.posts()
        self.assertIn("- [L7] ab\n", harness.read_file(os.path.join(self.mem, "lessons.md")))


if __name__ == "__main__":
    unittest.main()
