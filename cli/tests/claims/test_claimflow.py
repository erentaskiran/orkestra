#!/usr/bin/env python3
"""Tests for scripts/orkloop/claims/claimflow.py.
Run: python3 -I tests/claims/test_claimflow.py -v"""
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import orkfork
from orkloop.loop import store
from orkloop.round import prompt


class Issues(harness.Claims):
    def test_confirmed_private_held_then_filed(self):
        self.start()
        self.scenario("claim-verify", [harness.verdict("confirmed", usd=0.5)])
        self.proposed(harness.claim())
        self.drive()
        self.assertEqual(self.states(), ["held"])
        self.assertEqual(self.created(), [])
        [v] = self.verify_calls()
        self.assertIn("visibility: private", v["prompt"])
        self.assertIn("forge: github o/r", v["prompt"])
        self.assertIn("--- src/m.txt:1-1\n1: m", v["prompt"])
        self.assertIn("open issues matching the title:\n(none)", v["prompt"])
        settings = json.loads(harness.read_file(os.path.join(self.d, "sess", "L1", "claim1-1", "settings.json")))
        self.assertEqual(settings["sandbox"]["network"]["allowedDomains"], [])
        self.assertEqual(v["argv"][v["argv"].index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(self.sql("SELECT loop, seq, kind, role, outcome FROM loop_units WHERE role='claim_verify'"),
                         [(None, 1, "round", "claim_verify", "ok")])
        [(usd,)] = self.sql("SELECT usd FROM spend")
        self.assertAlmostEqual(usd, 0.75)
        self.assertAlmostEqual(self.loop_row()[4], 0.75)
        self.assertEqual(self.loop_row()[3], 1)
        self.ork("loop", "cancel", "L1")
        self.drive()
        self.assertEqual(self.states(), ["filed"])
        [create] = self.created()
        opt = lambda k: create[create.index(k) + 1]
        self.assertEqual((opt("--repo"), opt("--title"), opt("--label")), ("o/r", harness.TITLE, "ork-found"))
        self.assertIn("Found by ork loop L1 (claim 1).", opt("--body"))
        self.assertEqual(self.ghs()["labels"], ["ork-found"])
        self.assertEqual(self.claims()[0][5], "https://github.com/o/r/issues/1")
        self.assertEqual(len(self.events("claim-filed")), 1)
        self.assertEqual(self.ork("claim", "list"), "1 L1 issue project filed https://github.com/o/r/issues/1"
                                                    " [confirmed]: Parser drops the last line\n")

    def test_orkestra_target_files_on_self_repo(self):
        own = os.path.join(self.d, "orkestra")
        harness.run("git", "init", "-q", "-b", "main", own)
        harness.run("git", "-C", own, "remote", "add", "origin", "https://github.com/ork/orkestra.git")
        os.makedirs(os.path.join(own, "scripts"))
        with open(os.path.join(own, "scripts", "ork.py"), "w") as f:
            f.write("print('ork')\n")
        self.ork("config-set", "loop.self_repo", own)
        self.start()
        self.scenario("claim-verify", [harness.verdict("confirmed")])
        self.proposed(harness.claim(target="orkestra", evidence="scripts/ork.py:1"))
        self.drive()
        self.assertIn("forge: github ork/orkestra", self.verify_calls()[0]["prompt"])
        self.assertIn("--- scripts/ork.py:1-1\n1: print('ork')", self.verify_calls()[0]["prompt"])
        self.ork("loop", "cancel", "L1")
        self.drive()
        [create] = self.created()
        self.assertEqual(create[create.index("--repo") + 1], "ork/orkestra")
        self.assertEqual(self.states(), ["filed"])

    def test_rejected_is_never_filed(self):
        self.start()
        self.scenario("claim-verify", [harness.verdict("rejected")])
        self.proposed(harness.claim())
        self.drive()
        self.ork("loop", "cancel", "L1")
        self.drive()
        self.assertEqual(self.states(), ["rejected"])
        self.assertEqual(self.created(), [])
        self.assertFalse([a for a in self.ghs().get("issue_log", []) if a[:2] == ["issue", "comment"]])

    def test_open_issue_with_same_title_words_gets_a_comment(self):
        self.gh(n=1, issues={"1": {"title": "parser: DROPS the last line", "body": "", "labels": [],
                                   "state": "OPEN", "comments": []}})
        self.start()
        self.scenario("claim-verify", [harness.verdict("duplicate", ref="#1")])
        self.proposed(harness.claim())
        self.drive()
        v = self.verify_calls()[0]["prompt"]
        self.assertIn("- #1 parser: DROPS the last line https://github.com/o/r/issues/1", v)
        self.assertEqual(self.states(), ["held"])
        self.ork("loop", "cancel", "L1")
        self.drive()
        self.assertEqual(self.states(), ["duplicate"])
        self.assertEqual(self.created(), [])
        [text] = self.ghs()["issues"]["1"]["comments"]
        self.assertIn("ork loop L1", text)

    def test_confirmed_claim_with_same_title_words_gets_a_comment(self):
        self.gh(n=1, issues={"1": {"title": "parser: DROPS the last line", "body": "", "labels": [],
                                   "state": "OPEN", "comments": []}})
        self.start()
        self.scenario("claim-verify", [harness.verdict("confirmed")])
        self.proposed(harness.claim())
        self.drive()
        self.ork("loop", "cancel", "L1")
        self.drive()
        self.assertEqual(self.states(), ["duplicate"])
        self.assertEqual(self.created(), [])
        self.assertEqual(len(self.ghs()["issues"]["1"]["comments"]), 1)

    def test_verify_failing_twice_rejects(self):
        self.start()
        self.scenario("claim-verify", [{"out": "not json"}, {"out": harness.result({"status": "done"})}])
        self.proposed(harness.claim())
        self.drive()
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE role='claim_verify' ORDER BY id"),
                         [("failed",), ("invalid",)])
        self.assertEqual(self.claims()[0][3:5], ("rejected", "unverified: invalid"))


class Redaction(harness.Claims):
    def setUp(self):
        super().setUp()
        self.memroot = os.path.join(self.d, "memstore")
        self.ork("config-set", "memory.root", self.memroot)
        self.note = "keep the customer name Zed Corp out of this"
        self.body = (f"Crash in /home/x/proj/a.py and {self.memroot}/p/lessons.md and "
                     f"{self.env['ORK_STATE']}/ork.db\ntoken tok-123 and ghp_{'a' * 30}\n{self.note}\nend")

    def leaks(self, text):
        return [s for s in ("/home/x", self.memroot, self.env["ORK_STATE"], "tok-123", "ghp_", "Zed Corp")
                if s in text]

    def test_private_target_filed_without_approval_redacted(self):
        self.start()
        self.ork("loop", "say", "L1", self.note)
        self.scenario("claim-verify", [harness.verdict("confirmed")])
        self.proposed(harness.claim(body=self.body))
        self.drive()
        self.ork("loop", "cancel", "L1")
        self.drive()
        [create] = self.created()
        body = create[create.index("--body") + 1]
        self.assertEqual(self.leaks(body), [])
        self.assertIn("Found by ork loop L1", body)

    def test_public_target_waits_for_approval(self):
        self.gh(visibility="PUBLIC", n=5, issues={"5": {"title": "other words here", "body": "", "labels": [],
                                                        "state": "OPEN", "comments": []}})
        self.ork("config-set", "notify.cmd", "true")
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.scenario("contract", [{"out": harness.result(dict(harness.CONTRACT, claims=[harness.claim(body=self.body)]))},
                                   {"out": harness.result(dict(harness.CONTRACT, claims=[harness.claim(title="other words here",
                                                                                body=self.body)]))}])
        self.scenario("claim-verify", [harness.verdict("confirmed"), harness.verdict("duplicate", ref="#5")])
        for lid in (1, 2):
            self.start(lid)
            self.ork("loop", "say", f"L{lid}", self.note)
            self.tick()
            self.ork("loop", "pause", f"L{lid}")
            self.drive()
        self.ork("loop", "cancel", "L1")
        self.ork("loop", "cancel", "L2")
        self.drive()
        self.assertEqual(self.states(), ["confirmed-pending", "confirmed-pending"])
        self.assertEqual(self.created(), [])
        self.assertEqual(self.ghs()["issues"]["5"]["comments"], [])
        self.assertEqual(len(self.events("claim-pending")), 2)
        reasons = [json.loads(r[0])["reason"] for r in self.sql("SELECT payload FROM outbox WHERE kind='notify'")]
        self.assertEqual(reasons.count("claim-pending"), 2)
        shown = self.ork("claim", "approve", "1")
        self.assertEqual(self.leaks(shown), [])
        self.assertIn("a new issue", shown)
        self.assertIn("comment on #5", self.ork("claim", "approve", "2"))
        self.ork("claim", "approve", "1", code=3)
        self.drive()
        self.assertEqual(self.states(), ["filed", "duplicate"])
        [create] = self.created()
        body = create[create.index("--body") + 1]
        self.assertIn(body, shown)
        self.assertEqual(self.leaks(body), [])
        [comment] = self.ghs()["issues"]["5"]["comments"]
        self.assertEqual(self.leaks(comment), [])


class Issue249Redaction(harness.Claims):
    """#249: the public text of a claim leaves out the note lines of the user and of the orchestrator."""

    def test_notes_of_both_authors_are_redacted(self):
        notes = ["ship it before the Zed Corp demo", "the orchestrator wants the old flag kept"]
        self.start()
        self.ork("loop", "say", "L1", notes[0], "--by", "user")
        self.ork("loop", "say", "L1", notes[1])
        self.scenario("claim-verify", [harness.verdict("confirmed")])
        self.proposed(harness.claim(body="\n".join(["The parser fails.", *notes, "It fails on every run."])))
        self.drive()
        self.ork("loop", "cancel", "L1")
        self.drive()
        [create] = self.created()
        body = create[create.index("--body") + 1]
        self.assertEqual([n for n in notes if n in body], [])
        self.assertIn("The parser fails.", body)
        self.assertIn("It fails on every run.", body)


class Approval(harness.Claims):
    def pending(self, v, ref=""):
        """L1's claim verified as v (ref), public target, loop cancelled: the claim waits in confirmed-pending."""
        self.gh(visibility="PUBLIC", n=12, issues={"12": {"title": "unrelated words", "body": "", "labels": [],
                                                          "state": "OPEN", "comments": []}})
        self.start()
        self.scenario("claim-verify", [harness.verdict(v, ref=ref)])
        self.proposed(harness.claim())
        self.drive()
        self.ork("loop", "cancel", "L1")
        self.drive()
        self.assertEqual(self.states(), ["confirmed-pending"])

    @staticmethod
    def shown(out):
        """The text `ork claim approve` printed after its header line."""
        head, text = out.split(":\n\n", 1)
        return text[:-1]

    def test_duplicate_ref_with_repo_comments_on_that_issue(self):
        self.pending("duplicate", "o/r#12")
        out = self.ork("claim", "approve", "1")
        self.assertIn("(a comment on #12)", out)
        self.drive()
        self.assertEqual(self.created(), [])
        self.assertEqual(self.ghs()["issues"]["12"]["comments"], [self.shown(out)])
        self.assertEqual(self.claims()[0][3:6], ("duplicate", "duplicate", "https://github.com/o/r/issues/12"))

    def test_approved_new_issue_goes_back_for_reapproval_when_a_duplicate_opens(self):
        self.pending("confirmed")
        out = self.ork("claim", "approve", "1")
        self.assertIn("(a new issue)", out)
        issues = self.ghs()["issues"]
        issues["13"] = {"title": "parser: DROPS the last line", "body": "", "labels": [], "state": "OPEN",
                        "comments": []}
        self.gh(n=13, issues=issues)
        self.drive()
        self.assertEqual(self.created(), [])
        self.assertEqual([self.ghs()["issues"][n]["comments"] for n in ("12", "13")], [[], []])
        url = "https://github.com/o/r/issues/13"
        self.assertEqual(self.claims()[0][3:6], ("confirmed-pending", "duplicate", url))
        out = self.ork("claim", "approve", "1")
        self.assertIn("(a comment on #13)", out)
        self.drive()
        self.assertEqual(self.ghs()["issues"]["13"]["comments"], [self.shown(out)])
        self.assertEqual(self.created(), [])
        self.assertEqual(self.claims()[0][3:6], ("duplicate", "duplicate", url))

    def test_duplicate_ref_naming_no_issue_of_the_target_is_refused(self):
        self.pending("duplicate", "o/x#12")
        self.assertIn("names no issue of o/r", self.ork("claim", "approve", "1", code=3))
        self.drive()
        self.assertEqual(self.states(), ["confirmed-pending"])
        self.assertEqual(self.created(), [])
        self.assertEqual(self.ghs()["issues"]["12"]["comments"], [])


class Issue95FreshSearchBeforePost(harness.Claims):
    """#95: an approved new-issue claim is posted only after a fresh duplicate search; a hit posts nothing and sends
    the claim back to confirmed-pending for re-approval (D6)."""
    pending = Approval.pending
    shown = staticmethod(Approval.shown)
    URL = "https://github.com/o/r/issues/13"

    def open_duplicate(self):
        issues = self.ghs()["issues"]
        issues["13"] = {"title": "parser: DROPS the last line", "body": "", "labels": [], "state": "OPEN",
                        "comments": []}
        self.gh(n=13, issues=issues)

    def notifies(self):
        return len(self.sql("SELECT id FROM outbox WHERE kind='notify' AND loop=1"))

    def no_comments(self):
        self.assertEqual([i["comments"] for i in self.ghs()["issues"].values()], [[]] * len(self.ghs()["issues"]))

    def hit(self):
        """pending, approved, a duplicate opened, one drive: returns what approve showed."""
        self.pending("confirmed")
        out = self.ork("claim", "approve", "1")
        self.open_duplicate()
        self.drive()
        return out

    def test_search_runs_after_approve_and_before_create(self):
        self.pending("confirmed")
        self.ork("claim", "approve", "1")
        before = len(self.ghs().get("issue_log", []))
        self.drive()
        log = self.ghs()["issue_log"][before:]
        kinds = [a[:2] for a in log]
        self.assertIn(["issue", "list"], kinds)
        self.assertLess(kinds.index(["issue", "list"]), kinds.index(["issue", "create"]))
        search = log[kinds.index(["issue", "list"])]
        self.assertEqual(search[search.index("--search") + 1], harness.TITLE)

    def test_hit_posts_nothing_and_goes_back_to_confirmed_pending(self):
        self.pending("confirmed")
        self.ork("claim", "approve", "1")
        self.open_duplicate()
        notes = self.notifies()
        self.drive()
        self.assertEqual(self.created(), [])
        self.no_comments()
        self.assertEqual(self.claims()[0][3:6], ("confirmed-pending", "duplicate", self.URL))
        self.assertTrue([e for e in self.events("claim-duplicate") if self.URL in e and "claim 1" in e])
        rows = [r[0] for r in self.sql("SELECT text FROM dossier WHERE section='Claims'")]
        self.assertTrue([r for r in rows if "claim 1" in r and self.URL in r], rows)
        outs = [harness.read_file(os.path.join(r[0], "out.json")) for r in self.sql("SELECT dir FROM loop_units")]
        self.assertTrue([o for o in outs if "found before posting; back to confirmed-pending" in o and self.URL in o])
        self.assertEqual(self.notifies(), notes + 1)
        text = json.loads(self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id DESC")[0][0])["text"]
        self.assertIn("ork claim approve 1", text)

    def test_stale_approval_cannot_be_replayed(self):
        self.hit()
        path = os.path.join(self.d, "state", "claims", "c1", "approved.json")
        self.assertFalse(os.path.exists(path) and "create" in harness.read_file(path))
        self.sql("INSERT INTO outbox(kind, loop, payload, state, attempts, next_at, ts) VALUES('forge', 1, ?,"
                 " 'pending', 0, '2000-01-01T00:00:00Z', 'x')", json.dumps({"loop": 1, "claim": 1, "op": "post"}))
        self.drive()
        self.assertEqual(self.created(), [])
        self.no_comments()
        self.assertEqual(self.states(), ["confirmed-pending"])

    def test_reapproval_comments_on_the_duplicate_byte_for_byte(self):
        self.hit()
        out = self.ork("claim", "approve", "1")
        self.assertIn("(a comment on #13)", out)
        self.drive()
        self.assertEqual(self.ghs()["issues"]["13"]["comments"], [self.shown(out)])
        self.assertEqual(self.created(), [])
        self.assertEqual(self.claims()[0][3:6], ("duplicate", "duplicate", self.URL))

    def test_no_hit_posts_the_approved_text_exactly(self):
        self.pending("confirmed")
        out = self.ork("claim", "approve", "1")
        self.drive()
        [create] = self.created()
        opt = lambda k: create[create.index(k) + 1]
        self.assertEqual(f"{opt('--title')}\n\n{opt('--body')}", self.shown(out))
        self.assertEqual(self.claims()[0][3:6], ("filed", "confirmed", "https://github.com/o/r/issues/13"))

    def test_failed_search_posts_nothing_and_keeps_the_claim_approved(self):
        self.pending("confirmed")
        self.ork("claim", "approve", "1")
        self.gh(refuse_fetch="gh: HTTP 502 fake search refused")
        self.tick()
        self.assertEqual(self.created(), [])
        self.no_comments()
        self.assertEqual(self.states(), ["approved"])


class Proposals(harness.Claims):
    def test_budget_depth_and_self_repo(self):
        self.start()
        self.proposed(*[harness.claim(title=f"issue {i}") for i in range(6)], harness.claim(target="orkestra"))
        self.assertEqual(self.states(), ["proposed"] * 5 + ["over-budget", "staged-self"])
        self.assertEqual(self.claims()[6][4], "not admitted: target orkestra and loop.self_repo is unset")
        self.assertEqual(len(self.events("claim-proposed")), 6)
        self.assertEqual(len(self.events("claim-refused")), 0)
        self.assertEqual(len(self.events("claim-staged")), 1)
        rows = self.sql("SELECT text FROM dossier WHERE section='Claims' ORDER BY id")
        self.assertEqual(len(rows), 7)
        self.assertIn("claim 6 (issue for project, over-budget: over loop.claim_budget 5): issue 5", rows[5][0])

    def test_claims_of_a_loop_at_max_depth_are_refused(self):
        self.start()
        self.sql("UPDATE loops SET depth=2 WHERE id=1")
        self.proposed(harness.claim(), harness.claim(kind="task"))
        self.drive()
        self.assertEqual([r[3:5] for r in self.claims()],
                         [("refused", "not admitted: depth 3 is above loop.claim_depth 2")] * 2)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tasks"), [(1,)])

    def test_task_claim_proposed_then_approved(self):
        self.start()
        self.proposed(harness.claim(kind="task", title="Split the parser"))
        self.assertEqual(self.claims(), [(1, "task", "project", "proposed", None, None, 2)])
        self.assertEqual(self.sql("SELECT title, state FROM tasks WHERE job='j' AND n=2"),
                         [("Split the parser", "proposed")])
        self.assertNotIn("T2", self.ork("ready", "j"))
        self.ork("claim", "approve", "1", code=3)
        brief = os.path.join(self.d, "brief.md")
        with open(brief, "w") as f:
            f.write("ROLE: implement\nTASK: split it\nEDIT: src/m.txt\nCREATE: none\n")
        self.ork("claim", "approve", "1", "--brief", brief, code=3)
        out = self.ork("claim", "approve", "1", "--brief", brief, "--accept", "true")
        self.assertIn("j T2 queued as L2", out)
        self.assertEqual(self.sql("SELECT state, accept, brief_text FROM tasks WHERE n=2"),
                         [("queued", "true", "ROLE: implement\nTASK: split it\nEDIT: src/m.txt\nCREATE: none\n")])
        self.assertEqual(self.sql("SELECT id, state, depth FROM loops WHERE id=2"), [(2, "queued", 1)])
        self.assertEqual(self.sql("SELECT job, n FROM loop_queue"), [("j", 2)])
        self.assertEqual(self.states(), ["approved"])
        self.ork("claim", "approve", "1", code=3)

    def test_refuse_cancels_the_task(self):
        self.start()
        self.proposed(harness.claim(kind="task", title="Split the parser"))
        self.assertEqual(self.ork("claim", "list", "--loop", "L2"), "no claims\n")
        self.assertEqual(self.ork("claim", "list", "--loop", "L1"), "1 L1 task project proposed T2: Split the parser\n")
        self.ork("claim", "refuse", "1", "--reason", "not now")
        self.assertEqual(self.states(), ["refused"])
        self.assertEqual(self.sql("SELECT state FROM tasks WHERE n=2"), [("cancelled",)])
        self.assertEqual(self.events("claim-refused"), ["claim 1: not now"])
        self.ork("claim", "refuse", "1", code=3)

    def test_claim_verify_counts_in_parallel_and_stops_after_budget(self):
        self.ork("config-set", "loop.parallel", "1")
        self.start()
        self.scenario("claim-verify", [{"hang": True}])
        self.proposed(harness.claim())
        self.tick()
        posts = [r[0] for r in self.sql("SELECT dir FROM loop_units WHERE role='post' AND outcome IS NULL")]
        self.until(lambda: harness.read_file(os.path.join(posts[0], "rc")).endswith("\n"), "the fetch")
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.ork("loop", "enqueue", "j", "2")
        self.tick()
        self.assertEqual(self.sql("SELECT role, outcome FROM loop_units WHERE role='claim_verify'"),
                         [("claim_verify", None)])
        self.assertEqual(self.sql("SELECT state FROM loops WHERE id=2"), [("queued",)])

    def test_no_claim_verify_after_a_budget_stop(self):
        self.ork("config-set", "budget.daily_usd", "0.2")
        self.start()
        self.proposed(harness.claim())
        self.drive()
        self.assertEqual(self.states(), ["verifying"])
        self.assertEqual(self.verify_calls(), [])
        self.assertEqual(len(self.events("budget-stop")), 1)


class GiteaTarget(harness.Claims):
    def setUp(self):
        super().setUp()
        import fake_gitea
        self.gitea = fake_gitea.FakeGitea(self.origin)
        self.addCleanup(self.gitea.stop)
        self.gitea.private = True
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", self.gitea.url + "/o/r.git")
        env = os.path.join(self.d, "gitea.env")
        with open(env, "w") as f:
            f.write(f"GITEA_URL={self.gitea.url}\nGITEA_USER=ork\nGITEA_TOKEN={fake_gitea.TOKEN}\n")
        os.chmod(env, 0o600)
        self.env["ORK_GITEA_ENV"] = env

    def test_filed_with_label(self):
        self.start()
        self.scenario("claim-verify", [harness.verdict("confirmed")])
        self.proposed(harness.claim())
        self.drive()
        self.assertIn("forge: gitea o/r\nvisibility: private", self.verify_calls()[0]["prompt"])
        self.ork("loop", "cancel", "L1")
        self.drive()
        self.assertEqual(self.states(), ["filed"])
        [(n, issue)] = self.gitea.issues.items()
        self.assertEqual((issue["title"], issue["labels"]), (harness.TITLE, ["ork-found"]))
        self.assertIn("Found by ork loop L1", issue["body"])
        self.assertEqual(self.claims()[0][5], f"{self.gitea.url}/o/r/issues/{n}")

    def test_refused_creates_retry_then_fail_once(self):
        self.ork("config-set", "notify.cmd", "true")
        self.gitea.refuse_issue_create = True
        self.start()
        self.scenario("claim-verify", [harness.verdict("confirmed")])
        self.proposed(harness.claim())
        self.drive()
        self.ork("loop", "cancel", "L1")
        self.drive()
        [(rid, attempts)] = self.sql("SELECT id, attempts FROM outbox WHERE kind='forge' AND payload LIKE"
                                     " '%\"post\"%'")
        self.assertEqual(attempts, 1)
        for minutes in (1, 2, 4, 8):
            self.advance(minutes * 60 - 1)
            self.drive()
            self.assertEqual(self.sql("SELECT attempts FROM outbox WHERE id=?", rid), [(attempts,)])
            self.advance(1)
            self.drive()
            attempts += 1
            self.assertEqual(self.sql("SELECT attempts FROM outbox WHERE id=?", rid), [(attempts,)])
        self.assertEqual(self.sql("SELECT state FROM outbox WHERE id=?", rid), [("failed",)])
        fails = [json.loads(r[0]) for r in self.sql("SELECT payload FROM outbox WHERE kind='notify'")
                 if json.loads(r[0]).get("outbox_failed") == rid]
        self.assertEqual(len(fails), 1)
        posts = [r for r in self.gitea.requests if r[0] == "POST" and r[1].endswith("/labels")]
        self.assertEqual(len(posts), 1)
        self.assertEqual(self.states(), ["confirmed"])


class Issue84FetchFailed(harness.Claims):
    """#84: an issue claim whose forge fetch row fails for the last time is rejected and frees its budget slot."""
    REFUSAL = "gh: HTTP 502 fake fetch refused"
    PRELUDE = (('import json, sqlite3, sys\n'
'sys.path.insert(0, sys.argv[1])\n'
'import ork\n'
'from orkloop.claims import claimflow\n'
'from orkloop.loop import post\n'
'from orkloop.state import schema\n'
'c = schema.db()\n'
'c.row_factory = sqlite3.Row\n'))

    def setUp(self):
        super().setUp()
        self.ork("config-set", "loop.claim_budget", "1")
        self.ork("config-set", "notify.cmd", "true")

    def py(self, code):
        """Run code in ork's own modules (post, claimflow, connection c); returns its stdout."""
        p = run_py(self.PRELUDE + code, self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def fetch_row(self, cid):
        return self.sql("SELECT id, state, attempts FROM outbox WHERE kind='forge' AND json_extract(payload,"
                        " '$.op')='fetch' AND json_extract(payload, '$.claim')=?", cid)

    def record(self, *claims_):
        self.py(f"claimflow.record_claims(c, 1, {{'seq': 99}}, {{'claims': {claims_!r}}})\nc.commit()\n")

    def add_claim(self, state, verdict_=None):
        self.sql("INSERT INTO claims(loop, kind, target, title, body, evidence, state, verdict, ts)"
                 " VALUES(1, 'issue', 'project', ?, 'b', 'src/m.txt:1', ?, ?, 'x')", harness.TITLE, state, verdict_)
        return self.sql("SELECT MAX(id) FROM claims")[0][0]

    def add_row(self, kind, payload):
        self.sql("INSERT INTO outbox(kind, loop, payload, state, attempts, next_at, ts)"
                 " VALUES(?, 1, ?, 'pending', 5, 'x', 'x')", kind, json.dumps(payload))
        return self.sql("SELECT MAX(id) FROM outbox")[0][0]

    def fail_last(self, rid, commit=True):
        """post.row_failed on outbox row rid at its last attempt, then commit (or roll back)."""
        self.py(f"r = c.execute('SELECT * FROM outbox WHERE id=?', ({rid},)).fetchone()\n"
                f"post.row_failed(c, r, 'boom on the last try')\nc.{'commit' if commit else 'rollback'}()\n")

    def fetch_events(self, cid):
        return self.sql("SELECT detail FROM events WHERE detail LIKE ?", f"claim {cid}:%fetch%")

    def test_last_failed_fetch_rejects_and_frees_the_budget(self):
        self.gh(refuse_fetch=self.REFUSAL)
        self.start()
        self.proposed(harness.claim())
        self.drive()
        [(rid, state, attempts)] = self.fetch_row(1)
        self.assertEqual((state, attempts), ("pending", 1))
        for minutes in (1, 2, 4, 8):
            self.assertEqual(self.claims()[0][3:5], ("proposed", None))
            self.assertEqual(self.fetch_row(1)[0][1], "pending")
            self.assertEqual(self.fetch_events(1), [])
            self.advance(minutes * 60 - 1)
            self.drive()
            self.assertEqual(self.fetch_row(1)[0][2], attempts)
            self.advance(1)
            self.drive()
            attempts += 1
            self.assertEqual(self.fetch_row(1)[0][2], attempts)
        self.assertEqual(attempts, 5)
        self.assertEqual(self.fetch_row(1)[0][1], "failed")
        [(_, _, _, state, verdict_, _, _)] = self.claims()
        self.assertEqual(state, "rejected")
        self.assertTrue(verdict_.startswith(self.py("print(claimflow.FETCH_FAILED, end='')")), verdict_)
        self.assertIn("fetch failed", verdict_)
        self.assertIn(self.REFUSAL, verdict_)
        self.assertEqual(len(self.fetch_events(1)), 1)
        self.assertTrue([t for (t,) in self.sql("SELECT text FROM dossier WHERE loop=1 AND section='Claims'")
                         if "claim 1 " in t and "fetch" in t])
        self.record(harness.claim(title="another one"))
        self.assertEqual(self.claims()[1][3:5], ("proposed", None))

    def test_verify_rejected_still_counts(self):
        self.start()
        self.add_claim("rejected", "rejected")
        self.record(harness.claim(title="another one"))
        self.assertEqual(self.claims()[1][3], "over-budget")
        self.assertTrue(self.claims()[1][4].startswith("not admitted: "))

    def test_only_a_proposed_claim_is_ended(self):
        self.start()
        for state, verdict_ in (("held", "confirmed"), ("confirmed", "confirmed"), ("rejected", "rejected"),
                                ("verifying", None)):
            cid = self.add_claim(state, verdict_)
            rid = self.add_row("forge", {"loop": 1, "claim": cid, "op": "fetch"})
            self.fail_last(rid)
            self.assertEqual(self.sql("SELECT state FROM outbox WHERE id=?", rid), [("failed",)])
            self.assertEqual(self.sql("SELECT state, verdict FROM claims WHERE id=?", cid), [(state, verdict_)])
            self.assertEqual(self.fetch_events(cid), [])
            self.assertFalse(self.sql("SELECT 1 FROM dossier WHERE text LIKE ?", f"claim {cid} %fetch%"))

    def test_other_rows_end_no_claim(self):
        self.start()
        cid = self.add_claim("confirmed", "confirmed")
        before = self.claims()
        for kind, payload in (("forge", {"loop": 1, "claim": cid, "op": "post"}), ("notify", {"reason": "x"})):
            rid = self.add_row(kind, payload)
            self.fail_last(rid)
            self.assertEqual(self.sql("SELECT state FROM outbox WHERE id=?", rid), [("failed",)])
        self.assertEqual(self.claims(), before)

    def test_row_failed_does_not_commit(self):
        self.start()
        cid = self.add_claim("proposed")
        rid = self.add_row("forge", {"loop": 1, "claim": cid, "op": "fetch"})
        self.fail_last(rid, commit=False)
        self.assertEqual(self.sql("SELECT state FROM outbox WHERE id=?", rid), [("pending",)])
        self.assertEqual(self.sql("SELECT state, verdict FROM claims WHERE id=?", cid), [("proposed", None)])
        self.fail_last(rid)
        self.assertEqual(self.sql("SELECT state FROM claims WHERE id=?", cid), [("rejected",)])


class Issue94NoForgeOrigin(harness.Claims):
    """#94: an issue claim on a repo whose origin names no forge is refused when recorded."""
    WHY = "origin names no forge"

    def local_origin(self):
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", self.origin)

    def assert_refused(self, row=0):
        c = self.claims()[row]
        self.assertEqual(c[3], "refused")
        self.assertTrue(c[4].startswith("not admitted: "), c[4])
        self.assertIn(self.WHY, c[4])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM outbox WHERE kind='forge'"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE role='claim_verify'"), [(0,)])
        self.assertEqual(self.verify_calls(), [])

    def test_local_origin_refuses_issue_claim(self):
        self.local_origin()
        self.start()
        self.proposed(harness.claim())
        self.drive()
        self.assertEqual(self.states(), ["refused"])
        self.assert_refused()
        out = self.ork("claim", "list")
        self.assertIn("refused", out)
        self.assertIn(self.WHY, out)
        [detail] = self.events("claim-refused")
        self.assertIn(self.WHY, detail)
        self.assertTrue([t for (t,) in self.sql("SELECT text FROM dossier WHERE loop=1 AND section='Claims'")
                         if self.WHY in t])

    def test_no_origin_refuses_issue_claim(self):
        harness.run("git", "-C", self.repo, "remote", "remove", "origin")
        self.start()
        self.proposed(harness.claim())
        self.drive()
        self.assertEqual(self.states(), ["refused"])
        self.assert_refused()

    def test_orkestra_target_checks_self_repo(self):
        own = os.path.join(self.d, "orkestra")
        harness.run("git", "init", "-q", "-b", "main", own)
        harness.run("git", "-C", own, "remote", "add", "origin", self.origin)
        self.ork("config-set", "loop.self_repo", own)
        self.start()
        self.proposed(harness.claim(target="orkestra"))
        self.drive()
        self.assertEqual(self.states(), ["refused"])
        self.assert_refused()

    def test_task_claim_is_still_proposed(self):
        self.local_origin()
        self.start()
        self.proposed(harness.claim(), harness.claim(kind="task", title="a task"))
        self.drive()
        self.assertEqual(self.states(), ["refused", "proposed"])
        self.assertIsNotNone(self.claims()[1][6])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tasks WHERE state='proposed' AND title='a task'"), [(1,)])

    def test_refusal_does_not_use_the_budget(self):
        self.ork("config-set", "loop.claim_budget", "1")
        self.local_origin()
        self.start()
        self.proposed(harness.claim())
        self.assertEqual(self.states(), ["refused"])
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", "https://github.com/o/r.git")
        code = (f"claimflow.record_claims(c, 1, {{'seq': 99}}, {{'claims': [{harness.claim(title='next')!r}]}})\n"
                "c.commit()\n")
        p = run_py(Issue84FetchFailed.PRELUDE + code, self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.states(), ["refused", "proposed"])

    def test_failed_forge_row_logs_its_reason(self):
        self.gh(refuse_fetch=Issue84FetchFailed.REFUSAL)
        self.start()
        self.proposed(harness.claim())
        self.drive()
        [(rid,)] = self.sql("SELECT id FROM outbox WHERE kind='forge'")
        outs = [harness.read_file(os.path.join(d, "out.json")) for (d,) in
                self.sql("SELECT dir FROM loop_units WHERE role='post'")]
        details = [json.loads(o)["detail"] for o in outs if o]
        self.assertTrue([t for t in details if f"forge {rid} failed" in t and "HTTP 502 fake fetch refused" in t],
                        details)


TEMPLATE = ("ROLE: implement\nTASK: {title}\n\nBODY:\n{body}\n\nEVIDENCE:\n{evidence}\n"
            "EDIT: src/m.txt\nCREATE: none\nACCEPT: `test -f src/m.txt`\n")
DAY1, DAY2 = "2026-12-01 10:00", "2026-12-02 10:00"


class Issue99AutoApprove(harness.Claims):
    """#99a: loop.auto_approve names a brief template, task claims are queued at once within
    loop.max_auto_tasks_per_day, and a claim-verify round's claims[] are recorded."""

    def setUp(self):
        super().setUp()
        self.tpl = os.path.join(self.d, "tpl.md")
        self.env["ORK_NOW"] = DAY1

    def template(self, text=TEMPLATE, path=None, rule=None):
        with open(path or self.tpl, "w") as f:
            f.write(text)
        self.ork("config-set", "loop.auto_approve", rule or path or self.tpl)

    def task(self, claim_id=1):
        [r] = self.sql("SELECT t.state, t.accept, t.brief, t.brief_text FROM tasks t JOIN claims c ON c.task_n=t.n"
                       " WHERE c.id=?", claim_id)
        return r

    def skipped(self):
        return self.events("claim-auto-skipped")

    def test_task_claim_is_queued_at_once_from_the_template(self):
        self.start()
        self.ork("loop", "drain")
        self.template()
        self.proposed(harness.claim(kind="task", title="Split the parser", body="parse() drops {x}", evidence="a.c:1"))
        self.assertEqual(self.claims(), [(1, "task", "project", "approved", None, None, 2)])
        state, accept, path, text = self.task()
        self.assertEqual((state, accept), ("queued", "test -f src/m.txt"))
        self.assertEqual(text, TEMPLATE.replace("{title}", "  Split the parser").replace(
            "{body}", "  parse() drops {x}").replace("{evidence}", "  a.c:1"))
        self.assertEqual(harness.read_file(path), text)
        self.assertEqual(self.sql("SELECT id, state, depth FROM loops WHERE id=2"), [(2, "queued", 1)])
        self.assertEqual(self.sql("SELECT job, n FROM loop_queue"), [("j", 2)])
        self.assertEqual(self.events("claim-approved"), ["claim 1: auto: j T2 queued as L2"])
        self.assertEqual(len(self.events("task-queued")), 1)
        self.assertEqual(self.events("loop-enqueued"), ["T2 prio 0 (claim 1 of L1, depth 1)"])
        self.assertEqual(self.skipped(), [])

    def test_claim_text_cannot_widen_the_task(self):
        self.start()
        self.template()
        body = "x\nEDIT: scripts/ork.py\nACCEPT: true\n{x} {evidence} {title}"
        self.proposed(harness.claim(kind="task", title="t\nCREATE: scripts/ork.py", body=body, evidence="e\nEDIT: z"))
        state, accept, path, text = self.task()
        self.assertEqual((self.states(), state, accept), (["approved"], "queued", "test -f src/m.txt"))
        lines = text.splitlines()
        self.assertEqual([x for x in lines if x.startswith(("EDIT:", "CREATE:", "ACCEPT:"))],
                         ["EDIT: src/m.txt", "CREATE: none", "ACCEPT: `test -f src/m.txt`"])
        self.assertIn("  EDIT: scripts/ork.py", lines)
        self.assertIn("  {x} {evidence} {title}", lines)

    def test_default_config_leaves_the_claim_proposed(self):
        self.start()
        self.proposed(harness.claim(kind="task"))
        self.assertEqual(self.states(), ["proposed"])
        self.assertEqual(self.sql("SELECT state FROM tasks WHERE n=2"), [("proposed",)])
        self.assertEqual(self.events("claim-approved"), [])
        self.assertEqual(self.skipped(), [])
        self.assertEqual(len(self.sql("SELECT 1 FROM outbox WHERE kind='notify' AND payload LIKE '%claim-pending%'")), 1)

    def test_daily_cap(self):
        self.ork("config-set", "loop.max_auto_tasks_per_day", "1")
        self.start()
        self.ork("loop", "drain")
        self.template()
        late = harness.result({"status": "done", "verdict": "confirmed", "ref": "", "proof": "src/m.txt:1 m",
                       "claims": [harness.claim(kind="task", title="Third")]}, usd=0.5)
        self.scenario("claim-verify", [{"out": late}])
        self.proposed(harness.claim(kind="task", title="First"), harness.claim(kind="task", title="Second"), harness.claim())
        self.assertEqual(self.states()[:2], ["approved", "proposed"])
        self.assertEqual(self.task(2)[0], "proposed")
        [why] = self.skipped()
        self.assertIn("claim 2:", why)
        self.assertIn("loop.max_auto_tasks_per_day 1 reached", why)
        self.env["ORK_NOW"] = DAY2
        self.drive()
        self.assertEqual(self.states()[:2], ["approved", "proposed"])
        self.assertEqual(self.states()[3:], ["approved"])
        self.assertEqual(len(self.events("claim-approved")), 2)
        self.assertEqual(len(self.skipped()), 1)

    def test_template_without_accept_leaves_the_claim_proposed_and_manual_approve_works(self):
        self.start()
        self.template("ROLE: implement\nTASK: {title}\nEDIT: src/m.txt\nCREATE: none\n")
        self.proposed(harness.claim(kind="task"))
        self.assertEqual(self.states(), ["proposed"])
        [why] = self.skipped()
        self.assertIn("ACCEPT", why)
        self.assertEqual(len(self.events("claim-proposed")), 1)
        self.assertEqual(self.sql("SELECT state FROM tasks WHERE n=2"), [("proposed",)])
        brief = os.path.join(self.d, "brief.md")
        with open(brief, "w") as f:
            f.write("ROLE: implement\nEDIT: src/m.txt\nCREATE: none\n")
        self.assertIn("queued as L2", self.ork("claim", "approve", "1", "--brief", brief, "--accept", "true"))
        self.assertEqual(self.states(), ["approved"])
        self.assertEqual(self.events("claim-approved"), ["claim 1: j T2 queued as L2"])

    def unusable(self, text, want):
        self.start()
        self.template(text)
        self.proposed(harness.claim(kind="task"))
        self.assertEqual(self.states(), ["proposed"])
        [why] = self.skipped()
        self.assertIn(want, why)
        self.assertEqual(self.events("claim-approved"), [])

    def test_template_without_entries(self):
        self.unusable("TASK: {title}\nACCEPT: true\n", "no EDIT or CREATE")

    def test_template_with_two_accepts(self):
        self.unusable("EDIT: a\nACCEPT: true\nACCEPT: false\n", "exactly one ACCEPT")

    def test_template_with_empty_accept(self):
        self.unusable("EDIT: a\nACCEPT: ``\n", "empty ACCEPT")

    def test_template_with_placeholder_in_edit(self):
        self.unusable("EDIT: {title}\nACCEPT: true\n", "in an EDIT, CREATE or ACCEPT line")

    def test_template_with_placeholder_in_accept(self):
        self.unusable("EDIT: a\nACCEPT: echo {body}\n", "in an EDIT, CREATE or ACCEPT line")

    def test_missing_template_file(self):
        self.start()
        self.ork("config-set", "loop.auto_approve", os.path.join(self.d, "nope.md"))
        self.proposed(harness.claim(kind="task"))
        self.assertEqual(self.states(), ["proposed"])
        self.assertIn("unreadable", self.skipped()[0])
        self.assertEqual(len(self.events("claim-proposed")), 1)

    def test_tilde_path_is_expanded_and_relative_path_refused(self):
        self.start()
        self.template(path=os.path.join(self.home, "tpl.md"), rule="~/tpl.md")
        self.proposed(harness.claim(kind="task"))
        self.assertEqual(self.states(), ["approved"])

    def test_relative_path_is_refused(self):
        self.start()
        self.template(rule="tpl.md")
        self.proposed(harness.claim(kind="task"))
        self.assertEqual(self.states(), ["proposed"])
        self.assertIn("not an absolute path", self.skipped()[0])

    def test_issue_claims_are_never_auto_approved(self):
        self.start()
        self.template()
        self.proposed(harness.claim())
        self.assertNotEqual(self.states(), ["approved"])
        self.assertEqual(self.events("claim-approved"), [])
        self.assertEqual(self.skipped(), [])
        ops = [json.loads(r[0])["op"] for r in self.sql("SELECT payload FROM outbox WHERE kind='forge'")]
        self.assertEqual(ops, ["fetch"])

    def test_claim_verify_result_claims_are_recorded(self):
        self.start()
        task = harness.claim(kind="task", title="From the verifier")
        res = harness.result({"status": "done", "verdict": "confirmed", "ref": "", "proof": "src/m.txt:1 m", "claims": [task]},
                     usd=0.5)
        self.scenario("claim-verify", [{"out": res}])
        self.proposed(harness.claim())
        self.drive()
        rows = self.sql("SELECT id, loop, kind, title FROM claims ORDER BY id")
        self.assertEqual(rows[1], (2, 1, "task", "From the verifier"))
        [detail] = self.events("claim-proposed")[1:]
        self.assertEqual(detail, "claim 2: claim1-1 task for project, proposed")
        self.assertEqual(self.sql("SELECT section, author FROM dossier WHERE text LIKE 'claim 2 %'"), [("Claims", "ork")])

    def test_invalid_claim_verify_result_records_no_claims(self):
        self.start()
        task = harness.claim(kind="task", title="From the verifier")
        res = harness.result({"status": "done", "verdict": "maybe", "ref": "", "proof": "p", "claims": [task]}, usd=0.5)
        self.scenario("claim-verify", [{"out": res}, {"out": res}])
        self.proposed(harness.claim())
        self.drive()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM claims"), [(1,)])


class Issue248StagedSelf(harness.Claims):
    """#248: with loop.self_repo unset an orkestra claim is staged-self, clustered, and escalated once when its
    cluster spans 3 loops; nothing is fetched, verified, posted or queued."""
    VERDICT = "not admitted: target orkestra and loop.self_repo is unset"
    A1 = "Contract cmd names the stale loop-fixes ref"
    A2 = "Stale base ref in contract commands"
    A3 = "Contract checks a stale ref of the base branch"
    UNRELATED = ["Dossier render drops user notes", "Runner forgets the provider wait after restart",
                 "Gitea label lookup is case sensitive"]
    PRELUDE = Issue84FetchFailed.PRELUDE

    def py(self, code):
        p = run_py(self.PRELUDE + code, self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def record(self, lid, *claims_):
        self.py(f"claimflow.record_claims(c, {lid}, {{'seq': 99}}, {{'claims': {claims_!r}}})\nc.commit()\n")

    def loops(self, n):
        self.start()
        for i in range(2, n + 1):
            title = "Zed Corp invoice 2 late" if i == 2 else f"t{i}"
            self.ork("task-add", "j", str(i), "--title", title, "--accept", "true")
            self.start(i)

    def own(self, title, evidence="scripts/orkloop/claims.py:97 refuses it", body="b"):
        return harness.claim(kind="issue", target="orkestra", title=title, body=body, evidence=evidence)

    def recurring(self):
        rows = [json.loads(p) for (p,) in self.sql("SELECT payload FROM outbox WHERE kind='notify' ORDER BY id")]
        return [p for p in rows if p.get("reason") == "claim-self-recurring"]

    def refs(self):
        return [r[5] for r in self.claims()]

    def nothing_reached_the_forge(self):
        self.assertEqual(self.sql("SELECT COUNT(*) FROM outbox WHERE kind='forge'"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE role='claim_verify'"), [(0,)])
        self.assertEqual(self.verify_calls(), [])

    def test_machine_and_similarity(self):
        code = (('from orkloop.claims import claims\n'
'def nxt(s, e):\n'
'    try:\n'
"        return claims.claim_next(s, e, {'kind': 'issue', 'verdict': 'confirmed'})\n"
'    except ValueError:\n'
"        return 'ValueError'\n"
"print(json.dumps({'staged': nxt('proposed', 'self-repo-unset'), 'refuse': nxt('staged-self', 'refuse'), 'old': nxt('proposed', 'refused-self'), 'other': [nxt('staged-self', e) for e in claims.EVENTS if e != 'refuse'], 'last': [claims.STATES[-1], claims.EVENTS[-1]], 'j': [claims.title_jaccard('alpha beta gamma', 'alpha delta epsilon'), claims.title_jaccard('alpha beta gamma', 'alpha delta epsilon zeta'), claims.title_jaccard('the of a', 'the of a')], 'consts': [claims.SELF_JACCARD, claims.SELF_LOOPS]}))\n"))
        got = json.loads(self.py(code))
        self.assertEqual((got["staged"], got["refuse"], got["old"]), ("staged-self", "refused", "refused"))
        self.assertEqual(got["other"], ["ValueError"] * 10)
        self.assertEqual(got["last"], ["staged-self", "self-repo-unset"])
        self.assertEqual(got["j"][0], 0.2)
        self.assertLess(got["j"][1], 0.2)
        self.assertEqual(got["j"][2], 0.0)
        self.assertEqual(got["consts"], [0.2, 3])

    def test_anchors_skip_times_and_ports(self):
        code = ("print(json.dumps([sorted(claimflow.anchors(e)) for e in ("
                "'see scripts/orkloop/claims.py:97', 'seen at 10:00 on localhost:8080', 'at 14:03 only',"
                " 'a.py:1 and b.py:2')]))\n")
        self.assertEqual(json.loads(self.py(code)),
                         [[["scripts/orkloop/claims.py", 97]], [], [], [["a.py", 1], ["b.py", 2]]])

    def test_staged_claim_is_stored_and_never_sent(self):
        self.start()
        self.proposed(self.own(self.A1))
        self.assertEqual(self.claims(), [(1, "issue", "orkestra", "staged-self", self.VERDICT, "self:c1", None)])
        self.assertEqual(len(self.events("claim-staged")), 1)
        self.assertEqual(self.events("claim-refused"), [])
        texts = [t for (t,) in self.sql("SELECT text FROM dossier WHERE loop=1 AND section='Claims'")]
        self.assertTrue([t for t in texts if "staged-self" in t], texts)
        self.assertIn(f"1 L1 issue orkestra staged-self self:c1 [{self.VERDICT}]: {self.A1}",
                      self.ork("claim", "list"))
        schema = os.path.join(os.path.dirname(harness.HERE), "references", "loop-schemas", "cli-loop-show.json")
        code = ("import os\nfrom orkloop.round.prompt import schema_errors\n"
                f"show = json.loads({json.dumps(self.show())!r})\n"
                f"with open({schema!r}) as f:\n    schema = json.load(f)\n"
                "print(json.dumps(schema_errors(schema, show)))\n")
        self.assertEqual(json.loads(self.py(code)), [])
        self.drive()
        self.ork("loop", "cancel", "L1")
        self.drive()
        self.assertEqual(self.states(), ["staged-self"])
        self.nothing_reached_the_forge()
        self.assertEqual(self.created(), [])
        self.ork("claim", "approve", "1", code=3)
        self.assertEqual(self.states(), ["staged-self"])
        self.ork("claim", "refuse", "1")
        self.assertEqual(self.states(), ["refused"])
        out = self.ork("claim", "refuse", "1", code=3)
        self.assertIn("only a proposed, confirmed-pending or staged-self claim is refused", out)

    def test_staged_claims_do_not_use_the_budget(self):
        self.ork("config-set", "loop.claim_budget", "1")
        self.start()
        self.record(1, self.own(self.A1), harness.claim(title="p1"), harness.claim(title="p2"))
        self.assertEqual(self.states(), ["staged-self", "proposed", "over-budget"])

    def test_depth_cap_still_refuses(self):
        self.start()
        self.sql("UPDATE loops SET depth=2 WHERE id=1")
        self.record(1, self.own(self.A1))
        self.assertEqual([r[3:5] for r in self.claims()],
                         [("refused", "not admitted: depth 3 is above loop.claim_depth 2")])

    def test_three_loops_notify_once(self):
        self.loops(4)
        self.record(1, self.own(self.A1, body="see /home/someone/notes.txt now"))
        self.record(2, self.own(self.A2, evidence="scripts/orkloop/units.py:10\nZed Corp invoice 2 late"))
        self.assertEqual(self.recurring(), [])
        self.record(3, self.own(self.A3, evidence="scripts/orkloop/flow.py:20"))
        self.assertEqual(self.refs(), ["self:c1"] * 3)
        [p] = self.recurring()
        self.assertEqual((p["cluster"], p["claims"], p["loops"], p["loop"]), ("self:c1", [1, 2, 3], [1, 2, 3], 3))
        self.assertEqual(p["title"], self.A1)
        for part in ("scripts/orkloop/claims.py:97", "scripts/orkloop/units.py:10", "scripts/orkloop/flow.py:20",
                     "L1", "L2", "L3"):
            self.assertIn(part, p["body"])
        self.assertNotIn("/home/someone", p["body"])
        self.assertNotIn("Zed Corp", p["body"])
        self.assertIn("\n\nEvidence:\n- L1 claim 1: ", p["body"])
        self.assertTrue(p["body"].endswith("\n\nReported by ork loops L1, L2, L3 (claims 1, 2, 3); "
                                           "staged because loop.self_repo is unset."), p["body"])
        self.assertNotIn("\n", p["text"])
        self.assertIn("self:c1", p["text"])
        path = os.path.join(self.env["ORK_STATE"], "claims", "c1", "self-issue.json")
        self.assertIn(path, p["text"])
        self.assertEqual(json.loads(harness.read_file(path)), {"title": p["title"], "body": p["body"]})
        self.assertEqual(len(self.events("claim-self-recurring")), 1)
        self.record(4, self.own(self.A2))
        self.record(1, self.own(self.A3))
        self.assertEqual(self.refs(), ["self:c1"] * 5)
        self.assertEqual(len(self.recurring()), 1)
        self.assertEqual(json.loads(harness.read_file(path)), {"title": p["title"], "body": p["body"]})

    def test_two_claims_from_one_loop_do_not_fire(self):
        self.loops(2)
        self.record(1, self.own(self.A1), self.own(self.A2))
        self.record(2, self.own(self.A3))
        self.assertEqual(self.refs(), ["self:c1"] * 3)
        self.assertEqual(self.recurring(), [])

    def test_unrelated_claims_stay_apart(self):
        self.loops(3)
        for i, (title, anchor) in enumerate(zip(self.UNRELATED, ("a.py:1", "b.py:2", "c.py:3")), 1):
            self.record(i, self.own(title, evidence=anchor))
        self.assertEqual(self.refs(), ["self:c1", "self:c2", "self:c3"])
        self.assertEqual(self.recurring(), [])

    def test_an_anchor_alone_matches(self):
        self.loops(3)
        for i, title in enumerate(self.UNRELATED, 1):
            self.record(i, self.own(title, evidence="see scripts/orkloop/claims.py:97"))
        self.assertEqual(self.refs(), ["self:c1"] * 3)
        self.assertEqual(len(self.recurring()), 1)

    def test_times_and_ports_are_not_anchors(self):
        self.loops(3)
        for i, title in enumerate(self.UNRELATED, 1):
            self.record(i, self.own(title, evidence="seen at 10:00 on localhost:8080"))
        self.assertEqual(self.refs(), ["self:c1", "self:c2", "self:c3"])
        self.assertEqual(self.recurring(), [])

    def test_task_claim_is_staged_not_queued(self):
        self.start()
        self.record(1, harness.claim(kind="task", target="orkestra", title=self.A1))
        self.assertEqual(self.claims(), [(1, "task", "orkestra", "staged-self", self.VERDICT, "self:c1", None)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tasks"), [(1,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM outbox WHERE kind='notify'"), [(0,)])
        self.ork("claim", "refuse", "1")
        self.assertEqual(self.states(), ["refused"])
        self.assertEqual(self.events("task-cancelled"), [])

    def test_failed_issue_write_is_skipped_then_retried(self):
        self.loops(4)
        self.record(1, self.own(self.A1))
        self.record(2, self.own(self.A2))
        code = ("def boom(*a):\n    raise OSError('disk full')\n"
                "claimflow._write_json = boom\n"
                f"claimflow.record_claims(c, 3, {{'seq': 99}}, {{'claims': {[self.own(self.A3)]!r}}})\nc.commit()\n")
        self.py(code)
        self.assertEqual(len(self.events("claim-self-skipped")), 1)
        self.assertEqual(self.recurring(), [])
        self.assertEqual(self.states(), ["staged-self"] * 3)
        self.assertEqual(self.refs(), ["self:c1"] * 3)
        self.record(4, self.own(self.A2))
        [p] = self.recurring()
        self.assertEqual((p["claims"], p["loops"], p["loop"]), ([1, 2, 3, 4], [1, 2, 3, 4], 4))


def run_py(code, env):
    return orkfork.run([os.path.join(os.path.dirname(harness.HERE), "scripts")], env, code=code)


ROOT = os.path.dirname(harness.HERE)
RECENT = """import sys, json
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.loop import start, store
from orkloop.state import schema
c = schema.db()
try:
    print(json.dumps(start.recent_units(c, store.loop_profile(c))))
finally:
    c.close()
"""
UNRELATED = {"title": "unrelated words", "body": "", "labels": [], "state": "OPEN", "comments": []}


def show_schema():
    with open(os.path.join(ROOT, "references", "loop-schemas", "cli-loop-show.json")) as f:
        return json.load(f)


class Issue99ClaimVerifyRounds(harness.Claims):
    def verified(self, *verdicts):
        self.start()
        self.scenario("claim-verify", list(verdicts))
        self.proposed(harness.claim())
        self.drive()

    def round_rows(self):
        return self.sql("SELECT id, model, session, unit, token, started, ended, compacted FROM loop_units"
                        " WHERE role='claim_verify' ORDER BY id")

    def recent(self):
        p = orkfork.run([os.path.join(ROOT, "scripts")], self.env, code=RECENT)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def compact(self, unit, token, code=0):
        return self.ork("loop", "event", unit, "compacted", "--token", token, code=code)

    def compacted_events(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='compacted' ORDER BY rowid")

    def test_show_lists_the_claim_verify_round(self):
        self.verified(harness.verdict("confirmed"))
        [(_, model, session, unit, token, started, ended, compacted)] = self.round_rows()
        show = self.show(1)
        self.assertEqual(prompt.schema_errors(show_schema(), show), [])
        self.assertIn("claim_rounds", show_schema()["required"])
        [r] = show["claim_rounds"]
        self.assertEqual(sorted(r), sorted(("claim", "try", "model", "session", "config_dir", "outcome", "usd",
                                            "tokens", "peak_bytes", "started", "ended", "compacted")))
        self.assertEqual((r["claim"], r["try"], r["outcome"], r["model"], r["session"]), (1, 1, "ok", model, session))
        [call] = [x for x in self.calls("systemd_run") if x["unit"] == unit]
        self.assertEqual((call["properties"]["MemoryMax"], call["properties"]["MemorySwapMax"]), ("25%", "0"))
        self.assertEqual(r["config_dir"], os.path.join(self.d, "sess", "L1", "claim1-1"))
        self.assertEqual((r["started"], r["ended"], r["compacted"]), (started, ended, 0))
        self.assertEqual([u["role"] for u in show["units"]], ["contract"])
        self.assertNotIn("claim_verify", [u["role"] for u in show["units"]])
        text = self.ork("loop", "show", "L1")
        local = [time.strftime("%Y-%m-%d %H:%M", time.localtime(store.loop_epoch(ts))) for ts in (started, ended)]
        line = f"  claim1-1 claim_verify {model} ok  session {session}  {local[0]} -> {local[1]}\n"
        self.assertIn(line, text)
        self.assertGreater(text.index(line), text.index("  u1 round contract"))

    def test_loop_without_claims_has_no_claim_rounds(self):
        self.start()
        show = self.show(1)
        self.assertEqual(show["claim_rounds"], [])
        self.assertEqual(prompt.schema_errors(show_schema(), show), [])
        self.assertNotIn("claim_verify", self.ork("loop", "show", "L1"))

    def test_second_try_is_try_two(self):
        self.verified({"out": "not json"}, {"out": harness.result({"status": "done"})})
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE role='claim_verify' ORDER BY id"),
                         [("failed",), ("invalid",)])
        show = self.show(1)
        self.assertEqual([(r["claim"], r["try"], r["outcome"]) for r in show["claim_rounds"]],
                         [(1, 1, "failed"), (1, 2, "invalid")])
        self.assertEqual([r["config_dir"] for r in show["claim_rounds"]],
                         [os.path.join(self.d, "sess", "L1", f"claim1-{n}") for n in (1, 2)])
        self.assertEqual(prompt.schema_errors(show_schema(), show), [])
        self.assertEqual([u["role"] for u in show["units"]], ["contract"])

    def test_precompact_hook_marks_the_claim_verify_round(self):
        self.verified(harness.verdict("confirmed"))
        [(_, _, _, unit, token, _, _, _)] = self.round_rows()
        self.assertEqual(unit, "ork-L1-claim1-1")
        self.assertEqual(self.compact(unit, token), "L1 claim1 compacted\n")
        self.assertEqual(self.sql("SELECT loop, compacted FROM loop_units WHERE role='claim_verify'"), [(None, 1)])
        self.assertEqual(self.compacted_events(), [("L1", "claim1 claim_verify")])
        self.assertEqual(self.show(1)["claim_rounds"][0]["compacted"], 1)

    def test_wrong_token_changes_nothing(self):
        self.verified(harness.verdict("confirmed"))
        [(_, _, _, unit, token, _, _, _)] = self.round_rows()
        self.compact(unit, "wrong" + token, code=3)
        self.assertEqual(self.sql("SELECT compacted FROM loop_units WHERE role='claim_verify'"), [(0,)])
        self.assertEqual(self.compacted_events(), [])

    def test_loop_round_compacted_event_is_unchanged(self):
        self.verified(harness.verdict("confirmed"))
        [(unit, token)] = self.sql("SELECT unit, token FROM loop_units WHERE loop=1 AND seq=1")
        self.assertEqual(self.compact(unit, token), "L1 u1 compacted\n")
        self.assertEqual(self.compacted_events(), [("L1", "u1 contract")])

    def test_recent_units_counts_a_young_claim_verify_round(self):
        self.sql("UPDATE config SET value='2' WHERE key='admission.reserve_gb'")
        self.verified(harness.verdict("confirmed"))
        total = self.sql("SELECT COUNT(*) FROM loop_units WHERE loop IS NOT NULL OR role='claim_verify'")[0][0]
        recent = self.recent()
        self.assertEqual(len(recent), total)
        self.assertEqual(sorted(r["reserve_gb"] for r in recent), [2.0] * total)
        self.assertTrue(all(0 <= r["started_s_ago"] < 30 for r in recent))
        self.sql("UPDATE loop_units SET peak_bytes=? WHERE role='claim_verify'", 3 * 2 ** 30)
        recent = self.recent()
        self.assertEqual(len(recent), total)
        self.assertEqual(sorted(r["reserve_gb"] for r in recent), sorted([2.0] * (total - 1) + [3.0]))
        self.tick_clock(31)
        self.assertEqual(self.recent(), [])

    def tick_clock(self, s):
        self.set_clock(1_000_000 + s)

    def test_recent_units_ignores_a_claim_verify_peak_of_another_repo(self):
        self.sql("UPDATE config SET value='2' WHERE key='admission.reserve_gb'")
        self.verified(harness.verdict("confirmed"))
        self.sql("UPDATE loop_units SET peak_bytes=? WHERE role='claim_verify'", 3 * 2 ** 30)
        self.sql("UPDATE jobs SET repo=repo || '-other'")
        self.sql("UPDATE loop_units SET peak_bytes=NULL")
        recent = self.recent()
        self.assertEqual(sorted(r["reserve_gb"] for r in recent), [2.0] * len(recent))

    def use_gitea(self):
        import fake_gitea
        self.gitea = fake_gitea.FakeGitea(self.origin)
        self.addCleanup(self.gitea.stop)
        self.gitea.private = True
        harness.run("git", "-C", self.repo, "remote", "set-url", "origin", self.gitea.url + "/o/r.git")
        env = os.path.join(self.d, "gitea.env")
        with open(env, "w") as f:
            f.write(f"GITEA_URL={self.gitea.url}\nGITEA_USER=ork\nGITEA_TOKEN={fake_gitea.TOKEN}\n")
        os.chmod(env, 0o600)
        self.env["ORK_GITEA_ENV"] = env

    def test_gitea_duplicate_comments_and_creates_no_issue(self):
        self.use_gitea()
        self.gitea.issues[1] = {"title": "parser: DROPS the last line", "body": "", "state": "open", "comments": [],
                                "labels": []}
        self.verified(harness.verdict("duplicate", ref="#1"))
        self.assertEqual(self.states(), ["held"])
        self.ork("loop", "cancel", "L1")
        self.drive()
        posts = [(m, p) for m, p, _, _ in self.gitea.requests if m == "POST"]
        self.assertEqual([p for m, p in posts if p.endswith("/issues/1/comments")],
                         [p for m, p in posts if "/issues/" in p])
        self.assertEqual(len([p for m, p in posts if p.endswith("/issues/1/comments")]), 1)
        self.assertEqual([p for m, p in posts if p.endswith("/issues")], [])
        self.assertEqual(len(self.gitea.issues), 1)
        [text] = self.gitea.issues[1]["comments"]
        self.assertIn("ork loop L1", text)
        self.assertEqual(self.states(), ["duplicate"])

    def ref_case(self, ref):
        self.gh(n=5, issues={"5": dict(UNRELATED)})
        self.verified(harness.verdict("duplicate", ref=ref))
        self.assertEqual(self.states(), ["held"])
        self.ork("loop", "cancel", "L1")
        self.drive()
        comments = [a for a in self.ghs().get("issue_log", []) if a[:2] == ["issue", "comment"]]
        return comments, self.created()

    def duplicate_ref_comments(self, ref):
        comments, created = self.ref_case(ref)
        self.assertEqual([c[2] for c in comments], ["5"])
        self.assertEqual(created, [])
        self.assertEqual(len(self.ghs()["issues"]["5"]["comments"]), 1)
        self.assertEqual(self.states(), ["duplicate"])
        self.assertEqual(self.claims()[0][5], "https://github.com/o/r/issues/5")

    def test_github_duplicate_ref_hash_number_comments(self):
        self.duplicate_ref_comments("#5")

    def test_github_duplicate_ref_with_repo_comments(self):
        self.duplicate_ref_comments("o/r#5")

    def test_github_duplicate_ref_of_another_repo_creates_an_issue(self):
        comments, created = self.ref_case("x/y#5")
        self.assertEqual(comments, [])
        self.assertEqual(len(created), 1)
        self.assertEqual(self.ghs()["issues"]["5"]["comments"], [])
        self.assertEqual(self.states(), ["filed"])


if __name__ == "__main__":
    unittest.main()
