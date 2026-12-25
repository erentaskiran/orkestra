#!/usr/bin/env python3
"""Tests for cli/orkloop/brief/dispatch.py.
Run: python3 -I cli/tests/brief/test_dispatch.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.state import schema


class Dispatch(harness.Base):
    def test_attempts_from_before_the_upgrade_are_not_blocked(self):
        self.task(1)
        at = self.start(1, dispatch=False)
        sys.path.insert(0, os.path.dirname(harness.ORK))
        os.environ.update({k: v for k, v in self.env.items() if k.startswith("ORK_")})
        import importlib, ork
        importlib.reload(ork)
        c = schema.db()
        c.execute("UPDATE attempts SET collapsed=NULL WHERE id=?", (at["attempt"],))
        c.commit()
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.ork("review", at["attempt"], "--verdict", "pass")
        self.assertIn("MERGED", self.ork("land", at["attempt"]))

    def test_dispatch_needs_a_checked_brief(self):
        self.task(1)
        at = json.loads(self.ork("attempt-new", "j", "1"))
        self.assertIn("brief-check", self.ork("dispatch", at["attempt"], code=3))
        self.ork("brief-check", "j", "1")
        out = self.ork("dispatch", at["attempt"])
        self.assertIn("worker-rules.md completely before anything else", out)
        self.assertIn("No Co-Authored-By line", out)
        path = os.path.join(self.d, "briefs", "j", "T1.md")
        self.assertIn(f"Then read {path} completely", out)
        self.assertTrue(os.path.exists(path))
        self.assertIn(f"REPO: {at['wt']}", out)
        with open(self.brief, "a") as f:
            f.write("PITFALLS:\n- new\n")
        self.task(1)
        self.assertIn("brief-check", self.ork("dispatch", at["attempt"], code=3))

    def test_brief_survives_lost_tmp(self):
        self.task(1)
        os.remove(self.brief)
        at = self.start(1)
        with open(os.path.join(self.d, "briefs", "j", "T1.md")) as f:
            self.assertIn("TASK: add a file", f.read())
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])

    def test_land_needs_a_worker_dispatch(self):
        self.task(1)
        at = self.start(1, dispatch=False)
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "pass")
        self.assertIn("no worker was dispatched", self.ork("land", at["attempt"], code=3))

    def test_collapsed_attempt_lands_but_is_capped(self):
        self.task(1)
        self.task(2)
        at = json.loads(self.ork("attempt-new", "j", "1", "--collapse"))
        self.work(at["wt"], "src/t1.txt")
        self.ork("verify", at["attempt"])
        self.review(at["attempt"], "--verdict", "pass")
        self.assertIn("MERGED", self.ork("land", at["attempt"]))
        big = json.loads(self.ork("attempt-new", "j", "2", "--collapse"))
        self.work(big["wt"], "src/t2.txt", "".join(f"line {i}\n" for i in range(60)))
        self.assertIn("this is worker work", self.ork("verify", big["attempt"], code=1))


if __name__ == "__main__":
    unittest.main()
