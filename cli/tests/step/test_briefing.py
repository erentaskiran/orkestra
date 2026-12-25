#!/usr/bin/env python3
"""Tests for scripts/orkloop/step/briefing.py: the brief round of a loop from an issue, its commit and its clean-up.
Run: python3 -I tests/step/test_briefing.py -v"""
import contextlib
import json
import os
import shutil
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.forge import issues
from orkloop.loop import store
from orkloop.state import config
from orkloop.step import briefing


TITLE, BODY = "x is not set", "Set x."
TEST, WORD = "tests/test_x.py", "ZEBRAFIX"
DIRT = (f"mkdir -p build tests && echo {WORD} > src/fix.py && echo {WORD} >> a.txt && echo {WORD} > build/fix.py && "
        f"echo {WORD} > tests/conftest.py && echo {WORD} > tests/test_unnamed.py && git add src/fix.py")
LEFT = ("src/fix.py", "build", "tests/conftest.py", "tests/test_unnamed.py")
HANG = [{"hang": True}]
CFG = {k: config.LOOP_KEYS[k][0] for k in ("loop.test_globs", "loop.protected_globs")}
KEEP = [".venv/", "target/"]


class BriefRound(harness.Land):
    def setUp(self):
        super().setUp()
        self.put_files({".gitignore": "build/\ntarget/\n", "tests/test_old.py": "old\n"})
        self.commit("rules")
        self.git("push", "-q", "origin", "main")

    def git(self, *args, wt=None):
        return harness.run("git", "-C", wt or self.repo, *args)

    def put_files(self, files):
        for path, text in files.items():
            fakelib.write_text(os.path.join(self.repo, path), text)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def from_issue(self, *sets):
        """Loop L1 of task 1, which was made from the open issue #7, before its start step."""
        self.preflight()
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN"}})
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, '2026-01-01 10:00')", BODY, issues.digest(TITLE, BODY))
        self.start(1, "start", *sets)

    def tree(self):
        [(wt, base)] = self.sql("SELECT wt, base_sha FROM attempts")
        return wt, base

    def task(self):
        [row] = self.sql("SELECT brief_text, accept, brief FROM tasks WHERE n=1")
        return row

    def red_head(self):
        return self.sql("SELECT red_head FROM loops")[0][0]

    def brief_commits(self):
        return [sha for (sha,) in self.sql("SELECT sha FROM loop_commits WHERE role='brief' ORDER BY rowid")]

    def prompts(self, role):
        return [c["prompt"] for c in self.calls("claude") if c["role"] == role]

    def assert_clean(self, wt):
        self.assertEqual(self.git("status", "--porcelain", wt=wt), "")
        for path in LEFT:
            self.assertFalse(os.path.lexists(os.path.join(wt, path)), path)
        self.assertEqual(harness.read_file(os.path.join(wt, "a.txt")), "a\n")

    def old_config(self):
        """The frozen config as an ork before the roles brief and challenge made it."""
        frozen = json.loads(self.sql("SELECT config FROM loops")[0][0])
        self.sql("UPDATE loops SET config=?", json.dumps({k: v for k, v in frozen.items() if not k.startswith(("loop.brief.", "loop.challenge."))}))
        return json.dumps(frozen)

    def kill(self, unit):
        self.active(unit)
        fakelib.kill_tree(self.state("units.json")[unit]["pgid"])
        self.until(lambda: self.state("units.json").get(unit, {}).get("ActiveState") != "active", f"{unit} ended")
        self.advance(20)

    def test_only_the_test_is_committed_and_the_loop_goes_on_to_green(self):
        self.scenario("brief", [harness.brief_round(write={TEST: "TOKEN = 'tok-123'\n"}), harness.brief_round(sh=DIRT)])
        self.scenario("contract", [{"out": harness.result(harness.FLOW_CONTRACT)}])
        self.scenario("green", [harness.green(1)])
        self.scenario("review", HANG)
        self.from_issue()
        self.drive()
        wt, base = self.tree()
        self.assertEqual(self.loop_row()[:3], ("brief", "parked", "secret-in-diff"))
        self.assertEqual((self.git("rev-parse", "HEAD", wt=wt), self.brief_commits()), (base, []))
        self.ork("loop", "resume", "L1")
        self.drive(stop_at=5)
        self.assertEqual((self.loop_row()[0], self.task()), ("brief", (None, "true", None)))
        self.drive(stop_at=15)
        self.assertEqual(self.roles(), [
            ("start", "ok"), ("brief", "ok"), ("commit", "ok"), ("brief", "ok"), ("commit", "ok"), ("briefcheck", "ok"),
            ("challenge", "ok"), ("collect", "ok"), ("wrong", "ok"), ("contract", "ok"), ("collect", "ok"),
            ("green", "ok"), ("commit", "ok"), ("verify", "ok"), ("review", None)])
        [sha] = self.brief_commits()
        self.assertEqual((self.red_head(), self.git("rev-parse", f"{sha}^", wt=wt)), (sha, base))
        self.assertEqual(self.git("diff", "--name-only", base, sha, wt=wt), TEST)
        self.assertEqual(self.git("diff", "--name-only", sha, "HEAD", wt=wt), "src/x.py")
        self.assert_clean(wt)
        text, accept, path = self.task()
        self.assertEqual((accept, harness.read_file(path)), (harness.BRIEF["accept"], text))
        for line in ("EDIT: a.txt", "CREATE: src/x.py", f"FIXED TESTS: {TEST}", f"ACCEPT: {accept}"):
            self.assertIn(line, text.splitlines())
        for role in ("contract", "green"):
            self.assertIn(text.strip(), self.prompts(role)[0])
        self.until(lambda: self.prompts("review"), "review started")
        for told in (text, self.git("log", "-p", f"{base}..HEAD", wt=wt), *(c["prompt"] for c in self.calls("claude"))):
            self.assertNotIn(WORD, told)
        self.sql("UPDATE loops SET state='parked'")
        for phase in ("start", "brief", "challenge"):
            self.assertIn("not a phase this loop has reached", self.ork("loop", "resume", "L1", "--phase", phase, code=3))

    def test_a_question_is_answered_and_a_no_parks(self):
        asked = {"status": "question", "questions": ["Which port?"]}
        no = {"status": "no", "reason": "It works as documented.", "evidence": "the run passes"}
        write = {TEST: harness.BRIEF_TEST}
        self.scenario("brief", [{"write": write, "sh": DIRT, "out": harness.result(r)} for r in (asked, no)])
        self.from_issue()
        self.drive()
        wt, base = self.tree()
        for reason, told in (("question", "Which port?"), ("not-for-a-loop", no["reason"])):
            self.assertEqual(self.loop_row()[:3], ("brief", "parked", reason))
            self.assertIn(told, self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id DESC")[0][0])
            self.assertEqual((self.git("rev-parse", "HEAD", wt=wt), self.brief_commits(), self.red_head()), (base, [], None))
            self.assert_clean(wt)
            self.assertFalse(os.path.exists(os.path.join(wt, TEST)))
            if reason == "question":
                self.ork("loop", "say", "L1", "Port 80.")
                self.ork("loop", "resume", "L1", "--phase", "contract", code=3)
                self.ork("loop", "resume", "L1", "--phase", "brief")
                self.drive()
        first, second = self.prompts("brief")
        for words in ("Which port?", "Port 80."):
            self.assertNotIn(words, first)
            self.assertIn(words, second)
        self.assertEqual(self.task(), (None, "true", None))
        models = self.show()["models"]
        self.old_config()
        self.assertIn(f"{models['green']}/{models['review']}", self.ork("loops"))
        [listed] = json.loads(self.ork("loops", "--json"))["loops"]
        self.assertEqual(listed["models"], {r: m for r, m in models.items() if r not in ("brief", "challenge")})
        self.assertIn("L1 j T1  brief/parked", self.ork("loop", "show", "L1"))

    def test_a_loop_of_an_older_ork_goes_to_contract(self):
        self.scenario("contract", HANG)
        self.from_issue()
        new = self.old_config()
        self.drive(stop_at=2)
        self.assertEqual(self.units(), [(1, "step", "start", "ok"), (2, "round", "contract", None)])
        old = self.sql("SELECT config FROM loops")[0][0]
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            c.row_factory = sqlite3.Row

            def state(frozen):
                c.execute("UPDATE loops SET config=?", (frozen,))
                loop = c.execute("SELECT * FROM loops").fetchone()
                got = store.loop_state(c, loop, store.loop_cfg(c, loop))
                return got["brief"], got["reached"]

            self.assertEqual(state(old), (False, ["start", "contract"]))
            self.assertEqual(state(new), (True, ["contract"]))
            c.execute("DELETE FROM issue_runs")
            self.assertEqual(state(new), (False, ["start", "contract"]))
            c.rollback()

    def test_a_later_round_changes_or_drops_its_earlier_test(self):
        one, two = "tests/test_one.py", "tests/test_two.py"
        self.scenario("brief", [
            harness.brief_round({"tests": [name], "accept": f"python3 -I {path}"}, write={path: harness.BRIEF_TEST.replace("SetsX", word)})
            for name, path, word in ((one, one, "First"), (f"./{one}", one, "Second"), (two, two, "Third"))])
        self.from_issue("--set", "loop.max_total_rounds=1")
        for k, (path, word) in enumerate(((one, "First"), (one, "Second"), (two, "Third")), 1):
            if k > 1:
                self.ork("loop", "resume", "L1", "--phase", "brief")
            self.drive()
            self.assertEqual(self.loop_row()[:3], ("challenge", "parked", "max-total-rounds"))
            wt, base = self.tree()
            shas = self.brief_commits()
            self.assertEqual((len(shas), shas[-1], self.red_head()), (k, self.git("rev-parse", "HEAD", wt=wt), shas[-1]))
            self.assertEqual(self.git("diff", "--name-only", base, "HEAD", wt=wt), path)
            self.assertEqual(self.git("show", f"HEAD:{path}", wt=wt), harness.BRIEF_TEST.replace("SetsX", word).strip())
            self.assertIn(f"FIXED TESTS: {path}", self.task()[0].splitlines())
        self.assertFalse(os.path.exists(os.path.join(wt, one)))

    def test_a_round_and_a_commit_step_that_die_leave_one_commit(self):
        half = "tests/test_half.py"
        marker, bindir = os.path.join(self.d, "hang"), os.path.join(self.home, ".local", "bin")
        os.makedirs(bindir, exist_ok=True)
        with open(os.path.join(bindir, "git"), "w") as f:
            f.write(f"#!/bin/sh\n{shutil.which('git')} \"$@\"\nrc=$?\n"
                    f"for a; do [ \"$a\" = commit ] && [ -e {marker} ] && sleep 600; done\nexit $rc\n")
        os.chmod(os.path.join(bindir, "git"), 0o755)
        self.scenario("brief", [{"write": {half: "impor"}, "hang": True}, harness.brief_round(sh=DIRT)])
        self.scenario("challenge", HANG)
        self.from_issue()
        self.drive(stop_at=2)
        wt, base = self.tree()
        self.until(lambda: harness.read_file(os.path.join(wt, half)) == "impor", "half a test")
        self.kill("ork-L1-u2")
        open(marker, "w").close()
        self.tick(post=False)
        self.round(1, 3, post=False)
        self.until(lambda: self.git("log", "-1", "--format=%b", wt=wt) == "L1 u3 brief", "commit made")
        self.kill("ork-L1-u4")
        os.remove(marker)
        self.assertEqual((self.brief_commits(), self.red_head()), ([], None))
        self.assertTrue(os.path.exists(os.path.join(wt, "build")))
        self.drive(stop_at=7)
        self.assertEqual(self.roles(), [("start", "ok"), ("brief", "lost"), ("brief", "ok"), ("commit", "lost"),
                                        ("commit", "ok"), ("briefcheck", "ok"), ("challenge", None)])
        head = self.git("rev-parse", "HEAD", wt=wt)
        self.assertEqual((self.brief_commits(), self.red_head(), self.git("rev-parse", "HEAD^", wt=wt)), ([head], head, base))
        self.assertEqual(self.git("diff", "--name-only", base, head, wt=wt), TEST)
        self.assert_clean(wt)
        self.assertFalse(os.path.exists(os.path.join(wt, half)))
        self.assertIn(f"FIXED TESTS: {TEST}", self.task()[0].splitlines())

    def test_the_choice_of_files(self):
        base = self.git("rev-parse", "HEAD")
        self.put_files({"tests/test_new.py": "n", "tests/test_dot.py": "d", "tests/test_old.py": "changed", "tests/conftest.py": "c",
                        "tests/test_unnamed.py": "u", "src/code.py": "c", "other/test_far.py": "f", "target/test_built.py": "b"})
        os.symlink("test_new.py", os.path.join(self.repo, "tests", "test_link.py"))
        os.symlink("../other", os.path.join(self.repo, "tests", "sub"))
        for name, want in (("tests/test_new.py", ["tests/test_new.py"]), ("./tests/test_dot.py", ["tests/test_dot.py"]),
                           ("target/test_built.py", ["target/test_built.py"]), ("tests/test_old.py", []),
                           ("./tests/test_old.py", []), ("tests/test_link.py", []), ("tests/sub/test_far.py", []),
                           ("tests/conftest.py", []), ("src/code.py", []), ("tests/test_gone.py", []), ("tests", [])):
            with self.subTest(name=name):
                self.assertEqual(briefing.chosen(self.repo, [name], base, CFG), want)
        self.assertEqual(briefing.chosen(self.repo, ["tests/test_new.py", "tests/./test_new.py"], base, CFG), ["tests/test_new.py"])

    def test_the_clean_up(self):
        for rules, stays in (("build/\ntarget/\n", True), ("build/\n", False)):
            with self.subTest(rules=rules):
                shutil.rmtree(os.path.join(self.repo, "target"), ignore_errors=True)
                self.put_files({".gitignore": rules, "m.txt": rules})
                self.commit("rules")
                self.put_files({".gitignore": ".venv/\n" if stays else "target/\n.venv/\n", "a.txt": "changed", "new.py": "n",
                                "build/x": "b", "target/x": "t", ".venv/x": "v", "tests/.gitignore": "*\n"})
                self.git("add", "new.py")
                briefing.clean(self.repo, KEEP)
                self.assertEqual(self.git("status", "--porcelain"), "")
                self.assertEqual([harness.read_file(os.path.join(self.repo, p)) for p in (".gitignore", "a.txt")], [rules, "a\n"])
                there = [p for p in ("new.py", "build", "target", ".venv", "tests/.gitignore")
                         if os.path.exists(os.path.join(self.repo, p))]
                self.assertEqual(there, ["target"] if stays else [])

    def test_the_fixed_tests_are_those_of_the_newest_brief_commit(self):
        a, b = "tests/test_a.py", "tests/test_b.py"
        base = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "work")
        with contextlib.closing(sqlite3.connect(":memory:")) as c:
            c.row_factory = sqlite3.Row
            c.execute("CREATE TABLE loop_commits(loop INTEGER, unit INTEGER, sha TEXT PRIMARY KEY, role TEXT)")

            def fixed(at):
                return briefing.fixed_tests(c, self.repo, 1, at)

            def made(path, role="brief", lid=1):
                self.put_files({path: path})
                sha = self.commit(path)
                c.execute("INSERT INTO loop_commits VALUES(?, 1, ?, ?)", (lid, sha, role))
                return sha

            self.assertEqual(fixed(base), (None, []))
            first = made(a)
            self.assertEqual(fixed(base), (first, [a]))
            second = made(b)
            self.assertEqual(fixed(base), (second, [a, b]))
            made("src/x.py", role="green")
            made("tests/test_c.py", lid=2)
            self.assertEqual(fixed(base), (second, [a, b]))
            self.git("checkout", "-q", "main")
            self.put_files({"tests/test_main.py": "m", a: "the base has it now"})
            newer = self.commit("moved")
            self.git("checkout", "-q", "work")
            self.git("merge", "-q", "-X", "ours", "-m", "sync", "main")
            self.assertEqual(fixed(newer), (second, [a, b]))


if __name__ == "__main__":
    unittest.main()
