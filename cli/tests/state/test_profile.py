#!/usr/bin/env python3
"""Tests for cli/orkloop/state/profile.py.
Run: python3 -I cli/tests/state/test_profile.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Config(harness.Base):
    def test_profile(self):
        self.assertIn("no profile yet", self.ork("config-show"))
        self.ork("config-set", "model.review", "claude-opus-5-5")
        self.ork("config-set", "nope", "x", code=2)
        out = self.ork("config-show")
        self.assertIn("model.review = claude-opus-5-5", out)
        self.assertIn("model.lookup = (default)", out)


if __name__ == "__main__":
    unittest.main()
