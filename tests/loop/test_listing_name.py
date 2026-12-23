#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/listing.py: dossier names of titles that are too long for a file name.
Run: python3 -I tests/loop/test_listing_name.py -v"""
import contextlib
import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import post
from orkloop.round import dossier
from orkloop.state import schema

LETTERS = ("a", "\N{LATIN SMALL LETTER E WITH ACUTE}", "\N{MATHEMATICAL DOUBLE-STRUCK CAPITAL A}")


class Issue617LongTitle(harness.Rounds):
    """post.render_loop runs in this process; the title is set in the database."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, self.env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        harness.load_ork()
        self.start()
        self.mem = os.path.join(self.memory_root(), "repo", "ork")
        self.tasks = os.path.join(self.mem, "tasks")
        self.archive = os.path.join(self.mem, "archive")

    def title(self, title):
        self.sql("UPDATE tasks SET title=?", title)

    def done(self):
        self.sql("UPDATE loops SET phase='done', state='done'")

    def render(self):
        with contextlib.closing(schema.db()) as c:
            return post.render_loop(c, 1)

    def names(self, folder):
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def assert_cut(self, name, prefix, title, ending=".md"):
        self.assertTrue(name.startswith(prefix), name)
        self.assertTrue(name.endswith(ending), name)
        kept = name[len(prefix):-len(ending)]
        self.assertTrue(title.startswith(kept), name)
        self.assertLessEqual(len(name.encode()), 255)
        self.assertGreater(len((name + title[len(kept)]).encode()), 255, "more of the title fits")

    def edit(self, path, line):
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def test_long_titles_are_cut_by_bytes(self):
        for letter in LETTERS:
            for shift in range(4):
                title = "x" * shift + letter * 256
                with self.subTest(letter=letter, shift=shift):
                    self.title(title)
                    path = self.render()
                    self.assertEqual(os.path.dirname(path), self.tasks)
                    self.assert_cut(os.path.basename(path), "j T1 ", title)
                    self.assertIn(title, harness.read_file(path).splitlines()[0])

    def test_names_that_fit_are_unchanged(self):
        for title in ("t", "a/b", "y" * 247):
            with self.subTest(title=title):
                self.title(title)
                path = self.render()
                self.assertEqual(path, os.path.join(self.tasks, f"j T1 {title.replace('/', '-')}.md"))
                self.assertTrue(os.path.isfile(path))
        self.done()
        for title in ("t", "a/b", "z" * 244):
            with self.subTest(archived=title):
                self.sql("DELETE FROM events WHERE kind='distilled'")
                self.title(title)
                self.assertEqual(self.render(), os.path.join(self.archive, f"j T1 L1 {title.replace('/', '-')}.md"))

    def test_hand_edits_of_a_cut_name_get_cut_copies(self):
        title = LETTERS[1] * 256
        self.title(title)
        path = self.render()
        with mock.patch.object(dossier, "_utc_stamp", lambda: "20260101T000000Z"):
            for line in ("first hand edit", "second hand edit"):
                self.edit(path, line)
                self.assertEqual(self.render(), path)
        copies = [n for n in self.names(self.tasks) if n != os.path.basename(path)]
        self.assertEqual(len(copies), 2, copies)
        for ending, line in ((".edited-20260101T000000Z.md", "first hand edit"),
                             (".edited-20260101T000000Z-1.md", "second hand edit")):
            [name] = [n for n in copies if n.endswith(ending)]
            self.assert_cut(name, "j T1 ", title, ending)
            self.assertIn(line, harness.read_file(os.path.join(self.tasks, name)))
            self.assertIn(line, harness.read_file(path))

    def test_done_loop_moves_to_a_cut_archive_name(self):
        title = LETTERS[2] * 256
        self.title(title)
        first = self.render()
        self.done()
        path = self.render()
        self.assertFalse(os.path.exists(first))
        self.assertEqual(os.path.dirname(path), self.archive)
        self.assert_cut(os.path.basename(path), "j T1 L1 ", title)
        self.assertIn(title, harness.read_file(path).splitlines()[0])
        self.sql("INSERT INTO dossier(loop, section, author, text, external, ts)"
                 " VALUES(1, 'Decisions', 'user', 'a later entry', 0, '2026-01-01 00:00')")
        self.assertEqual(self.render(), path)
        self.assertEqual(self.names(self.archive), [os.path.basename(path)])
        self.assertIn("a later entry", harness.read_file(path))
        self.assertEqual(self.events("distilled"), [f"dossier archived to {path}"])

    def events(self, kind):
        return [r[0] for r in self.sql("SELECT detail FROM events WHERE kind=? ORDER BY rowid", kind)]

    def test_name_that_is_too_long_only_in_the_archive(self):
        for size in (244, 245, 246, 247):
            title = "w" * size
            with self.subTest(size=size):
                self.sql("UPDATE loops SET phase='contract', state='running'")
                self.sql("DELETE FROM events WHERE kind='distilled'")
                self.title(title)
                first = self.render()
                self.assertEqual(os.path.basename(first), f"j T1 {title}.md")
                self.edit(first, f"edit of size {size}")
                self.done()
                path = self.render()
                self.assertFalse(os.path.exists(first))
                self.assertEqual([n for n in self.names(self.tasks) if not re.search(r"\.edited-", n)], [])
                name = os.path.basename(path)
                self.assertEqual(os.path.dirname(path), self.archive)
                self.assertEqual(name, f"j T1 L1 {title[:244]}.md")
                self.assertIn(f"edit of size {size}", harness.read_file(path))

    def test_event_with_a_name_that_is_too_long(self):
        title = "v" * 300
        self.title(title)
        folder = os.path.join(self.d, "elsewhere")
        self.sql("INSERT INTO events VALUES('2026-01-01T00:00:00Z', 'j', 'L1', 'distilled', ?)",
                 f"dossier archived to {os.path.join(folder, f'j T1 L1 {title}.md')}")
        self.done()
        path = self.render()
        self.assertEqual(os.path.dirname(path), folder)
        self.assert_cut(os.path.basename(path), "j T1 L1 ", title)
        self.assertIn(title, harness.read_file(path).splitlines()[0])
        self.assertEqual(self.show()["dossier_path"], path)


if __name__ == "__main__":
    unittest.main()
