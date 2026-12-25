#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/control.py: `ork loop resume --allow-change` lets one loop make one shown change of a file.
Run: python3 -I cli/tests/loop/test_control_allowchange.py -v"""
import json
import os
import re
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
import orkfork
from orkloop.round import prompt

LISTED, NAMES, FIXED, PROTECTED = "src/x.py", "tests/test_names.py", "tests/test_fixed.py", "ci/x.yml"
BRIEF = f"ROLE: implement\nTASK: set x\nEDIT: none\nCREATE: {LISTED}, {FIXED}\nACCEPT: test -f {LISTED}"
HEX = "0123456789abcdef" * 2
KEY = f"k{HEX}"
BASE = ["one", "two", "three", "four", "five", KEY, *(f"row{i}" for i in range(7, 31))]
TOLD = "rest of the file"


def text(lines):
    return "".join(f"{line}\n" for line in lines)


def change(line, before, after):
    return {"line": line, "before": before, "after": after}


def asked(status, path, wanted):
    changes = {} if wanted is None else {"needs_changes": [{"path": path, **wanted}]}
    return {"status": status, "summary": "s", "disputes": [], "questions": ["may I?"], "needs_files": [path], **changes}


class AllowChange(harness.Flow):
    def setUp(self):
        super().setUp()
        for path in (NAMES, PROTECTED):
            fakelib.write_text(os.path.join(self.repo, path), text(BASE))
        self.commit(self.repo)
        harness.run("git", "-C", self.repo, "push", "-q", "origin", "main")
        self.sql("UPDATE tasks SET brief_text=?, accept=?", BRIEF, f"test -f {LISTED}")
        self.aid, self.wt = self.started("loop.protected_globs=ci/**", "loop.max_rounds=1")[:2]
        fakelib.write_text(os.path.join(self.wt, FIXED), text(BASE))
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'brief')", self.commit(self.wt))

    def start(self, *args):
        self.ork("brief-check", "j", "1")
        return super().start(*args)

    def commit(self, folder):
        for args in (("add", "-A"), ("commit", "-qm", "work", "--allow-empty")):
            harness.run("git", "-C", folder, *args)
        return harness.run("git", "-C", folder, "rev-parse", "HEAD")

    def stop(self):
        said = self.ork("snapshot", "L1")
        self.assertNotIn(HEX, said, "a secret is shown")
        stop = json.loads(said)["stop"]
        [row] = [row for row in stop["wants"] if row["limit"] == "files"]
        self.assertLessEqual({"change", "change_command"}, set(row), "keys of a row with limit files")
        return stop, row

    def unit(self, role, said):
        [(seq,)] = self.sql("SELECT MAX(seq) + 1 FROM loop_units")
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, dir, started, ended, outcome) VALUES(1,?,'round',?,?,?,?,?,'ok')",
                 seq, role, role, self.udir(1, seq), "2100-01-01T00:00:00Z", f"2100-01-01T{seq // 60:02}:{seq % 60:02}:00Z")
        fakelib.write_text(os.path.join(self.udir(1, seq), "out.json"), json.dumps(harness.result(said)))

    def ask(self, wanted, path=NAMES, judged=False):
        """The files row of L1 as it parks after a green round that names path and the wanted change of it."""
        self.unit("green", asked("blocked" if judged else "question", path, wanted))
        if judged:
            self.unit("judge", {})
        self.sql("UPDATE loops SET state='parked', phase=?, park_reason=?, open_blockers=?, seq=(SELECT MAX(seq) FROM loop_units)",
                 *(("judge", "max-rounds", '[{"id": "F1"}]') if judged else ("green", "question", "[]")))
        return self.stop()[1]

    def allow(self, wanted, judged=False):
        row = self.ask(wanted, judged=judged)
        self.assertEqual(row["change"], wanted)
        self.ork(*shlex.split(row["change_command"])[1:])
        self.assertEqual(self.loop_row()[:2], ("green", "running"), row["change_command"])

    def kept(self):
        tables = self.sql("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        return {name: rows for (name,) in tables if (rows := self.sql(f'SELECT * FROM "{name}"'))}

    def refused(self, *args):
        before = self.kept()
        got = orkfork.run(["loop", "resume", "L1", *args], self.env)
        self.assertEqual((got.returncode, self.kept() == before), (3, True), f"(exit code, nothing changed) of {args}: {got.stdout}{got.stderr}")
        self.assertNotIn(HEX, got.stdout + got.stderr, "a secret is shown")

    def next_verify(self):
        """Run a green round with its commit and verify, and no more than start the round after them."""
        self.drive(stop_at=self.sql("SELECT MAX(seq) FROM loop_units")[0][0] + 4)

    def test_a_loop_makes_the_allowed_change_and_no_other(self):
        fakelib.write_text(os.path.join(self.wt, NAMES), text([*BASE, "red line"]))
        self.sql("INSERT INTO loop_commits(loop, unit, sha, role) VALUES(1, 1, ?, 'red')", red := self.commit(self.wt))
        self.sql("UPDATE loops SET red_head=?", red)
        wanted, right = change(2, [], ["zebra"]), [BASE[0], "zebra", *BASE[1:], "red line"]
        self.scenario("green", [{"out": harness.result(asked("blocked", NAMES, wanted))},
                                dict(harness.green(2), write={LISTED: "x = 2\n", NAMES: text([*right, "evil"])}),
                                dict(harness.green(3), write={LISTED: "x = 3\n", NAMES: text(right)})])
        self.scenario("review", [{"hang": True}])
        self.drive()
        stop, row = self.stop()
        self.assertEqual((row["wants"], row["answer"], row["change"]), (NAMES, "allow", wanted))
        self.assertEqual(shlex.split(stop["command"]), ["ork", "loop", "resume", "L1", "--phase", "green", "--allow-file", NAMES])
        before = len(self.ork("log", "-n", "999").splitlines())
        self.ork(*shlex.split(row["change_command"])[1:])
        self.assertIn(NAMES, "\n".join(self.ork("log", "-n", "999").splitlines()[before:]))
        self.next_verify()
        self.assertEqual(self.loop_row()[:3], ("verify", "parked", "max-rounds"), self.rounds())
        for needle in (NAMES, "evil"):
            self.assertIn(needle, self.rounds()[-1])
        row = self.stop()[1]
        self.assertEqual([row[key] for key in ("wants", "claimed", "answer", "change", "change_command")], [NAMES, False, "allow", None, None])
        self.ork("loop", "resume", "L1", "--phase", "green")
        self.next_verify()
        self.assertEqual(self.loop_row()[:2], ("review", "running"), self.rounds()[-1])
        needles = [NAMES, "zebra", TOLD]
        self.assertEqual([[x for x in needles if x in said] for said in self.prompts("green")[:2]], [[], needles], "told before and after")
        self.assertIn(TOLD, self.prompts("review")[0])

    def test_which_change_is_shown_and_what_is_refused(self):
        many = BASE[6:27]
        for name, wanted, shown in (
                ("20 lines on each side", change(7, many[:20], ["new"] * 20), True),
                ("lines after the last one", change(31, [], ["new"]), True),
                ("lines taken away", change(4, ["four"], []), True),
                ("21 lines before", change(7, many, ["new"]), False),
                ("21 lines after", change(7, [], ["new"] * 21), False),
                ("none named", None, False),
                ("other lines stand there", change(3, ["four"], ["new"]), False),
                ("past the end", change(40, [], ["new"]), False),
                ("two lines as one", change(2, [], ["new\nline"]), False),
                ("a secret before", change(6, [KEY], ["new"]), False),
                ("a secret after", change(6, [], [KEY]), False)):
            with self.subTest(name):
                row = self.ask(wanted)
                self.assertEqual((row["change"], row["change_command"] is None), (wanted if shown else None, not shown))
                if not shown:
                    self.refused("--allow-change", NAMES)
        for path in (PROTECTED, FIXED):
            with self.subTest(path):
                row = self.ask(change(2, [], ["new"]), path)
                self.assertEqual((row["answer"], row["change_command"]), ("never", None))
                self.refused("--allow-change", path)
        old = shlex.split(self.ask(change(2, [], ["old"]))["change_command"])[4:]
        self.ask(change(2, [], ["new"]))
        self.refused(*old)
        self.refused("--allow-change", NAMES, "--allow-change", LISTED)
        self.sql("UPDATE loops SET state='running', park_reason=NULL")
        self.refused("--allow-change", NAMES)

    def test_what_a_later_verify_accepts(self):
        path = os.path.join(self.wt, NAMES)
        fakelib.write_text(os.path.join(self.wt, LISTED), "x = 1\n")
        self.commit(self.wt)
        self.allow(change(2, [], ["added"]))
        self.allow(change(2, ["two"], ["TWO"]))
        self.allow(change(4, ["four"], []), judged=True)
        rest = BASE[4:]
        right = text(["one", "added", "TWO", "three", *rest])

        def verify(name, said, *beyond, mode=0o644):
            with self.subTest(name):
                with open(path, "w", newline="") as f:
                    f.write(said)
                os.chmod(path, mode)
                self.commit(self.wt)
                got = orkfork.run(["verify", self.aid], self.env)
                self.assertEqual(got.returncode, 1 if beyond else 0, got.stdout + got.stderr)
                for needle in beyond:
                    self.assertIn(needle, got.stdout + got.stderr)

        verify("a line more", text(["one", "added", "evil", "TWO", "three", *rest]), NAMES, "evil")
        verify("a line less", text(["one", "added", "TWO", "three", *rest[1:]]), NAMES, "five")
        verify("one change twice", text(["one", "added", "TWO", "three", *rest, "added"]), NAMES, "added")
        verify("the change at another place", text(["one", "TWO", "three", *rest, "added"]), NAMES, "added")
        verify("another line end", right.replace("three\n", "three\r\n"), NAMES, "three")
        verify("no line end at the end", right[:-1], NAMES)
        verify("another file mode", right, NAMES, mode=0o755)
        verify("the allowed changes", right)
        self.allow(change(2, ["added"], ["newer"]))
        right = right.replace("added", "newer")
        verify("a change of an allowed line", right)
        with open(path, "w") as f:
            f.write(text(["above", *BASE]))
        self.sql("UPDATE attempts SET base_sha=?", self.commit(self.wt))
        verify("after a sync that moved the lines", "above\n" + right)

    def test_a_round_can_name_the_change_and_the_docs_describe_it(self):
        contract = {"criteria": [], "deps": [], **asked("question", NAMES, change(2, [], ["added"]))}
        green = dict(contract)
        del contract["summary"], contract["disputes"], green["criteria"], green["deps"]
        roles = "\n" + harness.read_file(os.path.join(harness.ROOT, "cli", "references", "loop-roles.md"))
        for role, result in (("green", green), ("contract", contract)):
            self.assertEqual(prompt.validate_result(role, result, {"tdd": False, "open_blockers": []}), [], role)
            self.assertIn("needs_changes", roles.partition(f"\n## {role}\n")[2].partition("\n## ")[0], f"the rules of {role}")
        docs = harness.read_file(os.path.join(harness.ROOT, "docs", "cli.md"))
        named = {word for span in re.findall(r"`([^`\n]+)`", docs) for word in re.findall(r"[\w-]+", span)}
        self.assertEqual({"change", "change_command", "line", "before", "after", "--allow-change"} - named, set(), "not named in docs/cli.md")


if __name__ == "__main__":
    unittest.main()
