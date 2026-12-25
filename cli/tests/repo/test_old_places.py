#!/usr/bin/env python3
"""Tests for the old places that installs from before cli/ and skills/ name: `git pull` changes neither an alias nor a link.
Run: python3 -I cli/tests/repo/test_old_places.py -v"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.guards import guards
from orkloop.state import config

COLD_STARTS = 1, "the old path scripts/ork.py, started with interpreter flags, is what the test checks"

NAMED = re.compile(r"<(skill dir|orkestra skill dir|checkout)>/([\w./-]*\w)")


class OldPlaces(unittest.TestCase):
    """Skill links as install.sh made them before the move (to the top of the checkout) and as it makes them now."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ork-places-")
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.links = {}
        for name, top in (("old", harness.ROOT), ("new", os.path.join(harness.ROOT, "skills"))):
            folder = os.path.join(self.home, name)
            os.mkdir(folder)
            self.links[name] = [os.path.join(folder, skill) for skill in ("orkestra", "orkestra-setup")]
            os.symlink(top if name == "old" else os.path.join(top, "orkestra"), self.links[name][0])
            os.symlink(os.path.join(top, "orkestra-setup"), self.links[name][1])

    def ork(self, folder, *args):
        env = dict(os.environ, HOME=self.home, ORK_STATE=os.path.join(self.home, "state"))
        return subprocess.run([sys.executable, *args[:1], os.path.join(folder, "scripts", "ork.py"), *args[1:]], env=env, cwd=self.home,
                              capture_output=True, text=True, errors="replace")

    def test_scripts_ork_py_runs_the_cli(self):
        for folder in (harness.ROOT, self.links["old"][0], self.links["new"][0]):
            for flag in ("-B", "-I"):
                with self.subTest(folder=folder, flag=flag):
                    p = self.ork(folder, flag, "loop", "runner", "--units")
                    self.assertEqual((p.returncode, p.stderr), (0, ""))
                    self.assertRegex(p.stdout, rf"(?m)^ExecStart=\S+ {re.escape(harness.ORK)} loop runner$")
            self.assertEqual(self.ork(folder, "-B", "no-such-command").returncode, 2)

    def test_a_proof_with_the_old_path_of_its_test_runs(self):
        """ork.db keeps the proofs of promises as commands, such as `python3 -I tests/plan/test_recheck.py Issue432Recheck`."""
        p = subprocess.run([sys.executable, "-I", "tests/repo/test_map.py"], cwd=harness.ROOT, capture_output=True, text=True, errors="replace")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_a_class_has_its_own_cost_under_the_old_path(self):
        with mock.patch.object(sys.modules[__name__], "__file__", os.path.join(harness.ROOT, "tests", "repo", "test_old_places.py")):
            self.assertEqual(harness.cost_name(OldPlaces), "repo/test_old_places.OldPlaces")

    def test_the_default_settings_know_the_tests_of_this_repository(self):
        """Rounds that build ork may not weaken a test file or a helper of the tests, wherever the folder is."""
        globs = [g.strip() for g in config.LOOP_KEYS["loop.test_globs"][0].split(",")]
        files = [os.path.relpath(os.path.join(folder, name), harness.ROOT)
                 for folder, _, names in os.walk(os.path.join(harness.ROOT, "cli", "tests")) for name in names]
        self.assertIn("cli/tests/harness.py", files)
        self.assertEqual([path for path in files if not guards.match_globs(path, globs)], [])

    def test_a_skill_finds_the_files_that_it_names(self):
        for name, (skill, setup) in self.links.items():
            line = harness.read_file(os.path.join(skill, "SKILL.md"))
            command = re.search(r"`(dirname .*<skill dir>.*)`", line).group(1).replace("<skill dir>", skill)
            checkout = subprocess.run(["sh", "-c", command], capture_output=True, text=True, errors="replace").stdout.strip()
            self.assertEqual(checkout, os.path.realpath(harness.ROOT))
            beside = os.path.join(os.path.dirname(os.path.realpath(setup)), "orkestra")
            tops = {"skill dir": skill, "orkestra skill dir": beside, "checkout": checkout}
            references = os.path.join(skill, "references")
            texts = [os.path.join(skill, "SKILL.md"), os.path.join(setup, "SKILL.md"), *(os.path.join(references, x) for x in os.listdir(references))]
            named = {(top, path) for text in texts for top, path in NAMED.findall(harness.read_file(text))}
            self.assertGreater(len(named), 6)
            for top, path in sorted(named):
                with self.subTest(link=name, top=top, path=path):
                    self.assertTrue(os.path.isfile(os.path.join(tops[top], path)))


if __name__ == "__main__":
    unittest.main()
