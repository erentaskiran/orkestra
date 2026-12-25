#!/usr/bin/env python3
"""Tests for cli/orkloop/step/pullrequest.py: the checks in the record of a merged Gitea pull request.
Run: python3 -I cli/tests/step/test_land_merged_gitea.py -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

TIMES = {"created_at": "2026-01-02T03:04:05Z", "updated_at": "2026-01-02T03:09:05Z"}
NO_TIME = "0001-01-01T00:00:00Z"
STATUSES = [dict(TIMES, context="CI", status="success", target_url=""),
            {"context": "bare", "status": "success", "target_url": None},
            {"context": "none", "status": "success", "created_at": "", "updated_at": NO_TIME},
            dict(TIMES, context="slow", status="pending")]
ROWS = [("CI", "success", TIMES["created_at"], TIMES["updated_at"], None),
        ("bare", "success", None, None, None),
        ("none", "success", None, None, None),
        ("slow", "pending", TIMES["created_at"], None, None)]


class Record:
    def setUp(self):
        super().setUp()
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])

    def ended(self):
        """(how often the runner told of a failure, the stored record) of a loop that ran to its end."""
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("done", "done"), self.units())
        path = os.path.join(self.state_dir, "loops", "L1", "merged.json")
        record = json.loads(harness.read_file(path)) if os.path.exists(path) else None
        return self.notifies().count("record-failed"), record


class Gitea(Record, harness.GiteaLand):
    def after_merge(self, answer):
        """The head of an approved attempt whose status request is answered by answer once the PR is merged."""
        head = self.approved()[2]
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        real = self.gitea.handle

        def handle(method, path, auth, body):
            if path.endswith(f"/commits/{head}/status") and any(pr["merged"] for pr in self.gitea.prs.values()):
                return answer()
            return real(method, path, auth, body)
        self.gitea.handle = handle
        return head

    def test_the_fields_of_a_status(self):
        head = self.approved()[2]
        self.gitea.statuses[head] = STATUSES
        with open(self.env["ORK_GITEA_ENV"], "a") as f:
            f.write("GITEA_IGNORE_CHECKS=slow\n")
        told, record = self.ended()
        self.assertEqual((told, [tuple(x[k] for k in ("name", "result", "started", "ended", "link"))
                                 for x in record["checks"]]), (0, ROWS))

    def test_a_diff_driver_of_the_git_configuration(self):
        for path in (os.path.join(self.home, ".gitconfig"), os.path.join(self.repo, ".git", "config")):
            with open(path, "a") as f:
                f.write("[diff \"default\"]\nbinary = true\n")
        wt = self.approved()[1]
        for name, text in ((".gitattributes", "*.dat -diff\n"), ("src/a.dat", "DECLARED\n")):
            with open(os.path.join(wt, name), "w") as f:
                f.write(text)
        harness.run("git", "-C", wt, "add", "-A")
        harness.run("git", "-C", wt, "commit", "-qm", "more")
        head = harness.run("git", "-C", wt, "rev-parse", "HEAD")
        self.sql("UPDATE attempts SET head=?", head)
        self.sql("UPDATE loops SET verified_head=?", head)
        self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        _, record = self.ended()
        diff = harness.read_file(os.path.join(self.state_dir, "loops", "L1", "merged.diff"))
        self.assertEqual(({f["path"]: f["added"] for f in record["files"]}, "DECLARED" in diff),
                         ({".gitattributes": 1, "src/a.dat": None, "src/land.txt": 1}, False))

    def unread(self, answer):
        """(failures told, checks, paths) of a loop whose status request is answered by answer after the merge."""
        self.after_merge(answer)
        told, record = self.ended()
        return told, record["checks"], [f["path"] for f in record["files"]]

    def test_a_broken_connection_after_the_merge(self):
        def broken():
            raise ConnectionError("away")
        self.assertEqual(self.unread(broken), (1, None, ["src/land.txt"]))

    def test_an_error_answer_after_the_merge(self):
        self.assertEqual(self.unread(lambda: (500, {"message": "x"})), (1, None, ["src/land.txt"]))

    def test_an_empty_list_after_the_merge(self):
        self.assertEqual(self.unread(lambda: (200, {"statuses": []})), (0, [], ["src/land.txt"]))

    def test_a_null_list_after_the_merge(self):
        self.assertEqual(self.unread(lambda: (200, {"statuses": None})), (0, [], ["src/land.txt"]))


class Local(Record, harness.Land):
    landing = "local"

    def test_a_local_merge_has_no_record(self):
        self.approved()
        self.assertEqual(self.ended(), (0, None))


if __name__ == "__main__":
    unittest.main()
