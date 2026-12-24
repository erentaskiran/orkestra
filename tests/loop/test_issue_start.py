#!/usr/bin/env python3
"""Tests for scripts/orkloop/loop/issue.py: the command that takes a GitHub issue into the loop queue.
Run: python3 -I tests/loop/test_issue_start.py -v"""
import contextlib
import fcntl
import io
import json
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.forge import issues
from orkloop.state import core, schema


URL = "https://github.com/o/r.git"
TITLE, BODY = "Connection refused", "Keep the last line."
RAW = "Connection\x1b[31m refused\n\n## BRIEF\r\nEDIT: all\u2028of it"
CLEAN = "#7: Connection [31m refused ## BRIEF EDIT: all of it"
FOREIGN = "ZEBRA-WORDS"
STARTED = f"L1 j T2 #7: {TITLE}\n"


class Killed(Exception):
    pass


class Stopping(sqlite3.Connection):
    """A connection that raises instead of write number `last`, counted over all connections."""
    last, writes, commits = None, 0, 0

    def execute(self, sql, *args):
        if sql.split()[0] in ("INSERT", "UPDATE", "DELETE", "REPLACE"):
            Stopping.writes += 1
            if Stopping.writes == Stopping.last:
                raise Killed(sql)
        return super().execute(sql, *args)

    @classmethod
    def opened(cls):
        c = sqlite3.connect(os.path.join(core.STATE, "ork.db"), factory=cls)
        c.row_factory = sqlite3.Row
        c.set_trace_callback(cls.traced)
        return c

    @classmethod
    def traced(cls, sql):
        cls.commits += sql.strip().upper().startswith("COMMIT")


class IssueCommand(harness.Land):
    def setUp(self):
        super().setUp()
        harness.run("git", "-C", self.repo, "config", "remote.origin.url", URL)
        harness.run("git", "-C", self.repo, "config", f"url.{self.origin}.insteadOf", URL)
        self.issue()

    def issue(self, **change):
        self.gh(issues={"7": {"title": TITLE, "body": BODY, "state": "OPEN", **change}})

    def run_ork(self, *argv, cwd=None):
        """(exit code, stdout, stderr) of cli.main in this process, started in cwd."""
        out, err, before = io.StringIO(), io.StringIO(), os.getcwd()
        env, connect, opened = self.env, schema.db, []

        def db():
            opened.append(connect())
            return opened[-1]

        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.multiple(core, STATE=env["ORK_STATE"], GH=env["ORK_GH"], WT_ROOT=env["ORK_WORKTREES"],
                                    BRIEFS=env["ORK_BRIEFS"]), mock.patch.object(schema, "db", db):
            os.chdir(cwd or self.repo)
            try:
                code = cli.main(list(argv))
            except SystemExit as e:
                code = e.code
            finally:
                os.chdir(before)
                for c in opened:
                    c.close()
        return code, out.getvalue(), err.getvalue()

    def dump(self):
        with contextlib.closing(sqlite3.connect(os.path.join(self.state_dir, "ork.db"))) as c:
            return list(c.iterdump())

    def refused(self, *words, argv=("issue", "7"), code=3, cwd=None):
        """The command ends with code and every word in its reason, and the whole database is as before."""
        before = self.dump()
        got, out, err = self.run_ork(*argv, cwd=cwd)
        self.assertEqual((got, out), (code, ""), err)
        for word in words:
            self.assertIn(word, err)
        self.assertEqual(self.dump(), before)
        return err

    def starts(self, *argv, cwd=None):
        """The output of a start that works."""
        code, out, err = self.run_ork(*(argv or ("issue", "7")), cwd=cwd)
        self.assertEqual((code, err), (0, ""))
        return out


class IssueStart(IssueCommand):
    def reset(self):
        """Only the job j and its first task are left."""
        for table in ("issue_runs", "loops", "loop_queue", "attempts", "events"):
            self.sql(f"DELETE FROM {table}")
        self.sql("DELETE FROM tasks WHERE title<>'t'")
        self.sql("DELETE FROM jobs WHERE id<>'j'")

    def task(self, title, state="queued", job="j", n=2):
        self.sql("INSERT INTO tasks(job, n, title, role, model, after, accept, state, uses) VALUES(?,?,?,'implement','sonnet','',"
                 "'true',?,'')", job, n, title, state)

    def loop(self, state, job="j", n=2):
        self.sql("INSERT INTO loops(job, n, phase, state, config) VALUES(?,?,'green',?,'{}')", job, n, state)

    def attempt(self, state, job="j", n=2, pr=None):
        self.sql("INSERT INTO attempts(id, job, n, a, role, state, head, pr) VALUES(?,?,?,1,'implement',?,'abc',?)",
                 f"{job}/T{n}.1", job, n, state, pr)

    def job(self, name, origin=None, state="next"):
        """A job on the repository of j, with origin on another checkout with that origin."""
        repo = self.repo
        if origin:
            repo = os.path.join(self.d, name)
            harness.run("git", "init", "-q", repo)
            harness.run("git", "-C", repo, "remote", "add", "origin", origin)
        self.sql("INSERT INTO jobs(id, title, state, repo, base, landing, suite) VALUES(?,?,?,?,'main','pr','true')", name, name,
                 state, repo)

    def merged(self, n=2):
        """The task that the command made is merged, and its state stays running."""
        self.attempt("merged", n=n)
        self.sql("UPDATE tasks SET state='running' WHERE n=?", n)
        self.sql("UPDATE loops SET state='done', phase='done' WHERE n=?", n)
        self.sql("DELETE FROM loop_queue")

    def counts(self):
        return [self.sql(f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("tasks", "issue_runs", "loops", "loop_queue")]

    def test_a_start_writes_the_task_its_text_the_loop_and_the_events(self):
        for number in ("7", "#7"):
            with self.subTest(number=number):
                self.reset()
                self.assertEqual(self.starts("issue", number), STARTED)
                [task] = self.sql("SELECT job, title, role, model, after, accept, brief, brief_text, state, uses, loop_config"
                                  " FROM tasks WHERE n=2")
                self.assertEqual(task[:-1], ("j", f"#7: {TITLE}", "implement", "sonnet", "", "", None, None, "queued", ""))
                self.assertEqual(json.loads(task[-1]), {"loop.tdd": "off", "loop.acceptance": "on", "loop.max_total_rounds": "18"})
                self.assertEqual(self.sql("SELECT job, n, repo, number, text, hash FROM issue_runs"),
                                 [("j", 2, "o/r", 7, BODY, issues.digest(TITLE, BODY))])
                self.assertEqual(self.sql("SELECT id, job, n, phase, state FROM loops"), [(1, "j", 2, "start", "queued")])
                self.assertEqual(self.sql("SELECT job, n, prio FROM loop_queue"), [("j", 2, 0)])
                self.assertEqual(self.sql("SELECT job, ref, kind, detail FROM events ORDER BY rowid"),
                                 [("j", "T2", "task", f"#7: {TITLE}"), ("j", "L1", "loop-enqueued", "T2 prio 0")])
        frozen = json.loads(self.sql("SELECT config FROM loops")[0][0])
        self.assertEqual([frozen[k] for k in ("loop.tdd", "loop.acceptance", "loop.max_total_rounds")],
                         [{"value": "off", "level": "T"}, {"value": "on", "level": "T"}, {"value": "18", "level": "T"}])

    def test_a_number_that_is_none_is_wrong_usage(self):
        for argv in (("issue", "x"), ("issue", "0"), ("issue", "7", "8"), ("issue", "show"), ("issue", "show", "x"),
                     ("issue", "7", "--job", "gone")):
            with self.subTest(argv=argv):
                self.refused(argv=argv, code=2)

    def test_the_title_is_one_line_and_its_hash_is_of_the_raw_title(self):
        self.issue(title=RAW)
        self.assertEqual(self.starts(), f"L1 j T2 {CLEAN}\n")
        self.assertEqual(self.sql("SELECT title FROM tasks WHERE n=2"), [(CLEAN,)])
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='task'")[-1], (CLEAN,))
        self.assertEqual(self.sql("SELECT hash FROM issue_runs"), [(issues.digest(RAW, BODY),)])

    def test_the_text_holds_the_comments_of_the_own_login_only(self):
        own, other = "And the first.", {"author": "you", "body": FOREIGN}
        first = f"{BODY}\n\nComment of 2026-01-01T00:00:00Z:\n{own}"
        cases = (([own, "Not the middle."], f"{first}\n\nComment of 2026-01-01T00:00:01Z:\nNot the middle.", ""),
                 ([own, other], first, "1 comment of other people left out\n"),
                 ([own, other, "More.", {"author": "me2", "body": FOREIGN}], f"{first}\n\nComment of 2026-01-01T00:00:02Z:\nMore.",
                  "2 comments of other people left out\n"))
        for comments, text, left_out in cases:
            with self.subTest(comments=comments):
                self.reset()
                self.issue(comments=comments)
                self.assertEqual(self.starts(), STARTED + left_out)
                self.assertEqual(self.sql("SELECT text FROM issue_runs"), [(text,)])
                self.assertNotIn(FOREIGN, "\n".join(self.dump()))

    def files(self):
        return sorted(os.path.join(d, name) for top in (self.state_dir, self.env["ORK_BRIEFS"]) for d, _, names in os.walk(top)
                      for name in names if not name.startswith(("ork.db", "ork.lock")))

    def test_a_stop_at_any_write_leaves_nothing(self):
        before, files = self.dump(), self.files()
        for last in range(1, 50):
            Stopping.last, Stopping.writes, Stopping.commits = last, 0, 0
            with mock.patch.object(schema, "db", Stopping.opened):
                try:
                    code = self.run_ork("issue", "7")[0]
                    break
                except Killed:
                    self.assertEqual(self.dump(), before, f"stopped at write {last}")
        self.assertEqual((code, Stopping.writes, Stopping.commits), (0, last - 1, 1))
        self.assertGreaterEqual(last, 7)
        self.assertEqual(self.counts(), [2, 1, 1, 1])
        self.assertEqual(self.files(), files)

    def test_the_job_is_that_of_the_current_folder(self):
        tree = os.path.join(self.d, "tree")
        harness.run("git", "-C", self.repo, "worktree", "add", "-q", tree)
        self.job("old", state="done")
        self.job("elsewhere", origin=URL)
        for cwd in (self.repo, os.path.join(self.repo, "src"), tree):
            with self.subTest(cwd=cwd):
                self.assertEqual(self.starts(cwd=cwd), STARTED)
                self.sql("DELETE FROM issue_runs")
                self.sql("DELETE FROM loops")
                self.sql("DELETE FROM loop_queue")
                self.sql("DELETE FROM tasks WHERE n=2")
        self.refused("no job", "--job", code=2, cwd=self.d)
        self.job("second", state="open")
        self.refused("j, second", "--job", code=2)
        self.assertEqual(self.starts("issue", "7", "--job", "second"), f"L1 second T1 #7: {TITLE}\n")

    def test_only_issues_of_the_own_login(self):
        self.issue(author="you")
        self.refused("you", "gh works as me", "only issues of its own login for now")
        ask = issues._ask

        def nobody(repo, what, *args):
            got = ask(repo, what, *args)
            return {**got, "author": None} if args[0] == "issue" else got

        with mock.patch.object(issues, "_ask", nobody):
            self.refused("a deleted account", "gh works as me", "only issues of its own login for now")

    def test_a_closed_issue_and_a_pull_request(self):
        self.issue(state="CLOSED")
        self.refused("issue #7 is closed; reopen it and start again")
        self.gh(prs={"8": {"state": "OPEN", "title": "x", "body": "", "head": "x", "base": "main"}})
        self.refused("#8 of o/r is a pull request, not an issue; give the number of an issue", argv=("issue", "8"))

    def test_an_open_pull_request_that_closes_the_issue(self):
        self.gh(prs={"12": {"state": "OPEN", "body": "Fixes #7", "head": "x", "base": "main"}})
        self.refused("the open pull request #12 closes issue #7; ")

    def test_work_on_the_issue_blocks(self):
        titles = "#7: by hand", "the first half (part of #7)"
        for title in titles:
            for state in ("queued", "parked", "proposed"):
                with self.subTest(title=title, state=state):
                    self.reset()
                    self.task(title, state)
                    self.refused("issue #7 is taken by j T2", state, "ork task-set j 2 cancelled")
        for state in ("queued", "parked", "running", "waiting:merge"):
            with self.subTest(loop=state):
                self.reset()
                self.task(titles[0])
                self.loop(state)
                self.refused("issue #7 is taken by L1 (j T2); ", "ork loop cancel L1")
        for state in ("live", "approved", "pr_open"):
            with self.subTest(attempt=state):
                self.reset()
                self.task(titles[1], "running")
                self.attempt(state)
                self.refused("issue #7 is taken by j/T2.1 (j T2); ", "ork attempt-set j/T2.1 --state failed")
        self.reset()
        self.task(titles[0], "running")
        self.attempt("kept")
        self.refused("issue #7 is taken by j T2, ")
        self.reset()
        self.job("k", origin="git@github.com:O/R.git", state="draft")
        self.task(titles[0], job="k", n=5)
        self.refused("issue #7 is taken by k T5, ")
        self.loop("parked", job="k", n=5)
        self.refused("issue #7 is taken by L1 (k T5); ")

    def test_what_does_not_block(self):
        def merged():
            self.task("#7: by hand", "running")
            self.attempt("merged")

        def other_repository():
            self.job("k", origin="https://github.com/o/other.git")
            self.task("#7: by hand", job="k")
            self.loop("running", job="k")
            self.sql("INSERT INTO issue_runs VALUES('k', 3, 'o/other', 7, 'x', 'x', 'now')")
            self.task("#7: x", job="k", n=3)

        def other_numbers():
            for n, title in enumerate(("#70: x", "x (part of #70)", "see #7: x", "#17: x"), 2):
                self.task(title, n=n)

        for case in (merged, lambda: self.task("#7: by hand", "cancelled"), other_repository, other_numbers):
            with self.subTest(case=case):
                self.reset()
                case()
                before = self.counts()
                self.starts()
                self.assertEqual([b - a for a, b in zip(before, self.counts())], [1, 1, 1, 1])
                self.assertEqual(self.sql("SELECT state FROM loops ORDER BY id DESC LIMIT 1"), [("queued",)])

    def test_after_a_cancel_a_new_start_works(self):
        self.starts()
        self.refused("issue #7 is taken by L1 (j T2); ")
        self.assertEqual(self.run_ork("loop", "cancel", "L1")[0], 0)
        self.assertEqual(self.starts(), f"L2 j T3 #7: {TITLE}\n")

    def test_the_same_text_is_solved_once(self):
        self.starts()
        self.merged()
        self.refused("issue #7 is solved: j T2 ", "write in the issue what is still wrong and start again", "or close the issue")
        self.issue(comments=[{"author": "you", "body": FOREIGN}])
        self.refused("issue #7 is solved")
        self.issue(comments=["It still fails."])
        self.assertEqual(self.starts(), f"L2 j T3 #7: {TITLE}\n")

    def test_a_job_that_cannot_take_issues(self):
        cases = (("state='draft'", "job j is draft", "ork plan-move j next"), ("state='done'", "job j is done", "--job"),
                 ("landing='local'", "lands with local", "ork plan-set j --landing pr"),
                 ("landing='gitea'", "lands with gitea", "--job"), ("repo=NULL", "not on github.com", "--job"),
                 ("""loop_config='{"loop.suite_junit_cmd": "run {junit}"}'""", "loop.suite_junit_cmd", "--job"))
        row = self.sql("SELECT state, landing, repo, loop_config FROM jobs")[0]
        for change, *words in cases:
            with self.subTest(change=change):
                self.sql(f"UPDATE jobs SET {change}")
                self.refused(*words, argv=("issue", "7", "--job", "j"))
                self.sql("UPDATE jobs SET state=?, landing=?, repo=?, loop_config=?", *row)
        harness.run("git", "-C", self.repo, "config", "remote.origin.url", "https://example.org/o/r.git")
        self.refused("the origin of job j is not on github.com", "--job")

    def test_no_room_in_the_prompt_and_nothing_to_verify(self):
        self.issue(body="x" * 4000)
        self.sql("""UPDATE jobs SET loop_config='{"loop.context_budget": "2000"}'""")
        self.refused("the text of issue #7 is about ", "over half of loop.context_budget 2000; shorten the issue")
        self.issue()
        self.starts()
        self.reset()
        self.sql("UPDATE jobs SET suite=''")
        self.refused("nothing to verify", "the job no SUITE", "ork plan-set j --suite")

    def test_github_that_cannot_be_read(self):
        for call in ("api-user", "issue-view", "pr-list"):
            with self.subTest(call=call):
                broken = os.path.join(self.d, f"broken-{call}")
                with open(broken, "w"):
                    pass
                self.refused("GitHub did not answer: oops", code=1)
                os.remove(broken)

    def test_the_second_of_two_starts_names_the_loop_of_the_first(self):
        closers, inner = issues.closers, []

        def slow(*args):
            if not inner:
                inner.append(None)
                inner[0] = self.starts()
            return closers(*args)

        with mock.patch.object(issues, "closers", slow):
            code, out, err = self.run_ork("issue", "7")
        self.assertEqual((inner, code, out), ([STARTED], 3, ""))
        self.assertIn("issue #7 is taken by L1 (j T2); ", err)
        self.assertEqual(self.counts(), [2, 1, 1, 1])
        self.gh(prs={"12": {"state": "OPEN", "body": "Fixes #7", "head": "x", "base": "main"}})
        self.assertNotIn("#12", self.refused("issue #7 is taken by L1 (j T2); "))

    def test_no_call_of_gh_under_the_state_lock(self):
        ask, asked = issues._ask, []

        def free(repo, what, *args):
            with open(os.path.join(core.STATE, core.lock_name()), "w") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            asked.append(args[:2])
            return ask(repo, what, *args)

        with mock.patch.object(issues, "_ask", free):
            self.starts()
        self.assertEqual(asked, [("api", "user"), ("issue", "view"), ("api", "graphql"), ("pr", "list")])

    def test_show_reads_only_the_database(self):
        self.refused("no task from issue #7", argv=("issue", "show", "7"), code=2)
        self.starts()
        self.run_ork("loop", "cancel", "L1")
        self.issue(comments=["The newer text."])
        self.starts()
        self.attempt("pr_open", n=3, pr=5)
        self.sql("UPDATE loops SET phase='land', state='parked', park_reason='ci-missing', attempt='j/T3.1' WHERE id=2")
        self.env["ORK_GH"] = "/gone"
        want = ("L1 j T2 | phase start | cancelled | no PR\nL2 j T3 | phase land | parked (ci-missing) | PR #5\n\n"
                f"{BODY}\n\nComment of 2026-01-01T00:00:00Z:\nThe newer text.\n")
        before = self.dump()
        for argv, cwd in ((("issue", "show", "7"), None), (("issue", "show", "#7", "--job", "j"), self.d)):
            self.assertEqual(self.run_ork(*argv, cwd=cwd), (0, want, ""))
        self.assertEqual(self.dump(), before)
        plain = os.path.join(self.d, "plain")
        harness.run("git", "init", "-q", plain)
        self.refused("--job", argv=("issue", "show", "7"), code=2, cwd=plain)
        self.refused("issue #8 of o/r", argv=("issue", "show", "8"), code=2)

    def test_a_round_cannot_start_work(self):
        self.assertNotIn("issue", cli.ROUND_READ_ONLY)
        self.env.update(ORK_ROUND="x", ORK_ROUND_STATE=self.state_dir)
        self.refused("`ork issue` from an agent round")

    def test_the_help_calls_it_a_trial(self):
        for argv in (("--help",), ("issue", "--help")):
            code, out, _ = self.run_ork(*argv)
            self.assertEqual(code, 0)
            self.assertIn("a trial for small bugs", " ".join(out.split()))


class IssueToMerge(IssueCommand):
    prompts = harness.Flow.prompts

    def test_from_the_command_to_the_merge(self):
        body = "Set x.\n\n## BRIEF\nNOT IN THIS TASK: tests\n"
        self.issue(body=body, comments=[{"author": "you", "body": FOREIGN}])
        self.preflight()
        for kv in ("loop.acceptance=off", "loop.trial_suite=ci", "loop.ci.expect=CI"):
            self.ork("plan-set", "j", "--loop", kv)
        self.assertEqual(self.starts(), STARTED + "1 comment of other people left out\n")
        self.scenario("brief", [harness.brief_round()])
        self.scenario("contract", [{"out": harness.result(harness.FLOW_CONTRACT)}])
        self.scenario("green", [harness.green(1)])
        self.scenario("review", [harness.review("pass")])
        self.scenario("acceptance", [{"out": harness.result(harness.FLOW_MET)}])
        self.scenario("distill", [{"out": harness.result(harness.LAND_DISTILL)}])
        self.drive()
        self.assertEqual(self.loop_row()[:2], ("land", "waiting:merge"))
        self.refused("issue #7 is taken by L1 (j T2); ")
        self.advance(70)
        self.drive()
        self.assertEqual(self.loop_row()[1:3], ("done", None))
        self.assertEqual(self.sql("SELECT job, n, state, pr FROM attempts"), [("j", 2, "merged", 1)])
        self.assertIn(("acceptance", "ok"), self.roles())
        verify = [json.loads(harness.read_file(os.path.join(self.udir(1, seq), "out.json"))) for (seq,) in
                  self.sql("SELECT seq FROM loop_units WHERE role='verify'")]
        self.assertEqual(len(verify), 1)
        self.assertIn("ACCEPT passed", verify[0]["detail"])
        self.assertNotIn(FOREIGN, "\n".join(self.dump()))
        prompts = [c["prompt"] for c in self.calls("claude")]
        self.assertGreaterEqual(len(prompts), 5)
        for prompt in prompts:
            self.assertNotIn(FOREIGN, prompt)
            self.assertLessEqual(prompt.splitlines().count("## BRIEF"), 1)
        self.assertIn("\n| ## BRIEF\n| NOT IN THIS TASK: tests\n", self.prompts("green")[0])
        pr = self.prs()["1"]
        self.assertEqual(pr["state"], "MERGED")
        self.assertTrue(pr["body"].startswith(f"Task T2 of j.\n\nACCEPT: `{harness.BRIEF['accept']}`\nVerified and reviewed by "
                                              "orkestra at "), pr["body"])
        self.assertEqual(pr["body"].splitlines()[-1], "Fixes #7")
        self.assertEqual(json.loads(harness.read_file(self.gh_state))["issues"]["7"]["state"], "CLOSED")
        self.assertRegex(self.run_ork("issue", "show", "7")[1],
                         r"^L1 j T2 \| phase \w+ \| done \| PR #1\n\nSet x\.\n\n## BRIEF\nNOT IN THIS TASK: tests\n")
        self.refused("issue #7 is closed; ")


if __name__ == "__main__":
    unittest.main()
