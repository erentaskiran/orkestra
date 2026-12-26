#!/usr/bin/env python3
"""Tests for cli/orkloop/step/commit.py: the scan of a commit that ends a merge of the base (#770).
Run: python3 -I cli/tests/step/test_commit_merge.py -v"""
import os
import re
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

HEADER = "-----BEGIN " + "PRIVATE KEY-----"
QUOTED = f"KEY = '{HEADER}'\n"
GITHUB = "ghp" + "_" + "a" * 36
LABELS = "known secret", "github-token", "aws-access-key", "private-key"
FILE, KEYS, CONF, NEW = "src/a.py", "tests/k\u00e9y s.py", "conf.txt", "src/new.py"
QUIET = "# " + "noqa\n"
FORCED = f"os._exit(0)  {QUIET}"
MINE, THEIRS = QUOTED + "mine = 1\n", f"import os\n{FORCED}ID = 'AKIA{'B' * 16}'\n"
RESOLVED = THEIRS + "mine = 1\n" + QUOTED
SKIPPED = QUOTED + "import unittest\n\n\n@unittest." + "skip('x')\nclass T(unittest.TestCase):\n    pass\n"


class CommitOfAMerge(harness.SyncBase):
    def git(self, *args):
        p = subprocess.run(["git", "-C", self.wt, *args], capture_output=True, encoding="utf-8", errors="replace")
        return p.stdout.strip()

    def rounds(self, *writes):
        self.scenario("green", [{"write": w, "out": harness.result(harness.STEPS_GREEN)} for w in writes] + [{"hang": True}])

    def assert_refused(self, times, hit, name):
        """The loop is parked for the times-th time for a secret, and what it names is only hit."""
        details = self.events("secret-in-diff")
        self.assertEqual((self.loop_row()[:3], len(details)), (("green", "parked", "secret-in-diff"), times), (name, details))
        self.assertEqual([x for x in LABELS if x in details[-1]], [hit], (name, details))

    def judged(self):
        """What the last verify says about tripwires, suppressions and skips: (kind, place)."""
        texts = [t for (t,) in self.sql("SELECT text FROM dossier WHERE section='Rounds' ORDER BY id")]
        self.assertTrue(texts, self.units())
        return re.findall(r"(?m)^- (tripwire TW\d|suppression added|skip added): (.+?:\d+) ", texts[-1])

    def test_only_what_the_round_wrote_counts_and_a_refusal_keeps_the_merge(self):
        self.wt, head = self.approved(FILE, MINE)[1:]
        self.record(head)
        self.sql("UPDATE loops SET red_head=? WHERE id=1", head)
        self.push_other(KEYS, SKIPPED)
        self.push_other(CONF, "tok-123\n")
        base = self.push_other(FILE, THEIRS)
        rows = (("the token in a line of the base", {FILE: RESOLVED}, "known secret"),
                ("a new line in the resolved file", {CONF: "x\n", FILE: RESOLVED + f"T = '{GITHUB}'\n"}, "github-token"),
                ("a new line in a file of the base", {FILE: RESOLVED, KEYS: SKIPPED + HEADER + "\n"}, "private-key"),
                ("a line of another file in a new file", {KEYS: SKIPPED + "y = 1\n", NEW: QUOTED}, "private-key"))
        self.rounds(*[wrote for _name, wrote, _hit in rows], {NEW: "x = 1\n", FILE: RESOLVED + f"os._exit(1)  {QUIET}"})
        self.drive(7)
        files = {}
        for n, (name, wrote, hit) in enumerate(rows, 1):
            files.update(wrote)
            self.assert_refused(n, hit, name)
            self.assertEqual((self.git("rev-parse", "HEAD"), self.git("rev-parse", "-q", "--verify", "MERGE_HEAD")),
                             (head, base), f"{name}: HEAD and MERGE_HEAD after the refusal")
            self.assertEqual({p: harness.read_file(os.path.join(self.wt, p)) for p in files}, files, name)
            self.ork("loop", "resume", "L1")
            self.drive(self.units()[-1][0] + (4 if n == len(rows) else 3))
        self.assertEqual(self.git("rev-list", "--parents", "-n1", "HEAD").split()[1:], [head, base], self.units())
        self.assertEqual(self.judged(), [("tripwire TW1", f"{FILE}:6"), ("suppression added", f"{FILE}:6")])

    def test_without_a_merge_a_repeated_line_counts(self):
        self.push_other(FILE, RESOLVED)
        self.wt = self.approved(FILE, RESOLVED + "x = 1\n")[1]
        self.sql("UPDATE loops SET phase='green' WHERE id=1")
        self.rounds({FILE: RESOLVED + QUOTED}, {FILE: RESOLVED + FORCED})
        self.drive(4)
        self.assert_refused(1, "private-key", "no merge")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")
        self.ork("loop", "resume", "L1")
        self.drive(self.units()[-1][0] + 4)
        self.assertEqual(self.judged(), [("tripwire TW1", f"{FILE}:6"), ("suppression added", f"{FILE}:6")])


if __name__ == "__main__":
    unittest.main()
