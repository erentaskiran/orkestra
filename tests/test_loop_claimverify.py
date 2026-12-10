#!/usr/bin/env python3
"""SIM tests for claim-verify rounds as first-class units (issue #99 part b): `ork loop show` lists them, the
PreCompact hook works for them, the admission settle reserve counts them, and the forge_post duplicate paths
(a Gitea comment, the verdict's ref) are covered.
Run: python3 -I tests/test_loop_claimverify.py -v"""
import json, os, subprocess, sys, time, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)
import ork
from orkloop import units
from orkloop.prompt import schema_errors
import test_loop_claimflow as cf
from test_loop import read_file, run
from test_loop_claimflow import TITLE, claim, verdict

ORK = os.path.join(ROOT, "scripts", "ork.py")
RECENT = """import sys, json
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import runner, units
c = ork.db()
try:
    print(json.dumps(runner.recent_units(c, units.loop_profile(c))))
finally:
    c.close()
"""
UNRELATED = {"title": "unrelated words", "body": "", "labels": [], "state": "OPEN", "comments": []}


def show_schema():
    with open(os.path.join(ROOT, "references", "loop-schemas", "cli-loop-show.json")) as f:
        return json.load(f)


class Issue99ClaimVerifyRounds(cf.Claims):
    def verified(self, *verdicts):
        self.start()
        self.scenario("claim-verify", list(verdicts))
        self.proposed(claim())
        self.drive()

    def round_rows(self):
        return self.sql("SELECT id, model, session, unit, token, started, ended, compacted FROM loop_units"
                        " WHERE role='claim_verify' ORDER BY id")

    def recent(self):
        p = subprocess.run([sys.executable, "-I", "-c", RECENT, os.path.join(ROOT, "scripts")], env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def compact(self, unit, token, code=0):
        return self.ork("loop", "event", unit, "compacted", "--token", token, code=code)

    def compacted_events(self):
        return self.sql("SELECT ref, detail FROM events WHERE kind='compacted' ORDER BY rowid")

    def test_show_lists_the_claim_verify_round(self):
        self.verified(verdict("confirmed"))
        [(_, model, session, unit, token, started, ended, compacted)] = self.round_rows()
        show = self.show(1)
        self.assertEqual(schema_errors(show_schema(), show), [])
        self.assertIn("claim_rounds", show_schema()["required"])
        [r] = show["claim_rounds"]
        self.assertEqual(sorted(r), sorted(("claim", "try", "model", "session", "config_dir", "outcome", "usd",
                                            "tokens", "peak_bytes", "started", "ended", "compacted")))
        self.assertEqual((r["claim"], r["try"], r["outcome"], r["model"], r["session"]), (1, 1, "ok", model, session))
        self.assertEqual(r["config_dir"], os.path.join(self.d, "sess", "L1", "claim1-1"))
        self.assertEqual((r["started"], r["ended"], r["compacted"]), (started, ended, 0))
        self.assertEqual([u["role"] for u in show["units"]], ["contract"])
        self.assertNotIn("claim_verify", [u["role"] for u in show["units"]])
        text = self.ork("loop", "show", "L1")
        local = [time.strftime("%Y-%m-%d %H:%M", time.localtime(units.loop_epoch(ts))) for ts in (started, ended)]
        line = f"  claim1-1 claim_verify {model} ok  session {session}  {local[0]} -> {local[1]}\n"
        self.assertIn(line, text)
        self.assertGreater(text.index(line), text.index("  u1 round contract"))

    def test_loop_without_claims_has_no_claim_rounds(self):
        self.start()
        show = self.show(1)
        self.assertEqual(show["claim_rounds"], [])
        self.assertEqual(schema_errors(show_schema(), show), [])
        self.assertNotIn("claim_verify", self.ork("loop", "show", "L1"))

    def test_second_try_is_try_two(self):
        self.verified({"out": "not json"}, {"out": cf.result({"status": "done"})})
        self.assertEqual(self.sql("SELECT outcome FROM loop_units WHERE role='claim_verify' ORDER BY id"),
                         [("failed",), ("invalid",)])
        show = self.show(1)
        self.assertEqual([(r["claim"], r["try"], r["outcome"]) for r in show["claim_rounds"]],
                         [(1, 1, "failed"), (1, 2, "invalid")])
        self.assertEqual([r["config_dir"] for r in show["claim_rounds"]],
                         [os.path.join(self.d, "sess", "L1", f"claim1-{n}") for n in (1, 2)])
        self.assertEqual(schema_errors(show_schema(), show), [])
        self.assertEqual([u["role"] for u in show["units"]], ["contract"])

    def test_precompact_hook_marks_the_claim_verify_round(self):
        self.verified(verdict("confirmed"))
        [(_, _, _, unit, token, _, _, _)] = self.round_rows()
        self.assertEqual(unit, "ork-L1-claim1-1")
        self.assertEqual(self.compact(unit, token), "L1 claim1 compacted\n")
        self.assertEqual(self.sql("SELECT loop, compacted FROM loop_units WHERE role='claim_verify'"), [(None, 1)])
        self.assertEqual(self.compacted_events(), [("L1", "claim1 claim_verify")])
        self.assertEqual(self.show(1)["claim_rounds"][0]["compacted"], 1)

    def test_wrong_token_changes_nothing(self):
        self.verified(verdict("confirmed"))
        [(_, _, _, unit, token, _, _, _)] = self.round_rows()
        self.compact(unit, "wrong" + token, code=3)
        self.assertEqual(self.sql("SELECT compacted FROM loop_units WHERE role='claim_verify'"), [(0,)])
        self.assertEqual(self.compacted_events(), [])

    def test_loop_round_compacted_event_is_unchanged(self):
        self.verified(verdict("confirmed"))
        [(unit, token)] = self.sql("SELECT unit, token FROM loop_units WHERE loop=1 AND seq=1")
        self.assertEqual(self.compact(unit, token), "L1 u1 compacted\n")
        self.assertEqual(self.compacted_events(), [("L1", "u1 contract")])

    def test_recent_units_counts_a_young_claim_verify_round(self):
        self.sql("UPDATE config SET value='2' WHERE key='admission.reserve_gb'")
        self.verified(verdict("confirmed"))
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
        self.verified(verdict("confirmed"))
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
        run("git", "-C", self.repo, "remote", "set-url", "origin", self.gitea.url + "/o/r.git")
        env = os.path.join(self.d, "gitea.env")
        with open(env, "w") as f:
            f.write(f"GITEA_URL={self.gitea.url}\nGITEA_USER=ork\nGITEA_TOKEN={fake_gitea.TOKEN}\n")
        os.chmod(env, 0o600)
        self.env["ORK_GITEA_ENV"] = env

    def test_gitea_duplicate_comments_and_creates_no_issue(self):
        self.use_gitea()
        self.gitea.issues[1] = {"title": "parser: DROPS the last line", "body": "", "state": "open", "comments": [],
                                "labels": []}
        self.verified(verdict("duplicate", ref="#1"))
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
        self.verified(verdict("duplicate", ref=ref))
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
