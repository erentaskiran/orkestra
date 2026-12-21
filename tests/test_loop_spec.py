#!/usr/bin/env python3
"""Tests for `ork spec` (#362): stored promises and the approval of their exact text.
Run: python3 -I tests/test_loop_spec.py"""
import io, os, random, re, sqlite3, sys, types, unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ork import Base, run

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from orkloop import core, spec

FIELDS = ("text", "why", "state", "state_why", "ask", "ask_why", "replaces")


class SpecBase(Base):
    def path(self):
        return os.path.join(self.env["ORK_STATE"], "ork.db")

    def connect(self):
        c = sqlite3.connect(self.path(), timeout=60)
        c.row_factory = sqlite3.Row
        return c

    def q(self, sql, *args):
        c = self.connect()
        try:
            rows = [tuple(r) for r in c.execute(sql, args)]
            c.commit()
            return rows
        finally:
            c.close()

    def new(self, sid="S", repo=None, title="A title", *more):
        return self.ork("spec", "new", sid, "--repo", repo or self.repo, "--title", title, *more)

    def add(self, *a, code=0):
        return self.ork("spec", "add", *a, code=code)

    def show(self, sid="S"):
        return self.ork("spec", "show", sid)

    def printed(self, sid="S"):
        return re.search(rf"^to approve exactly this text: ork spec approve {sid} ([0-9a-f]{{16}})$",
                         self.show(sid), re.M).group(1)

    def approve(self, sid="S"):
        return self.ork("spec", "approve", sid, self.printed(sid))

    def block(self, pid, sid="S"):
        lines = self.show(sid).splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith(f"- {pid} "))
        out = []
        for line in lines[start + 1:]:
            if not line.startswith("    "):
                break
            out.append(line[4:])
        return out

    def row(self, pid):
        return dict(zip(FIELDS, self.q(f"SELECT {', '.join(FIELDS)} FROM promises WHERE id=?", pid)[0]))

    def rows(self):
        return self.q("SELECT * FROM promises ORDER BY spec, n")

    def states(self):
        return self.q("SELECT id, state, state_why FROM promises ORDER BY spec, n")


class Issue362Promises(SpecBase):
    def test_new_add_show(self):
        self.new()
        out = self.add("S", "Users can log in", "Users can log out")
        self.assertEqual(out.splitlines(), ["S-1 Users can log in", "S-2 Users can log out"])
        shown = self.show()
        lines = shown.splitlines()
        self.assertEqual(lines[:2], ["S: A title", f"repo: {os.path.realpath(self.repo)}"])
        self.assertNotIn("doc:", shown)
        self.assertEqual(self.block("S-1"), ["not approved"])
        self.assertIn("- S-2 Users can log out", lines)
        self.assertIn("2 promises: not approved 2", lines)
        self.printed()
        self.add("S", "Users can sign up", "--why", "asked for")
        self.assertEqual(self.row("S-3")["why"], "asked for")
        self.assertEqual(self.block("S-3"), ["why: asked for", "not approved"])
        self.add("S", "Users can leave", "--why", " ")
        self.assertIsNone(self.row("S-4")["why"])
        self.assertEqual((self.row("S-1")["state"], self.row("S-1")["ask"]), ("new", "add"))

    def test_new_refusals(self):
        self.new("S", None, "First", "--doc", "")
        self.assertEqual(self.q("SELECT doc FROM specs"), [(None,)])
        self.ork("spec", "new", "S", "--repo", self.repo, "--title", "Second", code=3)
        for bad in ("ab", "1A", "A-B", "AB\n"):
            self.ork("spec", "new", bad, "--repo", self.repo, "--title", "t", code=2)
        self.ork("spec", "new", "T", "--repo", self.repo, "--title", " \t", code=2)
        self.assertEqual(self.q("SELECT id, title FROM specs"), [("S", "First")])
        self.new("D2", None, "Other", "--doc", "docs/why")
        self.assertIn("doc: docs/why", self.show("D2").splitlines())

    def test_bad_add_and_unknown_ids(self):
        self.new()
        out = self.add("S", "Good text", " \n", code=2)
        self.assertNotIn("S-1", out)
        self.assertEqual(self.rows(), [])
        self.add("X", "text", code=2)
        self.ork("spec", "show", "X", code=2)
        self.ork("spec", "approve", "X", "0" * 16, code=2)
        self.ork("spec", "drop", "S-9", "--why", "r", code=2)
        self.ork("spec", "accept", "S-9", "--why", "r", code=2)
        self.ork("spec", "keep", "S-9", code=2)

    def test_one_printable_line(self):
        dirty = "one\ntwo\tthree\x1bfour\r\n- S-9 fake"
        self.new("S", None, dirty, "--doc", dirty)
        self.add("S", dirty, "--why", dirty)
        self.ork("spec", "drop", "S-1", "--why", dirty)
        lines = self.show().splitlines()
        self.assertEqual([x for x in lines if x.startswith("- ")], ["- S-1 one two three four - S-9 fake"])
        stored = self.q("SELECT title, doc FROM specs")[0] + self.q("SELECT text, why, ask_why FROM promises")[0]
        for text in stored:
            self.assertEqual(text, "one two three four - S-9 fake")

    def test_one_line_property(self):
        rng = random.Random(362)
        alphabet = "ab. \t\n\r\x00\x1b\x7f\x85\xa0\u2028\u200b\ud800é"
        for _ in range(2000):
            out = spec.one_line("".join(rng.choice(alphabet) for _ in range(rng.randrange(12))))
            self.assertTrue(out.isprintable(), repr(out))
            self.assertNotIn("  ", out)
            self.assertEqual(out, out.strip())
            self.assertEqual(out, spec.one_line(out))

    def test_warnings(self):
        self.new()
        texts = ["Users can log in; users can log out", "Users log in. Users log out.", "The login.py file works",
                 "The login() call works"]
        for n, text in enumerate(texts, 1):
            lines = self.add("S", text).splitlines()
            self.assertEqual(lines[0], f"S-{n} {text}")
            self.assertEqual(len(lines), 2, lines)
            self.assertEqual(self.row(f"S-{n}")["text"], text)
        self.assertEqual(len(self.add("S", "Users can log in with version 2.0.").splitlines()), 1)

    def test_replaces(self):
        self.new()
        self.new("T")
        self.add("S", "old", "gone")
        self.add("T", "elsewhere")
        self.ork("spec", "drop", "S-2", "--why", "no")
        self.approve()
        self.add("S", "newer", "--replaces", "S-1")
        self.assertEqual(self.row("S-3")["replaces"], "S-1")
        self.assertEqual((self.row("S-1")["ask"], self.row("S-1")["ask_why"]), ("drop", "replaced by S-3"))
        self.assertIn("replaces S-1", self.block("S-3"))
        before = self.rows()
        for args, code in ((("a", "b", "--replaces", "S-3"), 2), (("a", " ", "--replaces", "S-3"), 2),
                           (("a", "--replaces", "T-1"), 3), (("a", "--replaces", "S-2"), 3),
                           (("a", "--replaces", "S-1"), 3)):
            out = self.add("S", *args, code=code)
            self.assertNotIn("S-4", out)
            self.assertEqual(self.rows(), before)

    def repo_of(self, sid):
        return self.q("SELECT repo FROM specs WHERE id=?", sid)[0][0]

    def test_repository_root(self):
        link = os.path.join(self.d, "link")
        os.symlink(self.repo, link)
        linked = os.path.join(self.d, "linked")
        run("git", "-C", self.repo, "worktree", "add", "-q", "-b", "side", linked)
        for sid, path in (("A", os.path.join(self.repo, "src")), ("B", link), ("C", linked)):
            self.new(sid, path)
            self.assertEqual(self.repo_of(sid), os.path.realpath(self.repo))
        bare = os.path.join(self.d, "bare.git")
        run("git", "clone", "-q", "--bare", self.repo, bare)
        for sid, name in (("E", "one"), ("F", "two")):
            wt = os.path.join(self.d, name)
            run("git", "-C", bare, "worktree", "add", "-q", "-b", name, wt)
            self.new(sid, wt)
        self.assertEqual(self.repo_of("E"), self.repo_of("F"))
        self.assertEqual(self.repo_of("E"), os.path.realpath(bare))

    def test_bad_repository(self):
        plain = os.path.join(self.d, "plain")
        os.mkdir(plain)
        odd = os.path.join(self.d, "od\nd")
        run("git", "init", "-q", odd)
        self.env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(self.d)
        for path in (os.path.join(self.d, "missing"), plain, odd):
            self.ork("spec", "new", "S", "--repo", path, "--title", "t", code=2)
        self.ork("spec", "show", "S", code=2)

    def test_parallel_adds(self):
        self.new()
        with mock.patch.dict(os.environ, {"ORK_TEST_SPAWN": "1"}), ThreadPoolExecutor(8) as pool:
            outs = list(pool.map(lambda i: self.ork("spec", "add", "S", f"text {i}"), range(8)))
        want = [f"S-{n}" for n in range(1, 9)]
        self.assertEqual(sorted(out.split()[0] for out in outs), want)
        self.assertEqual([r[0] for r in self.q("SELECT id FROM promises ORDER BY n")], want)

    def test_round_guard(self):
        self.new()
        self.add("S", "a", "b")
        self.approve()
        self.ork("spec", "drop", "S-2", "--why", "r")
        code = self.printed()
        snapshot = lambda: [self.q(f"SELECT * FROM {t}") for t in ("specs", "promises", "events")]
        before = snapshot()
        self.env.update(ORK_ROUND="1", ORK_ROUND_STATE=self.env["ORK_STATE"])
        self.assertIn("- S-1 a", self.show())
        for args in (("new", "T", "--repo", self.repo, "--title", "t"), ("add", "S", "c"),
                     ("drop", "S-1", "--why", "r"), ("accept", "S-1", "--why", "r"), ("keep", "S-2"),
                     ("approve", "S", code)):
            self.ork("spec", *args, code=3)
        self.assertEqual(snapshot(), before)

    def test_tables(self):
        self.new()
        columns = lambda t: [r[1] for r in self.q(f"PRAGMA table_info({t})")]
        self.assertEqual(columns("specs"), ["id", "repo", "title", "doc", "created"])
        self.assertEqual(columns("promises"), ["id", "spec", "n", "text", "why", "state", "state_why", "ask",
                                               "ask_why", "replaces"])
        self.assertEqual(columns("task_promises"), ["job", "n", "promise", "proof"])
        for state, ask in (("odd", None), ("new", "odd")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.q("INSERT INTO promises(id, spec, n, text, state, ask) VALUES('S-9','S',9,'t',?,?)", state, ask)
        self.add("S", "a")
        self.approve()
        self.ork("spec", "drop", "S-1", "--why", "r")
        self.ork("spec", "keep", "S-1")
        self.ork("spec", "accept", "S-1", "--why", "r")
        self.assertEqual(self.q("SELECT * FROM task_promises"), [])
        for t in ("task_promises", "promises", "specs"):
            self.q(f"DROP TABLE {t}")
        self.ork("plans")
        for t in ("specs", "promises", "task_promises"):
            self.assertTrue(columns(t))


class Issue362Approval(SpecBase):
    def setUp(self):
        super().setUp()
        self.new()

    def test_approve(self):
        self.add("S", "a")
        code = self.printed()
        self.assertEqual(self.ork("spec", "approve", "S", code).strip(), "S approved")
        self.assertEqual(self.block("S-1"), ["no task"])
        self.assertNotIn("to approve", self.show())
        self.assertIn("1 promises: no task 1", self.show().splitlines())
        self.ork("spec", "approve", "S", code, code=3)

    def refused_then_approved(self, old, change):
        change()
        before = self.states()
        self.ork("spec", "approve", "S", old, code=3)
        self.assertEqual(self.states(), before)
        self.approve()

    def test_changed_content(self):
        self.add("S", "a", "b")
        self.refused_then_approved(self.printed(), lambda: self.add("S", "c"))
        self.add("S", "d")
        self.refused_then_approved(self.printed(), lambda: self.ork("spec", "drop", "S-1", "--why", "r"))
        self.add("S", "e")
        self.ork("spec", "drop", "S-2", "--why", "r")
        self.refused_then_approved(self.printed(), lambda: self.ork("spec", "keep", "S-2"))

    def test_every_field_is_covered(self):
        self.add("S", "a")
        code = self.printed()
        changes = [("specs", f) for f in ("repo", "title", "doc")]
        changes += [("promises", f) for f in FIELDS]
        values = {"state": "active", "ask": "drop"}
        for table, field in changes:
            old = self.q(f"SELECT {field} FROM {table}")[0][0]
            self.q(f"UPDATE {table} SET {field}=?", values.get(field, "changed"))
            self.ork("spec", "approve", "S", code, code=3)
            self.q(f"UPDATE {table} SET {field}=?", old)
        self.ork("spec", "approve", "S", code)

    def test_code_keeps_fields_apart(self):
        self.add("S", "a")
        c = self.connect()
        self.addCleanup(c.close)

        def code(text, why):
            c.execute("UPDATE promises SET text=?, why=?", (text, why))
            return spec.code(c, "S")

        self.assertEqual(code("ab", "c"), code("ab", "c"))
        self.assertNotEqual(code("ab", "c"), code("a", "bc"))
        self.assertRegex(code("ab", "c"), r"^[0-9a-f]{16}$")

    def unchanged(self, pid):
        return {k: self.row(pid)[k] for k in ("state", "state_why", "text", "why")}

    def test_drop_accept_keep(self):
        self.add("S", "a", "b", "c")
        self.ork("spec", "accept", "S-1", "--why", "early", code=3)
        self.ork("spec", "keep", "S-1", code=3)
        self.ork("spec", "drop", "S-1", "--why", "r")
        self.ork("spec", "keep", "S-1")
        self.assertEqual((self.row("S-1")["ask"], self.row("S-1")["ask_why"]), ("add", None))
        self.assertEqual(self.block("S-1"), ["not approved"])
        self.approve()
        self.ork("spec", "keep", "S-1", code=3)
        for verb in ("drop", "accept"):
            before = self.unchanged("S-1")
            self.ork("spec", verb, "S-1", "--why", "because")
            self.assertEqual(self.unchanged("S-1"), before)
            self.assertEqual(self.block("S-1"), [f"asks to {verb}: because"])
            self.ork("spec", "keep", "S-1")
            self.assertEqual((self.row("S-1")["ask"], self.row("S-1")["ask_why"]), (None, None))
        self.ork("spec", "drop", "S-1", "--why", "not wanted")
        self.ork("spec", "accept", "S-2", "--why", "R1")
        self.add("S", "d")
        self.approve()
        self.assertEqual(self.block("S-1"), ["dropped: not wanted"])
        self.assertEqual(self.block("S-2"), ["accepted: R1"])
        self.assertEqual(self.block("S-4"), ["no task"])
        self.assertEqual((self.row("S-1")["ask"], self.row("S-1")["ask_why"]), (None, None))
        self.ork("spec", "drop", "S-2", "--why", "R2")
        self.assertEqual(self.block("S-2"), ["asks to drop: R2", "now accepted: R1"])
        self.assertEqual(self.row("S-2")["state_why"], "R1")
        self.ork("spec", "keep", "S-2")
        self.assertEqual(self.block("S-2"), ["accepted: R1"])
        before = self.rows()
        for verb in ("drop", "accept"):
            self.ork("spec", verb, "S-1", "--why", "r", code=3)
            self.ork("spec", verb, "S-3", code=2)
            self.ork("spec", verb, "S-3", "--why", " ", code=2)
        self.assertEqual(self.rows(), before)

    def test_replacement(self):
        self.add("S", "old")
        self.approve()
        self.add("S", "new", "--replaces", "S-1")
        for args in (("keep", "S-1"), ("accept", "S-1", "--why", "r")):
            self.assertIn("S-2", self.ork("spec", *args, code=3))
        self.approve()
        self.assertEqual(self.row("S-2")["state"], "active")
        self.assertEqual((self.row("S-1")["state"], self.row("S-1")["state_why"], self.row("S-1")["text"]),
                         ("dropped", "replaced by S-2", "old"))

    def test_keep_old_or_replacement(self):
        self.add("S", "old")
        self.approve()
        self.add("S", "new", "--replaces", "S-1")
        self.ork("spec", "drop", "S-2", "--why", "r")
        self.ork("spec", "keep", "S-1")
        self.ork("spec", "keep", "S-2", code=3)

    def test_show_reads_one_snapshot(self):
        self.add("S", "a")
        test = self

        class Racing:
            def __init__(self):
                self.c, self.raced = test.connect(), False

            def execute(self, sql, *args):
                cursor = self.c.execute(sql, *args)
                if sql.lstrip().startswith("SELECT") and not self.raced:
                    self.raced = True
                    rows = cursor.fetchall()
                    test.q("INSERT INTO promises(id, spec, n, text, state, ask) VALUES('S-2','S',2,'b','new','add')")
                    return types.SimpleNamespace(fetchone=lambda: rows[0] if rows else None, fetchall=lambda: rows)
                return cursor

            def rollback(self):
                self.c.rollback()

        racing, out = Racing(), io.StringIO()
        self.addCleanup(racing.c.close)
        with mock.patch.object(core, "db", lambda: racing, create=True), redirect_stdout(out):
            spec.cmd_show(types.SimpleNamespace(spec="S"))
        self.assertTrue(racing.raced)
        self.assertNotIn("- S-2", out.getvalue())
        code = out.getvalue().split()[-1]
        self.q("DELETE FROM promises WHERE id='S-2'")
        self.assertEqual(code, spec.code(racing.c, "S"))

    def test_events(self):
        self.add("S", "a", "b")
        first = self.printed()
        self.ork("spec", "approve", "S", first)
        self.ork("spec", "accept", "S-2", "--why", "r")
        self.ork("spec", "keep", "S-2")
        self.ork("spec", "accept", "S-2", "--why", "r")
        self.ork("spec", "drop", "S-1", "--why", "r")
        second = self.printed()
        self.ork("spec", "approve", "S", second)
        self.assertEqual(self.q("SELECT kind, ref, detail FROM events WHERE job='S' ORDER BY rowid"), [
            ("spec-new", "S", ""), ("promise-add", "S-1", ""), ("promise-add", "S-2", ""),
            ("promise-active", "S-1", ""), ("promise-active", "S-2", ""), ("spec-approved", "S", first),
            ("promise-ask-accept", "S-2", ""), ("promise-ask-none", "S-2", ""), ("promise-ask-accept", "S-2", ""),
            ("promise-ask-drop", "S-1", ""), ("promise-dropped", "S-1", ""), ("promise-accepted", "S-2", ""),
            ("spec-approved", "S", second)])


if __name__ == "__main__":
    unittest.main()
