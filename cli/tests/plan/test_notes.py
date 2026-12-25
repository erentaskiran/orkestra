#!/usr/bin/env python3
"""Tests for scripts/orkloop/plan/notes.py.
Run: python3 -I tests/plan/test_notes.py -v"""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Decisions(harness.Base):
    def test_uses_lists_running_attempts(self):
        self.ork("task-add", "j", "1", "--title", "a", "--accept", "true", "--uses", "D1,D3")
        self.ork("task-add", "j", "2", "--title", "b", "--accept", "true", "--uses", "D2")
        at = self.start(1, dispatch=False)
        out = self.ork("uses", "j", "D3")
        self.assertIn(at["attempt"], out)
        self.assertNotIn("T2", out)


class Programs(harness.Base):
    def test_program_decisions_bind_jobs_and_order_them(self):
        self.ork("program-new", "tm", "--title", "translator milestones")
        self.assertIn("P1", self.ork("decide", "tm", "100% coverage", "--by", "user"))
        self.assertIn("already recorded", self.ork("decide", "tm", "100% coverage"))
        self.ork("note", "tm", "pitfall", "Cargo.lock is stale")
        self.ork("plan-new", "Second", "--id", "k")
        self.ork("plan-set", "j", "--program", "tm")
        self.ork("plan-set", "k", "--program", "tm", "--after-jobs", "j", "--repo", self.repo, "--landing", "pr",
                 "--suite", "true", "--done-cond", "x")
        self.ork("plan-move", "k", "next")
        self.ork("preflight", "k")
        self.ork("task-add", "k", "1", "--title", "k1", "--accept", "false", "--uses", "P1")
        show = self.ork("plan-show", "k")
        self.assertIn("P1 100% coverage", show)
        self.assertIn("pitfall: Cargo.lock is stale", show)
        self.assertNotIn("k T1", self.ork("ready"))
        self.assertIn("comes after j", self.ork("attempt-new", "k", "1", code=3))
        self.assertIn("k waits for j", self.ork("status"))
        self.assertIn("k T1", self.ork("uses", "tm", "P1"))
        self.assertIn("- k | next", self.ork("program-show", "tm"))
        self.task(1)
        self.ork("land", self.through_review(1)["attempt"])
        self.ork("close", "j")
        self.assertIn("k T1", self.ork("ready"))


class Issue249DecisionAuthor(harness.Base):
    """#249: a decision recorded without --by is the orchestrator's; --by user makes it the user's."""

    def sql(self, q, *args):
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        try:
            r = c.execute(q, args).fetchall()
            c.commit()
            return r
        finally:
            c.close()

    def author(self, ident, show=("plan-show", "j")):
        [line] = [ln for ln in self.ork(*show).splitlines() if ln.startswith(f"- {ident} ")]
        return line.split(" | by: ")[1].split(" | ")[0]

    def decided(self):
        return [ln for ln in self.ork("status").splitlines() if ln.startswith("Decided for you: ")]

    def replaced(self):
        return self.sql("SELECT COUNT(*) FROM events WHERE kind='decision-replaced'")[0][0]

    def rows(self):
        return self.sql("SELECT n, text, by FROM decisions WHERE job='j' ORDER BY n")

    def test_default_is_the_orchestrators(self):
        self.ork("decide", "j", "use sqlite")
        self.ork("decide", "j", "keep the cli", "--by", "user")
        self.assertEqual((self.author("D1"), self.author("D2")), ("orkestra", "user"))
        self.assertEqual(self.rows(), [(1, "use sqlite", "orkestra"), (2, "keep the cli", "user")])
        self.assertEqual(self.decided(), ["Decided for you: j D1 use sqlite"])
        handoff = self.ork("handoff")
        self.assertIn("decided for the user: D1 use sqlite", handoff)
        self.assertNotIn("keep the cli", handoff)

    def test_other_author_is_stored_as_given(self):
        self.ork("decide", "j", "picked at night", "--by", "orkestra (full send)")
        self.assertEqual(self.author("D1"), "orkestra (full send)")
        self.assertEqual(self.decided(), ["Decided for you: j D1 picked at night"])
        self.assertIn("decided for the user: D1 picked at night", self.ork("handoff"))

    def test_an_author_nobody_is_told_about_is_refused(self):
        self.ork("decide", "j", "use sqlite")
        for by in ("orchestrator", "User", "Orkestra", "orkestrator", "orkestra ()", "user (night)", ""):
            for args in (("new",), ("use sqlite", "--replace", "1")):
                with self.subTest(by=by, args=args):
                    self.assertIn("user when the user decided it, else orkestra", self.ork("decide", "j", *args, "--by", by, code=2))
        self.assertIn("--by 'orchestrator': user when the user decided it, else orkestra or \"orkestra (<mode>)\"",
                      self.ork("decide", "j", "new", "--by", "orchestrator", code=2))
        self.assertEqual(self.rows(), [(1, "use sqlite", "orkestra")])

    def test_plain_repeat_changes_nothing(self):
        self.ork("decide", "j", "use sqlite", "--by", "user")
        self.ork("decide", "j", "keep the cli")
        before = self.rows()
        self.assertEqual(self.ork("decide", "j", "use sqlite").strip(), "D1 (already recorded by user)")
        self.assertEqual(self.ork("decide", "j", "keep the cli", "--by", "user").strip(),
                         "D2 (already recorded by orkestra)")
        self.assertEqual(self.ork("decide", "j", "use sqlite", "--by", "orkestra (full send)").strip(),
                         "D1 (already recorded by user)")
        self.assertEqual(self.rows(), before)

    def test_replace_with_same_text_keeps_the_users_decision(self):
        self.ork("decide", "j", "use sqlite", "--by", "user")
        for by in ((), ("--by", "user")):
            self.assertEqual(self.ork("decide", "j", "use sqlite", "--replace", "1", *by).strip(), "D1 unchanged")
        self.assertEqual(self.author("D1"), "user")
        self.assertEqual(self.replaced(), 0)
        self.assertEqual(self.decided(), [])

    def test_replace_with_new_text(self):
        self.ork("decide", "j", "use sqlite", "--by", "user")
        self.assertIn("D1 (replaced; ork uses j D1", self.ork("decide", "j", "use postgres", "--replace", "1"))
        self.assertEqual(self.author("D1"), "orkestra")
        self.assertEqual(self.decided(), ["Decided for you: j D1 use postgres"])
        self.ork("decide", "j", "use mariadb", "--replace", "1", "--by", "user")
        self.assertEqual(self.author("D1"), "user")
        self.assertEqual(self.decided(), [])

    def test_replace_changes_only_the_author(self):
        self.ork("decide", "j", "use sqlite")
        out = self.ork("decide", "j", "use sqlite", "--replace", "1", "--by", "user")
        self.assertEqual(out.strip(), "D1 now by user")
        self.assertNotIn("ork uses", out)
        self.assertEqual(self.replaced(), 1)
        self.assertEqual(self.author("D1"), "user")
        self.assertEqual(self.decided(), [])

    def test_program_decisions(self):
        self.ork("program-new", "tm", "--title", "translator milestones")
        self.ork("plan-set", "j", "--program", "tm")
        self.ork("decide", "tm", "full coverage")
        self.ork("decide", "tm", "stdlib only", "--by", "user")
        show = ("program-show", "tm")
        self.assertEqual((self.author("P1", show), self.author("P2", show)), ("orkestra", "user"))
        self.assertEqual(self.decided(), ["Decided for you: tm P1 full coverage"])

    def test_stored_authors_are_not_rewritten(self):
        self.ork("decide", "j", "first")
        self.sql("INSERT INTO decisions VALUES('j', 2, 'old row', 'user', '2026-01-01 00:00')")
        self.ork("decide", "j", "third")
        self.ork("decide", "j", "first, again", "--replace", "1")
        self.assertEqual(self.sql("SELECT by FROM decisions WHERE job='j' AND n=2"), [("user",)])
        self.assertEqual(self.author("D2"), "user")

    def test_help_states_the_default(self):
        text = lambda *a: " ".join(self.ork(*a, "--help").split())
        self.assertIn("user: the user said it (default: orkestra)", text("decide"))
        self.assertIn("--by {user,orkestra}", text("loop", "say"))
        loop = text("loop")
        self.assertIn("add a note to a loop's dossier", loop)
        self.assertNotIn("user note", loop)


if __name__ == "__main__":
    unittest.main()
