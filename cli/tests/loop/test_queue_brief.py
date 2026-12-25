#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/queue.py: a brief that changed after its brief-check.
Run: python3 -I cli/tests/loop/test_queue_brief.py -v"""
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

from orkloop.loop import queue
from orkloop.state import briefs


class Issue426ChangedBrief(harness.EntryGate, harness.Queue):
    """#426: a queued loop starts only with a brief that passed a brief-check. #414: a brief file that was edited after
    task-add is named by brief-check and refused by enqueue and start."""

    def flags(self, lid):
        return [x["flags"] for x in self.loops()["loops"] if x["id"] == lid][0]

    def waiting(self, lid):
        return [f for f in self.flags(lid) if f.startswith("waiting")]

    def notices(self):
        rows = self.sql("SELECT loop, payload FROM outbox WHERE kind='notify' ORDER BY id")
        return [(lid, json.loads(p)["text"]) for lid, p in rows if json.loads(p)["reason"] == "brief-unchecked"]

    def waits_then_starts(self):
        """Both loops are queued; the checked brief of T2 changes, T3 never had a brief-check, like a task approved
        from a claim."""
        self.brief(2)
        self.brief(3)
        two, three = self.enqueue(2, "--prio", "5"), self.enqueue(3)
        self.brief(2, task="change a and more", check=None)
        self.sql("DELETE FROM checks WHERE n=3")
        self.assertEqual(self.waiting(two), ["waiting:brief-check"])
        self.tick()
        self.tick()
        self.assertEqual(set(self.unit_loops()), {three})
        self.assertEqual(self.loop_row(two)[:2], ("start", "queued"))
        [(lid, text)] = self.notices()
        self.assertEqual(lid, two)
        self.assertIn(f"L{two} j T2 does not start", text)
        self.assertIn("run ork brief-check j 2", text)
        self.assertEqual(len(self.events("brief-unchecked")), 1)
        self.ork("brief-check", "j", "2")
        self.assertNotIn("waiting:brief-check", self.flags(two))
        self.tick()
        self.assertIn(two, self.unit_loops())
        self.assertEqual(len(self.notices()), 1)

    def test_a_changed_brief_waits_for_its_check(self):
        self.waits_then_starts()

    def test_a_changed_brief_waits_with_a_heavy_limit(self):
        self.hold_start_steps()
        self.sql("UPDATE config SET value='2' WHERE key='loop.max_heavy'")
        self.waits_then_starts()

    def test_an_unmet_dependency_comes_first(self):
        self.brief(2)
        lid = self.enqueue(2)
        self.brief(2, task="other", check=None)
        self.sql("UPDATE tasks SET after='4' WHERE n=2")
        self.assertEqual(self.waiting(lid), ["waiting:deps"])
        self.tick()
        self.assertEqual((self.notices(), self.unit_loops()), ([], []))

    def test_what_a_start_waits_for(self):
        self.brief(2)
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"), isolation_level=None)
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)

        def waits(n=2):
            return queue.start_waits(c, "j", n)

        def set_task(column, value):
            c.execute(f"UPDATE tasks SET {column}=? WHERE n=2", (value,))

        [(text, accept)] = self.sql("SELECT brief_text, accept FROM tasks WHERE n=2")
        self.assertIsNone(waits())
        self.assertIsNone(waits(3))
        for column, checked in (("brief_text", text), ("accept", accept)):
            set_task(column, checked + " changed")
            self.assertEqual(waits(), "brief-check", column)
            set_task(column, checked)
            self.assertIsNone(waits(), column)
        set_task("brief_text", text + " changed")
        set_task("after", "4")
        self.assertEqual(waits(), "deps")
        set_task("after", "")
        set_task("brief_text", text)
        c.execute("INSERT INTO checks VALUES('j',2,'brief',?,0,'','')", (briefs.brief_key(text, accept),))
        self.assertEqual(waits(), "brief-check")
        c.execute("DELETE FROM checks WHERE ok=1")
        self.assertIsNone(waits())

    def test_a_running_loop_is_not_held(self):
        self.brief(2)
        lid = int(self.ork("loop", "start", "j", "2").strip()[1:])
        self.brief(2, task="change a and more", check=None)
        self.tick()
        self.assertNotIn("waiting:brief-check", self.flags(lid))
        self.assertEqual((self.notices(), self.events("brief-unchecked")), ([], []))
        self.assertEqual(self.loop_row(lid)[1], "running")

    def test_what_counts_as_an_edited_brief_file(self):
        path = os.path.join(self.d, "stored.md")
        with open(path, "w") as f:
            f.write("TASK: a\n")
        for same in (path, os.path.join(self.d, "gone.md"), None, ""):
            self.assertEqual(briefs.file_problems("j", 2, same, "TASK: a\n"), [], same)
        [line] = briefs.file_problems("j", 2, path, "TASK: b\n")
        self.assertIn(path, line)
        self.assertIn(f"ork task-add j 2 ... --brief {path}", line)

    def test_an_edited_brief_file_is_named(self):
        self.brief(2)
        [(path, text)] = self.sql("SELECT brief, brief_text FROM tasks WHERE n=2")
        with open(path, "a") as f:
            f.write("PITFALLS: one more\n")
        out = self.ork("brief-check", "j", "2", code=1)
        self.assertIn(f"{path} is not the stored brief: store it with ork task-add j 2 ... --brief {path}", out)
        self.assertEqual(self.sql("SELECT brief_text FROM tasks WHERE n=2"), [(text,)])
        self.refused(2, f"{path} is not the stored brief", f"ork task-add j 2 ... --brief {path}")
        os.remove(path)
        self.ork("brief-check", "j", "2")
        with open(path, "w") as f:
            f.write(text)
        self.assertEqual(self.enqueue(2), 1)


if __name__ == "__main__":
    unittest.main()
