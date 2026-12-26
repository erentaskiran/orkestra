#!/usr/bin/env python3
"""Further cases of ork loose (#757) beside test_tick_loose.py.
Run: python3 -I cli/tests/loop/test_tick_loose_cases.py -v"""
import contextlib
import fcntl
import io
import json
import os
import shlex
import signal
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import orkfork
from orkloop import cli
from orkloop.loop import byhand, places
from orkloop.state import core
from orkloop.step import loose

COLD_STARTS = 1, "--run has to wait for its place as a process while the test ticks beside it"

LEFTOVERS = """import json, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import tick
from orkloop.state import schema
print(json.dumps(tick.trial_leftovers(schema.db())))
"""


class Repo(unittest.TestCase):
    """The merged change and its pieces, on a repository of its own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@localhost")

    def git(self, *a):
        return harness.run("git", "-C", self.repo, *a)

    def commit(self, message, files=(), remove=()):
        for name, data in dict(files).items():
            full = os.path.join(self.repo, name)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
        for name in remove:
            os.remove(os.path.join(self.repo, name))
        self.git("add", "-A")
        self.git("commit", "-qm", message, "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def test_comment_signs_and_documents(self):
        comments = {"a.py": b"# x\n", "a.sh": b"# x\n", "a.c": b"// x\n", "a.sql": b"-- x\n"}
        code = {"b.c": b"#define A 1\n", "b.h": b"#include <a.h>\n", "b.css": b"#menu {\n", "b.sh": b"#!/bin/sh\n",
                "b.unknown": b"# x\n", "s.py": b's = """\n# x\n"""\n', "docs/CMakeLists.txt": b"project(a)\n"}
        documents = {"d.md": b"x\n", "d.markdown": b"x\n", "d.rst": b"x\n", "d.adoc": b"x\n"}
        old = self.commit("base", {"moved.py": b"v = 1\n", "mode.py": b"v = 2\n"})
        os.chmod(os.path.join(self.repo, "mode.py"), 0o755)
        os.rename(os.path.join(self.repo, "moved.py"), os.path.join(self.repo, "renamed.py"))
        new = self.commit("work", {**comments, **code, **documents, "bin.dat": b"\0\1\n", "tests/t.py": b"x = 1\n"})
        found = loose.split(self.repo, old, new, ["tests/**"])
        self.assertEqual(sorted(p["file"] for p in found), sorted(code))

    def test_removed_at_the_top_and_deleted(self):
        old = self.commit("base", {"top.py": b"a = 1\nb = 2\n", "gone.py": b"g = 1\n"})
        os.chmod(os.path.join(self.repo, "gone.py"), 0o755)
        old = self.commit("mode")
        new = self.commit("work", {"top.py": b"b = 2\n"}, remove=["gone.py"])
        found = {p["file"]: p for p in loose.split(self.repo, old, new, [])}
        self.assertEqual({k: p["lines"] for k, p in found.items()}, {"top.py": [0, 0], "gone.py": [0, 0]})
        for piece in found.values():
            self.assertIsNone(loose.undo(self.repo, self.repo, piece))
        with open(os.path.join(self.repo, "top.py"), "rb") as f:
            self.assertEqual(f.read(), b"a = 1\nb = 2\n")
        self.assertTrue(os.access(os.path.join(self.repo, "gone.py"), os.X_OK))
        self.assertIn("does not apply", loose.undo(self.repo, self.repo, found["top.py"]))

    def test_the_change_does_not_depend_on_where_the_base_is(self):
        lines = b"".join(b"v%d = %d\n" % (n, n) for n in range(20))
        base = self.commit("base", {"a.py": lines})
        self.git("checkout", "-qb", "work")
        head = self.commit("work", {"a.py": lines + b"w = 1\n"})
        for how in ("merge", "squash", "rebase"):
            with self.subTest(how=how):
                self.git("checkout", "-qf", "-B", "main", base)
                before = self.commit("other", {"a.py": b"o = 1\n" + lines})
                if how == "merge":
                    self.git("merge", "-q", "--no-ff", "--no-edit", "work")
                elif how == "squash":
                    self.git("merge", "-q", "--squash", "work")
                    self.git("commit", "-qm", "squashed")
                else:
                    self.git("cherry-pick", head)
                merged = self.git("rev-parse", "HEAD")
                later = self.commit("later", {"b.py": b"b = 1\n"})
                for ref, detail in ((later, f"pr #1 merge {merged}"), (before, "pr #1 merge unknown")):
                    old, new = loose.find(self.repo, ref, base, head, detail)
                    self.assertEqual([(p["file"], p["lines"]) for p in loose.split(self.repo, old, new, [])],
                                     [("a.py", [22, 22])])
        self.assertIsNone(loose.find(self.repo, base, base, "0" * 40, "pr #1 merge " + "0" * 40))


class Stubbed(loose.Runs):
    def __init__(self, accept, reports):
        self.accept, self.shown, self.suite = "accept", ["a", "b"], "suite"
        self.accepts, self.reports = list(accept), list(reports)

    def run_accept(self, piece):
        return self.accepts.pop(0)

    def run_suite(self, piece):
        return self.reports.pop(0)


class Results(unittest.TestCase):
    def test_a_test_that_fails_with_the_full_change_says_nothing(self):
        red = {"a": "failed", "b": "passed"}
        runs = Stubbed([0, 1, 0, 0, 0], [red, red, {"a": "failed", "b": "failed"}, "no report"])
        full = runs.full()
        self.assertEqual((full["why"], full["known"]), ("", ["b"]))
        self.assertEqual(runs.piece({}, full), ("held", ["accept"], ""))
        result, tests, why = runs.piece({}, full)
        self.assertEqual((result, tests), ("unclear", []))
        self.assertIn("already fails with the full change", why)
        self.assertEqual(runs.piece({}, full), ("held", ["b"], ""))
        self.assertEqual(runs.piece({}, full), ("unclear", [], "no report"))

    def test_setup_that_fails_leaves_every_piece_unclear(self):
        full = Stubbed(["SETUP failed in the trial worktree (exit 1)"], []).full()
        self.assertIn("SETUP failed", full["why"])


class Trials(harness.MergeClock, harness.SyncBase):
    """A merged loop of one piece. Its ACCEPT fails without the piece, after it blocks while the file block is there."""

    def setUp(self):
        super().setUp()
        self.push_other("src/calc.py", "v = 1\n")
        block, blocked = (shlex.quote(os.path.join(self.d, name)) for name in ("block", "blocked"))
        self.accept = (f"grep -q 'v = 2' src/calc.py || {{ test ! -e {block} || {{ echo $$ > {blocked}; "
                       "exec sleep 600; }; false; }")
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", self.accept)
        self.orks(["config-set", "loop.max_heavy", "1"])

    def merged(self):
        self.approved("src/calc.py", "v = 2\n")
        self.drive()

    def block(self, on):
        flag = os.path.join(self.d, "block")
        if on:
            open(flag, "w").close()
        else:
            os.remove(flag)

    def loose(self):
        return json.loads(self.ork("loose", "L1"))

    def _open_launches(self):
        return self.sql("SELECT unit, dir FROM loop_units WHERE ended IS NULL AND unit IS NOT NULL")

    def blocked(self):
        """The process id of the command of the runner's trial that blocks."""
        name = os.path.join(self.d, "blocked")
        for _ in range(4):
            self.advance(40)
            self.tick(post=False)
        self.until(lambda: harness.read_file(name).endswith("\n"), "the trial at its piece")
        return int(harness.read_file(name))

    def waiting_entry(self):
        path = os.path.join(self.env["ORK_STATE"], "heavy", "0-1.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump({"boot": places.boot(), "pid": os.getpid(), "pid_start": places.pid_start(os.getpid()),
                       "name": "make", "unit": "ork-heavy-x", "state": "waiting", "asked": 0, "order": 1,
                       "until": 2_000_000, "started": None}, f)
        return path

    def tries(self):
        with open(os.path.join(self.env["ORK_STATE"], "loose", "L2.tries")) as f:
            return json.load(f)

    def trial_dirs(self):
        root = os.path.join(self.env["ORK_STATE"], "trial")
        return os.listdir(root) if os.path.isdir(root) else []

    def leftovers(self):
        p = orkfork.run([os.path.dirname(harness.ORK)], self.env, code=LEFTOVERS)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_restart_and_a_run_beside_the_runner(self):
        self.merged()
        self.orks(["config-set", "loop.loose_check", "on"])
        self.block(True)
        pid = self.blocked()
        held = self.trial_dirs()
        self.assertEqual((self.leftovers(), self.trial_dirs(), self.gone(pid)), ([], held, False))
        self.block(False)
        queue = os.path.join(self.env["ORK_STATE"], "heavy")
        run = self.spawn(sys.executable, harness.ORK, "loose", "L1", "--run")
        self.until(lambda: os.path.isdir(queue) and os.listdir(queue), "--run in the queue")
        self.tick(post=False)
        self.assertTrue(self.gone(pid))
        code = run.wait(timeout=harness.WAIT)
        out, err = run.stdout.read(), run.stderr.read()
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["done"], out)
        self.assertEqual(self.loose(), json.loads(out))
        self.assertEqual(self.trial_dirs(), [])
        self.assertNotIn(os.path.join(self.env["ORK_STATE"], "trial"),
                         harness.run("git", "-C", self.repo, "worktree", "list"))
        scopes = set()
        for call in self.calls("systemd_run"):
            bound = call["properties"].get("BindsTo")
            if bound and any(self.accept in w for w in call["command"]):
                self.assertIn(bound.removesuffix(".scope"), scopes, call)
            scopes.add(call["unit"].removesuffix(".scope"))

    def test_a_tick_does_not_wait_for_the_lock_of_a_landing(self):
        self.merged()
        self.orks(["config-set", "loop.loose_check", "on"])
        self.block(True)
        pid = self.blocked()
        left = self.trial_dirs()
        self.assertEqual(len(left), 1)

        def open_units():
            return self.sql("SELECT id FROM loop_units WHERE role='loose' AND outcome IS NULL")
        lock = os.path.join(self.env["ORK_STATE"], core.lock_name(self.repo))
        self.assertTrue(os.path.exists(lock))
        with open(lock, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            entry = self.waiting_entry()
            self.tick(post=False)
            self.assertEqual((self.gone(pid), open_units(), self.trial_dirs()), (True, [], left))
            os.remove(entry)
            self.advance(40)
            self.tick(post=False)
            self.assertEqual(len(open_units()), 1)
            self.until(lambda: len(self.trial_dirs()) == 2, "the next trial at the lock")
            self.waiting_entry()
            self.tick(post=False)
            self.assertEqual((open_units(), len(self.trial_dirs())), ([], 2))
        self.tick(post=False)
        self.assertEqual(self.trial_dirs(), [])
        self.assertNotIn(os.path.join(self.env["ORK_STATE"], "trial"),
                         harness.run("git", "-C", self.repo, "worktree", "list"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE role='loose'"), [(1,)])

    def test_a_trial_stopped_before_its_first_result_lists_every_piece(self):
        self.merged()
        self.assertEqual(self.loose(), {"loop": 1, "done": False, "pieces": None})
        self.orks(["config-set", "loop.loose_check", "on"])
        self.block(True)
        blocked = os.path.join(self.d, "blocked")
        want = {"loop": 1, "done": False,
                "pieces": [{"file": "src/calc.py", "lines": [1, 1], "result": None, "tests": [], "why": ""}]}
        for where, accept in (("the full run", f"echo $$ > {shlex.quote(blocked)}; exec sleep 600"),
                              ("the first piece", self.accept)):
            with self.subTest(where=where):
                self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", accept)
                pid = self.blocked()
                os.remove(blocked)
                entry = self.waiting_entry()
                self.tick(post=False)
                self.assertTrue(self.gone(pid))
                self.assertEqual(self.loose(), want)
                os.remove(entry)

    def test_a_trial_that_fails_as_a_whole_stands_in_nobody_s_way(self):
        self.merged()
        for table, change in (("loops", "id=2, attempt='x'"), ("attempts", "id='x', head='" + "0" * 40 + "'")):
            self.sql(f"CREATE TABLE copy AS SELECT * FROM {table} LIMIT 1")
            self.sql(f"UPDATE copy SET {change}")
            self.sql(f"INSERT INTO {table} SELECT * FROM copy")
            self.sql("DROP TABLE copy")
        self.sql("INSERT INTO events VALUES('', 'j', 'x', 'merged', ?)", "pr #1 merge " + "0" * 40)
        self.orks(["config-set", "loop.loose_check", "on"])
        rows = self.sql("SELECT * FROM loops")

        def settle():
            self.advance(40)
            self.tick(post=False)
            self.until(lambda: not any(u.get("ActiveState") == "active" for u in self.state("units.json").values()),
                       "no unit runs")
        for _ in range(4):
            settle()
        self.assertEqual(json.loads(self.ork("loose", "L2")), {"loop": 2, "done": False, "pieces": None})
        self.assertEqual((self.loose()["done"], self.tries()), (True, 1))
        self.assertEqual(self.sql("SELECT * FROM loops"), rows)
        for name in ("L2.json", "L2.tries"):
            os.remove(os.path.join(self.env["ORK_STATE"], "loose", name))
        self.sql("UPDATE loops SET job='nojob' WHERE id=2")
        units = set()
        for _ in range(6):
            settle()
            units.update(self.sql("SELECT seq, started FROM loop_units WHERE role='loose' AND outcome IS NULL"))
        self.assertEqual(self.tries(), 3)
        self.assertLessEqual(len(units), 3)

    def test_no_place_in_time(self):
        self.merged()
        before = self.ork("loose", "L1")
        holder = self.spawn("sleep", "600")
        path = self.waiting_entry()
        with open(path) as f:
            entry = json.load(f)
        with open(path, "w") as f:
            json.dump(dict(entry, pid=holder.pid, pid_start=places.pid_start(holder.pid), state="running",
                           started=0), f)
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        self.addCleanup(harness.load_ork)
        for s in byhand.SIGNALS:
            self.addCleanup(signal.signal, s, signal.signal(s, signal.SIG_DFL))
        clock = mock.Mock(sleep=lambda seconds: self.advance(max(seconds, 600)))
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(byhand, "time", clock), \
                self.assertRaises(SystemExit) as end:
            cli.main(["loose", "L1", "--run"])
        self.assertEqual(end.exception.code, byhand.NO_PLACE, err.getvalue())
        self.assertEqual((os.listdir(os.path.dirname(path)), self.ork("loose", "L1")),
                         ([os.path.basename(path)], before))


if __name__ == "__main__":
    unittest.main()
