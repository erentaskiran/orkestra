#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/post.py: a new post step beside the folders of later steps, after an older ork.db was put back (#675).
Run: python3 -I cli/tests/loop/test_post_leftover.py -v"""
import json
import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import store, tick


T0 = 1_000_000
OLD = {"c1/peak": "8192\n", "c1/rc": "0\n", "err.log": "old error\n", "gate_closed": "", "handled": "1\n2\n3\n",
       "memory": "1024\noom 1\noom_kill 1\n", "out.json": '{"event": "pass", "detail": "old"}\n', "peak": "4096\n", "prompt.txt": "",
       "rc": "0\n", "rows.json": "[1]", "systemd-run.err": "old reason\n"}


class Issue675PostStep(harness.Rounds):
    """#675: the rows of ork.db end before the folders below loops/L0 do. With /bin/false for systemd-run nothing runs, so a
    step has only what its folder held before and what the test writes there."""

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.d, "said.log")
        self.orks(["config-set", "notify.cmd", f'echo "$ORK_NOTIFY_REASON" >> {self.log}'],
                  ["config-set", "memory.sync_cmd", f"echo synced >> {self.log}"])
        self.seed_check()
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()

    def nothing_runs(self):
        patch = mock.patch.dict(os.environ, ORK_SYSTEMD_RUN="/bin/false")
        patch.start()
        self.addCleanup(patch.stop)

    def leave(self, *seqs, **files):
        """The folders of post steps that ended after the copy of ork.db was made."""
        for seq in seqs:
            folder = self.udir(0, seq)
            shutil.rmtree(folder, ignore_errors=True)
            os.makedirs(os.path.join(folder, "c1"))
            for name, text in {**OLD, **files}.items():
                with open(os.path.join(folder, name), "w") as f:
                    f.write(text)

    def held(self, folder):
        """The text of each file below folder by its path there."""
        paths = [os.path.join(top, name) for top, _, names in os.walk(folder) for name in names]
        return {os.path.relpath(path, folder): harness.read_file(path) for path in paths}

    def add(self, kind, attempts=0, **payload):
        self.sql("INSERT INTO outbox(kind, payload, state, attempts, next_at, ts) VALUES(?, ?, 'pending', ?, ?, 'x')",
                 kind, json.dumps(payload), attempts, store.loop_ts(T0))

    def tick_at(self, t):
        self.set_clock(T0 + t)
        tick.loop_tick()

    def steps(self):
        return self.sql("SELECT outcome, error, peak_bytes FROM loop_units WHERE role='post' ORDER BY id")

    def outbox(self):
        return self.sql("SELECT kind, state, attempts FROM outbox ORDER BY id")

    def folder(self):
        return self.sql("SELECT dir FROM loop_units WHERE role='post' ORDER BY id DESC LIMIT 1")[0][0]

    def test_a_running_step_stays_open_beside_an_old_rc(self):
        self.nothing_runs()
        for rc in ("0\n", "1\n", "124\n"):
            with self.subTest(rc=rc):
                self.sql("DELETE FROM loop_units")
                self.sql("DELETE FROM outbox")
                shutil.rmtree(os.path.dirname(self.udir(0, 1)), ignore_errors=True)
                self.leave(1, 2, 3, rc=rc)
                self.add("notify", reason="first")
                self.tick_at(0)
                self.add("notify", reason="second")
                self.tick_at(0)
                self.tick_at(1)
                self.assertEqual(self.steps(), [(None, None, None)], "a post step still runs, and it is the only one")
                self.assertEqual(self.outbox(), [("notify", "pending", 1), ("notify", "pending", 0)])

    def test_an_old_folder_that_takes_no_change_gives_no_result(self):
        """Whether a step starts then or not, none ends with what the folder says."""
        self.nothing_runs()
        self.leave(1)
        self.add("notify", reason="first")
        os.chmod(self.udir(0, 1), 0o500)
        try:
            self.tick_at(0)
            self.tick_at(1)
        finally:
            if os.path.exists(self.udir(0, 1)):
                os.chmod(self.udir(0, 1), 0o700)
        self.assertEqual([step for step in self.steps() if step != (None, None, None)], [])
        self.assertEqual([(kind, state) for kind, state, _ in self.outbox()], [("notify", "pending")])

    def test_a_step_that_never_started_is_lost_without_the_old_reasons(self):
        self.nothing_runs()
        self.leave(1, 2)
        self.add("notify", reason="first")
        self.tick_at(0)
        self.tick_at(60)
        self.assertEqual(self.steps(), [("lost", "no rc and the scope is gone", None), (None, None, None)])
        self.assertEqual(self.outbox(), [("notify", "pending", 1)], "a step that never started is no attempt")

    def test_a_failed_step_counts_for_a_row_that_an_old_step_handled(self):
        self.nothing_runs()
        self.leave(1)
        self.add("render", attempts=4)
        self.tick_at(0)
        for name, text in (("out.json", ""), ("err.log", "new error\n"), ("rc", "1\n")):
            with open(os.path.join(self.folder(), name), "w") as f:
                f.write(text)
        self.tick_at(1)
        [(outcome, error, peak), *_] = self.steps()
        self.assertEqual((outcome, error, peak), ("failed", "exit 1; new error", None))
        self.assertEqual(self.outbox()[0], ("render", "failed", 5))

    def test_the_step_does_its_own_work_and_ends_with_its_own_result(self):
        self.leave(1, 2, 3)
        self.add("notify", reason="first")
        self.add("sync")
        self.tick_at(0)
        rc = os.path.join(self.folder(), "rc")
        self.until(lambda: harness.read_file(rc).endswith("\n"), "rc of the new post step")
        self.tick_at(1)
        self.assertEqual(harness.read_file(self.log), "first\nsynced\n")
        self.assertEqual([outcome for outcome, _, _ in self.steps()], ["ok"])
        self.assertEqual(self.outbox(), [("notify", "done", 1), ("sync", "done", 1)])

    def test_the_folder_of_a_step_that_ork_db_knows_is_left_alone(self):
        self.nothing_runs()
        self.leave(1, 2, 3)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started, ended, outcome)"
                 " VALUES(NULL, 1, 'step', 'post', 'ork-L0-u1', ?, ?, ?, 'ok')", self.udir(0, 1), store.loop_ts(T0), store.loop_ts(T0))
        self.add("notify", reason="first")
        self.tick_at(0)
        self.tick_at(1)
        self.assertEqual([outcome for outcome, _, _ in self.steps()], ["ok", None])
        self.assertNotEqual(self.folder(), self.udir(0, 1))
        self.assertEqual(self.held(self.udir(0, 1)), OLD)


if __name__ == "__main__":
    unittest.main()
