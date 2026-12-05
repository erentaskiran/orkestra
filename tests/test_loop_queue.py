#!/usr/bin/env python3
"""Tests for the loop queue and lifecycle (scripts/orkloop/queue.py, runner.py): enqueue and queue priority,
pause, resume, cancel, drain, `ork loops`, `ork loop show --json`, and the runner service (V-Q1, V-Q2, V-Q4,
V-Q6, V-Q9 b/f, V-O1 schema part). Run: python3 -I tests/test_loop_queue.py -v"""
import json, os, socket, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)
from orkloop.phase import loop_transition  # noqa: E402
from orkloop.prompt import schema_errors  # noqa: E402
import test_loop  # noqa: E402
from test_loop import result  # noqa: E402

CONTRACT = {"status": "done", "criteria": [], "deps": []}
DISTILL = {"status": "done", "lessons": [], "reviewer_patterns": []}


def schema(name):
    with open(os.path.join(ROOT, "references", "loop-schemas", name)) as f:
        return json.load(f)


class Queue(test_loop.Rounds):
    def setUp(self):
        super().setUp()
        for n in (2, 3, 4):
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")

    def enqueue(self, n, *args):
        return int(self.ork("loop", "enqueue", "j", str(n), *args).strip()[1:])

    def unit_loops(self):
        return [r[0] for r in self.sql("SELECT loop FROM loop_units WHERE loop IS NOT NULL ORDER BY id")]  # post units belong to no loop

    def events(self, kind):
        return self.sql("SELECT ref, detail FROM events WHERE kind=? ORDER BY rowid", kind)

    def loops(self):
        return json.loads(self.ork("loops", "--json"))

    def hold_start_steps(self):
        """A preflight, so a started loop's start step makes its attempt, and a baseline that never ends: every
        start step stays open (a started loop's first unit is its start step)."""
        self.ork("plan-set", "j", "--suite", "true", "--done", "true", "--done-cond", "done", "--landing", "local")
        self.ork("plan-move", "j", "next")
        self.ork("preflight", "j")
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=sleep 600")


class Enqueue(Queue):
    def test_live_task_refused_one_queue_row(self):  # V-Q1 (a)
        self.assertEqual(self.enqueue(1), 1)
        self.assertEqual(self.loop_row()[:2], ("start", "queued"))
        self.ork("loop", "start", "j", "1", code=3)
        self.ork("loop", "enqueue", "j", "1", code=3)
        self.assertEqual(self.sql("SELECT job, n, prio FROM loop_queue"), [("j", 1, 0)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loops"), [(1,)])
        self.assertEqual(self.events("loop-enqueued"), [("L1", "T1 prio 0")])

    def test_start_comes_before_the_queue(self):  # V-Q1 (b), V-Q6 cancel
        self.ork("config-set", "loop.parallel", "1")
        self.hold_start_steps()
        self.scenario("distill", [{"out": result(DISTILL)}, {"out": result(DISTILL)}])
        self.start(1, "distill")                     # L1: T0 of V-Q1, running
        self.assertEqual(self.enqueue(3), 2)         # enqueued in an order other than n order
        self.assertEqual(self.enqueue(2), 3)
        self.start(4, "distill")                     # L4: `start` goes to the front
        self.tick()
        self.assertEqual(self.unit_loops(), [1])
        self.round(1, 1)                             # L1 done, L4 starts; the queue waits
        self.assertEqual(self.loop_row(1)[:2], ("done", "done"))
        self.assertEqual(self.unit_loops(), [1, 4])
        self.assertEqual(self.loop_row(2)[:2], ("start", "queued"))
        self.round(4, 1)                             # L4 done, the queue's head (T3) starts
        self.assertEqual(self.unit_loops(), [1, 4, 2])
        self.assertEqual(self.loop_row(2)[:2], ("start", "running"))
        self.assertEqual(self.loop_row(3)[:2], ("start", "queued"))
        self.assertEqual(self.sql("SELECT n FROM loop_queue"), [(2,)])
        self.active("ork-L2-u1")
        self.tick()
        self.assertEqual(self.unit_loops(), [1, 4, 2])  # loop.parallel=1 holds T2 back (V-Q4)
        self.ork("loop", "cancel", "L2")
        stops = [c["args"] for c in self.calls("systemctl") if c["command"] == ["stop"]]
        self.assertEqual(stops, [["ork-L2-u1.scope", "ork-L2-u1"]])
        self.assertEqual(self.state("units.json")["ork-L2-u1"]["ActiveState"], "inactive")
        self.advance(16)
        self.tick()                                  # L2's stopped unit is collected; T2 starts, L2 does not
        self.assertEqual(self.unit_loops(), [1, 4, 2, 3])
        self.assertEqual(self.loop_row(2)[:2], ("start", "cancelled"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=2"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_queue"), [(0,)])

    def test_higher_prio_starts_first(self):
        self.ork("config-set", "loop.parallel", "1")
        self.scenario("contract", [{"hang": True}])
        self.enqueue(2)
        self.enqueue(3, "--prio", "5")
        self.enqueue(4, "--prio", "-1")
        self.tick()
        self.assertEqual(self.unit_loops(), [2])
        self.assertEqual([r[0] for r in self.sql("SELECT state FROM loops ORDER BY id")],
                         ["queued", "running", "queued"])
        self.assertEqual(self.events("loop-started"), [("L2", "T3")])

    def test_enqueue_freezes_start_values(self):
        self.enqueue(1, "--set", "loop.max_rounds=7")
        self.ork("task-set", "j", "1", "--loop", "loop.max_rounds=2")
        self.assertEqual(self.show()["config"]["loop.max_rounds"], {"value": "7", "level": "S"})

    def test_parallel_two_of_four(self):  # V-Q4
        self.ork("config-set", "loop.parallel", "2")
        self.hold_start_steps()
        for n in (1, 2, 3, 4):
            self.enqueue(n)
        for _ in range(3):
            self.tick()
            self.assertEqual(self.unit_loops(), [1, 2])
        self.assertEqual([r[0] for r in self.sql("SELECT state FROM loops ORDER BY id")],
                         ["running", "running", "queued", "queued"])

    def test_parallel_none_starts_all(self):  # V-Q4
        self.scenario("contract", [{"hang": True}] * 4)
        for n in (1, 2, 3, 4):
            self.enqueue(n)
        self.tick()
        self.assertEqual(sorted(self.unit_loops()), [1, 2, 3, 4])


class Lifecycle(Queue):
    def test_pause_finishes_the_unit_then_resume(self):  # V-Q6 pause/resume
        self.start(1, None, "--set", "loop.tdd=off")
        self.scenario("contract", [{"sleep": 30, "out": result(CONTRACT)}])
        self.scenario("green", [{"hang": True}])
        self.tick()
        self.active("ork-L1-u1")
        self.ork("loop", "pause", "L1")
        self.assertEqual(self.loop_row()[:2], ("contract", "paused"))
        self.advance(30)
        self.round(1, 1)                             # the contract round finishes and still counts
        self.assertEqual(self.loop_row()[:2], ("green", "paused"))
        self.assertEqual(self.show()["units"][0]["outcome"], "ok")
        for _ in range(3):
            self.tick()
        self.assertEqual(self.unit_loops(), [1])
        self.ork("loop", "resume", "L1")
        self.assertEqual(self.loop_row()[:2], ("green", "running"))
        self.tick()
        self.assertEqual([(u["role"], u["outcome"]) for u in self.show()["units"]], [("contract", "ok"),
                                                                                     ("green", None)])
        self.assertEqual([r[0] for r in self.events("paused") + self.events("resumed")], ["L1", "L1"])

    def test_pause_holds_through_a_provider_limit(self):  # V-Q6: the unit's result counts, the pause holds
        self.start(1, None, "--set", "loop.tdd=off")
        self.scenario("contract", [{"sleep": 30, "out": {"type": "result", "is_error": True,
                                                         "api_error_status": 429}}])
        self.tick()
        self.active("ork-L1-u1")
        self.ork("loop", "pause", "L1")
        self.advance(30)
        self.round(1, 1)
        self.assertEqual(self.show()["units"][0]["outcome"], "provider-limit")
        self.assertEqual(self.loop_row()[:2], ("contract", "paused"))
        self.assertEqual(self.sql("SELECT wait_kind FROM loops"), [("provider",)])
        self.assertEqual(self.events("provider-wait"), [("L1", "u1")])
        self.tick()
        self.assertEqual(self.unit_loops(), [1])

    def test_failed_runner_check_tick_says_why(self):  # design §7.5: the gate holds, and the tick says so
        self.start(1, None, "--set", "loop.tdd=off")
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json"), "w") as f:
            json.dump({"ok": False, "failed": ["bwrap"], "cli": {}}, f)
        self.env["ORK_SYSTEMD_RUN"] = "true"  # the changed-CLI re-check is launched, never runs
        self.tick()
        self.env["ORK_SYSTEMD_RUN"] = self.bin("fake_systemd_run.py")
        out = self.tick()                            # same CLI now, the recorded check still failed
        self.assertIn("runner: the last `ork loop runner --check` did not pass (re-check after an agent CLI "
                      "change did not finish); no unit starts this tick", out)
        self.assertEqual(self.unit_loops(), [])

    def test_pause_and_resume_refusals(self):
        self.enqueue(1)
        self.ork("loop", "pause", "L1", code=3)      # queued: nothing runs yet
        self.ork("loop", "resume", "L1", code=3)
        self.ork("loop", "pause", "L9", code=2)
        self.ork("loop", "cancel", "L1")
        self.ork("loop", "cancel", "L1", code=3)
        self.ork("loop", "resume", "L1", code=3)

    def test_drain(self):  # V-Q6 drain
        self.scenario("distill", [{"out": result(DISTILL)}])
        self.start(1, "distill")
        self.enqueue(2)
        self.enqueue(3)
        self.ork("loop", "drain")
        self.assertEqual(self.events("drained"), [("loops", "2 queued stay queued; 1 running go on")])
        self.tick()
        self.round(1, 1)
        for _ in range(2):
            self.tick()
        self.assertEqual(self.loop_row(1)[:2], ("done", "done"))
        self.assertEqual([r[0] for r in self.sql("SELECT state FROM loops WHERE id>1")], ["queued", "queued"])
        self.assertEqual(self.unit_loops(), [1])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_queue"), [(2,)])

    def test_drain_off(self):  # D7: drain holds until `ork loop drain --off`
        self.scenario("contract", [{"hang": True}])
        self.enqueue(1)
        self.ork("loop", "drain")
        for _ in range(2):
            self.tick()
        self.assertEqual(self.unit_loops(), [])
        self.assertEqual(self.loop_row()[:2], ("start", "queued"))
        self.assertEqual(self.ork("loop", "drain", "--off").strip(), "drain off: 1 queued start again")
        self.assertEqual(self.events("drained"), [("loops", "1 queued stay queued; 0 running go on"),
                                                  ("loops", "off: 1 queued start again")])
        self.tick()
        self.assertEqual(self.unit_loops(), [1])
        self.assertEqual(self.sql("SELECT state FROM loops"), [("running",)])
        self.ork("loop", "drain", "--off")  # already off: nothing to lift, no error
        self.assertEqual(len(self.events("drained")), 2)

    def test_cancel_keeps_attempt_worktree_and_dossier(self):  # V-Q6 cancel
        self.start(1, "green", "--set", "loop.tdd=off")
        self.scenario("green", [{"hang": True}])
        wt = os.path.join(self.d, "wts", "j-T1")
        test_loop.run("git", "-C", self.repo, "worktree", "add", "-q", "-b", "ork/j/T1", wt)
        self.sql("INSERT INTO attempts(id, job, n, a, wt, state) VALUES('j-T1-a1', 'j', 1, 1, ?, 'live')", wt)
        self.sql("UPDATE loops SET attempt='j-T1-a1'")
        dossier = self.show()["dossier_path"]
        self.assertEqual(dossier, os.path.join(self.home, ".local", "share", "orkestra", "memory", "repo", "ork",
                                               "tasks", "j T1 t.md"))
        os.makedirs(os.path.dirname(dossier))
        with open(dossier, "w") as f:
            f.write("# j T1 t\n")
        self.tick()
        self.active("ork-L1-u1")
        self.ork("loop", "cancel", "L1")
        self.assertIn(["stop"], [c["command"] for c in self.calls("systemctl")])
        self.assertEqual(self.loop_row()[:2], ("green", "cancelled"))
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("kept",)])
        self.assertTrue(os.path.isdir(wt))
        self.assertTrue(os.path.isfile(dossier))
        self.advance(16)
        self.tick()
        self.assertEqual([u["outcome"] for u in self.show()["units"]], ["lost"])  # never retried
        self.assertEqual(len(self.calls("systemd_run")), 1)

    def test_cancel_leaves_a_merged_attempt(self):
        self.start(1, "distill")
        self.sql("INSERT INTO attempts(id, job, n, a, state) VALUES('j-T1-a1', 'j', 1, 1, 'merged')")
        self.sql("UPDATE loops SET attempt='j-T1-a1'")
        self.ork("loop", "cancel", "L1")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)])
        self.assertEqual(self.loop_row()[:2], ("distill", "cancelled"))

    def park(self, phase, blocked):
        self.start(1, phase, "--set", "loop.tdd=off")
        self.sql("UPDATE loops SET state='parked', park_reason='max-rounds', blocked_rounds=?, total_rounds=? "
                 "WHERE id=1", blocked, blocked)

    def test_resume_add_rounds(self):  # V-Q9 (b)
        self.park("green", 3)
        self.ork("loop", "resume", "L1", "--add-rounds", "2")
        self.assertEqual(self.loop_row()[:3], ("green", "running", None))
        cfg = self.show()["config"]
        self.assertEqual((cfg["loop.max_rounds"], cfg["loop.max_total_rounds"]),
                         ({"value": "5", "level": "resume"}, {"value": "14", "level": "resume"}))
        values = {k: v["value"] for k, v in cfg.items()}
        loop = {"phase": "green", "state": "running", "blocked_rounds": 3, "open_blockers": [], "tdd": False,
                "reached": ["start", "contract", "green"]}
        loop = loop_transition(loop, "green-blocked", values)  # the first green round after resume blocked
        self.assertEqual((loop["phase"], loop["state"]), ("green", "running"))  # a second one is allowed
        loop = loop_transition(loop, "green-blocked", values)
        self.assertEqual((loop["state"], loop["park_reason"]), ("parked", "max-rounds"))
        self.assertIn("loop.max_rounds 3 -> 5", self.events("resumed")[0][1])

    def test_resume_default_allows_one_more_round(self):
        self.park("review", 3)
        self.sql("UPDATE loops SET total_rounds=12 WHERE id=1")
        self.ork("loop", "resume", "L1")
        cfg = self.show()["config"]
        self.assertEqual((cfg["loop.max_rounds"]["value"], cfg["loop.max_total_rounds"]["value"]), ("4", "13"))

    def test_resume_phase_not_reached(self):  # V-Q9 (f)
        self.park("green", 3)
        self.ork("loop", "resume", "L1", "--phase", "land", code=3)
        self.assertEqual(self.loop_row()[:3], ("green", "parked", "max-rounds"))
        self.ork("loop", "resume", "L1", "--phase", "contract")
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))
        self.ork("loop", "resume", "L1", code=3)     # running now


class Issue91GateClosedWithoutCheck(Queue):
    """Issue #91 (design §7.5): with no runner check recorded the tick starts no unit and says why."""

    def tick_unseeded(self):  # Rounds.tick seeds a passing check; this one must not
        return self.ork("loop", "runner", "--once")

    def check_path(self):
        return os.path.join(self.env["ORK_STATE"], "runner-check.json")

    def assert_closed(self, out):
        self.assertIn("ork loop runner --check", out)
        self.assertIn("no unit starts this tick", out)
        self.assertNotIn("did not pass", out)
        self.assertEqual(self.unit_loops(), [])
        self.assertEqual(self.calls("systemd_run"), [])  # no unit, and no detached re-check either
        self.assertFalse(os.path.exists(self.check_path()))
        self.assertEqual(self.loop_row()[1], "queued")

    def test_missing_check_starts_no_unit_then_passing_check_starts_it(self):
        self.enqueue(1)
        self.assertFalse(os.path.exists(self.check_path()))
        self.assert_closed(self.tick_unseeded())
        with open(self.check_path(), "w") as f:
            json.dump({"ok": True, "failed": [], "cli": self.cli_identity(), "enableWeakerNestedSandbox": False}, f)
        self.tick_unseeded()
        self.assertEqual(self.unit_loops(), [1])

    def test_malformed_check_starts_no_unit(self):
        self.enqueue(1)
        os.makedirs(os.path.dirname(self.check_path()), exist_ok=True)
        with open(self.check_path(), "w") as f:
            f.write("{not json")
        out = self.tick_unseeded()
        self.assertIn("ork loop runner --check", out)
        self.assertIn("no unit starts this tick", out)
        self.assertNotIn("did not pass", out)
        self.assertEqual(self.unit_loops(), [])
        self.assertEqual(self.calls("systemd_run"), [])
        with open(self.check_path()) as f:
            self.assertEqual(f.read(), "{not json")


class Listing(Queue):
    def test_json_matches_the_schemas(self):  # V-O1 (schema part)
        proc = self.env["ORK_PROC_ROOT"]
        for pid, comm, cg in (("101", "claude", "0::/user.slice/user-1000.slice/app.slice/term.scope\n"),
                              ("102", "claude", "0::/user.slice/user-1000.slice/user@1000.service/ork.slice/"
                                                "ork-L1-u1.scope\n"),
                              ("103", "bash", "0::/user.slice/x.scope\n")):
            os.makedirs(os.path.join(proc, pid))
            for name, text in (("comm", comm + "\n"), ("cgroup", cg)):
                with open(os.path.join(proc, pid, name), "w") as f:
                    f.write(text)
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.enqueue(2)
        self.start(3, "green")
        self.sql("UPDATE loops SET state='parked', park_reason='question' WHERE id=3")
        self.tick()
        out = self.loops()
        self.assertEqual(schema_errors(schema("cli-loops.json"), out), [])
        self.assertEqual(out["unmanaged_claude"], 1)
        self.assertEqual([(x["id"], x["state"]) for x in out["loops"]], [(1, "running"), (2, "running"),
                                                                          (3, "parked")])
        x = out["loops"][0]
        self.assertEqual(x["flags"], ["mutation:off", "tdd:off"])
        self.assertEqual((x["models"]["green"], x["models"]["review"]), ("sonnet", "opus"))
        self.assertEqual(x["last_event"]["kind"], "unit-start")
        for lid in (1, 2, 3):
            show = self.show(lid)
            self.assertEqual(schema_errors(schema("cli-loop-show.json"), show), [], lid)
        self.assertIn("L1 j T1  contract/running", self.ork("loops"))
        self.assertIn("unmanaged claude processes: 1", self.ork("loops"))

    def test_tdd_flag_follows_the_baseline(self):  # loop.tdd=auto is on only with a recorded baseline (T1)
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=pytest --junitxml={junit}")
        self.start(1)
        self.assertEqual(self.loops()["loops"][0]["flags"], ["mutation:off", "tdd:off"])
        self.sql("INSERT INTO baseline(loop, base, test_ids, failing, count) VALUES(1, 'b', '[]', '[]', 0)")
        self.assertEqual(self.loops()["loops"][0]["flags"], ["mutation:off"])

    def test_corrupt_config_still_lists(self):
        self.start(1)
        self.sql("UPDATE loops SET config='{not json' WHERE id=1")
        out = self.loops()
        self.assertEqual(schema_errors(schema("cli-loops.json"), out), [])
        self.assertEqual((out["loops"][0]["models"], out["loops"][0]["flags"]), ({}, []))


class Service(Queue):
    def test_units(self):  # V-Q2 (units)
        self.ork("config-set", "notify.cmd", "notify-send ork \"$ORK_NOTIFY_REASON\" 100%")
        out = self.ork("loop", "runner", "--units")
        runner, notify = out.split("# ~/.config/systemd/user/ork-notify@.service\n")
        self.assertTrue(runner.startswith("# ~/.config/systemd/user/ork-loop-runner.service\n"))
        for line in ("Type=notify", "WatchdogSec=300", "Restart=on-failure", "OnFailure=ork-notify@%n.service",
                     f"Environment=PATH={self.env['PATH'].replace('%', '%%')}", "Environment=XDG_RUNTIME_DIR="):
            self.assertIn("\n" + line, runner)
        self.assertIn(" loop runner\n", runner)
        self.assertNotIn("Slice=", out)
        self.assertNotIn("--once", out)
        self.assertIn("\nType=oneshot\n", notify)
        self.assertIn("\nEnvironment=PATH=", notify)
        self.assertIn("\nEnvironment=XDG_RUNTIME_DIR=", notify)
        self.assertIn("\nExecStart=/bin/sh -c 'notify-send ork \"$$ORK_NOTIFY_REASON\" 100%%'\n", notify)

    def test_environment_keeps_dollar(self):
        self.env["ORK_STATE"] = os.path.join(self.d, "st$te%")
        out = self.ork("loop", "runner", "--units")
        self.assertIn(f"\nEnvironment=ORK_STATE='{self.d}/st$te%%'\n", out)

    def notify_socket(self):
        path = os.path.join(self.d, "notify.sock")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(s.close)
        s.bind(path)
        s.settimeout(test_loop.WAIT)
        self.env["NOTIFY_SOCKET"] = path
        return s

    def test_forever_runner_notifies(self):  # V-Q2 (sd_notify, watchdog)
        s = self.notify_socket()
        self.ork("config-set", "loop.tick_s", "0.05")
        self.hold_start_steps()
        self.enqueue(1)
        self.seed_check()
        p = self.spawn(sys.executable, test_loop.ORK, "loop", "runner")
        self.assertEqual(s.recv(256), b"READY=1")
        self.assertEqual(s.recv(256), b"WATCHDOG=1")
        self.assertEqual(s.recv(256), b"WATCHDOG=1")
        self.assertIsNone(p.poll())
        self.assertEqual(self.loop_row()[:2], ("start", "running"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-start'"), [(1,)])


if __name__ == "__main__":
    unittest.main()
