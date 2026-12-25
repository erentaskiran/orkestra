#!/usr/bin/env python3
"""Tests for the relative links in the pages of skills/ and docs/.
Run: python3 -I cli/tests/repo/test_links.py -v"""
import glob
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


LINK = re.compile(r"""\]\(\s*<?([^)\s>]+)|^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)|(?:src|srcset|href)="([^"\s]+)""", re.M)
HARNESSES = "skills/orkestra/references/harnesses.md"


class Issue728Links(unittest.TestCase):
    def test_every_relative_link_leads_to_a_file(self):
        found = [(os.path.relpath(page, harness.ROOT), "".join(groups).partition("#")[0]) for folder in ("skills", "docs")
                 for page in sorted(glob.glob(os.path.join(harness.ROOT, folder, "**", "*.md"), recursive=True))
                 for groups in LINK.findall(harness.read_file(page))]
        astray = [f"{page}: {link}" for page, link in found if link and not re.match(r"[a-z][a-z0-9+.-]*:", link, re.I)
                  and not os.path.exists(os.path.join(harness.ROOT, os.path.dirname(page), link))]
        self.assertEqual(astray, [], "relative links that lead nowhere")
        self.assertIn("CONTRIBUTING.md", [os.path.basename(link) for page, link in found if page == HARNESSES])


if __name__ == "__main__":
    unittest.main()
