#!/usr/bin/env python3
"""The cases of ork result and ork diff that test_snapshot_result.py does not show.
Run: python3 -I cli/tests/loop/test_snapshot_result_cases.py -v"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import orkfork
from orkloop.guards import proof
from orkloop.loop import result

MIB = 1024 * 1024
FACTS = ["base", "head", "files", "failed_before", "tests", "checks"]


def says(ran, end="OK"):
    return f"printf 'Ran {ran} tests in 0.1s\\n\\n{end}\\n'"


class Cases(harness.Flow):
    def call(self, *args):
        p = orkfork.run(args, self.env, timeout=harness.WAIT)
        self.assertNotIn("Traceback", p.stderr)
        return p

    def ask(self, *args):
        p = self.call(*args)
        self.assertEqual(p.returncode, 0, f"ork {' '.join(args)}: {p.stderr}")
        return json.loads(p.stdout)

    def refused(self, code, *args):
        p = self.call(*args)
        self.assertEqual((p.returncode, p.stdout), (code, ""), (args, p.stderr))
        return p.stderr.strip()

    def to(self, role):
        self.tick(post=False)
        for _ in range(60):
            open_ = self.sql("SELECT seq, role, session FROM loop_units WHERE loop=1 AND outcome IS NULL")
            if open_ and open_[0][1] == role:
                self.until(lambda: any(c["session"] == open_[0][2] for c in self.calls("claude")), f"the {role} call")
                return
            if open_:
                self.wait_rc(1, open_[0][0])
            self.tick(post=False)
        self.fail(f"no {role} round: {self.units()}")

    def verify_unit(self):
        return self.sql("SELECT seq, dir FROM loop_units WHERE loop=1 AND role='verify' ORDER BY seq DESC LIMIT 1")[0]

    def counts(self):
        out = self.ask("result", "L1")
        self.assertEqual(out["tests"] is None, "tests" in out["not_recorded"])
        return out["tests"] and [out["tests"][k] for k in ("passed", "failed", "skipped", "unit")]


class RedSuite(Cases):
    def red_after_green(self, printed):
        self.ork("plan-set", "j", "--suite", f"if grep -q 'x = 2' src/x.py; then {printed}; exit 1; fi; {says(8)}")
        self.scenario("green", [harness.green(1), harness.green(2), {"hang": True}])
        self.scenario("review", [harness.review("block", harness.finding("F1"))])
        self.started()
        self.to("review")
        self.assertEqual(self.counts()[:3], [8, 0, 0])
        self.to("green")
        self.tick(post=False)
        for _ in range(30):
            if len(self.sql("SELECT 1 FROM loop_units WHERE role='verify' AND outcome='ok'")) == 2:
                break
            [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE loop=1 AND outcome IS NULL")
            self.wait_rc(1, seq)
            self.tick(post=False)
        return self.counts(), self.verify_unit()[0]

    def test_counted_failures(self):
        counts, unit = self.red_after_green(says(3, "FAILED (failures=1)"))
        self.assertEqual(counts, [2, 1, 0, unit])

    def test_green_summary_with_a_failing_exit(self):
        self.assertIsNone(self.red_after_green(says(3))[0])

    def test_no_summary_with_a_failing_exit(self):
        self.assertIsNone(self.red_after_green("echo broken")[0])


class Summaries(unittest.TestCase):
    def test_an_expected_failure_is_skipped_not_failed(self):
        for end, counted in (("OK (expected failures=1)", (2, 0, 1)),
                             ("FAILED (failures=1, expected failures=1)", (1, 1, 1))):
            self.assertEqual(proof.counts(f"Ran 3 tests in 0.1s\n\n{end}\n"), counted, end)


class NewestVerify(unittest.TestCase):
    def test_a_later_refusal_of_head_takes_back_its_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            def unit(name, event, **report):
                folder = os.path.join(tmp, name)
                os.mkdir(folder)
                for file, value in (("out.json", {"event": event}), ("verify.json", report)):
                    if value:
                        with open(os.path.join(folder, file), "w") as f:
                            json.dump(value, f)
                return {"role": "verify", "outcome": "ok", "dir": folder}

            passed = unit("passed", "verify-pass", head="h", problems=[])
            unchanged = unit("unchanged", "verify-unchanged")
            refused = unit("refused", "verify-fail", head="h", problems=["SUITE failed"])
            self.assertIsNotNone(result._passed_verify([passed, unchanged], "h"))
            self.assertIsNone(result._passed_verify([passed, refused], "h"))


class OneFile(unittest.TestCase):
    def test_a_submodule_and_a_file_that_became_a_folder(self):
        with tempfile.TemporaryDirectory() as repo:
            def git(*args, text=None):
                return subprocess.run(["git", "-C", repo, *args], input=text, capture_output=True, text=True,
                                      check=True).stdout.strip()

            def tree(mode, kind, sha, name):
                return git("mktree", "--missing", text=f"{mode} {kind} {sha}\t{name}\n")

            git("init", "-q")
            blob = git("hash-object", "-w", "--stdin", text="below\n")
            for name in ("sub", "s*[b]?"):
                old, new = (tree("160000", "commit", digit * 40, name) for digit in "12")
                file = tree("100644", "blob", blob, name)
                folder = tree("040000", "tree", tree("100644", "blob", blob, "f"), name)
                for base, head, shown in ((old, new, "+Subproject commit 222"), (old, folder, "-Subproject commit 111"),
                                          (file, folder, "deleted file mode"), (folder, new, "+Subproject commit 222")):
                    with self.subTest(name=name, shown=shown, base=base):
                        diff, missing = result._made(repo, {"base": base, "head": head}, name, [])
                        self.assertIn(shown, diff)
                        self.assertEqual((diff.count("diff --git"), missing), (1, 0))


class NoCommit(Cases):
    def test_an_attempt_without_a_commit(self):
        base = self.started()[2]
        for step in ("running", "cancelled", "started again"):
            if step == "cancelled":
                self.ork("loop", "cancel", "L1")
            if step == "started again":
                self.ork("loop", "enqueue", "j", "1")
                self.tick(post=False)
                self.until(lambda: self.sql("SELECT head FROM attempts WHERE a=1") == [(base,)], "the recorded tip")
            with self.subTest(step):
                out = self.ask("result", "L1")
                self.assertEqual((out["base"], out["not_recorded"]), (base, FACTS[1:]))
                for args in ((), ("--file", "src/x.py")):
                    diff = self.ask("diff", "L1", *args)
                    self.assertEqual([diff[k] for k in ("base", "head", "diff", "missing", "not_recorded")],
                                     [base, None, None, None, ["head", "diff"]])


class Errors(Cases):
    def test_an_error_counts_as_failed(self):
        cases = "".join(f'<testcase name="{name}">{tag}</testcase>' for name, tag in
                        (("a", ""), ("b", "<failure/>"), ("c", "<skipped/>"), ("d", "<error/>")))
        self.ork("plan-set", "j", "--loop", "loop.tdd=off")
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd=echo '<testsuite>{cases}</testsuite>' > {{junit}}")
        self.scenario("green", [harness.green(1), {"hang": True}])
        self.started()
        self.to("green")
        self.tick(post=False)
        for _ in range(30):
            if self.sql("SELECT 1 FROM loop_units WHERE role='verify' AND outcome='ok'"):
                break
            [(seq,)] = self.sql("SELECT seq FROM loop_units WHERE loop=1 AND outcome IS NULL")
            self.wait_rc(1, seq)
            self.tick(post=False)
        self.assertEqual(self.counts(), [1, 2, 1, self.verify_unit()[0]])


class Verified(Cases):
    def setUp(self):
        super().setUp()
        self.ork("plan-set", "j", "--suite", says(3, "OK (skipped=1)"), "--setup", says(11))
        self.sql("UPDATE tasks SET accept=?", says(13))
        self.scenario("green", [harness.green(1, write={
            "src/a.txt": "a\n", "src/big.txt": ("abcdefg" * 13 + "\n") * 20000, "src/long.txt": "q" * (MIB + 100) + "\n",
            "src/m.txt": "m\n" * 100, "src/x.py": "x = 1\n"})])
        self.scenario("review", [{"hang": True}])
        base = self.started()[2]
        command = says(17)
        self.sql("INSERT INTO task_promises(job, n, promise, proof) VALUES('j', 1, 'S-1', ?)", command)
        self.sql("INSERT INTO checks VALUES('j', 1, 'proof-red', ?, 1, ?, '')", proof.key("S-1", command), base)
        self.to("review")
        [(self.base, self.head, self.wt)] = self.sql("SELECT base_sha, head, wt FROM attempts")

    def patch(self, *path):
        return subprocess.run(["git", "-C", self.repo, "diff-tree", "-r", "-p", "--full-index", self.base, self.head, "--",
                               *path], capture_output=True, check=True).stdout

    def record(self, diff, missing):
        folder = os.path.join(self.state_dir, "loops", "L1")
        names = ("a.txt", "big.txt", "long.txt", "m.txt", "x.py")
        with open(os.path.join(folder, "merged.diff"), "wb") as f:
            f.write(diff)
        with open(os.path.join(folder, "merged.json"), "w") as f:
            json.dump({"base": self.base, "head": self.head, "checks": [], "diff_missing": missing,
                       "files": [{"path": f"src/{n}", "added": 1, "deleted": 0} for n in names]}, f)

    def folders_are_no_files(self):
        for name in ("src", "src/", "src/*.py"):
            line = self.refused(2, "diff", "L1", "--file", name)
            self.assertIn(name, line)
            self.assertNotIn("\n", line)

    def test_a_verified_loop_and_its_record(self):
        seq, folder = self.verify_unit()
        self.assertEqual(self.counts(), [2, 0, 1, seq], "the SUITE, not SETUP, ACCEPT or the proof")
        os.remove(os.path.join(folder, "suite.json"))
        self.assertIsNone(self.counts(), "a verify that does not say which output is that of its SUITE")
        for path in ((), ("src/big.txt",), ("src/long.txt",)):
            whole = self.patch(*path)
            out = self.ask("diff", "L1", *(("--file", *path) if path else ()))
            shown = out["diff"].encode()
            self.assertTrue(len(shown) <= MIB and whole.startswith(shown) and shown.endswith(b"\n"), path)
            self.assertNotIn(b"qqq", shown)
            self.assertEqual(out["missing"], len(whole) - len(shown))
        self.folders_are_no_files()
        whole = self.patch()
        cut = whole.index(b"+m\n", whole.index(b"diff --git a/src/m.txt")) + 40
        self.record(whole[:cut], 5 * MIB)
        self.folders_are_no_files()
        first, last, behind = (self.ask("diff", "L1", "--file", f"src/{n}") for n in ("a.txt", "m.txt", "x.py"))
        self.assertEqual((first["diff"].encode(), first["missing"]), (self.patch("src/a.txt"), 0))
        self.assertTrue(last["diff"] and self.patch("src/m.txt").startswith(last["diff"].encode()))
        self.assertIsNone(last["missing"])
        self.assertEqual((behind["diff"], behind["missing"], behind["not_recorded"]), (None, None, ["diff"]))
        self.env.update(ORK_ROUND="x", ORK_ROUND_STATE=self.env["ORK_STATE"])
        for command in ("result", "diff"):
            self.refused(3, command, "L1")


if __name__ == "__main__":
    unittest.main()
