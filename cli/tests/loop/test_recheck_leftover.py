#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/recheck.py: a new recheck unit beside a folder that an earlier one left (#675).
Run: python3 -I tests/loop/test_recheck_leftover.py -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.guards import proof


class Issue675Recheck(harness.Proofs, harness.SyncBase):
    def setUp(self):
        super().setUp()
        self.ork("config-set", "loop.max_heavy", "1")
        repo, tip = os.path.realpath(self.repo), harness.run("git", "--git-dir", self.origin, "rev-parse", "main")
        self.sql("INSERT OR IGNORE INTO specs(id, repo, title, created) VALUES('S', ?, 'spec', '2026-01-01 00:00')", repo)
        self.sql("INSERT INTO promises(id, spec, n, text, state) VALUES('S-2', 'S', 2, 'p', 'active')")
        self.sql("INSERT INTO task_promises(job, n, promise, proof) VALUES('j', 2, 'S-2', 'true')")
        self.merged(2, tip)
        self.sql("UPDATE attempts SET base_sha=?, head=? WHERE id='j/T2.1'", tip, tip)
        for kind in ("proof-red", "proof-green", "proof-merged"):
            self.sql("INSERT INTO checks VALUES('j', 2, ?, ?, 1, ?, '')", kind, proof.key("S-2", "true"), tip)
        self.push_other("src/a.txt", "x\n")
        self.merged(3, harness.run("git", "--git-dir", self.origin, "rev-parse", "main"))
        self.env["ORK_SYSTEMD_RUN"] = "/bin/false"

    def merged(self, n, tip):
        self.sql("INSERT OR IGNORE INTO tasks(job, n, title, role, state, after) VALUES('j', ?, ?, 'implement', 'queued', '')",
                 n, f"later {n}")
        self.sql("INSERT OR IGNORE INTO attempts(id, job, n, a, role, state) VALUES(?, 'j', ?, 1, 'implement', 'merged')",
                 f"j/T{n}.1", n)
        self.sql("INSERT INTO events VALUES('2026-01-01 00:00', 'j', ?, 'merged', ?)", f"j/T{n}.1", f"pr #{n} merge {tip}")

    def word(self):
        lines = self.ork("spec", "show", "S").splitlines()
        return lines[next(i for i, line in enumerate(lines) if line.startswith("- S-2 ")) + 1].strip()

    def unlock(self):
        for top, folders, _ in os.walk(os.path.join(self.state_dir, "loops")):
            for path in (os.path.join(top, name) for name in folders):
                if not os.path.islink(path):
                    os.chmod(path, 0o700)

    def beside(self, frozen):
        for rc in ("0\n", "1\n"):
            with self.subTest(rc=rc):
                self.sql("DELETE FROM loop_units")
                folder = os.path.join(self.state_dir, "loops", "R", "u1")
                for sub in ("c1", "junit"):
                    os.makedirs(os.path.join(folder, sub), exist_ok=True)
                for name, text in (("item.json", "{}"), ("prompt.txt", ""), ("rc", rc), ("err.log", "old error\n"),
                                   ("out.json", '{"event": "pass", "result": {}}'), ("peak", "4096\n"),
                                   (os.path.join("c1", "peak"), "8192\n")):
                    with open(os.path.join(folder, name), "w") as f:
                        f.write(text)
                if frozen:
                    os.chmod(folder, 0o500)
                else:
                    os.chmod(os.path.join(folder, "junit"), 0)
                    os.chmod(os.path.join(folder, "c1"), 0o500)
                word = self.word()
                try:
                    for _ in range(3):
                        self.tick(post=False)
                    units = self.sql("SELECT outcome, error, peak_bytes FROM loop_units")
                    self.assertEqual([unit for unit in units if unit != (None, None, None)], [])
                    self.assertEqual(self.word(), word)
                finally:
                    self.unlock()

    def test_a_folder_that_takes_no_change_gives_no_result(self):
        self.beside(frozen=True)

    def test_locked_folders_in_an_old_folder_give_no_result(self):
        self.beside(frozen=False)


if __name__ == "__main__":
    unittest.main()
