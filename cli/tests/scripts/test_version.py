#!/usr/bin/env python3
"""Tests for tools/version.py.
Run: python3 -I cli/tests/scripts/test_version.py -v"""
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


SCRIPT = os.path.join(harness.ROOT, "tools", "version.py")
CHANGELOG = """# Changelog

Intro.

## [Unreleased]

{unreleased}
## [0.1.0] - 2026-12-01

### Added

- First release.

[Unreleased]: https://github.com/erentaskiran/orkestra/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/erentaskiran/orkestra/releases/tag/v0.1.0
"""


class Version(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="version-test-")
        self.write("### Fixed\n\n- a bug.\n")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def write(self, unreleased, version="0.1.0"):
        with open(os.path.join(self.d, "CHANGELOG.md"), "w") as f:
            f.write(CHANGELOG.format(unreleased=unreleased))
        with open(os.path.join(self.d, "VERSION"), "w") as f:
            f.write(version + "\n")

    def run_(self, *a, code=0):
        p = subprocess.run([sys.executable, "-I", SCRIPT, *a], cwd=self.d, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def read(self, name):
        with open(os.path.join(self.d, name)) as f:
            return f.read()

    def test_fixed_only_is_a_patch(self):
        self.assertEqual(self.run_("level", "--base", "0.1.0").strip(), "patch")
        self.assertEqual(self.run_("apply", "--base", "0.1.0", "--date", "2026-12-02").strip(), "0.1.1")
        log = self.read("CHANGELOG.md")
        self.assertIn("## [Unreleased]\n\n## [0.1.1] - 2026-12-02\n\n### Fixed\n\n- a bug.", log)
        self.assertIn("[Unreleased]: https://github.com/erentaskiran/orkestra/compare/v0.1.1...HEAD", log)
        self.assertIn("[0.1.1]: https://github.com/erentaskiran/orkestra/compare/v0.1.0...v0.1.1", log)
        self.assertEqual(self.read("VERSION"), "0.1.1\n")
        self.assertIn("0.1.0 -> 0.1.1 ok", self.run_("check", "--base", "0.1.0"))
        self.assertEqual(self.run_("notes", "0.1.1").strip(), "### Fixed\n\n- a bug.")

    def test_added_is_a_minor_and_label_wins(self):
        self.write("### Added\n\n- a command.\n")
        self.assertEqual(self.run_("level", "--base", "0.1.0").strip(), "minor")
        self.assertEqual(self.run_("level", "--base", "0.1.0", "--label", "major").strip(), "major")

    def test_apply_is_idempotent_and_follows_a_label_change(self):
        self.write("### Added\n\n- a command.\n")
        self.run_("apply", "--base", "0.1.0", "--date", "2026-12-02")
        first = self.read("CHANGELOG.md")
        self.run_("apply", "--base", "0.1.0", "--date", "2026-12-02")
        self.assertEqual(self.read("CHANGELOG.md"), first)
        self.assertEqual(self.read("VERSION"), "0.2.0\n")
        self.run_("apply", "--base", "0.1.0", "--label", "major", "--date", "2026-12-02")
        log = self.read("CHANGELOG.md")
        self.assertIn("## [1.0.0] - 2026-12-02", log)
        self.assertNotIn("## [0.2.0]", log)
        self.assertNotIn("[0.2.0]:", log)
        self.assertIn("[1.0.0]: https://github.com/erentaskiran/orkestra/compare/v0.1.0...v1.0.0", log)

    def test_base_moved_after_merge_renumbers(self):
        self.write("### Added\n\n- a command.\n")
        base = os.path.join(self.d, "base.md")
        with open(base, "w") as f:
            f.write(CHANGELOG.format(unreleased="").replace(
                "## [0.1.0]", "## [0.2.0] - 2026-12-02\n\n### Added\n\n- theirs.\n\n## [0.1.0]"))
        self.run_("apply", "--base", "0.1.0", "--date", "2026-12-02")
        self.run_("apply", "--base", "0.2.0", "--base-changelog", base, "--date", "2026-12-03")
        self.assertEqual(self.read("VERSION"), "0.3.0\n")
        log = self.read("CHANGELOG.md")
        self.assertIn("## [0.3.0] - 2026-12-03", log)
        self.assertIn("[0.3.0]: https://github.com/erentaskiran/orkestra/compare/v0.2.0...v0.3.0", log)

    def test_no_entries_refuses(self):
        self.write("")
        self.assertIn("no entries under ## [Unreleased]", self.run_("apply", "--base", "0.1.0", code=1))

    def test_check_needs_a_bump(self):
        self.assertIn("not above", self.run_("check", "--base", "0.1.0", code=1))


class Issue232PrCheck(Version):
    def snapshot(self):
        return self.read("VERSION"), self.read("CHANGELOG.md")

    def pr(self, *a, code=0):
        before = self.snapshot()
        out = self.run_("pr", *a, code=code)
        self.assertEqual(self.snapshot(), before)
        return out

    def test_equal_to_base_passes(self):
        out = self.pr("--base", "0.1.0")
        self.assertEqual(len(out.strip().splitlines()), 1)

    def test_equal_to_base_needs_no_changelog_section(self):
        self.write("")
        self.assertEqual(len(self.pr("--base", "0.1.0").strip().splitlines()), 1)

    def test_above_base_with_section_passes(self):
        self.run_("apply", "--base", "0.1.0", "--date", "2026-12-02")
        self.assertEqual(self.read("VERSION"), "0.1.1\n")
        out = self.pr("--base", "0.1.0")
        self.assertEqual(len(out.strip().splitlines()), 1)

    def test_above_base_without_section_fails(self):
        self.write("### Fixed\n\n- a bug.\n", "0.1.1")
        out = self.pr("--base", "0.1.0", code=1)
        self.assertIn("CHANGELOG.md", out)
        self.assertIn("0.1.1", out)

    def test_below_base_fails(self):
        self.write("### Fixed\n\n- a bug.\n", "0.0.9")
        out = self.pr("--base", "0.1.0", code=1)
        self.assertIn("below", out)
        self.assertNotIn("every PR bumps it", out)

    def test_compares_numerically(self):
        self.write("### Fixed\n\n- a bug.\n", "0.1.9")
        self.assertIn("below", self.pr("--base", "0.1.10", code=1))
        self.write("### Fixed\n\n- a bug.\n", "0.1.10")
        out = self.pr("--base", "0.1.9", code=1)
        self.assertNotIn("below", out)
        self.assertIn("0.1.10", out)

    def test_requires_base_and_takes_no_label(self):
        self.pr(code=2)
        self.pr("--base", "0.1.0", "--label", "minor", code=2)

    def test_malformed_version_fails(self):
        self.write("### Fixed\n\n- a bug.\n", "x")
        self.assertIn("not a version", self.pr("--base", "0.1.0", code=1))


class WorkflowFiles(unittest.TestCase):
    """The test and release workflows: triggers, time limits, permissions, check names, runner calls, log upload, and
    what stops a release."""
    ROOT = harness.ROOT
    FILES = "cli/tests/*/test_*.py"
    RUNNER = "python3 -I tools/junit_unittest.py --by class "

    def text(self, *path):
        with open(os.path.join(self.ROOT, *path), encoding="utf-8") as f:
            return f.read()

    def jobs(self, name):
        """(the text before `jobs:`, {job: its text}) of a workflow file."""
        head, body = self.text(".github", "workflows", name).split("\njobs:\n")
        parts = re.split(r"(?m)^  ([\w-]+):\n", body)
        return head, dict(zip(parts[1::2], parts[2::2]))

    def trigger(self, head):
        return re.search(r"(?ms)^on:\n(.*?)\n\n", head).group(1)

    def conditions(self, name):
        """The text of every `if:` of a workflow file, in order."""
        return re.findall(r"(?m)^ *(?:- )?if: (.*)$", self.text(".github", "workflows", name))

    def assert_limits(self, job, minutes):
        self.assertIn(f"\n    timeout-minutes: {minutes}\n", job)
        [limit] = re.findall(r"--timeout ([0-9]+) ", job)
        self.assertLess(int(limit), minutes * 60)

    def test_tests_workflow(self):
        head, jobs = self.jobs("test.yml")
        self.assertIn("\npermissions:\n  contents: read\n", head)
        self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", head)
        self.assertEqual(sorted(jobs), ["cli", "cli-spawn"])
        self.assertEqual(self.trigger(head), "  push:\n    branches: [main]\n  pull_request:")
        self.assertEqual(self.conditions("test.yml"), ["failure() || cancelled()"] * 2)
        self.assert_limits(jobs["cli"], 15)
        self.assert_limits(jobs["cli-spawn"], 25)
        self.assertIn("    name: cli (${{ matrix.python }}) ${{ matrix.shard }}/6\n", jobs["cli"])
        self.assertIn("        shard: [1, 2, 3, 4, 5, 6]\n", jobs["cli"])
        self.assertIn("""fromJSON(github.event_name == 'pull_request' && '["3.10", "3.14"]' || """
                      """'["3.10", "3.11", "3.12", "3.13", "3.14"]')""", jobs["cli"])
        self.assertIn(f"{self.RUNNER}--shard ${{{{ matrix.shard }}}}/6 --jobs 4 --timeout 480 .test-logs/junit.xml "
                      f"{self.FILES}\n", jobs["cli"])
        self.assertIn(f"{self.RUNNER}--shard ${{{{ matrix.run.shard }}}} --jobs 4 --timeout 900 .test-logs/junit.xml "
                      "${{ matrix.run.files }}\n", jobs["cli-spawn"])
        self.assertIn('ORK_TEST_SPAWN: "1"', jobs["cli-spawn"])
        for text in jobs.values():
            self.assertNotIn("permissions", text)
            self.assertNotIn("continue-on-error", text)
            self.assertIn("          path: .test-logs\n          include-hidden-files: true\n", text)

    def test_every_test_file_is_in_the_suite(self):
        for where, _, names in os.walk(harness.HERE):
            for name in fnmatch.filter(names, "test_*.py"):
                path = os.path.relpath(os.path.join(where, name), self.ROOT)
                with self.subTest(file=path):
                    self.assertTrue(fnmatch.fnmatch(path, self.FILES) and path.count("/") == 3)

    def test_cold_runs(self):
        _, jobs = self.jobs("test.yml")
        pull, main = (json.loads(x) for x in re.findall(r"'(\[\{.*?\}\])'", jobs["cli-spawn"]))
        self.assertEqual(pull, [{"id": "pr", "name": "cli-spawn", "shard": "1/1", "files": "cli/tests/attempt/test_create.py cli/tests/attempt/test_landing.py cli/tests/attempt/test_preflight.py cli/tests/attempt/test_prepare.py cli/tests/attempt/test_review.py cli/tests/attempt/test_settle.py cli/tests/brief/test_dispatch.py cli/tests/brief/test_lint.py cli/tests/forge/test_gitea.py cli/tests/forge/test_pull.py cli/tests/plan/test_close.py cli/tests/plan/test_jobs.py cli/tests/plan/test_notes.py cli/tests/plan/test_watch.py cli/tests/repo/test_comments.py cli/tests/state/test_briefs.py cli/tests/state/test_profile.py"}])
        self.assertEqual(main, [{"id": str(k), "name": f"cli-spawn {k}/3", "shard": f"{k}/3", "files": self.FILES}
                                for k in (1, 2, 3)])

    def test_release_workflow(self):
        head, jobs = self.jobs("release.yml")
        self.assertIn("\npermissions:\n  contents: read\n", head)
        self.assertEqual(sorted(jobs), ["cli", "desktop", "release", "version"])
        self.assertEqual(self.trigger(head), "  push:\n    branches: [main]\n  workflow_dispatch:")
        self.assertEqual(self.conditions("release.yml"), ["github.ref == 'refs/heads/main'", *["needs.version.outputs.new == 'true'"] * 2,
                                                              "github.ref == 'refs/heads/main' && needs.version.outputs.new == 'true'"])
        self.assert_limits(jobs["cli"], 45)
        self.assertIn(f"run: {self.RUNNER}--jobs 4 --timeout 600 - {self.FILES}\n", jobs["cli"])
        self.assertIn("    needs: version\n    if: needs.version.outputs.new == 'true'\n", jobs["cli"])
        self.assertIn("    needs: [version, cli, desktop]\n    if: github.ref == 'refs/heads/main' && needs.version.outputs.new == 'true'\n", jobs["release"])
        self.assertEqual([n for n, text in jobs.items() if "permissions" in text], ["release"])
        self.assertIn("\n    permissions:\n      contents: write\n    env:\n", jobs["release"])
        self.assertNotIn("junit_unittest", jobs["release"])
        self.assertIn('tools/archive.sh "$TAG" "assets/orkestra-${TAG}.tar.gz"\n', jobs["release"])
        self.assertIn("          fetch-depth: 0\n", jobs["version"])
        self.assertEqual(jobs.pop("desktop").strip(), "needs: version\n    if: needs.version.outputs.new == 'true'\n"
                         "    uses: ./.github/workflows/desktop-package.yml")
        for name, text in jobs.items():
            with self.subTest(job=name):
                self.assertEqual(text.count("actions/checkout@"), 1)
                self.assertIn("          persist-credentials: false\n", text)
                self.assertNotIn("continue-on-error", text)
                self.assertNotIn("always()", text)
                self.assertNotIn("cancelled()", text)

    def test_a_package_built_by_hand_cannot_be_published(self):
        head, jobs = self.jobs("desktop-package.yml")
        self.assertEqual(self.trigger(head), "  workflow_call:\n  workflow_dispatch:")
        self.assertIn("\npermissions:\n  contents: read\n", head)
        self.assertEqual(sorted(jobs), ["blood", "build", "try"])
        self.assertEqual(jobs.pop("blood").strip(), "uses: ./.github/workflows/blood.yml")
        self.assertIn("    needs: blood\n", jobs["build"])
        head, called = self.jobs("blood.yml")
        self.assertIn("\n  workflow_call:\n", head)
        self.assertIn("\npermissions:\n  contents: read\n", head)
        jobs.update(called)
        self.assertIn("    container: ubuntu:22.04@sha256:", jobs["build"])
        for name, text in jobs.items():
            with self.subTest(job=name):
                self.assertIn("          persist-credentials: false\n", text)
                for word in ("permissions", "secrets", "token", "gh release", "actions/cache", "continue-on-error", "always()"):
                    self.assertNotIn(word, text)

    def test_what_makes_a_release_is_pinned(self):
        for name in ("release.yml", "desktop-package.yml", "blood.yml"):
            text = self.text(".github", "workflows", name)
            uses = [u for u in re.findall(r"uses: (\S+)", text) if not u.startswith("./")]
            images = re.findall(r"\b(?:ubuntu|debian|fedora):\S+", text)
            self.assertTrue(uses)
            for found in uses + images:
                with self.subTest(file=name, found=found):
                    self.assertRegex(found, r"@([0-9a-f]{40}|sha256:[0-9a-f]{64})$")

    def test_pre_commit_hook_runs_no_tests(self):
        hook = self.text(".githooks", "pre-commit")
        self.assertIn("tools/check_*.py", hook)
        self.assertNotIn("test", hook)


if __name__ == "__main__":
    unittest.main()
