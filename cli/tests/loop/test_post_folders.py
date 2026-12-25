#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/post.py: the folder of an ended post step is removed some time after its end (#664).
Run: python3 -I cli/tests/loop/test_post_folders.py -v"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
import orkfork
from orkloop.loop import store


DAY = 86400
NOW = 100
ENDS = (("ok", None), ("failed", "exit 1; boom"), ("timeout", "timeout(1) exit 124"), ("lost", "no rc and the scope is gone"))
FILES = {"err.log": "boom\n", "handled": "", "memory": "", "out.json": "{}\n", "peak": "1\n", "prompt.txt": "", "rc": "0\n",
         "rows.json": "[]", "systemd-run.err": ""}
SERVICE = """import json, os, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import tick
folder, seen = sys.argv[2], []
for day in json.loads(sys.argv[3]):
    with open(os.environ["ORK_CLOCK"], "w") as f:
        f.write(str(day * 86400))
    tick.loop_tick()
    seen.append([day, [name for name in ("u1", "u2") if os.path.exists(os.path.join(folder, name))]])
print("SEEN " + json.dumps(seen))
"""


def stamp(day):
    return store.loop_ts(int(day * DAY))


class PostFolders(harness.Rounds):
    """The state folder of a runner on day NOW of a fake clock. The rows and folders are written by hand, as the runner leaves
    them, and nothing is started: a unit that the runner wants to start gets /bin/false for systemd-run."""

    def setUp(self):
        super().setUp()
        self.env["ORK_SYSTEMD_RUN"] = "/bin/false"
        self.set_clock(NOW * DAY)
        self.loops = os.path.join(self.env["ORK_STATE"], "loops")
        self.folder = os.path.join(self.loops, "L0")

    def unit(self, seq, ended, started=None, end=ENDS[0], files=FILES, path=None, loop=None, kind="step", role="post", unit=None):
        """The row of a unit that ended on day ended (None: it is open), and its folder with files (None: no folder)."""
        path = path or os.path.join(self.folder, f"u{seq}")
        outcome, error = end if ended is not None else (None, None)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, unit, dir, started, ended, outcome, error) VALUES(?,?,?,?,?,?,?,?,?,?)",
                 loop, seq, kind, role, unit or f"ork-L0-u{seq}", path, stamp(ended if started is None else started),
                 None if ended is None else stamp(ended), outcome, error)
        if files is not None:
            self.fill(path, files)
        return path

    def fill(self, path, files=FILES):
        os.makedirs(path)
        for name, text in files.items():
            fakelib.write_text(os.path.join(path, name), text)

    def run_tick(self):
        """One tick of the runner. It must not start a check of the sandbox in the background."""
        self.seed_check()
        out = self.ork("loop", "runner", "--once")
        self.assertNotIn("runs detached", out)
        return out

    def there(self, *seqs):
        """Those of the post steps seqs whose folder exists."""
        return [seq for seq in seqs if os.path.lexists(os.path.join(self.folder, f"u{seq}"))]

    def files(self, seq):
        return sorted(os.listdir(os.path.join(self.folder, f"u{seq}")))


class WhichFoldersGo(PostFolders):
    def test_the_old_ones_go_and_the_new_ones_stay(self):
        old, new = [], []
        for n, end in enumerate(ENDS):
            old += [10 + n, 20 + n]
            new += [30 + n, 40 + n]
            self.unit(10 + n, NOW - 90, end=end)
            self.unit(20 + n, NOW - 14.1, end=end)
            self.unit(30 + n, NOW - 6.9, end=end)
            self.unit(40 + n, NOW, end=end)
        self.assertEqual(self.there(*old, *new), old + new)
        self.run_tick()
        self.assertEqual(self.there(*old), [], "folders of steps that ended more than 14 days ago")
        self.assertEqual(self.there(*new), new, "folders of steps that ended less than 7 days ago")
        self.assertEqual({seq: self.files(seq) for seq in new}, {seq: sorted(FILES) for seq in new})

    def test_the_end_counts_and_not_the_start(self):
        self.unit(1, NOW - 1, started=NOW - 60)
        self.unit(2, NOW - 59, started=NOW - 60)
        self.run_tick()
        self.assertEqual(self.there(1, 2), [1])

    def test_many_folders(self):
        """The number of the folders does not matter, neither of the old ones nor of the new ones."""
        old, new = list(range(1, 151)), list(range(151, 301))
        for seq in old:
            self.unit(seq, NOW - 30, files={"rc": "0\n"})
        for seq in new:
            self.unit(seq, NOW - 2, files={"rc": "0\n"})
        self.run_tick()
        self.assertEqual(self.there(*old), [])
        self.assertEqual(self.there(*new), new)

    def test_what_a_killed_run_left_goes_too(self):
        """A folder that lost some or all of its files, and one that is gone already, between two whole ones."""
        self.unit(1, NOW - 30)
        self.unit(2, NOW - 30, files={"systemd-run.err": ""})
        self.unit(3, NOW - 30, files={})
        self.unit(4, NOW - 30, files=None)
        self.unit(5, NOW - 30)
        self.run_tick()
        self.assertEqual(self.there(1, 2, 3, 4, 5), [])

    def test_a_step_without_its_result_taken_keeps_its_folder(self):
        """Step 1 still runs, 2 and 3 ended while no runner was there: the tick takes their results, and their time begins."""
        self.unit(1, None, started=NOW - 60, files={"out.json": "", "rows.json": "[]"})
        self.put("units.json", {"ork-L0-u1": {"ActiveState": "activating", "Result": "success"}})
        self.unit(2, None, started=NOW - 60)
        self.unit(3, None, started=NOW - 60, files=dict(FILES, rc="1\n"))
        self.unit(4, NOW - 60)
        self.run_tick()
        self.assertEqual(self.there(1, 2, 3, 4), [1, 2, 3])
        rows = self.sql("SELECT seq, outcome, error, ended FROM loop_units WHERE seq<4 ORDER BY seq")
        self.assertEqual(rows, [(1, None, None, None), (2, "ok", None, stamp(NOW)), (3, "failed", "exit 1; boom", stamp(NOW))])
        self.set_clock((NOW + 6.9) * DAY)
        self.run_tick()
        self.assertEqual(self.there(1, 2, 3), [1, 2, 3])
        self.set_clock((NOW + 14.1) * DAY)
        self.run_tick()
        self.assertEqual(self.there(1, 2, 3), [1])

    def test_no_other_folder_goes(self):
        """The folders of loops, of rechecks and of claim rounds, one that no row knows, and that of another state folder."""
        self.unit(1, NOW - 60)
        other = os.path.join(self.d, "other", "loops", "L0", "u2")
        kept = [self.unit(1, NOW - 60, path=os.path.join(self.loops, "L1", "u1"), loop=1, role="verify", unit="ork-L1-u1"),
                self.unit(2, NOW - 60, path=os.path.join(self.loops, "L1", "u2"), loop=1, kind="round", role="green", unit="ork-L1-u2"),
                self.unit(1, NOW - 60, path=os.path.join(self.loops, "R", "u1"), role="recheck", unit="ork-R-u1"),
                self.unit(1, NOW - 60, path=os.path.join(self.loops, "L1", "claim1-1"), kind="round", role="claim_verify", unit="ork-claim1-1"),
                self.unit(2, NOW - 60, path=other),
                os.path.join(self.folder, "u77")]
        self.fill(kept[-1])
        self.run_tick()
        self.assertEqual(self.there(1), [])
        self.assertEqual([path for path in kept if not os.path.exists(os.path.join(path, "out.json"))], [], "these are gone or emptied")

    def other_units(self, seq, ended):
        """The rows of a recheck, a claim round and a verify step of loop 1 that have the number seq too."""
        self.unit(seq, ended, files=None, path=os.path.join(self.loops, "R", f"u{seq}"), role="recheck", unit=f"ork-R-u{seq}")
        self.unit(seq, ended, files=None, path=os.path.join(self.loops, "L1", f"claim{seq}-1"), kind="round", role="claim_verify",
                  unit=f"ork-claim{seq}-1")
        self.unit(seq, ended, files=None, path=os.path.join(self.loops, "L1", f"u{seq}"), loop=1, role="verify", unit=f"ork-L1-u{seq}")

    def test_only_the_end_of_the_post_step_itself_counts(self):
        """Units of other roles share the numbers of the post steps. Their rows were written before (1, 3, 5) or after
        (2, 4, 6) that of the post step. Steps 1 and 2 are young, 3 and 4 run, 5 and 6 are old."""
        running = {"out.json": "", "rows.json": "[]"}
        self.put("units.json", {f"ork-L0-u{seq}": {"ActiveState": "activating", "Result": "success"} for seq in (3, 4)})
        for seq, ended, others, files in ((1, NOW - 1, NOW - 60, FILES), (3, None, NOW - 60, running), (5, NOW - 60, NOW - 1, FILES)):
            self.other_units(seq, others)
            self.unit(seq, ended, started=NOW - 60, files=files)
            self.unit(seq + 1, ended, started=NOW - 60, files=files)
            self.other_units(seq + 1, others)
        self.run_tick()
        self.assertEqual(self.there(1, 2, 3, 4, 5, 6), [1, 2, 3, 4])
        self.assertEqual({seq: self.files(seq) for seq in (1, 2, 3, 4)},
                         {1: sorted(FILES), 2: sorted(FILES), 3: sorted(running), 4: sorted(running)})

    def test_a_state_folder_that_was_copied(self):
        """The rows name the place the state folder was copied from. The folders of the copy go when they are due, and nothing
        goes at the old place."""
        old = [self.unit(seq, ended, path=os.path.join(self.d, "other", "loops", "L0", f"u{seq}"))
               for seq, ended in ((1, NOW - 60), (2, NOW - 1))]
        for seq in (1, 2):
            self.fill(os.path.join(self.folder, f"u{seq}"))
        self.run_tick()
        self.assertEqual(self.there(1, 2), [2])
        self.assertEqual([sorted(os.listdir(path)) for path in old], [sorted(FILES)] * 2)


class WhenTheyGo(PostFolders):
    def test_a_runner_that_works_for_weeks(self):
        """One process makes all the ticks. Step 1 ended on day 100 and step 2 on day 110."""
        self.unit(1, NOW)
        self.unit(2, NOW + 10)
        self.seed_check()
        days = [NOW, NOW + 1, NOW + 6, NOW + 15, NOW + 16, NOW + 25]
        p = orkfork.run([os.path.dirname(harness.ORK), self.folder, json.dumps(days)], self.env, code=SERVICE)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("runs detached", p.stdout + p.stderr)
        [seen] = [json.loads(line[5:]) for line in p.stdout.splitlines() if line.startswith("SEEN ")]
        self.assertEqual(seen, [[100, ["u1", "u2"]], [101, ["u1", "u2"]], [106, ["u1", "u2"]], [115, ["u2"]], [116, ["u2"]], [125, []]])

    def test_while_the_last_runner_check_failed(self):
        self.unit(1, NOW - 60)
        self.unit(2, NOW - 1)
        fakelib.write_text(os.path.join(self.env["ORK_STATE"], "runner-check.json"), json.dumps(
            {"ok": False, "failed": ["round setup"], "ts": "x", "cli": self.cli_identity(), "enableWeakerNestedSandbox": False}))
        self.assertIn("the last `ork loop runner --check` did not pass (round setup)", self.run_tick())
        self.assertEqual(self.there(1, 2), [2])

    def test_while_the_queue_is_drained(self):
        self.unit(1, NOW - 60)
        self.unit(2, NOW - 1)
        self.ork("loop", "drain")
        self.run_tick()
        self.assertEqual(self.there(1, 2), [2])

    def test_one_that_cannot_be_removed_stops_nothing(self):
        """The first folder is locked. The others go, the runner starts the next post step, and a later tick tries again."""
        for seq in (1, 2, 3):
            self.unit(seq, NOW - 60)
        self.sql("INSERT INTO outbox(kind, payload, state, attempts, next_at, ts) VALUES('notify', ?, 'pending', 0, ?, 'x')",
                 json.dumps({"reason": "a message"}), stamp(NOW))
        locked = os.path.join(self.folder, "u1")
        fakelib.write_text(os.path.join(locked, "in", "left.txt"), "left")
        try:
            os.chmod(os.path.join(locked, "in"), 0)
            os.chmod(locked, 0o500)
            self.run_tick()
            self.assertEqual(self.there(2, 3), [])
            self.assertEqual(self.sql("SELECT seq FROM loop_units WHERE role='post' ORDER BY seq"), [(1,), (2,), (3,), (4,)])
        finally:
            subprocess.run(["chmod", "-R", "u+rwx", self.folder], check=False, capture_output=True)
        self.set_clock((NOW + 2) * DAY)
        self.run_tick()
        self.assertEqual(self.there(1), [])


class WhatStays(PostFolders):
    def rows(self, table):
        return self.sql(f"SELECT rowid, * FROM {table} ORDER BY rowid")

    def test_the_rows_stay_and_the_commands_work(self):
        self.start(1)
        self.sql("UPDATE loops SET phase='done', state='cancelled'")
        self.sql("DELETE FROM outbox")
        self.sql("INSERT INTO outbox(kind, loop, payload, state, attempts, next_at, ts) VALUES('render', 1, '{}', 'done', 1, ?, 'x')",
                 stamp(NOW - 60))
        for seq, end in enumerate(ENDS, 1):
            self.unit(seq, NOW - 60, end=end)
            self.sql("INSERT INTO events VALUES('2026-01-01 00:00', NULL, 'post', 'unit-start', ?)", f"u{seq} step post: outbox 1")
        before = {table: self.rows(table) for table in ("loop_units", "outbox", "events")}
        self.run_tick()
        self.assertEqual(self.there(1, 2, 3, 4), [])
        self.assertEqual(self.rows("loop_units"), before["loop_units"])
        self.assertEqual(self.rows("outbox"), before["outbox"])
        self.assertEqual(self.rows("events")[:len(before["events"])], before["events"])
        for argv in (["loop", "show", "L1"], ["loop", "show", "L1", "--json"], ["loops"], ["loops", "--json"], ["status"], ["log"],
                     ["watchdog"], ["handoff"], ["plan-show", "j"]):
            with self.subTest(command=argv):
                self.assertNotIn("Traceback", self.ork(*argv))


if __name__ == "__main__":
    unittest.main()
