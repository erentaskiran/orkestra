#!/usr/bin/env python3
"""Tests for package/licences.py. Run: python3 -I desktop/tests/test_licences.py"""
import glob
import os
import sys
import tempfile
import unittest

DESKTOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(DESKTOP, "package"))
import licences

MIT = "Copyright (c) A\n\nPermission is hereby granted,\nfree of charge, to any person"
APACHE = "Apache License\n   Version 2.0, January 2004"


class Licences(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ork-licences-")
        self.addCleanup(tmp.cleanup)
        self.top = tmp.name

    def crate(self, name, licence, repository=None, **files):
        folder = os.path.join(self.top, name)
        os.mkdir(folder)
        for file, text in files.items():
            with open(os.path.join(folder, file), "w") as f:
                f.write(text)
        return {"name": name, "version": "1.0.0", "license": licence, "repository": repository, "folder": folder, "authors": []}

    def texts(self, crate, *others):
        return licences.texts_of(crate, [crate, *others], APACHE, beside=os.path.join(self.top, "beside"))

    def refused(self, crate, *words):
        with self.assertRaises(SystemExit) as e:
            self.texts(crate)
        for word in (crate["name"], *words):
            self.assertIn(word, str(e.exception))

    def test_expressions(self):
        for text, want in (("MIT", True), ("MIT/GPL-3.0", True), ("MIT AND GPL-3.0", False), ("(GPL-3.0 OR MIT) AND ISC", True),
                           ("Apache-2.0 WITH LLVM-exception", True), ("GPL-3.0-only", False), ("", False)):
            with self.subTest(text=text):
                self.assertEqual(licences.holds(text, licences.KNOWN), want)

    def test_a_licence_that_is_not_on_the_list_ends_the_build(self):
        self.refused(self.crate("viral", "GPL-3.0-only", LICENSE=MIT), "GPL-3.0-only", "KNOWN")
        self.refused(self.crate("silent", None, LICENSE=MIT), "KNOWN")

    def test_a_crate_without_its_text_ends_the_build(self):
        self.refused(self.crate("bare", "MIT"), "without its licence text")
        self.refused(self.crate("wrong", "MIT AND ISC", LICENSE=MIT), "without its licence text")

    def test_where_a_text_comes_from(self):
        self.assertEqual(self.texts(self.crate("own", "MIT", LICENSE=MIT, NOTICE="By A")), [MIT, "By A"])
        self.assertEqual(self.texts(self.crate("either", "MIT OR Apache-2.0")), [APACHE])
        whole = self.crate("whole", "MIT", "https://a/b", LICENSE=MIT)
        self.assertEqual(self.texts(self.crate("part", "MIT", "https://a/b"), whole), [MIT])

    def test_equal_texts_stand_once(self):
        crates = [self.crate("a", "MIT", LICENSE=MIT), self.crate("b", "MIT", LICENSE=MIT.replace("\n", "\n  "))]
        text = licences.document(crates, ["ours 1"], APACHE)
        self.assertIn("under LICENSE:\n  ours 1\n", text)
        self.assertEqual((text.count("texts: 1\n"), text.count("Permission is hereby")), (2, 1))

    def test_our_own_crates(self):
        window, blood = os.path.join(self.top, "desktop"), os.path.join(self.top, "blood")
        for folder, source, want in ((window, None, True), (os.path.join(window, "no-kde-blur"), None, True), (licences.JOIN, None, True),
                                     (os.path.join(blood, "other"), None, False), (window + "-2", None, False), (licences.JOIN, licences.CRATES_IO, False)):
            with self.subTest(folder, source=source):
                self.assertEqual(licences.is_own({"folder": folder, "source": source}, window), want)
        with open(os.path.join(licences.JOIN, "Cargo.toml"), encoding="utf-8") as f:
            self.assertIn('name = "ork-hot"\n', f.read())

    def test_the_parts_in_blood_bring_their_texts(self):
        for name in licences.BLOOD_TEXTS:
            self.assertIn(name, licences.document([], ["ours 1"], APACHE))
        out = os.path.join(self.top, "out")
        with self.assertRaises(SystemExit) as e:
            licences.main([out, self.top])
        self.assertIn("musl.txt", str(e.exception))
        self.assertFalse(os.path.exists(out))

    def test_kept_texts_belong_to_crates_that_are_used(self):
        with open(os.path.join(DESKTOP, "Cargo.lock"), encoding="utf-8") as f:
            lock = f.read()
        for path in glob.glob(os.path.join(DESKTOP, "package", "licences", "*")):
            self.assertIn(f'\nname = "{os.path.basename(path)[:-4]}"\n', lock)


if __name__ == "__main__":
    unittest.main()
