#!/usr/bin/env python3
"""Tests for scripts/orkloop/plan/spec.py: which of the promises that replace each other is in force.
Run: python3 -I tests/plan/test_spec_chain.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


class Issue376Chain(harness.SpecBase):
    """S-2 replaces S-1, S-3 replaces S-2; S-4 is linked to none of them and always in force."""

    def setUp(self):
        super().setUp()
        self.new()
        self.add("S", "one")

    def chain(self, approve=()):
        for n, text in ((2, "two"), (3, "three")):
            if n in approve:
                self.approve()
            self.add("S", text, "--replaces", f"S-{n - 1}")
        self.add("S", "four")

    def in_force(self):
        """What approve would leave in force of the linked promises."""
        return [r[0] for r in self.q("SELECT id FROM promises WHERE state<>'dropped' AND ask IS NOT 'drop' AND id<>'S-4'"
                                     " ORDER BY n")]

    def refused(self, names, *args):
        before = self.rows()
        self.assertIn(f"drop {names} first", self.ork("spec", *args, code=3))
        self.assertEqual(self.rows(), before)

    def approved(self, pid):
        self.approve()
        self.assertEqual(self.in_force(), [pid])
        self.assertEqual(self.row(pid)["state"], "active")
        self.assertEqual(self.row("S-4")["state"], "active")

    def test_the_newest_is_in_force_until_it_is_dropped(self):
        self.chain(approve=(2,))
        self.assertEqual(self.in_force(), ["S-3"])
        for args in (("keep", "S-1"), ("accept", "S-1", "--why", "r"), ("keep", "S-2")):
            self.refused("S-3", *args)
        self.approved("S-3")

    def test_the_oldest_kept_holds_back_the_others(self):
        self.chain(approve=(2,))
        self.ork("spec", "drop", "S-3", "--why", "r")
        self.assertEqual(self.in_force(), [])
        self.ork("spec", "keep", "S-1")
        for pid in ("S-2", "S-3"):
            self.refused("S-1", "keep", pid)
        self.approved("S-1")

    def test_the_middle_one_kept_holds_back_both_ends(self):
        self.chain()
        self.ork("spec", "drop", "S-3", "--why", "r")
        self.ork("spec", "keep", "S-2")
        for pid in ("S-1", "S-3"):
            self.refused("S-2", "keep", pid)
        self.approved("S-2")

    def test_two_replacements_of_one_promise(self):
        self.add("S", "two", "--replaces", "S-1")
        self.ork("spec", "drop", "S-2", "--why", "r")
        self.ork("spec", "keep", "S-1")
        self.add("S", "three", "--replaces", "S-1")
        self.add("S", "four")
        self.refused("S-3", "keep", "S-2")
        self.approved("S-3")

    def test_the_walk_has_no_limit_and_turns_at_a_fork(self):
        for n in (1, 2, 3):
            self.add("S", "next", "--replaces", f"S-{n}")
        self.refused("S-4", "keep", "S-1")
        self.ork("spec", "drop", "S-4", "--why", "r")
        self.ork("spec", "keep", "S-1")
        for old in ("S-1", "S-5"):
            self.add("S", "fork", "--replaces", old)
        self.refused("S-6", "keep", "S-4")

    def test_an_approved_drop_leaves_the_rest_free(self):
        self.chain(approve=(2, 3))
        self.ork("spec", "drop", "S-3", "--why", "r")
        self.ork("spec", "keep", "S-2")
        self.ork("spec", "accept", "S-2", "--why", "r")
        self.ork("spec", "keep", "S-2")
        self.approved("S-2")
        self.assertEqual(self.row("S-1")["state"], "dropped")


if __name__ == "__main__":
    unittest.main()
