#!/usr/bin/env python3
"""Tests for scripts/orkloop/attempt/gate.py: every way to a merge x every fact that is out of date at the last moment.
Run: python3 -I tests/attempt/test_gate.py -v"""
import ast
import contextlib
import copy
import glob
import io
import json
import os
import sqlite3
import subprocess
import sys
import unittest
import warnings
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.attempt import gate
from orkloop.forge import gitea
from orkloop.loop import store
from orkloop.state import core
from orkloop.step import land, trial


CHECK = {"name": "CI", "state": "SUCCESS", "bucket": "pass", "link": harness._link(77, 1)}
RUNNING = {**CHECK, "state": "IN_PROGRESS", "bucket": "pending"}
STALE = {
    "checks": {"red": "failed", "running": "CI", "expected": "OTHER (expected, not posted)"},
    "base": {"moved": "base moved since the trial", "rewritten": "does not hold", "suite": "SUITE"},
    "request": {"pushed": "is not the verified head", "retargeted": "it goes into dev"},
    "target": {"job_base": "now lands with", "job_landing": "now lands with"},
    "approval": {"blocked": "changed before the merge: verified", "cancelled": "changed before the merge: kept",
                 "other_head": "changed before the merge"},
}
NO_PULL_REQUEST = ("checks", "request")
MERGES = {"attempt/landing.try_land": 2, "attempt/landing.gitea_land": 1, "attempt/settle.settle_jobs": 1,
          "step/pullrequest._github": 1}
ELSEWHERE = {"forge/pull.pr_merge": 1, "attempt/trial.trial_merge": 1, "step/trial.loop_trial": 1, "step/sync.step_sync": 2}


class Way:
    """One way to a merge. ready() brings it to the point before the command or step; go() runs that and returns what it
    said. The fact goes stale at the start of gate.last_look, so after everything else that this way reads. again: the
    command that a hand is told to run after the base moved. never: what it does not say when only a new trial or a person
    helps: success by hand, and in a loop a refusal, of which five park it. pending: what it says while only a check runs."""
    again = never = ""
    pending = "."

    def test_every_stale_fact(self):
        self.assertEqual(list(STALE), [f.__name__ for f in gate.FACTS], "a fact of gate.FACTS needs its rows in STALE")
        self.ready()
        with self.kept():
            self.look(lambda: None)
            self.assertTrue(self.merged(), "nothing is stale, and it did not merge: the rows below would prove nothing")
            self.assertIn("merge", self.next[0], "the first command or request after gate.last_look must be the merge")
        for fact, cases in STALE.items():
            if self.landing == "local" and fact in NO_PULL_REQUEST:
                continue
            for name, said in cases.items():
                with self.kept():
                    got = self.look(getattr(self, name))
                    self.assertFalse(self.merged(), f"merged although a fact was out of date: {fact}, {name}: {got}")
                    self.assertIn(said, got, f"{fact}, {name}")
                    if self.never and fact in ("base", "target"):
                        self.assertNotIn(self.never, got, f"{fact}, {name}")
                    if name in ("running", "expected"):
                        self.assertRegex(got, self.pending, f"{fact}, {name}")
                    if name in ("moved", "suite"):
                        self.assertIn(self.again, got)

    def look(self, stale):
        real, looks, popen, http = gate.last_look, [], subprocess.Popen, gitea.http_json
        self.next = []

        def last_look(*args, **kwargs):
            looks.append(args)
            stale()
            why = real(*args, **kwargs)
            self.next.clear()
            return why

        def ran(cmd, *args, **kwargs):
            self.next.append(cmd)
            return popen(cmd, *args, **kwargs)

        def asked(method, url, *args, **kwargs):
            self.next.append(url.split("/"))
            return http(method, url, *args, **kwargs)
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(gate, "last_look", last_look), \
                mock.patch.object(subprocess, "Popen", ran), mock.patch.object(gitea, "http_json", asked), \
                mock.patch.multiple(core, STATE=self.env["ORK_STATE"], GH=self.env["ORK_GH"], WT_ROOT=self.env["ORK_WORKTREES"],
                                    GITEA_ENV=self.env.get("ORK_GITEA_ENV")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), warnings.catch_warnings():
            warnings.simplefilter("ignore")
            said = self.go()
        self.assertEqual(len(looks), 1, f"this way did not ask gate.last_look once: {said} {out.getvalue()}")
        return f"{said} {out.getvalue()}"

    @contextlib.contextmanager
    def kept(self):
        """The database, the forge and the branches are after the block what they were before, unless it failed."""
        db, forge = os.path.join(self.env["ORK_STATE"], "ork.db"), os.path.join(self.d, "gh.json")
        saved, text = sqlite3.connect(":memory:"), harness.read_file(forge)
        with contextlib.closing(sqlite3.connect(db)) as c:
            c.backup(saved)
        refs = {d: self.refs(d) for d in (self.origin, self.repo)}
        server = copy.deepcopy((self.gitea.prs, self.gitea.statuses, self.gitea.reviews)) if self.landing == "gitea" else ()
        yield
        with contextlib.closing(sqlite3.connect(db)) as c:
            saved.backup(c)
        saved.close()
        if text:
            with open(forge, "w") as f:
                f.write(text)
        elif os.path.exists(forge):
            os.remove(forge)
        for d, old in refs.items():
            words = [f"update {ref} {sha}" for ref, sha in old.items()] + [f"delete {ref}" for ref in self.refs(d) if ref not in old]
            subprocess.run(["git", "-C", d, "update-ref", "--stdin"], input="\n".join(words) + "\n", text=True, check=True)
        subprocess.run(["git", "-C", self.repo, "reset", "-q", "--hard"], check=True)
        if server:
            self.gitea.prs, self.gitea.statuses, self.gitea.reviews = server

    def refs(self, repo):
        lines = harness.run("git", "-C", repo, "for-each-ref", "--format=%(refname) %(objectname)").splitlines()
        return dict(line.split() for line in lines if "/HEAD " not in line)

    def db(self, query, *args):
        with contextlib.closing(sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))) as c, c:
            return c.execute(query, args).fetchall()

    def gh_pr(self, **change):
        path = os.path.join(self.d, "gh.json")
        state = json.loads(harness.read_file(path))
        state["prs"]["1"].update(change)
        with open(path, "w") as f:
            json.dump(state, f)

    def merged(self):
        if self.landing == "gitea":
            return self.gitea.prs[1]["merged"]
        if self.landing == "pr":
            return json.loads(harness.read_file(os.path.join(self.d, "gh.json")))["prs"]["1"]["state"] == "MERGED"
        return harness.run("git", "-C", self.repo, "rev-list", "--merges", "--count", "main") != "0"

    def main(self):
        return self.repo if self.landing == "local" else self.origin

    def commit_on(self, repo, branch):
        """A new commit without a change on a branch of repo."""
        git = ["git", "-C", repo, "-c", "user.name=o", "-c", "user.email=o@x"]
        new = harness.run(*git, "commit-tree", f"{branch}^{{tree}}", "-p", branch, "-m", "other")
        harness.run(*git, "update-ref", f"refs/heads/{branch}", new)

    def ci(self, word):
        if self.landing == "gitea":
            for rows in self.gitea.statuses.values():
                rows[:] = [{"context": "CI", "status": {"fail": "failure"}.get(word, word)}]
        else:
            self.gh_pr(checks=[{**CHECK, "bucket": word}])

    def red(self):
        self.ci("fail")

    def running(self):
        self.ci("pending")

    def settings(self, key, value):
        """key of the loop that has the attempt; without a loop that of the job."""
        if key == "job.suite":
            self.db("UPDATE jobs SET suite=?", value)
        elif not self.db("SELECT 1 FROM loops"):
            self.ork("plan-set", "j", "--loop", f"{key}={value}")
        self.db("UPDATE loops SET config=json_set(config, ?, json(?))", f'$."{key}"', json.dumps({"value": value, "level": "resume"}))

    def expected(self):
        self.settings("loop.ci.expect", "OTHER")

    def suite(self):
        self.settings("job.suite", "test -d .")

    def moved(self):
        self.commit_on(self.main(), "main")

    def rewritten(self):
        tree = harness.run("git", "-C", self.main(), "rev-parse", "main^{tree}")
        new = harness.run("git", "-C", self.main(), "-c", "user.name=o", "-c", "user.email=o@x", "commit-tree", tree, "-m", "new")
        harness.run("git", "-C", self.main(), "update-ref", "refs/heads/main", new)

    def pushed(self):
        self.commit_on(self.origin, self.db("SELECT branch FROM attempts")[0][0])

    def retargeted(self):
        if self.landing == "gitea":
            self.gitea.prs[1]["base"] = "dev"
        else:
            self.gh_pr(base="dev")

    def job_base(self):
        self.db("UPDATE jobs SET base='dev'")

    def job_landing(self):
        self.db("UPDATE jobs SET landing=CASE landing WHEN 'local' THEN 'pr' ELSE 'local' END")

    def blocked(self):
        self.db("UPDATE attempts SET state='verified'")

    def cancelled(self):
        self.db("UPDATE attempts SET state='kept'")

    def other_head(self):
        self.db("UPDATE attempts SET head=base_sha")


class Hand(Way):
    command = ("land", "j/T1.1")
    again, never = "run ork land j/T1.1 for a new trial", "exit 0"

    def ready(self):
        self.task(1)
        self.through_review(1)
        self.first()

    def first(self):
        """What ran before the command: nothing."""

    def go(self):
        return f"exit {cli.main(list(self.command))}"


class LandByHand(Hand, harness.Base):
    again, pending = "run ork reconcile j for a new trial", "^exit 0 PR #1 open, waiting for checks: "


class LandByHandLocal(Hand, harness.Base):
    landing = "local"


class LandByHandGitea(Hand, harness.GiteaBase):
    pass


class LandByHandGiteaAgain(Hand, harness.GiteaBase):
    def first(self):
        self.ork("land", "j/T1.1", "--no-merge")


class Reconcile(Hand, harness.Base):
    command = ("reconcile", "j")
    never = ""
    again = "run ork reconcile j for a new trial"

    def first(self):
        with open(self.env["FAKE_GH_STATE"], "w") as f:
            json.dump({"n": 0, "prs": {}, "checks": [RUNNING]}, f)
        self.ork("land", "j/T1.1")
        self.gh_pr(checks=[CHECK])


class ReconcileNowLocal(Reconcile):
    """The job got local landing while its PR was open: the PR is still merged on GitHub, so its facts still count."""

    def first(self):
        super().first()
        self.ork("plan-set", "j", "--landing", "local")

    def main(self):
        return self.repo


class Step(Way):
    """The land step of a loop whose trial passed; waits: its PR was opened by an earlier land step."""
    waits = False

    def ready(self):
        head = self.approved()[2]
        c, ctx = self.begin()
        base = harness.run("git", "-C", self.main(), "rev-parse", "main")
        self.db("UPDATE loops SET merge_probe=?", trial._probe(head, base, ctx["cfg"]))
        if self.landing == "gitea":
            self.gitea.statuses[head] = [{"context": "CI", "status": "success"}]
        if self.waits:
            aid = ctx["loop"]["attempt"]
            harness.run("git", "-C", self.repo, "push", "-q", "origin", f"{head}:refs/heads/{self.db('SELECT branch FROM attempts')[0][0]}")
            branch = self.db("SELECT branch FROM attempts")[0][0]
            if self.landing == "gitea":
                self.gitea.prs[1] = {"base": "main", "head": branch, "title": "t", "state": "open", "merged": False}
            else:
                self.gh(n=1, prs={"1": {"base": "main", "head": branch, "state": "OPEN", "title": "t", "body": "", "checks": [CHECK]}})
            self.db("UPDATE attempts SET pr=1, state='pr_open' WHERE id=?", aid)

    def begin(self):
        """The connection and ctx of a land step that starts now."""
        c = sqlite3.connect(os.path.join(self.state_dir, "ork.db"))
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        loop = c.execute("SELECT * FROM loops").fetchone()
        return c, {"loop": loop, "cfg": store.loop_cfg(c, loop), "unit": c.execute("SELECT * FROM loop_units ORDER BY id DESC").fetchone()}

    def go(self):
        try:
            return json.dumps(land._land(*self.begin()))
        except (core.Failed, core.Refused) as e:
            return f"{type(e).__name__}: {e}"


class LandStep(Step, harness.Land):
    never = '"refusal"'


class LandStepWaiting(LandStep):
    waits = True


class LandStepLocal(Step, harness.Land):
    landing = "local"


class LandStepGitea(Step, harness.GiteaLand):
    pass


class LandStepGiteaWaiting(Step, harness.GiteaLand):
    waits = True


def merges(node):
    """Whether node is a merge call: `git merge` or `gh pr merge` as words, a URL that ends in /merge, or pr_merge."""
    name = (getattr(node.func, "attr", "") or getattr(node.func, "id", "")) if isinstance(node, ast.Call) else ""
    if name == "pr_merge":
        return True
    if isinstance(node, ast.JoinedStr):
        return str(getattr(node.values[-1], "value", "")).endswith("/merge")
    parts = node.args if isinstance(node, ast.Call) else node.elts if isinstance(node, (ast.List, ast.Tuple)) else ()
    words = [str(getattr(x, "value", "")) for x in parts]
    return any(w == "merge" and (name.endswith("git") or "git" in words[:i] or words[i - 1:i] == ["pr"] or
                                 "".join(words[i + 1:i + 2]).startswith("--")) for i, w in enumerate(words))


class EveryMerge(unittest.TestCase):
    def test_each_merge_call_asks_the_gate_and_has_its_way_here(self):
        root, found = os.path.join(harness.SCRIPTS, "orkloop"), {}
        for path in glob.glob(os.path.join(root, "**", "*.py"), recursive=True):
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for top in tree.body:
                n = sum(map(merges, ast.walk(top)))
                if n:
                    looks = sum(getattr(x, "attr", "") == "last_look" for x in ast.walk(top))
                    found[f"{os.path.relpath(path, root)[:-3]}.{getattr(top, 'name', 'module')}"] = n, looks
        self.assertEqual({name: n for name, (n, _looks) in found.items()}, {**MERGES, **ELSEWHERE}, "another call merges: let its "
                         "function call gate.last_look directly before it, give it a class with Way in this file, and count it in "
                         "MERGES (ELSEWHERE: it merges in a scratch worktree, or its callers ask)")
        self.assertEqual({name: found[name][1] for name in MERGES}, MERGES, "each merge call has a gate.last_look of its own")


if __name__ == "__main__":
    unittest.main()
