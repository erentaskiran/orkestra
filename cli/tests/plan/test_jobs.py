#!/usr/bin/env python3
"""Tests for cli/orkloop/plan/jobs.py.
Run: python3 -I cli/tests/plan/test_jobs.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Plans(harness.Base):
    def test_next_gate_and_open_on_first_attempt(self):
        self.ork("plan-new", "Other", "--id", "o")
        self.assertIn("missing done_cond, repo, suite", self.ork("plan-move", "o", "next", code=3))
        self.ork("task-add", "o", "1", "--title", "x", "--accept", "true")
        self.ork("attempt-new", "o", "1", code=3)
        self.task(1)
        self.start(1)
        self.assertIn("(j · open)", self.ork("plan-show", "j"))

    def test_plan_new_with_a_wrong_repository_makes_no_job(self):
        self.env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(self.d)
        for wrong in ("nowhere", "home"):
            os.makedirs(os.path.join(self.d, "home"), exist_ok=True)
            out = self.ork("plan-new", "Other", "--id", "o", "--repo", os.path.join(self.d, wrong), "--suite", "true", code=2)
            self.assertIn(f"{os.path.join(self.d, wrong)} is not a git repository that git can use; job o is not made\nfatal: ", out)
        self.assertIn('"id": "o"', self.ork("plan-new", "Other", "--id", "o", "--repo", self.repo, "--suite", "true"))
        folder = os.path.join(self.repo, "folder")
        os.makedirs(folder)
        self.assertIn('"id": "p"', self.ork("plan-new", "Folder of a repository", "--id", "p", "--repo", folder, "--suite", "true"))

    def test_decisions_notes_and_status(self):
        self.assertEqual(self.ork("decide", "j", "use sqlite").strip(), "D1")
        self.ork("decide", "j", "picked by me", "--by", "orkestra (full send)")
        self.ork("decide", "j", "use postgres", "--replace", "1")
        q = self.ork("note", "j", "question", "which port?").strip()
        self.ork("note", "j", "followup", "rename helper", "--source", "src/m.txt:1")
        show = self.ork("plan-show", "j")
        self.assertIn("D1 use postgres", show)
        self.assertIn("was: use sqlite", show)
        self.assertIn("which port?", show)
        status = self.ork("status")
        self.assertIn("Decided for you: j D2 picked by me", status)
        self.assertIn("Waiting on you: j " + q, status)
        self.ork("note-close", "j", q, "--reason", "8080")
        self.assertNotIn("which port?", self.ork("plan-show", "j").split("## Log")[0])
        self.assertIn("next", self.ork("plans"))

    def test_run(self):
        self.ork("run-start", "--mode", "night", "--until", "08:00", "--when-dry", "stop")
        self.ork("run-note", "service", "npm run dev | http://localhost:3000 | pid 42")
        self.ork("run-end", "--brief", "all good")
        out = self.ork("run-show")
        self.assertIn("night", out); self.assertIn("pid 42", out); self.assertIn("all good", out)


if __name__ == "__main__":
    unittest.main()
