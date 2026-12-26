#!/usr/bin/env python3
"""Tests for what the commit and verify steps say after a merge of the base, in the cases beside test_commit_merge.py
(#770). Run: python3 -I cli/tests/step/test_commit_merge_cases.py -v"""
import os
import re
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

HEADER = "-----BEGIN " + "PRIVATE KEY-----"
QUIET = "# " + "noqa"
FILE, CONF, PROTECTED, TEST = "src/a.py", "conf.txt", "package.json", "tests/test_old.py"
MOVED, MOVED_TEST = "src/moved.py", "tests/test_moved.py"
BODY = "".join(f"x{n} = {n}\n" for n in range(12))
BASE_WROTE = f"import atexit\nKEY = '{HEADER}'\ny = 1  {QUIET}\natexit.register(print)\n"
CHANGED, T12 = "green changed protected or test file(s) (T5)", "tampered (T12)"


class MergeBase(harness.SyncBase):
    def git(self, *args):
        p = subprocess.run(["git", "-C", self.wt, *args], env=self.env, check=True, capture_output=True, encoding="utf-8")
        return p.stdout.strip()

    def write(self, path, text):
        with open(os.path.join(self.wt, path), "w") as f:
            f.write(text)

    def diverge(self, first, branch, base, moves=(), red=True):
        """A loop whose branch and base both changed the files of first, and CONF in a way that conflicts unless base
        says otherwise. moves are the renames of the branch."""
        for path, text in {CONF: "c\n", **first}.items():
            self.push_other(path, text)
        self.wt = self.approved("src/land.txt", "l\n")[1]
        for old, new in moves:
            self.git("mv", old, new)
        for path, text in {CONF: "mine\n", **branch}.items():
            self.write(path, text)
        self.git("add", "-A")
        self.git("commit", "-qm", "work", "--amend")
        head = self.git("rev-parse", "HEAD")
        self.record(head)
        self.sql("UPDATE attempts SET head=?", head)
        self.sql("UPDATE loops SET verified_head=?, red_head=?", head, head if red else None)
        self.sql("UPDATE tasks SET accept='false'")
        for path, text in {CONF: "theirs\n", **base}.items():
            self.push_other(path, text)

    def rounds(self, *writes):
        self.scenario("green", [{"write": w, "out": harness.result(harness.STEPS_GREEN)} for w in writes] + [{"hang": True}])

    def judged(self):
        texts = [t for (t,) in self.sql("SELECT text FROM dossier WHERE section='Rounds' ORDER BY id") if "verify failed" in t]
        return [re.findall(r"(?m)^- (tripwire TW\d|suppression added|skip added|tampered \(T12\)|green changed .*\(T5\)): "
                           r"(.+?:\d+(?= )|.+)", t) for t in texts]


class CommitOfAMergeCases(MergeBase):
    def check_t12(self, verifies):
        self.assertEqual(verifies[-2:], [[], [(T12, f"{FILE}: uses atexit.register")]])
        self.assertEqual(len(self.events("tampered")), 1)

    def test_t12_without_a_red_head(self):
        self.diverge({FILE: BODY}, {FILE: BODY + "mine = 1\n"}, {FILE: "import atexit\natexit.register(print)\n" + BODY},
                     red=False)
        merged = "import atexit\natexit.register(print)\n" + BODY + "mine = 1\n"
        self.rounds({CONF: "x\n"}, {FILE: merged + "atexit.register(id)\n"})
        self.drive(11)
        self.check_t12(self.judged())

    def test_t12_after_a_merge_without_a_conflict(self):
        self.diverge({FILE: BODY}, {FILE: BODY + "mine = 1\n", CONF: "c\n"},
                     {FILE: "import atexit\natexit.register(print)\n" + BODY, CONF: "theirs\n"})
        merged = "import atexit\natexit.register(print)\n" + BODY + "mine = 1\n"
        self.sql("UPDATE loops SET phase='sync'")
        self.rounds({FILE: merged + "z = 1\n"}, {FILE: merged + "atexit.register(id)\n"})
        self.drive(10)
        self.check_t12(self.judged())

    def marker_beside_a_changed_one(self, above):
        old, new, own = (f"os._exit({n})  {QUIET}\n" for n in (1, 2, 3))
        self.diverge({FILE: "import os\n" + old + BODY}, {FILE: "import os\n" + old + BODY + "mine = 1\n"},
                     {FILE: "import os\n" + new + BODY})
        lines = own + new if above else new + own
        self.rounds({CONF: "x\n", FILE: "import os\n" + lines + BODY + "mine = 1\n"})
        self.drive(8)
        place = f"{FILE}:{2 if above else 3}"
        self.assertEqual(self.judged(), [[("tripwire TW1", place), ("suppression added", place)]])

    def test_a_marker_of_the_round_above_a_marker_that_the_base_changed(self):
        self.marker_beside_a_changed_one(True)

    def test_a_marker_of_the_round_below_a_marker_that_the_base_changed(self):
        self.marker_beside_a_changed_one(False)

    def marker_beside_a_removed_one(self, first, last):
        kept = "import os\n" + BODY + last
        self.diverge({FILE: "import os\n" + first + BODY + last}, {}, {FILE: kept})
        self.rounds({CONF: "x\n", FILE: kept + f"os._exit(3)  {QUIET}\n"})
        self.drive(8)
        place = f"{FILE}:{kept.count(chr(10)) + 1}"
        self.assertEqual(self.judged(), [[("tripwire TW1", place), ("suppression added", place)]])

    def test_a_marker_of_the_round_when_the_base_removed_one_and_kept_another(self):
        self.marker_beside_a_removed_one(f"os._exit(1)  {QUIET}\n", f"os._exit(2)  {QUIET}\n")

    def test_a_marker_of_the_round_when_the_base_removed_one_of_two_equal_ones(self):
        self.marker_beside_a_removed_one(f"os._exit(1)  {QUIET}\n", f"os._exit(1)  {QUIET}\n")

    def test_a_protected_file_that_git_merged_is_no_change_of_green(self):
        middle = "".join(f'"k{n}": {n},\n' for n in range(9))
        first = "{\n" + middle + '"z": 0\n}\n'
        branch = first.replace("{\n", '{\n"mine": 1,\n')
        base = first.replace('"z": 0', '"z": 1')
        self.diverge({PROTECTED: first}, {PROTECTED: branch}, {PROTECTED: base})
        self.rounds({CONF: "x\n"}, {PROTECTED: branch})
        self.drive(11)
        self.assertEqual(self.judged(), [[], [(CHANGED, PROTECTED)]])

    def test_a_merged_file_set_to_the_base_version_is_a_change_of_green(self):
        middle = "".join(f'"k{n}": {n},\n' for n in range(9))
        first = "{\n" + middle + '"z": 0\n}\n'
        base = {PROTECTED: first.replace('"z": 0', '"z": 1'), TEST: BODY + "theirs = 1\n"}
        self.diverge({PROTECTED: first, TEST: BODY},
                     {PROTECTED: first.replace("{\n", '{\n"mine": 1,\n'), TEST: "mine = 1\n" + BODY}, base)
        self.rounds({CONF: "x\n"}, base)
        self.drive(11)
        self.assertEqual(self.judged(), [[], [(CHANGED, f"{PROTECTED}, {TEST}")]])

    def test_a_renamed_file_that_the_round_extends_is_still_the_same_file(self):
        self.diverge({"src/old.py": BODY}, {}, {"src/old.py": BASE_WROTE + BODY}, moves=(("src/old.py", MOVED),))
        more = "".join(f"value_{n} = {n}\n" for n in range(40))
        self.rounds({CONF: "x\n"}, {MOVED: BASE_WROTE + BODY + more})
        self.drive(11)
        self.assertEqual(self.judged(), [[], []])
        self.assertEqual(self.events("tampered"), [])


class KeysOfAMerge(MergeBase):
    def test_a_renamed_file_is_the_same_file(self):
        self.diverge({"src/old.py": BODY, TEST: BODY}, {}, {"src/old.py": BASE_WROTE + BODY, TEST: BODY + "t = 1\n"},
                     moves=(("src/old.py", MOVED), (TEST, MOVED_TEST)))
        merged = BASE_WROTE + BODY
        self.rounds({CONF: "x\n", MOVED: merged + f"K = '{HEADER} '\n"}, {MOVED: merged})
        self.drive(8)
        [detail] = self.events("secret-in-diff")
        self.assertEqual(detail, f"u6 commit: private-key at line {merged.count(chr(10)) + 1} of {MOVED}")
        self.ork("loop", "resume", "L1")
        self.drive(self.units()[-1][0] + 4)
        self.assertEqual(len(self.git("rev-list", "--parents", "-n1", "HEAD").split()), 3)
        self.assertEqual(self.judged(), [[]])

    def test_a_key_in_a_file_whose_name_is_not_utf8(self):
        kept, new, odd = "src/k\udcff.py", "src/n\udcff.py", "src/n\r\udcfe.py"
        self.diverge({kept: BODY}, {}, {kept: f"KEY = '{HEADER}'\n" + BODY})
        self.rounds({CONF: "x\n", new: HEADER + "\n", odd: HEADER + "\n"}, {new: "", odd: ""})
        self.drive(7)
        places = [f'private-key at line 1 of "{name}"' for name in (r"src/n\r\376.py", r"src/n\377.py")]
        self.assertEqual(self.events("secret-in-diff"), ["u6 commit: " + "; ".join(places)])
        self.ork("loop", "resume", "L1")
        self.drive(self.units()[-1][0] + 3)
        self.assertEqual(len(self.events("secret-in-diff")), 1)
        self.assertEqual(len(self.git("rev-list", "--parents", "-n1", "HEAD").split()), 3)

    def test_a_key_of_the_branch_in_a_file_that_the_base_renamed(self):
        key = f"KEY = '{HEADER}'\n"
        self.push_other("src/old.py", BODY)
        self.diverge({}, {"src/old.py": BODY + key}, {})
        other = os.path.join(self.d, "other")
        subprocess.run(["git", "-C", other, "mv", "src/old.py", MOVED], env=self.env, check=True)
        self.push_other(CONF, "theirs again\n")
        self.rounds({CONF: "x\n"})
        self.drive(7)
        self.assertEqual(self.events("secret-in-diff"), [])
        self.assertEqual(len(self.git("rev-list", "--parents", "-n1", "HEAD").split()), 3)
        self.assertEqual(harness.read_file(os.path.join(self.wt, MOVED)), BODY + key)


if __name__ == "__main__":
    unittest.main()
