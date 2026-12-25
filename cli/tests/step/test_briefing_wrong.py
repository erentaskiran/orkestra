#!/usr/bin/env python3
"""Tests for the step wrong in cli/orkloop/step/briefing.py: ork runs ACCEPT on each wrong solution of a challenge, and one
that passes goes back to the brief round. Run: python3 -I cli/tests/step/test_briefing_wrong.py -v"""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop.forge import issues
from orkloop.loop import places, store
from orkloop.loop.phase import loop_transition
from orkloop.round import collect, inputs, launch, prompt
from orkloop.state import core, schema
from orkloop.step import briefing, kinds, redphase


TITLE, BODY = "x is not set", "Set x."
TEST, ACCEPT = "tests/test_x.py", harness.BRIEF["accept"]
WORD, HANG = "ZEBRAFIX", [{"hang": True}]
WEAK = '''import runpy
import unittest


class SetsX(unittest.TestCase):
    def test_x_is_set(self):
        try:
            seen = runpy.run_path("src/x.py").get("x")
        except FileNotFoundError:
            seen = None
        self.assertIsNotNone(seen, f"x is not set, saw {seen!r}")


if __name__ == "__main__":
    unittest.main()
'''
BETTER = WEAK.replace("self.assertIsNotNone(seen,", "self.assertIsInstance(seen, int,")
FAILED = "F\nFAIL: test_x\nAssertionError: {}\nRan 1 test in {}s\n\nFAILED (failures=1)\n"
PASSED = ".\nRan 1 test in 0.001s\n\nOK\n"
OWN_LIMIT, MACHINE_FULL = "1073741824\noom 1\noom_kill 1\n", "1073741824\noom 0\noom_kill 1\n"


def sets_x(n, text, case="x is read"):
    return harness.wrong(n, harness.new_file("src/x.py", text), case)


def own(blocks):
    """A finding that the challenge round itself gives."""
    return {"id": "F1", "blocks": blocks, "text": "t", "if_ignored": "i", "evidence": "e"}


def unread(n):
    """A wrong solution that adds a file which nobody reads."""
    return harness.wrong(n, harness.new_file(f"src/unread{n}.py", f"{WORD} = {n}"))


def changed(path, old="one", new="two", shown=None):
    """The git diff that changes the only line of the file path, whose name git writes as shown."""
    a, b = shown or (f"a/{path}\t", f"b/{path}\t")
    return f"diff --git {a.strip()} {b.strip()}\n--- {a}\n+++ {b}\n@@ -1 +1 @@\n-{old}\n+{new}\n"


def renamed(old, new):
    return f"diff --git a/{old} b/{new}\nsimilarity index 100%\nrename from {old}\nrename to {new}\n"


class WrongSolutions(harness.Land):
    def from_issue(self, briefs, challenges):
        """Loop L1 from the open issue #7, before its start step."""
        for role, steps in (("brief", briefs), ("challenge", challenges), ("contract", HANG)):
            self.scenario(role, steps)
        self.preflight()
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN"}})
        self.sql("INSERT INTO issue_runs VALUES('j', 1, 'o/r', 7, ?, ?, '2026-01-01 10:00')", BODY, issues.digest(TITLE, BODY))
        self.start(1, "start")

    def brief(self, n, test=WEAK):
        return harness.brief_round({"limits": [f"limit number {n}, see a.txt:1"]}, write={TEST: test})

    def prompts(self, role=None):
        return [harness.read_file(os.path.join(d, "prompt.txt")) for d, r in
                self.sql("SELECT dir, role FROM loop_units WHERE kind='round' ORDER BY seq") if role is None and r != "brief" or r == role]

    def told(self):
        return self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id DESC")[0][0]

    def runs(self):
        return len([b for b in self.calls("bwrap") if b["command"][-1:] == [ACCEPT]])

    def kill(self, unit):
        self.active(unit)
        fakelib.kill_tree(self.state("units.json")[unit]["pgid"])
        self.until(lambda: self.state("units.json").get(unit, {}).get("ActiveState") != "active", f"{unit} ended")
        self.advance(20)

    def assert_word_stays_out(self):
        """The text of a patch is in no commit, no file of the worktree, no message, no Rounds entry and no prompt but that of a
        brief round."""
        [(wt,)] = self.sql("SELECT wt FROM attempts")
        places_ = {"commits": harness.run("git", "-C", self.repo, "log", "-p", "--all"),
                   "messages": str(self.sql("SELECT payload FROM outbox WHERE kind='notify'")),
                   "rounds": str(self.sql("SELECT text FROM dossier WHERE section='Rounds'")),
                   "events": str(self.sql("SELECT detail FROM events")), "prompts": "\n".join(self.prompts())}
        for folder, dirs, files in os.walk(wt):
            dirs[:] = [d for d in dirs if d != ".git"]
            places_.update({os.path.join(folder, f): harness.read_file(os.path.join(folder, f)) for f in files})
        for name, text in places_.items():
            self.assertNotIn(WORD, text, name)

    def by_hand(self):
        """A loop after its start step and a commit with a test and some files, whose steps this process runs. self.reply gives the
        answer of ACCEPT for a run: (exit code, output) or what the kernel wrote about a kill."""
        _, self.wt, _ = self.started()[:3]
        for patch in (mock.patch.dict(os.environ, self.env), mock.patch.object(core, "STATE", self.state_dir),
                      mock.patch.object(redphase, "step_cmd", self.answer)):
            patch.start()
            self.addCleanup(patch.stop)
        self.c = schema.db()
        self.addCleanup(self.c.close)
        for path in (TEST, "tests/test_old.py", "src/a.py", "src/my file.py", "src/ü.py", "Makefile"):
            fakelib.write_text(os.path.join(self.wt, path), "one\n")
        for args in (("add", "-A"), ("commit", "-qm", "brief")):
            harness.run("git", "-C", self.wt, *args)
        self.head, self.seq, self.ran = harness.run("git", "-C", self.wt, "rev-parse", "HEAD"), 100, []
        self.checked = self.unit("step", "briefcheck", {"event": "pass", "report": {"head": self.head, "accept": f"{ACCEPT} && true"}})

    def unit(self, kind, role, out):
        self.seq += 1
        d = self.udir(1, self.seq)
        fakelib.write_text(os.path.join(d, "out.json"), json.dumps(out))
        self.c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, outcome) VALUES(1, ?, ?, ?, 'challenge', ?, 'ok')",
                       (self.seq, kind, role, d))
        self.c.commit()
        return d

    def answer(self, ctx, kind, trial, command, junit_dir=None):
        """step_cmd: note what the worktree holds, leave files behind, and give the answer of self.reply."""
        ctx["k"] = ctx.get("k", 0) + 1
        d = os.path.join(ctx["unit"]["dir"], f"c{ctx['k']}")
        for name in ("out.json", "err.log"):
            fakelib.write_text(os.path.join(d, name), "")
        if kind == "setup":
            for path in ("installed.txt", ".ork-tmp/setup"):
                fakelib.write_text(os.path.join(trial, path), "SETUP")
            fakelib.write_text(os.path.join(trial, "a.txt"), "SETUP")
            self.ran.append(kind)
            return ctx["k"], 0
        state = {"command": command, "kind": kind, "minutes": float(ctx["cfg"]["loop.step_timeout_min"]), "trial": trial,
                 "head": harness.run("git", "-C", trial, "rev-parse", "HEAD"), "tmp": os.listdir(os.path.join(trial, ".ork-tmp")),
                 "cache": os.listdir(os.path.join(trial, ".pytest_cache")),
                 "files": {p: harness.read_file(os.path.join(trial, p)) for p in ("a.txt", "installed.txt", "src/a.py", "src/x.py")}}
        self.ran.append(state)
        locked = os.path.join(trial, ".ork-tmp", "locked")
        fakelib.write_text(os.path.join(locked, "left"), "left")
        fakelib.write_text(os.path.join(trial, ".pytest_cache", "left"), "left")
        os.chmod(locked, 0)
        got = self.reply(state)
        if isinstance(got, str):
            fakelib.write_text(os.path.join(d, "memory"), got)
            raise core.Failed("suite command: out of memory")
        fakelib.write_text(os.path.join(d, "err.log"), got[1])
        return ctx["k"], got[0]

    def reply(self, state):
        """By default a test that fails and prints src/x.py and src/a.py."""
        return 1, FAILED.format((state["files"]["src/x.py"], state["files"]["src/a.py"]), "0.001")

    def step(self, tries, findings=(), cfg=None, **more):
        """(the verdict of the step, the findings that the loop reads) after a challenge with the wrong solutions tries."""
        self.ran = []
        result = {"status": "done", "understood": "u", "findings": list(findings), **({} if tries is None else {"wrong": tries}), **more}
        d = self.unit("round", "challenge", harness.result(result))
        loop = self.c.execute("SELECT * FROM loops WHERE id=1").fetchone()
        ctx = {"loop": loop, "wt": self.wt, "cfg": {**store.loop_cfg(self.c, loop), "job.setup": "make", **(cfg or {})},
               "pkg": os.path.join(self.d, "pkg"), "unit": {"loop": 1, "seq": self.seq + 1, "dir": self.udir(1, self.seq + 1), "unit": "x"}}
        got = kinds.STEP_KINDS["wrong"](self.c, ctx)
        return got, inputs.checked({"role": "challenge", "dir": d}, result)["findings"]

    def refused(self, *args, **kw):
        with self.assertRaises(core.Refused) as got:
            self.step(*args, **kw)
        self.c.execute("UPDATE loop_units SET outcome='invalid' WHERE seq=?", (self.seq,))
        return str(got.exception)

    def found(self, *args, **kw):
        got, findings = self.step(*args, **kw)
        self.assertEqual(got["event"], "pass")
        return findings

    def replying(self, reply):
        return mock.patch.object(self, "reply", reply)

    def test_a_wrong_solution_that_passes_comes_back_once_and_then_goes_on(self):
        slow = sets_x(1, "import time\ntime.sleep(900)")
        passing = sets_x(3, f"x = '{WORD}'", "x is a text")
        self.from_issue([self.brief(1), self.brief(2)], [harness.challenge(tries=[slow, sets_x(2, "y = 1"), passing]), harness.challenge(
            tries=[sets_x(n, text) for n, text in enumerate(("y = 2", "x = None", "z = 3"), 4)])])
        self.drive(stop_at=7)
        self.until(lambda: self.runs() == 4, "the patch that never ends")
        self.kill("ork-L1-u7")
        self.tick(post=False)
        self.until(lambda: self.runs() == 6, "the patch that never ends, again")
        self.advance(301)
        self.drive(stop_at=9)
        cycle = [("brief", "ok"), ("commit", "ok"), ("briefcheck", "ok"), ("challenge", "ok"), ("collect", "ok")]
        self.assertEqual(self.roles(), [("start", "ok"), *cycle, ("wrong", "lost"), ("wrong", "ok"), ("brief", None)])
        limits = [r["argv"] for r in self.calls("systemd_run") if "ork-L1-u8-c2" in str(r)]
        self.assertTrue(any("RuntimeMaxSec=360" in str(argv) for argv in limits), limits)
        self.drive(stop_at=15)
        self.assertEqual(self.roles()[8:], [*cycle, ("wrong", "ok"), ("contract", None)])
        first, second = self.prompts("brief")
        self.assertNotIn(WORD, first)
        told = second.split("\n## FINDINGS TO ADDRESS\n")[1]
        for words in ("W3", '"blocks": false', '"breaks": "R1"', '"case": "x is a text"', json.dumps(passing["patch"])):
            self.assertIn(words, told)
        for wrong in ("W1", "W2", "W5"):
            self.assertNotIn(wrong, told)
        [contract] = self.prompts("contract")
        self.assertEqual([line[:9] for line in contract.splitlines() if line.startswith("| u")], ["| u5-W3: "])
        self.assertEqual(self.sql("SELECT open_blockers FROM loops"), [("[]",)])
        self.assertIn(WORD, str(self.sql("SELECT text FROM dossier WHERE section='Follow-ups'")))
        self.assert_word_stays_out()
        self.assertEqual(os.listdir(os.path.join(self.state_dir, "trial")), [])

    def test_the_third_challenge_with_a_wrong_solution_that_passes_goes_on(self):
        passing = sets_x(1, f"x = '{WORD}'", "x is a text")
        tries = harness.challenge(tries=[passing, unread(2), unread(3)])
        self.from_issue([self.brief(n) for n in range(3)], [tries, harness.challenge(own(True)), tries])
        self.drive(stop_at=20)
        self.assertEqual((self.loop_row()[:3], self.roles()[19]), (("contract", "running", None), ("contract", None)))
        self.assertEqual(self.roles().count(("challenge", "ok")), 3)
        self.assertEqual(self.sql("SELECT payload FROM outbox WHERE kind='notify'"), [])
        [(event,)] = self.sql("SELECT detail FROM events WHERE kind='challenge-carried'")
        for words in ("u17-W1", "R1", "x is a text"):
            self.assertIn(words, event)
        self.assert_word_stays_out()

    def test_what_blocks(self):
        self.by_hand()
        three = [sets_x(n, f"y = {n}") for n in (1, 2, 3)]
        with self.replying(lambda state: (0, PASSED) if "y = 1" in state["files"]["src/x.py"] else (1, "caught")):
            passes = self.found(three)
            again = self.found([sets_x(n, f"z = {n}") for n in (1, 2, 3)])
        with self.replying(lambda state: (0, PASSED)):
            chance = self.found(three)
        self.assertEqual([[f["blocks"] for f in found] for found in (passes, again, chance)], [[False], [False], [True]])
        self.assertEqual((again[0]["id"], chance[0]["id"]), (passes[0]["id"], "ACCEPT"))
        for findings, ways in ((again, ("contract", "contract")), (chance, ("brief", "max-challenges"))):
            self.assertTrue(all(f["if_ignored"].strip() for f in findings))
            for count, want in enumerate(ways, 2):
                loop = {"phase": "challenge", "state": "running", "challenges": count, "open_blockers": []}
                event = collect.loop_result_event("challenge", {"status": "done", "findings": findings}, loop)
                new = loop_transition(loop, event, {})
                self.assertEqual(new.get("park_reason") or new["phase"], want)

    def test_a_finding_that_does_not_block_beside_known_wrong_solutions(self):
        self.by_hand()
        old = [sets_x(n, f"x = {n}") for n in range(3)]
        with self.replying(lambda state: (0, PASSED) if "x = " in state["files"]["src/x.py"] else (1, "caught")):
            self.found(old)
        with self.replying(lambda state: (0, PASSED) if "x = 1" in state["files"]["src/x.py"] else (1, "caught")):
            first, second = self.found(None, [own(False)])
        self.assertEqual((first, second["patch"]), (own(False), old[1]["patch"]))
        self.assertEqual([s["files"]["src/x.py"] for s in self.ran[1:]], ["", "x = 2\n", "x = 1\n", "x = 0\n"])
        self.c.execute("DELETE FROM loop_units WHERE role='challenge' AND seq=?", (self.seq,))
        with self.replying(lambda state: (1, "caught")):
            self.assertEqual(self.found(None, [own(False)]), [own(False)])
            self.assertEqual(len(self.ran), 5)
            self.c.execute("DELETE FROM loop_units WHERE role='challenge' AND seq=?", (self.seq,))
            self.assertEqual(self.found([sets_x(1, "y = 1")], [own(False)]), [own(False)])
            self.assertEqual(len(self.ran), 5)
        with self.replying(lambda state: (0, PASSED)):
            self.assertEqual([f["blocks"] for f in self.found(None, [own(False)])], [False, True])

    def test_two_refusals_park_with_the_reasons(self):
        self.from_issue([self.brief(1, BETTER)], [harness.challenge(tries=[unread(n) for n in (1, 2, 3)]),
                                                  harness.challenge(tries=[sets_x(1, "y = 1"), sets_x(2, "z = 1"), harness.wrong(3, WORD)])])
        self.drive()
        self.assertEqual(self.loop_row()[:3], ("challenge", "parked", "invalid-twice"))
        self.assertEqual(self.roles()[4:], [("challenge", "invalid"), ("collect", "ok"), ("wrong", "failed")] * 2)
        first, second = (e for (e,) in self.sql("SELECT error FROM loop_units WHERE role='challenge' ORDER BY seq"))
        self.assertIn(first, self.prompts("challenge")[1])
        for words in ("no wrong solution changes what ACCEPT prints", "change code that the test runs", "does not say what it saw"):
            self.assertIn(words, first)
        for words in ("2 wrong solution(s)", "W3 does not count: git does not apply it: error: "):
            self.assertIn(words, second)
            self.assertIn(words, self.told())
        before = self.loop_row()
        self.ork("loop", "resume", "L1", "--phase", "contract", code=3)
        self.assertEqual(self.loop_row(), before)
        self.assert_word_stays_out()

    def test_which_patches_count(self):
        self.by_hand()
        good = [sets_x(8, "y = 1"), sets_x(9, "z = 1")]
        long = harness.new_file("src/x.py", "y" * 10000)
        for name, patch, words in (
                ("no diff", "x = 1\n", "git does not apply it: error"), ("blank hunk", "diff --git a/src/a.py b/src/a.py\n", "git does not"),
                ("another text", changed("src/a.py", "zero"), "git does not apply it: error: patch failed: src/a.py"),
                ("no effect", changed("src/a.py", "one", "one"), "it changes nothing"), ("too long", long, f"it has {len(long)} characters"),
                ("a test file", changed("tests/test_old.py"), "touches the test file tests/test_old.py"),
                ("a new test file", harness.new_file("tests/test_ö.py", "n"), "touches the test file tests/test_ö.py"),
                ("a protected file", changed("Makefile"), "touches the protected file Makefile"),
                ("a rename into the tests", renamed("src/a.py", "tests/test_a.py"), "touches the test file tests/test_a.py"),
                ("a rename out of the tests", renamed("tests/test_old.py", "src/old.py"), "touches the test file tests/test_old.py"),
                ("the folder of a run", harness.new_file(".ork-tmp", "n"), "touches the reserved file .ork-tmp"),
                ("a file of SETUP", harness.new_file("installed.txt", "n"), "git does not apply it"),
                ("above the worktree", harness.new_file("../above.py", "n"), "git does not apply it: error: invalid path")):
            with self.subTest(name=name):
                text = self.refused([harness.wrong(1, patch), *good])
                line = next(x for x in text.splitlines() if x.startswith("- ") and "-W1 does not count" in x)
                self.assertIn(words, line)
                self.assertIn("2 wrong solution(s) in `wrong` count", text)
                self.assertEqual(len(self.ran), 4)
                self.assertFalse(os.path.exists(os.path.join(self.state_dir, "trial", "above.py")))
        for name, patch in (("no line end", changed("src/a.py").rstrip("\n")), ("a space", changed("src/my file.py")),
                            ("not ASCII", changed("src/ü.py")), ("the limit", long[:-2 - (len(long) - 10000)] + "\n"),
                            ("quoted by git", changed("src/ü.py", shown=('"a/src/\\303\\274.py"', '"b/src/\\303\\274.py"')))):
            with self.subTest(name=name):
                self.assertEqual(self.found([harness.wrong(1, patch), *good]), [])
                self.assertEqual(len(self.ran), 5)

    def test_what_the_answers_of_accept_mean(self):
        self.by_hand()
        three = [sets_x(n, f"y = {n}") for n in (1, 2, 3)]

        def when(answer, other=(1, FAILED.format("[1, 1] != [1, 4]", "0.001")), at="y = 1"):
            return self.replying(lambda state: answer if at in state["files"]["src/x.py"] else other)

        def at_base(answer):
            return self.replying(lambda state: answer if not state["files"]["src/x.py"] else (1, "caught"))

        for out, differs in ((FAILED.format("[1, 1] != [1, 4]", "0.732"), False), (FAILED.format("[0, 0] != [1, 4]", "0.001"), True),
                             (FAILED.format("[1, 1] != [1, 4]", "0.001") + "1", True)):
            with self.subTest(out=out), when((1, out)):
                if differs:
                    self.assertEqual(self.found(three), [])
                else:
                    self.assertIn("no wrong solution changes", self.refused(three))
        with when((1, "<X at 0x7f3a11223344>"), (1, "<X at 0x7f3a99887766>")):
            self.assertIn("no wrong solution changes", self.refused(three))
        with when((2, "same"), (1, "same")):
            self.assertEqual(self.found(three), [])
        for name, rc, out, passes in (("passed", 0, PASSED, True), ("skipped", 0, "Ran 1 test in 0.001s\n\nOK (skipped=1)\n", True),
                                      ("no test", 0, "Ran 0 tests in 0.000s\n\nOK\n", False), ("failed", 5, PASSED, False),
                                      ("time limit", 124, "", False)):
            with self.subTest(name=name), when((rc, out)):
                self.assertEqual([f["id"][-2:] for f in self.found(three)], ["W1"] if passes else [])
                self.c.execute("DELETE FROM loop_units WHERE role='challenge'")
        with when((0, PASSED)):
            [finding] = self.found([three[0], harness.wrong(2, "no diff"), harness.wrong(3, "no diff")])
        self.assertEqual((finding["patch"], finding["breaks"], finding["case"]), (three[0]["patch"], "R1", "x is read"))
        self.assertNotIn("diff --git", finding["text"])
        self.c.execute("DELETE FROM loop_units WHERE role='challenge'")
        with when(OWN_LIMIT):
            self.assertEqual(self.found(three), [])
            self.assertEqual(len(self.ran), 5)
        with when(MACHINE_FULL), self.assertRaisesRegex(core.Failed, "out of memory"):
            self.step(three)
        with at_base((0, PASSED)):
            [finding] = self.found(three)
            self.assertIn("depends on chance", finding["text"])
            self.assertEqual(len(self.ran), 2)
        for answer in (OWN_LIMIT, (124, ""), (None, ""), (1, "bwrap: Can't find source path\n")):
            with self.subTest(answer=answer), at_base(answer), self.assertRaises(core.Failed):
                self.step(three)
        self.assertEqual(self.found([sets_x(n, f"y = {n}") for n in range(8)]), [])
        self.assertEqual([s["files"]["src/x.py"] for s in self.ran[1:]], ["", *(f"y = {n}\n" for n in range(6))])

    def test_each_run_starts_from_the_same_worktree(self):
        self.by_hand()
        self.assertEqual(self.found([harness.wrong(1, changed("src/a.py")), sets_x(2, "y = 1"), harness.wrong(3, changed("a.txt", "a"))]
                                    + [sets_x(4, "y = 2"), harness.wrong(5, changed("src/a.py", "one", "three"))]), [])
        setup, *runs = self.ran
        self.assertEqual(setup, "setup")
        self.assertEqual([(s["files"]["src/a.py"], s["files"]["src/x.py"]) for s in runs],
                         [("one\n", ""), ("two\n", ""), ("one\n", "y = 1\n"), ("one\n", "y = 2\n"), ("three\n", "")])
        for state in runs:
            self.assertEqual((state["files"]["a.txt"], state["files"]["installed.txt"], state["tmp"], state["cache"]), ("SETUP", "SETUP", [], []))
            self.assertEqual((state["head"], state["command"], state["kind"], state["minutes"], state["trial"]),
                             (self.head, f"{ACCEPT} && true", "suite", 5.0, self.trial))
        self.assertFalse(os.path.exists(self.trial))

    def test_no_run_uses_what_python_compiled_from_another_patch(self):
        self.by_hand()
        caches = []

        def reply(state):
            """Run src/a.py in the open trial, with the same second on each version of it. All versions have the same size."""
            src = os.path.join(state["trial"], "src")
            caches.append(os.path.exists(os.path.join(src, "__pycache__")))
            os.utime(os.path.join(src, "a.py"), (1700000000, 1700000000))
            code = f"import sys; sys.path.insert(0, {src!r}); import a; print(a.v); sys.exit(a.v != 2)"
            ran = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
            self.assertTrue(os.path.exists(os.path.join(src, "__pycache__")))
            return ran.returncode, ran.stdout + ran.stderr

        with self.replying(reply):
            found = self.found([harness.wrong(n, changed("src/a.py", new=f"v={n}")) for n in (1, 2, 3)])
        self.assertEqual([f["id"] for f in found], [f"u{self.seq}-W2"])
        self.assertEqual(caches, [False] * 4)

    def test_known_wrong_solutions(self):
        self.by_hand()
        old = [sets_x(n, f"x = {n}") for n in range(5)]
        new = [sets_x(n, f"y = {n}") for n in (1, 2, 3)]

        def seen():
            return [s["files"]["src/x.py"].strip() for s in self.ran[2:]]

        with self.replying(lambda state: (0, PASSED) if "x = " in state["files"]["src/x.py"] else (1, "caught")):
            self.assertEqual(len(self.found(old)), 5)
            first = self.found(new)
            self.assertEqual(seen(), ["x = 4", "x = 3", "x = 2", "y = 1", "y = 2", "y = 3"])
            self.assertEqual([f["patch"] for f in first], [old[n]["patch"] for n in (4, 3, 2)])
        with self.replying(lambda state: (1, "caught")):
            self.assertIn("no wrong solution changes", self.refused(new))
            self.assertIn("0 wrong solution(s)", self.refused(None))
        self.assertEqual(self.found(new), [])
        self.assertEqual(len(seen()), 6)
        self.assertEqual(inputs.known_wrong(self.c, 1, self.seq + 1), [])
        self.assertEqual(len(inputs.known_wrong(self.c, 1, self.seq)), 3)
        self.assertEqual(self.found(new), [])
        self.assertEqual(seen(), ["y = 1", "y = 2", "y = 3"])

    def test_what_starts_no_run_and_what_fails_the_step(self):
        self.by_hand()
        older = {"id": "F1", "text": "t", "evidence": "e"}
        with mock.patch.object(briefing.verify, "trial", side_effect=AssertionError("a trial")):
            for findings in ([own(True)], [own(False), own(True)], [older]):
                self.assertEqual(self.found(None, findings), findings)
        self.assertEqual(self.ran, [])
        with mock.patch.object(redphase, "setup_trial", return_value="SETUP failed"), self.assertRaisesRegex(core.Failed, "SETUP failed"):
            self.step(harness.WRONG)
        fakelib.write_text(os.path.join(self.checked, "out.json"), json.dumps({"event": "pass", "detail": "no brief"}))
        with self.assertRaisesRegex(core.Failed, "no report of a briefcheck"):
            self.step(harness.WRONG)
        fakelib.write_text(os.path.join(self.d, "rc"), "3")
        step = {"kind": "step", "role": "wrong", "outcome": "failed", "dir": self.d}
        self.assertTrue(briefing.steps.after.red_refused(step))

    def test_the_result_the_place_and_the_phase(self):
        good = {"status": "done", "understood": "u", "findings": [], "wrong": harness.WRONG}
        found = {**good, "findings": [own(True)]}
        for result in (good, found, {k: v for k, v in found.items() if k != "wrong"}):
            self.assertEqual(prompt.validate_result("challenge", result, {}), [])
        bad = [{**good, "wrong": harness.WRONG[:n]} for n in range(3)] + [{k: v for k, v in good.items() if k != "wrong"}]
        for key in ("id", "breaks", "case", "patch"):
            for entry in ({**harness.WRONG[0], key: ""}, {**harness.WRONG[0], key: " \n\t"}, {k: v for k, v in harness.WRONG[0].items() if k != key}):
                bad.append({**good, "wrong": [entry, *harness.WRONG[1:]]})
        bad.append({**good, "wrong": [{**harness.WRONG[0], "more": "m"}, *harness.WRONG[1:]]})
        for result in bad:
            with self.subTest(result=result):
                self.assertTrue(prompt.validate_result("challenge", result, {}))
        self.assertIn("wrong", kinds.STEP_KINDS)
        self.assertTrue(places.heavy("wrong", {}))
        self.assertEqual(places.RANK["wrong"], places.RANK["redcheck"])
        for phase, outcome, want in (("challenge", "ok", ("collect", "wrong")), ("brief", "ok", ("collect",)), ("contract", "ok", ("collect",)),
                                     ("challenge", "invalid", ("collect",))):
            with self.subTest(phase=phase, outcome=outcome):
                self.assertEqual(launch.round_steps({"attempt": "a", "phase": phase}, {"role": "challenge", "outcome": outcome}), want)


if __name__ == "__main__":
    unittest.main()
