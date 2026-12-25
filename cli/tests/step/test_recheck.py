#!/usr/bin/env python3
"""Tests for cli/orkloop/step/recheck.py.
Run: python3 -I cli/tests/step/test_recheck.py -v"""
import contextlib
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import store
from orkloop.round import dirs
from orkloop.state import core
from orkloop.step import mutation, proofrun, recheck, redphase, verify


class Issue432Step(harness.LoopJob):
    def answer(self, took, rc=None, err=None, raised=None):
        def run_proof(c, ctx, repo, sha, cmd, limit_min=None):
            self.assertEqual(limit_min, 10)
            if raised:
                raise raised
            ctx["proof_s"] = took
            return err, 1, rc, "", False
        with mock.patch.object(proofrun, "run_proof", run_proof):
            return recheck.run_in(None, {}, "repo", "cmd")("sha")

    def test_the_answers(self):
        self.assertEqual(self.answer(1, 0)[0], "passed")
        self.assertEqual(self.answer(1, 1)[0], "red")
        self.assertEqual(self.answer(600, 124)[0], "stopped")
        self.assertEqual(self.answer(630, 137, "it was killed")[0], "stopped")
        self.assertEqual(self.answer(5, 137, "it was killed"), ("none", 5, "it was killed"))
        self.assertEqual(self.answer(0, raised=core.Failed("out of memory: x")), ("none", 0, "out of memory: x"))

    def test_the_limit_and_the_time_are_those_of_the_proof_alone(self):
        clock, seen = [0], []

        def setup(c, ctx, trial):
            seen.append(ctx["cfg"]["loop.step_timeout_min"])
            clock[0] += 900
            ctx["k"] = 1

        def command(ctx, k, kind, trial, cmd, junit_dir=None):
            seen.append(ctx["cfg"]["loop.step_timeout_min"])
            clock[0] += 7
            return 137
        ctx = {"loop": {"id": None}, "unit": {"dir": self.d}, "cfg": {"loop.step_timeout_min": "1"}}
        with mock.patch.object(verify, "trial", lambda *a: contextlib.nullcontext(self.d)), \
                mock.patch.object(redphase, "setup_trial", setup), \
                mock.patch.object(redphase.steps, "step_command", command), \
                mock.patch.object(mutation, "env_hash", lambda t: ""), \
                mock.patch.object(store, "loop_clock", lambda: clock[0]):
            answer = recheck.run_in(None, ctx, "repo", "cmd")("sha")
        self.assertEqual((answer[0], answer[1]), ("none", 7))
        self.assertEqual([float(x) for x in seen], [1, 10])
        self.assertEqual((ctx["k"], ctx["cfg"]), (2, {"loop.step_timeout_min": "1"}))

    def test_names(self):
        self.assertEqual((dirs.owner(None), dirs.owner(3)), ("R", "L3"))
        self.assertIn("run it as R", self.ork("loop", "step", "L1", "recheck", "--unit", "1", code=2))
        self.assertIn("no recheck step u1", self.ork("loop", "step", "R", "recheck", "--unit", "1", code=2))


if __name__ == "__main__":
    unittest.main()
