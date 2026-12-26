#!/usr/bin/env python3
"""Tests for the commands beside ork snapshot that say what one loop changed and what proves it: ork result, ork diff.
Run: python3 -I cli/tests/loop/test_snapshot_result.py -v"""
import fcntl
import json
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import orkfork
from orkloop.forge import issues
from orkloop.guards import proof
from orkloop.state import core

MIB = 1024 * 1024
WORD, TOKEN = "zqxj-notify-with-this-word", "ghp_" + "A1" * 15
TREE, BIG, LINE = "src/ağaç 1.txt", "src/big.txt", "src/line.txt"
SUITE = "printf 'Ran 3 tests in 0.1s\\n\\nOK (skipped=1)\\n\\nRan 5 tests in 0.1s\\n\\nOK\\n'"
ACCEPT = ("accept", harness.BRIEF["accept"])
FACTS = {"base", "head", "files", "failed_before", "tests", "checks"}
KEEP = {"id": "tests.test_keep.test_keep", "path": "tests/test_keep.py", "criterion": "K3", "hidden": False, "kind": "example"}
K3 = {"id": "K3", "text": "it stays", "proof": "test", "how": "an existing test passes", "generatable": False}


class Asked:
    def call(self, *args):
        p = orkfork.run(args, self.env, timeout=harness.WAIT)
        self.assertNotIn("Traceback", p.stderr)
        return p

    def ask(self, *args):
        """The answer of an ork command as JSON, with None for each fact that it names as not recorded and for no other."""
        p = self.call(*args)
        self.assertEqual((p.returncode, p.stdout.count("\n")), (0, 1), f"ork {' '.join(args)}: {p.stderr}{p.stdout[:500]}")
        out = json.loads(p.stdout)
        for secret in (WORD[:4], TOKEN):
            self.assertNotIn(secret, p.stdout, args)
        self.assertEqual(out["format"], 1)
        facts = FACTS if args[0] == "result" else {"base", "head", "diff"}
        self.assertEqual({key for key in facts if out[key] is None}, set(out["not_recorded"]), out)
        return out

    def raw(self, *args):
        p = self.call(*args)
        self.assertEqual(p.returncode, 0, f"ork {' '.join(args)}: {p.stderr}")
        return json.loads(p.stdout)

    def part(self, path):
        return str(self.ask("diff", "L1", "--file", path)["diff"])

    def files(self, out):
        return {f["path"]: (f["added"], f["deleted"]) for f in out["files"] or ()}

    def reviews(self, out):
        return [(r["unit"], [(f["id"], f["text"]) for f in r["findings"]], r["passed_later"]) for r in out["claimed"]["reviews"]]

    def counts(self, out):
        return out["tests"] and [out["tests"][key] for key in ("passed", "failed", "skipped", "unit")]

    def before(self, out):
        return [(x["kind"], x["name"]) for x in out["failed_before"] or ()]

    def unit(self, role, n=0):
        return self.sql("SELECT seq FROM loop_units WHERE role=? AND loop=1 ORDER BY seq", role)[n][0]


class Merged(Asked, harness.Land):
    def setUp(self):
        super().setUp()
        self.folder = os.path.join(self.state_dir, "loops", "L1")
        self.objects = os.path.join(self.repo, ".git", "objects")
        self.ran = os.path.join(self.d, "ran")

    def merge(self):
        """L1 of issue 7: a review blocks it, a later one passes, GitHub merges it."""
        self.ork("plan-set", "j", "--suite", SUITE)
        self.gh(issues={"7": {"title": "x is not set", "body": "Set x.", "state": "OPEN"}})
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, 'Set x.', ?, '2026-01-01 10:00')", issues.digest("x is not set", "Set x."))
        text = {TREE: f"1\n2\n{WORD}\n{TOKEN}\n", BIG: ("z" * 63 + "\n") * (24 * 1024),
                LINE: "z" * (MIB - 1000) + WORD * 40 + "z" * 1000 + "\n"}
        first = harness.green(1, sh="printf 'caf\\351\\n' > src/m.txt")
        first["write"].update(text)
        blocks = [dict(harness.finding("F1"), text=f"x is wrong {WORD}"), harness.finding("F2", path="src/x.py", line=1, quote="not there")]
        for role, steps in (("brief", [harness.brief_round({"may_change": ["src/x.py", "src/m.txt", BIG, TREE, LINE]})]),
                            ("contract", [{"out": harness.result(harness.FLOW_CONTRACT)}]), ("green", [first, harness.green(2)]),
                            ("review", [harness.review("block", *blocks), harness.review("pass")]),
                            ("acceptance", [{"out": harness.result(harness.FLOW_MET)}]),
                            ("distill", [{"out": harness.result(harness.LAND_DISTILL)}])):
            self.scenario(role, steps)
        self.preflight()
        self.start(1, "start")
        self.drive(stop_at=19)
        out = self.raw("result", "L1")
        self.assertEqual((self.before(out), self.counts(out)), ([ACCEPT], [7, 0, 1, self.unit("verify", 1)]), "the SUITE of verify")
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"), (self.units(), self.sql("SELECT error FROM loop_units WHERE error<>''")))
        self.sql("INSERT OR REPLACE INTO config(key, value) VALUES('notify.cmd', ?)", WORD)
        [(base, head)] = self.sql("SELECT base_sha, head FROM attempts")
        for promise, command, seen in (("S-1", "prove it", {"proof-red": base, "proof-green": head}), ("S-2", "not red", {"proof-green": head})):
            self.sql("INSERT INTO task_promises(job, n, promise, proof) VALUES('j', 1, ?, ?)", promise, command)
            for kind, sha in seen.items():
                self.sql("INSERT INTO checks VALUES('j', 1, ?, ?, 1, ?, '')", kind, proof.key(promise, command), sha)

    def trap(self):
        """Every program that the configuration of git or ork names writes to self.ran, and a runner's locks are held."""
        tool = os.path.join(self.d, "tool")
        with open(tool, "w") as f:
            f.write(f"#!/bin/sh\necho \"$0 $*\" >> '{self.ran}'\nexit 1\n")
        os.chmod(tool, 0o755)
        with open(os.path.join(self.home, ".gitconfig"), "a") as f:
            f.write(f"[core]\npager = {tool}\nfsmonitor = {tool}\nsshCommand = {tool}\n"
                    f"[diff]\nexternal = {tool}\n[diff \"own\"]\ntextconv = {tool}\n")
        with open(os.path.join(self.repo, ".git", "info", "attributes"), "w") as f:
            f.write("* diff=own\n")
        with open(os.path.join(self.repo, ".git", "config"), "a") as f:
            f.write(f"[remote \"origin\"]\npromisor = true\nuploadpack = {tool}\n[extensions]\npartialClone = origin\n")
        self.env["ORK_GH"] = tool
        for key in ("state", self.repo):
            lock = open(os.path.join(self.state_dir, core.lock_name(key)), "w")
            self.addCleanup(lock.close)
            fcntl.flock(lock, fcntl.LOCK_EX)

    def disk(self):
        """When each file and folder changed, without the two that sqlite itself makes beside ork.db for a reader."""
        found = {}
        for top in (self.state_dir, self.repo):
            for d, _, names in os.walk(top):
                for path in [d, *(os.path.join(d, name) for name in names)]:
                    found[path] = os.lstat(path).st_mtime_ns
        for path in (self.state_dir, *(os.path.join(self.state_dir, "ork.db" + end) for end in ("-wal", "-shm"))):
            found.pop(path, None)
        return found

    def record(self, end, content=None):
        path = os.path.join(self.folder, "merged." + end)
        if content is not None:
            with open(path, "wb") as f:
                f.write(content)
        with open(path, "rb") as f:
            return f.read()

    def assert_record(self, stored, whole):
        """The answers from the record alone; git has no commit."""
        before, out = self.disk(), self.ask("result", "L1")
        self.assertEqual([out[k] for k in ("id", "title", "issue", "pr", "state")], [1, "t", 7, 1, "done"])
        self.assertEqual([out[k] for k in ("base", "head", "files", "checks")], [stored[k] for k in ("base", "head", "files", "checks")])
        self.assertEqual((sorted(self.before(out)), self.counts(out)), ([ACCEPT, ("proof", "prove it")], [7, 0, 1, self.unit("trial")]))
        self.assertEqual(self.reviews(out), [(self.unit("review"), [("F1", "x is wrong [redacted]")], True)])
        self.assertNotIn("x is wrong", json.dumps({**out, "claimed": None}), "a claim of an agent beside what ork checked")
        snap = self.raw("snapshot", "L1")
        self.assertEqual([out[k] for k in ("started", "ended", "usd")], [snap[k] for k in ("started", "ended", "usd")])
        every, tree, big = self.ask("diff", "L1"), self.ask("diff", "L1", "--file", TREE), self.ask("diff", "L1", "--file", BIG)
        for part, size in ((every, len(whole)), (big, 24 * 1024 * 65)):
            shown = len(part["diff"].encode())
            self.assertTrue(MIB // 2 < shown <= MIB and abs(shown + part["missing"] - size) < 2000, (shown, part["missing"], size))
        self.assertIn("+caf\ufffd\n", self.part("src/m.txt"))
        self.assertEqual((tree["missing"], tree["diff"].count("diff --git "), tree["diff"].count("[redacted]")), (0, 1, 2), tree)
        self.assertIn("+1\n+2\n", tree["diff"])
        self.part(LINE)
        for args, word in ((("result", "L9"), "L9"), (("diff", "L9"), "L9"), (("diff", "L1", "--file", "a.txt"), "a.txt"),
                           (("diff", "L1", "--file", "../x.py"), "outside"), (("diff", "L1", "--file", "/etc/hostname"), "outside")):
            p = self.call(*args)
            self.assertEqual((p.returncode, p.stdout, p.stderr.strip().count("\n")), (2, "", 0), (args, p.stderr))
            self.assertIn(word, p.stderr, args)
        self.assertEqual({k: v for k, v in self.disk().items() if before.get(k) != v}, {}, "written")
        return out, every

    def test_a_merged_loop(self):
        self.merge()
        self.trap()
        stored, whole, away = json.loads(self.record("json")), self.record("diff"), self.objects + "-away"
        shutil.move(self.objects, away)
        os.mkdir(self.objects)
        answers = self.assert_record(stored, whole)
        cut = whole.index(b"diff --git a/src/x.py")
        self.record("diff", whole[:cut])
        self.record("json", json.dumps({**stored, "checks": None, "diff_missing": 7 * MIB}).encode())
        self.assertEqual(self.ask("result", "L1")["not_recorded"], ["checks"])
        self.assertGreater(self.ask("diff", "L1")["missing"], 7 * MIB)
        part = self.ask("diff", "L1", "--file", "src/x.py")
        self.assertFalse(part["diff"] is not None and part["missing"] == 0, f"a part that nobody has looks whole: {part}")
        os.rmdir(self.objects)
        shutil.move(away, self.objects)
        for text in (json.dumps(stored)[:40], json.dumps({**stored, "head": "a" * 40, "files": []})):
            self.record("json", text.encode())
            out = self.ask("result", "L1")
            self.assertEqual([out[k] for k in ("base", "head", "files", "checks")], [stored["base"], stored["head"], stored["files"], None], text)
            self.assertIn("+x = 2\n", self.part("src/x.py"))
        shutil.rmtree(self.objects)
        os.mkdir(self.objects)
        for end in ("json", "diff"):
            os.remove(os.path.join(self.folder, "merged." + end))
        self.assertLessEqual({"files", "checks"}, set(self.ask("result", "L1")["not_recorded"]))
        self.assertIn("diff", self.ask("diff", "L1")["not_recorded"])
        self.assertEqual(harness.read_file(self.ran), "", "a program of the configuration ran")
        text = harness.read_file(os.path.join(harness.ROOT, "docs", "cli.md"))
        words = {"ork result L<id>", "ork diff L<id>", "--file", *(key for answer in answers for key in answer)}
        self.assertEqual([x for x in sorted(words) if x not in text], [], "docs/cli.md does not name them")


class Open(Asked, harness.Tdd):
    def test_a_running_loop_and_a_cancelled_one(self):
        os.makedirs(os.path.join(self.repo, "tests"))
        with open(os.path.join(self.repo, "tests", "test_keep.py"), "w") as f:
            f.write("def test_keep():\n    pass\n\n\ndef test_skipped():\n    pass\n\n\ntest_skipped.skip = True\n")
        harness.run("git", "-C", self.repo, "add", "tests")
        harness.run("git", "-C", self.repo, "commit", "-qm", "existing tests")
        self.scenario("contract", [{"out": harness.result(dict(harness.TDD_CONTRACT, criteria=[harness.TDD_K1, harness.TDD_K2, K3]))}])
        self.scenario("red", [self.red(tests=[*harness.TESTS, KEEP])])
        self.scenario("green", [harness.tdd_green(), harness.tdd_green(harness.CALC.replace("+", "-")), {"hang": True}])
        self.scenario("review", [harness.review("block", harness.finding("F1", path="src/calc.py", line=1, quote="def add"), coverage=[
            {"criterion": k, "manual": "m"} for k in ("K1", "K2", "K3")])])
        wt, base = self.begin()[1:3]
        self.drive(stop_at=14)
        self.assertEqual(self.units()[-1], (14, "round", "green", None), self.units())
        self.assert_open(wt, base, "running", "add(a, b):\n+    return a + b", [2, 0, 1, self.unit("verify")])
        self.assertEqual(self.before(self.ask("result", "L1")), [("test", "tests.test_k1.test_add"), ("hidden", None)])
        self.sql("UPDATE loop_units SET outcome='failed' WHERE role='redcheck'")
        self.assertIn("failed_before", self.ask("result", "L1")["not_recorded"], "red only claims that its tests failed")
        self.sql("UPDATE loop_units SET outcome='ok' WHERE role='redcheck'")
        self.drive(stop_at=16)
        self.assertIn("failed_before", self.ask("result", "L1")["not_recorded"], "no verify has passed the new head")
        self.drive(stop_at=17)
        self.ork("loop", "cancel", "L1")
        harness.run("git", "-C", self.repo, "commit", "-q", "--allow-empty", "-m", "the base moves on")
        self.sql("UPDATE attempts SET base_sha=?", harness.run("git", "-C", self.repo, "rev-parse", "HEAD"))
        out = self.assert_open(wt, base, "cancelled", "add(a, b):\n+    return a - b", [1, 1, 1, self.unit("verify", 1)])
        self.assertIn("failed_before", out["not_recorded"], "verify refused this head")
        self.sql("INSERT INTO loops(id, job, n, phase, state, config, open_blockers) VALUES(2, 'j', 1, 'start', 'queued', '{}', '[]')")
        self.assertEqual(set(self.ask("result", "L2")["not_recorded"]), FACTS)
        self.assertEqual(set(self.ask("diff", "L2")["not_recorded"]), {"base", "head", "diff"})

    def assert_open(self, wt, base, state, code, counts):
        head = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        if state == "cancelled":
            branch = harness.run("git", "-C", wt, "branch", "--show-current")
            harness.run("git", "-C", self.repo, "worktree", "remove", "--force", wt)
            harness.run("git", "-C", self.repo, "branch", "-D", branch)
        out = self.ask("result", "L1")
        self.assertEqual([out[k] for k in ("state", "base", "head", "pr", "checks")], [state, base, head, None, None])
        self.assertEqual(self.files(out), {"src/calc.py": (6, 0), "tests/test_k1.py": (3, 0)})
        self.assertNotIn("test_k2", json.dumps(out), "the name of a hidden test")
        self.assertEqual(self.counts(out), counts)
        self.assertEqual(self.reviews(out), [(self.unit("review"), [("F1", "text of F1")], False)])
        self.assertIn(code, self.part("src/calc.py"))
        return out


if __name__ == "__main__":
    unittest.main()
