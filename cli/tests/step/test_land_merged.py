#!/usr/bin/env python3
"""Tests for cli/orkloop/step/land.py: the record of what a merged pull request changed.
Run: python3 -I cli/tests/step/test_land_merged.py -v"""
import json
import os
import stat
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

LIMIT = 5 * 1024 * 1024
STARTED, ENDED = "2026-01-02T03:04:05Z", "2026-01-02T03:09:05Z"
CHECK = {"name": "CI", "state": "SUCCESS", "bucket": "pass", "startedAt": STARTED, "completedAt": ENDED,
         "link": "https://github.com/o/r/actions/runs/7/job/8", "workflow": "tests", "event": "pull_request", "description": ""}
NO_TIME = "0001-01-01T00:00:00Z"
BARE = dict(CHECK, name="review", startedAt=NO_TIME, completedAt=NO_TIME, link="")
ROWS = [{"name": "CI", "result": "SUCCESS", "started": STARTED, "ended": ENDED, "link": CHECK["link"]},
        {"name": "review", "result": "SUCCESS", "started": None, "ended": None, "link": None}]
GH = f"""#!{sys.executable}
import json, os, subprocess, sys
here, args = os.path.dirname(os.path.abspath(sys.argv[0])), sys.argv[1:]
checks, down = args[:2] == ["pr", "checks"], os.path.join(here, "down")
if checks and os.path.exists(down + "-now"):
    sys.exit("error connecting to api.github.com")
p = subprocess.run([sys.executable, os.path.join(here, "gh-all"), *args], stdout=subprocess.PIPE, text=True)
if args[:2] == ["pr", "merge"] and os.path.exists(down):
    os.rename(down, down + "-now")
if checks and p.returncode == 0:
    asked = args[args.index("--json") + 1].split(",")
    p.stdout = json.dumps([{{key: row[key] for key in asked}} for row in json.loads(p.stdout)])
print(p.stdout, end="")
sys.exit(p.returncode)
"""


class Record:
    def setUp(self):
        super().setUp()
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.folder = os.path.join(self.state_dir, "loops", "L1")

    def path(self, end):
        return os.path.join(self.folder, "merged." + end)

    def change(self, files):
        """The head of the approved attempt, which adds these files (path: bytes) and renames a.txt."""
        _, wt, _ = self.approved()
        for path, content in files.items():
            with open(os.path.join(wt, path), "wb") as f:
                f.write(content)
        harness.run("git", "-C", wt, "mv", "a.txt", "b.txt")
        harness.run("git", "-C", wt, "add", "-A")
        harness.run("git", "-C", wt, "commit", "-qm", "more")
        head = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.sql("UPDATE attempts SET head=?", head)
        self.sql("UPDATE loops SET verified_head=?", head)
        return head

    def assert_done(self):
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("merged",)], self.units())
        self.assertEqual(self.loop_row()[:2], ("done", "done"), self.units())

    def read(self):
        """(record, its files as path: [added, deleted], diff)."""
        for end in ("json", "diff"):
            self.assertTrue(os.path.isfile(self.path(end)), f"no merged.{end} in {os.listdir(self.folder)}")
            self.assertEqual(oct(stat.S_IMODE(os.stat(self.path(end)).st_mode)), "0o600", end)
        with open(self.path("json"), encoding="utf-8") as f, open(self.path("diff"), "rb") as g:
            record, diff = json.load(f), g.read()
        self.assertEqual(set(record), {"base", "head", "files", "checks", "diff_missing"})
        return record, {f["path"]: [f["added"], f["deleted"]] for f in record["files"]}, diff


class GitHub(Record, harness.SyncBase):
    def setUp(self):
        super().setUp()
        gh = self.env["ORK_GH"]
        os.rename(gh, gh + "-all")
        with open(gh, "w") as f:
            f.write(GH)
        os.chmod(gh, 0o755)
        self.gh(checks=[CHECK, BARE])

    def ended(self):
        """(how often the runner told of a failure, the stored checks) of a loop that ran to its end."""
        self.drive()
        self.assert_done()
        return self.notifies().count("record-failed"), self.read()[0]["checks"] if os.path.exists(self.path("json")) else None

    def test_the_whole_change_stays(self):
        base, ran, tool = harness.run("git", "-C", self.repo, "rev-parse", "HEAD"), *(
            os.path.join(self.d, name) for name in ("ran", "tool"))
        self.gh(checks=[dict(CHECK, state="IN_PROGRESS", bucket="pending")])
        head = self.change({"src/ağaç 1.txt": b"1\n2\n", "src/m.txt": b"caf\xe9\n"})
        with open(tool, "w") as f:
            f.write(f"#!/bin/sh\necho \"$@\" >> '{ran}'\n")
        os.chmod(tool, 0o755)
        with open(os.path.join(self.home, ".gitconfig"), "a") as f:
            f.write(f"[core]\npager = {tool}\n[color]\nui = always\n[diff]\nnoprefix = true\nexternal = {tool}\n"
                    f"[diff \"own\"]\ntextconv = {tool}\n")
        with open(os.path.join(self.repo, ".git", "info", "attributes"), "w") as f:
            f.write("* diff=own\n")
        for end in ("json", "diff"):
            with open(self.path(end), "w") as f:
                f.write("of an older ork.db")
            os.link(self.path(end), os.path.join(self.d, "old-" + end))
        self.drive()
        self.push_other("src/other.txt", "o\n")
        self.gh(checks=[CHECK, BARE])
        self.assertIn("MERGED", self.ork("reconcile", "j"))
        harness.run("git", "-C", self.repo, "fetch", "-q", "origin")
        self.advance(70)
        self.drive()
        self.assert_done()
        self.ork("reconcile", "j")
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("cleaned",)])
        record, files, diff = self.read()
        self.assertEqual((record["base"], record["head"], record["diff_missing"]), (base, head, 0))
        self.assertEqual(files, {"a.txt": [0, 1], "b.txt": [1, 0], "src/ağaç 1.txt": [2, 0], "src/land.txt": [1, 0],
                                 "src/m.txt": [1, 1]})
        self.assertEqual(record["checks"], ROWS)
        self.assertEqual(harness.read_file(ran), "", "a program of the git configuration ran")
        index = dict(self.env, GIT_INDEX_FILE=os.path.join(self.d, "index"), HOME=self.d)
        for args in (("read-tree", base), ("apply", "--cached", self.path("diff")), ("diff", "--cached", "--exit-code", head)):
            p = subprocess.run(["git", "-C", self.repo, *args], env=index, capture_output=True)
            self.assertEqual(p.returncode, 0, (args, p.stdout, p.stderr, diff))
        for end in ("json", "diff"):
            self.assertEqual(harness.read_file(os.path.join(self.d, "old-" + end)), "of an older ork.db", "written in place")
            os.remove(self.path(end))
        self.ork("reconcile", "j")
        self.advance(70)
        self.drive()
        self.assertEqual([x for x in os.listdir(self.folder) if x.startswith("merged")], [], "a record of an old loop")

    def test_a_place_that_cannot_be_written(self):
        self.approved()
        os.makedirs(os.path.join(self.path("diff"), "in-the-way"))
        self.drive()
        self.assert_done()
        self.assertEqual([self.notifies().count(x) for x in ("landed", "record-failed")], [1, 1], self.notifies())
        self.assertFalse(os.path.exists(self.path("json")), "merged.json without its diff")

    def test_a_pull_request_without_checks(self):
        self.gh(checks=[])
        self.approved()
        self.assertEqual(self.ended(), (0, []))

    def test_a_github_that_is_away_after_the_merge(self):
        self.approved()
        with open(os.path.join(self.d, "down"), "w"):
            pass
        told, checks = self.ended()
        self.assertEqual((told, checks), (0, ROWS) if checks else (1, None))


class Gitea(Record, harness.GiteaLand):
    def test_a_large_diff_and_a_binary_file(self):
        head = self.change({"src/logo.bin": b"\0PIXELS\n", "src/z.txt": (b"z" * 1023 + b"\n") * 6144})
        self.gitea.statuses[head] = [{"context": "CI", "status": "success", "target_url": "https://ci.test/7"}]
        self.drive()
        self.assert_done()
        record, files, diff = self.read()
        self.assertEqual(files, {"a.txt": [0, 1], "b.txt": [1, 0], "src/land.txt": [1, 0], "src/logo.bin": [None, None],
                                 "src/z.txt": [6144, 0]})
        self.assertEqual((record["head"], record["checks"]), (head, [
            {"name": "CI", "result": "success", "started": None, "ended": None, "link": "https://ci.test/7"}]))
        self.assertTrue(LIMIT - 2048 < len(diff) <= LIMIT, len(diff))
        self.assertTrue(0 <= len(diff) + record["diff_missing"] - 6144 * 1025 < 2048, (len(diff), record["diff_missing"]))
        for text, there in ((b"src/logo.bin", True), (b"PIXELS", False), (b"GIT binary patch", False)):
            self.assertEqual(text in diff, there, (text, diff[:1500]))


class Document(unittest.TestCase):
    def test_the_state_folder(self):
        text = harness.read_file(os.path.join(harness.ROOT, "docs", "configuration.md"))
        self.assertEqual([x for x in ("loops/L<id>/merged.json", "loops/L<id>/merged.diff") if x not in text], [], "not named")


if __name__ == "__main__":
    unittest.main()
