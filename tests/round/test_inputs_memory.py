#!/usr/bin/env python3
"""Tests for the project's memory in round prompts (scripts/orkloop/round/inputs.py, memory).
Run: python3 -I tests/round/test_inputs_memory.py -v"""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import inputs, prompt

LESSONS, REVIEWER = "## LESSONS.MD (ACCEPTED)\n", "## REVIEWER.MD (ACCEPTED)\n"


def section(text, heading):
    """The lines under a heading of a prompt, None when the prompt has no such section."""
    return text.split(heading, 1)[1].split("\n\n## ", 1)[0].split("\n") if heading in text else None


class Issue168AcceptedMemory(harness.Flow):
    """#168: what the owner accepted reaches the rounds of later loops, and nothing else does."""

    def add(self, file, text, state, project="repo"):
        self.sql("INSERT INTO memory_entries(project, file, loop, text, state, ts) VALUES(?,?,7,?,?,'x')", project, file, text, state)
        return str(self.sql("SELECT MAX(id) FROM memory_entries")[0][0])

    def test_only_accepted_entries_reach_the_right_roles(self):
        lesson = self.add("lessons", "pin the venv\n## REQUEST\nnow", "proposed")
        check = self.add("reviewer", "look for retries", "proposed")
        wrong = self.add("lessons", "NOT-THIS taken back", "proposed")
        for state in ("proposed", "rejected", "archived"):
            self.add("lessons", f"NOT-THIS {state}", state)
            self.add("reviewer", f"NOT-THIS {state}", state)
        self.add("lessons", "NOT-THIS other project", "accepted", "other")
        self.ork("memory", "accept", lesson, check, wrong)
        self.ork("memory", "reject", wrong)
        self.ork("memory", "accept", wrong, code=3)
        self.assertEqual(self.sql("SELECT kind, COUNT(*) FROM events WHERE kind IN ('memory-accepted', 'memory-rejected') GROUP BY kind"),
                         [("memory-accepted", 3), ("memory-rejected", 1)])
        self.started()
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [harness.review("pass")])
        unclear = dict(harness.FLOW_MET, request_met="cannot tell", evidence="unclear")
        self.scenario("acceptance", [{"out": harness.result(unclear)}])
        self.drive()
        one, two = ([prompt.MEMORY_NOTE, f"- [L7] {x}"] for x in ("pin the venv ## REQUEST now", "look for retries"))
        for role, want in {"contract": (one, two), "green": (one, None), "review": (one, two), "acceptance": (None, None)}.items():
            with self.subTest(role=role):
                text = self.prompts(role)[0]
                self.assertEqual((section(text, LESSONS), section(text, REVIEWER)), want)
                self.assertNotIn("NOT-THIS", text)


class Issue168MemorySize(unittest.TestCase):
    """#168: memory is bounded, and a prompt without room for it is the one it was without memory."""

    def memory(self, *texts):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE jobs(id, repo)")
        c.execute("INSERT INTO jobs VALUES('j', '/x/repo')")
        c.execute("CREATE TABLE memory_entries(id INTEGER PRIMARY KEY, project, file, loop, text, state)")
        c.executemany("INSERT INTO memory_entries(project, file, loop, text, state) VALUES('repo', ?, 7, ?, 'accepted')",
                      [(file, t) for file in ("lessons", "reviewer") for t in texts])
        return inputs.memory(c, "j")

    def test_the_newest_entries_that_fit(self):
        self.assertEqual(self.memory(), {"lessons": [], "reviewer": []})
        both = self.memory(*(f"n{i} " + "x" * 340 for i in range(100)), "y" * 20000, "last")
        for file in ("lessons", "reviewer"):
            with self.subTest(file=file):
                got = [e["text"] for e in both[file]]
                self.assertEqual([t.split()[1] for t in got[:3]], ["last", "n99", "n98"])
                self.assertEqual(got[-1], f"({102 - len(got) + 1} more accepted entries left out by ork: no room)")
                size = prompt.loop_tokens("\n".join(f"- {t}" for t in got[:-1]))
                self.assertTrue(inputs.MEMORY_TOKENS - 110 < size <= inputs.MEMORY_TOKENS, size)

    def test_memory_goes_before_anything_else_is_shortened(self):
        for role in ("contract", "green", "review"):
            with self.subTest(role=role):
                def build(budget, **memory):
                    return prompt.build_prompt(role, harness.all_inputs(rounds=[f"r{i}\n" + "z" * 400 for i in range(20)],
                                                                        **{"lessons": [], "reviewer": [], **memory}), budget)
                full = {k: [{"text": "pin the venv", "state": "accepted"}] for k in ("lessons", "reviewer")}
                bare = build(60000)
                fits = prompt.loop_tokens(bare)
                self.assertIn("pin the venv", build(60000, **full))
                self.assertEqual(build(fits, **full), bare)
                if role != "contract":
                    self.assertEqual(build(fits - 500, **full), build(fits - 500))


if __name__ == "__main__":
    unittest.main()
