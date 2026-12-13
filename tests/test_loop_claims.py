#!/usr/bin/env python3
"""Unit tests for scripts/orkloop/claims.py: claim state machine (design §10), admission (I1, I6),
redaction and approval (I7), duplicate matching (I3), forge payloads (I4).
Run: python3 -I tests/test_loop_claims.py -v"""
import os, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)
from orkloop import claims
from test_loop import Sim

ISSUE_RUNNING = {"kind": "issue", "loop_running": True}
PRIVATE_ENDED = {"kind": "issue", "loop_running": False, "needs_approval": False}
PUBLIC_ENDED = {"kind": "issue", "loop_running": False, "needs_approval": True}


class ClaimMachine(unittest.TestCase):
    def test_issue_confirmed_private(self):
        s = claims.claim_next("verifying", "verified-confirmed", ISSUE_RUNNING)
        self.assertEqual(s, "held")
        s = claims.claim_next(s, "loop-ended", dict(PRIVATE_ENDED, verdict="confirmed"))
        self.assertEqual(s, "confirmed")
        self.assertEqual(claims.claim_next(s, "filed", PRIVATE_ENDED), "filed")

    def test_issue_duplicate_private_stays_duplicate(self):
        s = claims.claim_next("verifying", "verified-duplicate", ISSUE_RUNNING)
        self.assertEqual(s, "held")
        s = claims.claim_next(s, "loop-ended", dict(PRIVATE_ENDED, verdict="duplicate"))
        self.assertEqual(s, "duplicate")
        self.assertEqual(claims.claim_next(s, "filed", PRIVATE_ENDED), "duplicate")

    def test_public_confirmed_and_duplicate_wait_for_approval(self):
        for verdict, end in (("confirmed", "filed"), ("duplicate", "duplicate")):
            s = claims.claim_next("verifying", f"verified-{verdict}", ISSUE_RUNNING)
            s = claims.claim_next(s, "loop-ended", dict(PUBLIC_ENDED, verdict=verdict))
            self.assertEqual(s, "confirmed-pending")
            s = claims.claim_next(s, "approve", PUBLIC_ENDED)
            self.assertEqual(s, "approved")
            self.assertEqual(claims.claim_next(s, "filed", dict(PUBLIC_ENDED, verdict=verdict)), end)

    def test_public_refused(self):
        self.assertEqual(claims.claim_next("confirmed-pending", "refuse", PUBLIC_ENDED), "refused")

    def test_verified_after_loop_end_skips_hold(self):
        self.assertEqual(claims.claim_next("proposed", "verified-confirmed", PRIVATE_ENDED), "confirmed")
        self.assertEqual(claims.claim_next("proposed", "verified-duplicate", PRIVATE_ENDED), "duplicate")
        self.assertEqual(claims.claim_next("proposed", "verified-confirmed", PUBLIC_ENDED), "confirmed-pending")

    def test_missing_ctx_fails_closed(self):
        self.assertEqual(claims.claim_next("verifying", "verified-confirmed", {}), "held")
        self.assertEqual(claims.claim_next("held", "loop-ended", {"verdict": "confirmed"}), "confirmed-pending")
        with self.assertRaises(ValueError):
            claims.claim_next("held", "loop-ended", {})

    def test_rejected(self):
        self.assertEqual(claims.claim_next("verifying", "verified-rejected", ISSUE_RUNNING), "rejected")

    def test_admission_edges(self):
        self.assertEqual(claims.claim_next("proposed", "over-budget", {}), "over-budget")
        self.assertEqual(claims.claim_next("proposed", "refused-self", {}), "refused")

    def test_task_approve(self):
        task = {"kind": "task"}
        with self.assertRaises(ValueError):
            claims.claim_next("proposed", "approve", task)
        self.assertEqual(claims.claim_next("proposed", "approve", dict(task, brief_ok=True)), "approved")
        auto = dict(task, auto=True, template="t.md", max_auto=5)
        self.assertEqual(claims.claim_next("proposed", "approve", dict(auto, auto_today=4)), "approved")
        self.assertEqual(claims.claim_next("proposed", "approve", dict(auto, auto_today=5)), "proposed")
        self.assertEqual(claims.claim_next("proposed", "approve", dict(task, auto=True, template="t.md")), "proposed")
        with self.assertRaises(ValueError):
            claims.claim_next("proposed", "approve", dict(task, auto=True, auto_today=0, max_auto=5))
        self.assertEqual(claims.claim_next("proposed", "refuse", task), "refused")
        for event in ("verified-confirmed", "verified-rejected", "verified-duplicate"):
            with self.assertRaises(ValueError):
                claims.claim_next("proposed", event, task)
        with self.assertRaises(ValueError):
            claims.claim_next("approved", "filed", task)

    def test_duplicate_found_sends_an_approved_issue_claim_back_to_pending(self):
        self.assertEqual(claims.claim_next("approved", "duplicate-found", {"kind": "issue"}), "confirmed-pending")
        with self.assertRaises(ValueError):
            claims.claim_next("approved", "duplicate-found", {"kind": "task"})
        for state in claims.STATES:
            if state != "approved":
                with self.assertRaises(ValueError) as cm:
                    claims.claim_next(state, "duplicate-found", {"kind": "issue"})
                self.assertIn(repr(state), str(cm.exception))
                self.assertIn("'duplicate-found'", str(cm.exception))

    def test_issue_cannot_be_approved_unverified(self):
        with self.assertRaises(ValueError):
            claims.claim_next("proposed", "approve", {"kind": "issue", "brief_ok": True})

    def test_undrawn_edges_raise_naming_both_states(self):
        ctx = {"kind": "issue", "loop_running": False, "needs_approval": False, "verdict": "confirmed",
               "brief_ok": True}
        for state in claims.STATES:
            for event in claims.EVENTS:
                if (state, event) in claims.EDGES:
                    continue
                with self.subTest(state=state, event=event):
                    with self.assertRaises(ValueError) as cm:
                        claims.claim_next(state, event, ctx)
                    self.assertIn(repr(state), str(cm.exception))
                    self.assertIn(repr(event), str(cm.exception))

    def test_terminal_states_have_no_edges(self):
        for state in ("rejected", "filed", "over-budget", "refused"):
            self.assertFalse([e for (s, e) in claims.EDGES if s == state], state)

    def test_unknown_state_or_event(self):
        with self.assertRaises(ValueError):
            claims.claim_next("nope", "filed", {})
        with self.assertRaises(ValueError):
            claims.claim_next("confirmed", "nope", {})


def claim(target="project", kind="issue", title="t"):
    return {"kind": kind, "target": target, "title": title, "body": "b", "evidence": "e"}


class Admission(unittest.TestCase):
    def test_budget(self):
        cs = [claim(title=str(i)) for i in range(7)]
        out = claims.admit_claims(cs, budget=5, depth=0, max_depth=2, self_repo=None)
        self.assertEqual([c for c, _ in out], cs)
        self.assertEqual([s for _, s in out], ["proposed"] * 5 + ["over-budget"] * 2)

    def test_depth(self):
        cs = [claim(), claim(kind="task")]
        self.assertEqual({s for _, s in claims.admit_claims(cs, budget=5, depth=3, max_depth=2, self_repo="o/r")},
                         {"refused"})
        self.assertEqual({s for _, s in claims.admit_claims(cs, budget=5, depth=2, max_depth=2, self_repo="o/r")},
                         {"proposed"})

    def test_orkestra_target(self):
        cs = [claim(), claim(kind="task"), claim(target="orkestra")]
        out = claims.admit_claims(cs, budget=5, depth=0, max_depth=2, self_repo=None)
        self.assertEqual([s for _, s in out], ["proposed", "proposed", "staged-self"])
        out = claims.admit_claims(cs, budget=5, depth=0, max_depth=2, self_repo="me/orkestra")
        self.assertEqual([s for _, s in out], ["proposed"] * 3)

    def test_refused_do_not_use_budget(self):
        cs = [claim(target="orkestra"), claim(), claim()]
        out = claims.admit_claims(cs, budget=1, depth=0, max_depth=2, self_repo=None)
        self.assertEqual([s for _, s in out], ["staged-self", "proposed", "over-budget"])

    def test_input_not_mutated(self):
        cs = [claim()]
        before = [dict(c) for c in cs]
        claims.admit_claims(cs, budget=0, depth=0, max_depth=2, self_repo=None)
        self.assertEqual(cs, before)


TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
FILE_TOKEN = "0123456789abcdef0123456789abcdef01234567"
NOTE = "the customer is Acme Corp and pays monthly"


class Redaction(unittest.TestCase):
    def body(self):
        return ("Crash in /home/x/work/repo/src/m.py line 4\n"
                "see ~/notes/todo.md and /srv/mem/projects/a.md\n"
                f"gh said {TOKEN}; token file has {FILE_TOKEN}\n"
                f"   The customer is   Acme Corp and pays monthly.\n"
                "GITEA_TOKEN=s3cr3tvalue Authorization: token abc123\n"
                "commit 4f5e6d7c8b9a0f1e2d3c4b5a69788796a5b4c3d2 broke it")

    def redacted(self):
        return claims.redact(self.body(), home="/home/x", memory_root="/srv/mem", secrets=[FILE_TOKEN],
                             user_note_lines=[NOTE, "short line"])

    def test_v_i7_removes_everything(self):
        out = self.redacted()
        for leak in ("/home/x", "~/notes", "/srv/mem", TOKEN, FILE_TOKEN, "Acme", "s3cr3tvalue", "abc123"):
            self.assertNotIn(leak, out)
        self.assertIn("Crash in <path> line 4", out)
        self.assertIn("4f5e6d7c8b9a0f1e2d3c4b5a69788796a5b4c3d2", out)
        self.assertIn("GITEA_TOKEN=[redacted]", out)

    def test_short_note_lines_ignored(self):
        out = claims.redact("ok\nshort line here", home="", memory_root=None, secrets=[], user_note_lines=["ok"])
        self.assertEqual(out, "ok\nshort line here")

    def test_empty_values_keep_text(self):
        text = "nothing to hide in this text"
        self.assertEqual(claims.redact(text, home="", memory_root=None, secrets=["", "  "], user_note_lines=[]),
                         text)

    def test_idempotent(self):
        once = self.redacted()
        self.assertEqual(claims.redact(once, home="/home/x", memory_root="/srv/mem", secrets=[FILE_TOKEN],
                                       user_note_lines=[NOTE]), once)

    def test_other_home_and_user_prefix(self):
        out = claims.redact("a /home/bob/x and /home/xy/z and /Users/me/q", home="/Users/me", memory_root=None,
                            secrets=[], user_note_lines=[])
        self.assertEqual(out, "a <path> and <path> and <path>")
        out = claims.redact("file:///home/bob/x -I/home/bob/inc", home="/home/x", memory_root=None, secrets=[],
                            user_note_lines=[])
        self.assertNotIn("/home/bob", out)

    def test_private_key_block(self):
        out = claims.redact("k\n-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----\nz",
                            home="", memory_root=None, secrets=[], user_note_lines=[])
        self.assertEqual(out, "k\n[redacted]\nz")


class Approval(unittest.TestCase):
    def test_visibility(self):
        for target, want in (("PUBLIC", True), ("public", True), ("INTERNAL", True), (None, True), ("", True),
                             ("PRIVATE", False), ("private", False)):
            with self.subTest(target=target):
                self.assertIs(claims.needs_approval(target, "private"), want)
                self.assertIs(claims.needs_approval(target, "public"), want)


class Duplicates(unittest.TestCase):
    ISSUES = [{"number": 3, "title": "Crash in parser"}, {"number": 7, "title": "Parser: crash in!"},
              {"number": 9, "title": "Something else"}]

    def test_match(self):
        self.assertEqual(claims.find_duplicate("crash in PARSER", self.ISSUES), 3)
        self.assertEqual(claims.find_duplicate("in parser, crash", self.ISSUES[1:]), 7)

    def test_no_match(self):
        self.assertIsNone(claims.find_duplicate("crash in lexer", self.ISSUES))
        self.assertIsNone(claims.find_duplicate("crash in parser now", self.ISSUES))
        self.assertIsNone(claims.find_duplicate("!!!", [{"number": 1, "title": "???"}]))
        self.assertIsNone(claims.find_duplicate("x", []))


class ForgePayloads(unittest.TestCase):
    def test_gh_create(self):
        self.assertEqual(claims.gh_issue_create_argv("o/r", "T", "B\nL1"),
                         ["issue", "create", "--repo", "o/r", "--title", "T", "--body", "B\nL1",
                          "--label", "ork-found"])
        self.assertEqual(claims.gh_issue_create_argv("o/r", "T", "B", label="x")[-2:], ["--label", "x"])

    def test_gh_comment(self):
        self.assertEqual(claims.gh_issue_comment_argv("o/r", 12, "L1 dup"),
                         ["issue", "comment", "12", "--repo", "o/r", "--body", "L1 dup"])

    def test_gitea_create(self):
        self.assertEqual(claims.gitea_issue_create("o", "r", "T", "B", [4, "5"]),
                         ("POST", "/issues", {"title": "T", "body": "B", "labels": [4, 5]}))
        self.assertEqual(claims.gitea_issue_create("a b", "c/d", "T", "B", [])[1], "/issues")

    def test_gitea_comment(self):
        self.assertEqual(claims.gitea_issue_comment("o", "r", 12, "L1 dup"),
                         ("POST", "/issues/12/comments", {"body": "L1 dup"}))


if __name__ == "__main__":
    unittest.main()
