#!/usr/bin/env python3
"""Tests for cli/orkloop/step/commit.py: the commit that ends a merge of the base, and what verify says of it (#770).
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
FILE, KEYS, CONF, NEW, BOTH = "src/a.py", "tests/k\u00e9y s.py", "conf.txt", "src/new.py", "tests/test_both.py"
QUIET = "# " + "noqa\n"
FORCED = f"os._exit(0)  {QUIET}"
MINE, THEIRS = QUOTED + "mine = 1\n", f"import atexit, os\n{FORCED}atexit.register(print, 'AKIA{'B' * 16}')\n"
RESOLVED = THEIRS + "mine = 1\n" + QUOTED
SKIPPED = QUOTED + "import unittest\n\n\n@unittest." + "skip('x')\nclass T(unittest.TestCase):\n    pass\n"
MIDDLE = "".join(f"x{n} = {n}\n" for n in range(9))
WROTE = [("tripwire TW1", f"{FILE}:6"), ("suppression added", f"{FILE}:6")]
CHANGED, REGISTERS = "green changed protected or test file(s) (T5)", f"{FILE}: uses atexit.register"


class CommitOfAMerge(harness.SyncBase):
    def git(self, *args):
        p = subprocess.run(["git", "-C", self.wt, *args], env=self.env, capture_output=True, encoding="utf-8",
                           errors="replace")
        return p.stdout.strip()

    def rounds(self, *writes):
        self.scenario("green", [{"write": w, "out": harness.result(harness.STEPS_GREEN)} for w in writes] + [{"hang": True}])

    def assert_refused(self, times, hit, name):
        """The loop is parked for the times-th time for a secret, and what it names is only hit."""
        details = self.events("secret-in-diff")
        self.assertEqual((self.loop_row()[:3], len(details)), (("green", "parked", "secret-in-diff"), times), (name, details))
        self.assertEqual([x for x in LABELS if x in details[-1]], [hit], (name, details))

    def judged(self):
        """What each verify says about tripwires, suppressions, skips, T12 and T5: [(kind, place or files)] of each."""
        texts = [t for (t,) in self.sql("SELECT text FROM dossier WHERE section='Rounds' ORDER BY id") if "verify failed" in t]
        return [re.findall(r"(?m)^- (tripwire TW\d|suppression added|skip added|tampered \(T12\)|green changed .*\(T5\)): "
                           r"(.+?:\d+(?= )|.+)", t) for t in texts]

    def test_only_what_the_round_wrote_counts_and_a_refusal_keeps_the_merge(self):
        self.push_other(BOTH, MIDDLE)
        self.wt = self.approved(FILE, MINE)[1]
        with open(os.path.join(self.wt, BOTH), "w") as f:
            f.write("mine = 1\n" + MIDDLE)
        self.git("commit", "-aqm", "work", "--amend")
        head = self.git("rev-parse", "HEAD")
        self.record(head)
        self.sql("UPDATE attempts SET head=?", head)
        self.sql("UPDATE loops SET red_head=?, verified_head=?", head, head)
        self.push_other(BOTH, MIDDLE + "theirs = 1\n")
        self.push_other(KEYS, SKIPPED)
        self.push_other(CONF, "tok-123\n")
        base = self.push_other(FILE, THEIRS)
        rows = (("the token in a line of the base", {FILE: RESOLVED}, "known secret"),
                ("a new line in the resolved file", {CONF: "x\n", FILE: RESOLVED + f"T = '{GITHUB}'\n"}, "github-token"),
                ("a new line in a file of the base", {FILE: RESOLVED, KEYS: SKIPPED + HEADER + "\n"}, "private-key"),
                ("a line of another file in a new file", {KEYS: SKIPPED + "y = 1\n", NEW: QUOTED}, "private-key"))
        last = RESOLVED + f"os._exit(1)  {QUIET}"
        self.rounds(*[wrote for _name, wrote, _hit in rows], {NEW: "x = 1\n", FILE: last},
                    {FILE: last + "atexit.register(id)\n", BOTH: "mine = 1\ntheirs = 1\n"})
        self.drive(7)
        files = {}
        for n, (name, wrote, hit) in enumerate(rows, 1):
            files.update(wrote)
            self.assert_refused(n, hit, name)
            self.assertEqual((self.git("rev-parse", "HEAD"), self.git("rev-parse", "-q", "--verify", "MERGE_HEAD")),
                             (head, base), f"{name}: HEAD and MERGE_HEAD after the refusal")
            self.assertEqual({p: harness.read_file(os.path.join(self.wt, p)) for p in files}, files, name)
            self.ork("loop", "resume", "L1")
            self.drive(self.units()[-1][0] + (7 if n == len(rows) else 3))
        self.assertEqual(self.git("rev-list", "--parents", "-n1", "HEAD^").split()[1:], [head, base], self.units())
        self.assertEqual(self.judged(), [[(CHANGED, KEYS), *WROTE],
                                         [(CHANGED, f"{KEYS}, {BOTH}"), ("tampered (T12)", REGISTERS), *WROTE]])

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
        self.assertEqual(self.judged(), [[("tampered (T12)", REGISTERS), *WROTE]])


if __name__ == "__main__":
    unittest.main()
