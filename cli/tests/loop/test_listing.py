#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/listing.py.
Run: python3 -I tests/loop/test_listing.py -v"""
import calendar
import glob
import os
import re
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.round import prompt


class Issue97ArchiveAtDone(harness.Land):
    def setUp(self):
        super().setUp()
        self.tasks = os.path.join(self.mem, "tasks", "j T1 t.md")
        self.archived = os.path.join(self.mem, "archive", "j T1 L1 t.md")

    def done(self):
        self.approved()
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"))

    def edited(self):
        return glob.glob(os.path.join(self.mem, "*", "*.edited-*.md"))

    def test_collect_leaves_the_dossier_in_tasks_until_the_post_step(self):
        self.done()
        self.assertEqual(self.events("distilled"), [])
        self.assertFalse(os.path.exists(self.archived))
        self.assertTrue(self.sql("SELECT 1 FROM outbox WHERE loop=1 AND kind='render' AND state='pending'"))

    def test_archived_header_is_done_and_tasks_is_gone(self):
        self.done()
        self.posts()
        self.assertTrue(os.path.isfile(self.archived))
        self.assertFalse(os.path.exists(self.tasks))
        self.assertTrue(harness.read_file(self.archived).splitlines()[1].startswith("State: done/done"))
        self.assertEqual(self.events("distilled"), [f"dossier archived to {self.archived}"])
        self.assertEqual(self.show()["dossier_path"], self.archived)
        self.assertIn(f"dossier {self.archived}", self.ork("loop", "show", "L1"))

    def test_later_entry_updates_the_archive(self):
        self.done()
        self.posts()
        self.ork("loop", "say", "L1", "a late note")
        self.assertTrue(self.sql("SELECT 1 FROM outbox WHERE loop=1 AND kind='render' AND state='pending'"))
        self.posts()
        self.assertIn("a late note", harness.read_file(self.archived))
        self.assertFalse(os.path.exists(self.tasks))
        self.assertEqual(self.edited(), [])
        self.assertEqual(self.events("distilled"), [f"dossier archived to {self.archived}"])
        self.posts()
        self.assertEqual(self.events("distilled"), [f"dossier archived to {self.archived}"])


class Listing(harness.Queue):
    def test_json_matches_the_schemas(self):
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
        self.assertEqual(prompt.schema_errors(harness.schema("cli-loops.json"), out), [])
        self.assertEqual(out["unmanaged_claude"], 1)
        self.assertEqual([(x["id"], x["state"]) for x in out["loops"]], [(1, "running"), (2, "running"),
                                                                          (3, "parked")])
        x = out["loops"][0]
        self.assertEqual(x["flags"], ["mutation:off", "tdd:off"])
        self.assertEqual((x["models"]["green"], x["models"]["review"]), ("sonnet", "opus"))
        self.assertEqual(x["last_event"]["kind"], "unit-start")
        for lid in (1, 2, 3):
            show = self.show(lid)
            self.assertEqual(prompt.schema_errors(harness.schema("cli-loop-show.json"), show), [], lid)
        self.assertIn("L1 j T1  contract/running", self.ork("loops"))
        self.assertIn("unmanaged claude processes: 1", self.ork("loops"))

    def test_tdd_flag_follows_the_baseline(self):
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=pytest --junitxml={junit}")
        self.start(1)
        self.assertEqual(self.loops()["loops"][0]["flags"], ["mutation:off", "tdd:off"])
        self.sql("INSERT INTO baseline(loop, base, test_ids, failing, count) VALUES(1, 'b', '[]', '[]', 0)")
        self.assertEqual(self.loops()["loops"][0]["flags"], ["mutation:off"])

    def test_corrupt_config_still_lists(self):
        self.start(1)
        self.sql("UPDATE loops SET config='{not json' WHERE id=1")
        out = self.loops()
        self.assertEqual(prompt.schema_errors(harness.schema("cli-loops.json"), out), [])
        self.assertEqual((out["loops"][0]["models"], out["loops"][0]["flags"]), ({}, []))


class Issue108ShowFlags(harness.Queue):
    BASELINE = "INSERT INTO baseline(loop, base, test_ids, failing, count) VALUES(1, 'b', '[]', '[]', 0)"

    def head(self):
        return self.ork("loop", "show", "L1").splitlines()[0]

    def test_flags_end_the_header(self):
        self.start(1)
        self.assertEqual(self.show(1)["flags"], ["mutation:off", "tdd:off"])
        self.assertTrue(self.head().endswith("  [mutation:off tdd:off]"))

    def test_tdd_flag_follows_the_baseline(self):
        self.start(1)
        self.sql(self.BASELINE)
        self.assertNotIn("tdd:off", self.ork("loop", "show", "L1"))
        self.assertTrue(self.head().endswith("  [mutation:off]"))

    def test_suffix_equals_the_loops_listing(self):
        self.start(1)
        suffix = re.search(r"  \[[^\]]*\]$", self.head()).group()
        [line] = [ln for ln in self.ork("loops").splitlines() if ln.startswith("L1 ")]
        self.assertTrue(line.endswith(suffix))
        self.sql("UPDATE loops SET state='waiting:admission' WHERE id=1")
        self.assertTrue(self.head().endswith("  [mutation:off tdd:off waiting:admission]"))

    def test_no_flags_no_suffix(self):
        self.ork("plan-set", "j", "--loop", "loop.mutation.cmd=true")
        self.start(1)
        self.sql(self.BASELINE)
        self.assertEqual(self.show(1)["flags"], [])
        head = self.head()
        self.assertNotIn("[", head)
        self.assertRegex(head, r"updated \S+ \S+$")

    def test_only_the_header_carries_the_flags(self):
        self.start(1)
        lines = self.ork("loop", "show", "L1").splitlines()
        self.assertEqual(lines[1], "  dossier " + self.show(1)["dossier_path"])
        self.assertEqual([ln for ln in lines if "mutation:off" in ln], [lines[0]])

    def test_red_role_wording(self):
        text = " ".join(prompt.role_text("red").split())
        self.assertIn("Every criterion whose proof is not manual (test, cmd and output alike) needs at least one "
                      "test; ork's redcheck refuses red otherwise (T4).", text)
        self.assertNotIn("unless its `proof`", text)


class Issue97ShowAndStatus(harness.Steps):
    OFFSET = 5 * 3600 + 1800
    UTC_TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
    LOCAL_TS = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d")

    def setUp(self):
        super().setUp()
        self.env["TZ"] = "IST-5:30"

    def local(self, ts):
        t = calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")) + self.OFFSET
        return time.strftime("%Y-%m-%d %H:%M", time.gmtime(t))

    def step_and_round(self):
        aid = self.started()[0]
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.tick()
        self.round(1, 2)
        return aid

    def status_lines(self):
        return self.ork("status", "j").splitlines()

    def test_text_has_no_none_and_step_lines_omit_session_and_config_dir(self):
        self.step_and_round()
        text = self.ork("loop", "show", "L1")
        self.assertNotIn("None", text)
        lines = text.splitlines()
        [step] = [ln for ln in lines if ln.startswith("  u1 ")]
        self.assertNotIn("session ", step)
        self.assertNotIn("config dir", lines[lines.index(step) + 1])
        units = {u["seq"]: u for u in self.show()["units"]}
        [rnd] = [ln for ln in lines if ln.startswith("  u2 ")]
        self.assertIn(f"u2 round contract {units[2]['model']} ", rnd)
        self.assertIn(f"session {units[2]['session']}", rnd)
        self.assertIn(f"config dir {units[2]['config_dir']}", lines[lines.index(rnd) + 1])

    def test_times_are_local_in_the_loop_line_format(self):
        self.step_and_round()
        text = self.ork("loop", "show", "L1")
        self.assertIsNone(self.UTC_TS.search(text))
        first = text.splitlines()[0]
        for word in ("started", "updated"):
            self.assertRegex(first, rf"{word} \d{{4}}-\d\d-\d\d \d\d:\d\d(\s|$)")
        for u in self.show()["units"]:
            ended = self.local(u["ended"]) if u["ended"] else "-"
            self.assertIn(f"{self.local(u['started'])} -> {ended}", text)
            self.assertNotEqual(self.local(u["started"]), u["started"])
            self.assertRegex(self.local(u["started"]), self.LOCAL_TS)

    def test_json_keeps_stored_utc_and_keys(self):
        self.step_and_round()
        keys = {"seq", "kind", "role", "model", "session", "config_dir", "outcome", "usd", "tokens", "peak_bytes",
                "started", "ended", "compacted", "runner_build"}
        data = self.show()
        for u in data["units"]:
            self.assertEqual(set(u), keys)
            self.assertRegex(u["started"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        step = data["units"][0]
        self.assertEqual((step["model"], step["session"], step["config_dir"]), (None, None, None))

    def test_parked_loop_waits_on_you_and_running_loop_is_running(self):
        aid = self.step_and_round()
        running = [ln for ln in self.status_lines() if ln.startswith("Running: ")]
        phase, state = self.loop_row()[:2]
        self.assertEqual(state, "running")
        self.assertEqual(running, [f"Running: L1 j T1 {phase}/running"])
        self.assertFalse([ln for ln in self.status_lines() if aid in ln])
        self.sql("UPDATE loops SET state='parked', park_reason='blocked-max'")
        lines = self.status_lines()
        self.assertIn(f"Waiting on you: L1 j T1 {phase}/parked (blocked-max)", lines)
        self.assertFalse([ln for ln in lines if ln.startswith("Running:")])
        self.assertFalse([ln for ln in lines if aid in ln])

    def test_done_and_cancelled_loops_print_no_loop_line(self):
        aid = self.step_and_round()
        for phase, state in (("done", "done"), ("red", "cancelled")):
            self.sql("UPDATE loops SET phase=?, state=?", phase, state)
            lines = self.status_lines()
            self.assertFalse([ln for ln in lines if " L1 " in f" {ln} " or ln.startswith("L1 ")])
            self.assertIn(f"Running: {aid} | {self.sql('SELECT note FROM attempts')[0][0] or ''} [live]", lines)


class Issue337ShowFails(harness.Steps):
    """#337: a `systemctl show` that fails says nothing about the unit, so its row stays open."""

    def fail_show(self, on=True):
        """Point ORK_SYSTEMCTL at a wrapper whose `show` exits 1, or back at the fake."""
        fake = self.bin("fake_systemctl.py")
        wrapper = os.path.join(self.d, "show-fails")
        with open(wrapper, "w") as f:
            f.write("#!/bin/sh\ncase \" $* \" in *\" show \"*) echo 'Failed to connect to bus' >&2; exit 1;; esac\n"
                    f"exec {fake} \"$@\"\n")
        os.chmod(wrapper, 0o755)
        self.env["ORK_SYSTEMCTL"] = wrapper if on else fake

    def lost(self):
        return self.sql("SELECT detail FROM events WHERE kind='unit-lost'")

    def test_running_step_survives_a_failing_show(self):
        marker = os.path.join(self.d, "hang")
        open(marker, "w").close()
        self.preflight()
        self.ork("plan-set", "j", "--loop",
                 f"loop.suite_junit_cmd=while [ -e {marker} ]; do sleep 0.1; done; {harness.JUNIT}")
        self.start(1, "start")
        self.tick()
        self.active("ork-L1-u1-c1")
        self.advance(20)
        self.fail_show()
        self.collect()
        self.tick()
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        self.assertEqual(self.lost(), [])
        self.assertEqual([c["args"] for c in self.calls("systemctl") if c["command"] == ["stop"]], [])
        self.fail_show(False)
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        os.remove(marker)
        self.wait_rc(1, 1)
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", "ok")])

    def test_dead_step_is_lost_once_show_answers(self):
        self.preflight()
        self.ork("plan-set", "j", "--loop", "loop.suite_junit_cmd=sleep 600")
        self.start(1, "start")
        self.tick()
        self.active("ork-L1-u1-c1")
        fakelib.kill_tree(self.state("units.json")["ork-L1-u1"]["pgid"])
        self.until(lambda: self.state("units.json").get("ork-L1-u1", {}).get("ActiveState") != "active",
                   "step scope ended")
        self.advance(20)
        self.fail_show()
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", None)])
        self.fail_show(False)
        self.collect()
        self.assertEqual(self.units(), [(1, "step", "start", "lost")])

    def test_running_round_survives_a_failing_show(self):
        self.scenario("contract", [{"hang": True}])
        self.start(1, "contract")
        self.tick()
        self.active("ork-L1-u1")
        self.advance(20)
        self.fail_show()
        self.tick()
        self.assertEqual([(u[1], u[3]) for u in self.units()], [("round", None)])
        self.assertEqual(self.lost(), [])

    def test_scope_tells_unknown_from_gone(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import ork; from orkloop.loop import systemd; print(systemd.loop_scope('nope'))")

        def scope():
            p = self.sh(sys.executable, "-I", "-c", code, os.path.join(os.path.dirname(harness.HERE), "scripts"))
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout.strip()
        self.assertEqual(scope(), "(False, False)")
        self.fail_show()
        self.assertEqual(scope(), "(None, False)")


if __name__ == "__main__":
    unittest.main()
