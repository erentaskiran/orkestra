#!/usr/bin/env python3
"""Tests for cli/orkloop/round/launch.py.
Run: python3 -I cli/tests/round/test_launch.py -v"""
import fnmatch
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import launch, prompt

COLD_STARTS = 2, "ork is called from the shell of a round and with environments other than that of the test"


ROUND_ENV = {"HOME", "PATH", "LANG", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB",
             "CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_DISABLE_CLAUDE_MDS", "CLAUDE_CODE_TMPDIR", "ORK_ROUND",
             "ORK_ROUND_STATE", "ORK_STATE", "TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache"}
SHELL_ADDS = {"PWD", "OLDPWD", "SHLVL", "_"}


class UnitLaunch(harness.Rounds):
    """V-B3 (rounds), V-L2 (launch): systemd-run argv, the wrapper, the exact round environment, D and C."""

    def test_contract_round(self):
        with open("/proc/self/cgroup") as f:
            peak_dir = self.env["ORK_CGROUP_ROOT"] + f.read().split(":", 2)[2].strip()
        os.makedirs(peak_dir, exist_ok=True)
        with open(os.path.join(peak_dir, "memory.peak"), "w") as f:
            f.write("123456\n")
        self.assertEqual(self.start(), 1)
        self.scenario("contract", [{"out": harness.result({"status": "done", "criteria": [], "deps": []})}])
        self.tick()
        self.wait_rc(1, 1)
        [s] = self.calls("systemd_run")
        self.assertEqual(s["argv"][:6], ["--user", "--scope", "--slice=ork.slice", "--unit=ork-L1-u1", "-p",
                                         f"RuntimeMaxSec={120 * 60 + 60}"])
        env, rest = self.wrapper_env(s)
        self.assertEqual(set(env), ROUND_ENV)
        D, C = self.udir(1, 1), os.path.join(self.d, "sess", "L1", "u1")
        cache = os.path.join(self.cache_root(), "L1", "u1")
        self.assertEqual((env["HOME"], env["CLAUDE_CONFIG_DIR"]), (self.home, C))
        self.assertEqual((env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"], env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"],
                          env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"]), ("1", "1", "1"))
        self.assertEqual(env["ORK_STATE"], env["ORK_ROUND_STATE"])
        for k in ("TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache", "CLAUDE_CODE_TMPDIR"):
            self.assertTrue(env[k].startswith(cache + os.sep), (k, env[k]))
        self.assertEqual(rest[:2], ["sh", "-c"])
        self.assertIn("ulimit -c 0", rest[2])
        self.assertEqual(rest[3:8], ["sh", D, self.repo, self.bin("fake_timeout.py"), str(120 * 60)])
        self.assertEqual((rest[8:10], rest[11:13]), (["sh", "-c"], ["sh", self.token]))
        self.assertIn('exec 3<"$1"', rest[10])
        self.assertEqual(rest[13], self.bin("fake_bwrap.py"))
        self.assertEqual(self.cli_argv(rest[rest.index("--") + 1:])[0], self.bin("claude"))
        [c] = self.calls("claude")
        self.assertEqual((c["role"], c["violations"], c["cwd"]), ("contract", [], self.repo))
        self.assertEqual({k: v for k, v in c["env"].items() if k not in SHELL_ADDS},
                         dict(env, CLAUDE_CODE_OAUTH_TOKEN="tok-123"))
        self.assertNotIn(harness.LEAK, json.dumps(self.calls("claude") + self.calls("timeout")))
        self.assertNotIn(harness.LEAK, json.dumps(s["command"]))
        a = c["argv"]
        self.assertEqual(a[a.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(a[a.index("--settings") + 1], os.path.join(C, "settings.json"))
        self.assertNotIn("--add-dir", a)
        with open(os.path.join(C, "settings.json")) as f:
            settings = json.load(f)
        self.assertEqual(settings["sandbox"]["filesystem"]["allowWrite"], [cache])
        self.assertIn(f"Write(/{self.repo}/**)", settings["permissions"]["deny"])
        self.assertEqual(sorted(os.listdir(D)), ["err.log", "memory", "out.json", "peak", "prompt.txt", "rc",
                                                 "systemd-run.err"])
        self.assertTrue(c["prompt"].startswith("RULES: orkestra-loop-v1 · ROLE contract · LOOP L1 · UNIT u1\n"))
        with open(os.path.join(D, "prompt.txt")) as f:
            self.assertEqual(f.read(), c["prompt"])
        self.tick()
        u = self.show()["units"][0]
        self.assertEqual((u["seq"], u["kind"], u["role"], u["model"], u["session"], u["config_dir"], u["peak_bytes"],
                          u["outcome"]), (1, "round", "contract", "opus", c["session"], C, 123456, "ok"))

    def test_red_round_caches_under_hidden(self):
        self.start(1, "red", "--set", "loop.tdd=on")
        self.tick()
        self.wait_rc(1, 1)
        env, _ = self.wrapper_env(self.calls("systemd_run")[0])
        self.assertEqual(set(env), ROUND_ENV)
        tmp = os.path.join(self.hidden_root(), "L1", ".tmp")
        for k in ("TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache", "CLAUDE_CODE_TMPDIR"):
            self.assertTrue(env[k].startswith(tmp + os.sep), (k, env[k]))
        a = self.calls("claude")[0]["argv"]
        self.assertEqual(a[a.index("--permission-mode") + 1], "acceptEdits")
        self.assertEqual(a[a.index("--add-dir") + 1], os.path.dirname(tmp))
        self.assertEqual(stat_mode(os.path.dirname(tmp)), 0o700)

    def test_start_refuses_a_second_live_loop(self):
        self.start()
        self.ork("loop", "start", "j", "1", code=3)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loops"), [(1,)])
        self.assertEqual(self.loop_row()[:2], ("contract", "running"))

    def test_parallel_caps_open_units(self):
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.ork("config-set", "loop.parallel", "1")
        self.scenario("contract", [{"hang": True}])
        self.start(1)
        self.start(2)
        self.tick()
        self.active("ork-L1-u1")
        self.tick()
        self.assertEqual([c["unit"] for c in self.calls("systemd_run")], ["ork-L1-u1"])


def stat_mode(p):
    import stat
    return stat.S_IMODE(os.stat(p).st_mode)


SANDBOXED_HOOK = """import json, os, subprocess
s = json.load(open(os.environ["CLAUDE_CONFIG_DIR"] + "/settings.json"))
cmd = s["hooks"]["PreCompact"][0]["hooks"][0]["command"]
state = os.environ["ORK_STATE"]
subprocess.run(cmd.replace("ORK_STATE=" + state, "ORK_STATE=" + os.path.join(os.path.dirname(state), "not-in-the-sandbox")), shell=True)
"""


class Issue503Limits(harness.Flow):
    """The limits of the brief are part of the REQUEST that every round gets, when the contract had them."""
    BRIEF = "EDIT: src/x.py\nNOT IN THIS TASK: the gate half\n"
    LATE = BRIEF + "NOT IN THIS TASK: whatever is not done\n"

    def brief(self, text):
        self.sql("UPDATE tasks SET brief_text=?, title='build the argv once (part of #81)'", text)

    def requests(self, role):
        return [p.partition("\n## REQUEST\n")[2].partition("\n\n## ")[0] for p in self.prompts(role)]

    def test_all_rounds_judge_by_the_limits_of_the_contract(self):
        self.started()
        self.brief(self.BRIEF)
        self.scenario("green", [{"hang": True}])
        self.scenario("review", [harness.review("pass")])
        self.drive(stop_at=4)
        given = f"build the argv once (part of #81)\n\n{launch.LIMITS}\n- the gate half"
        self.assertEqual((self.requests("contract"), self.requests("green")), ([given], [given]))
        self.brief(self.LATE)
        late = f"{given}\n\n{launch.LATE_LIMITS}\n- whatever is not done"
        c = sqlite3.connect(os.path.join(self.env["ORK_STATE"], "ork.db"))
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        task = c.execute("SELECT * FROM tasks").fetchone()
        for role in ("red", "green", "review", "acceptance", "distill"):
            self.assertEqual(launch.request(c, 1, role, task), late)
        both = given + "\n- whatever is not done"
        self.assertEqual((launch.request(c, 1, "contract", task), launch.request(c, 2, "green", task)), (both, both))
        self.assertEqual(launch.request(c, 1, "acceptance", dict(task, brief_text=None)), task["title"])
        dropped = f"build the argv once (part of #81)\n\n{launch.LATE_LIMITS}\n- the gate half\n- whatever is not done"
        asked = f"\n## REQUEST\n{both}\n\n## BRIEF\n{self.LATE}"
        noted = f"\n## USER NOTES\n- whatever is not done\n{self.LATE}\n## REQUEST\n{given}\n\n## BRIEF\n{self.BRIEF}"
        for loop, outcome, status, text, now in ((1, "invalid", "done", asked, late), (2, "ok", "done", asked, late),
                                                 (1, "ok", "done", noted, late), (1, "ok", "question", asked, dropped),
                                                 (1, "ok", "done", asked, both)):
            with self.subTest(loop=loop, outcome=outcome, status=status):
                d = tempfile.mkdtemp(dir=self.env["ORK_STATE"])
                for name, content in (("prompt.txt", text), ("out.json", json.dumps({"structured_output": {"status": status}}))):
                    with open(os.path.join(d, name), "w") as f:
                        f.write(content)
                self.sql("INSERT INTO loop_units(loop, seq, kind, role, phase, outcome, dir) VALUES(?, 90 + (SELECT COUNT(*)"
                         " FROM loop_units), 'round', 'contract', 'contract', ?, ?)", loop, outcome, d)
                self.assertEqual(launch.request(c, 1, "acceptance", task), now)

    def test_the_roles_know_what_a_limit_excuses(self):
        for role in ("contract", "review", "acceptance"):
            self.assertIn("A limit excuses only what it names", " ".join(prompt.role_text(role).split()))
        for role in ("contract", "acceptance"):
            self.assertIn("leave nothing of what the first line of REQUEST asks for", " ".join(prompt.role_text(role).split()))


class Compaction(harness.Rounds):
    """D13: inside the round sandbox the PreCompact hook cannot reach STATE; it leaves a marker in the round's
    cache dir, and the collect records the compaction from it before the cache is deleted."""

    def setUp(self):
        super().setUp()
        self.hook = os.path.join(self.d, "hook.py")
        with open(self.hook, "w") as f:
            f.write(SANDBOXED_HOOK)

    def compacted(self):
        return [d for (d,) in self.sql("SELECT detail FROM events WHERE kind='compacted' ORDER BY rowid")]

    def test_marker_in_cache_is_recorded_and_a_read_only_copy_goes(self):
        self.start()
        copy = 'mkdir -p "$TMPDIR/copy" && echo x > "$TMPDIR/copy/f" && chmod -R a-w "$TMPDIR/copy"'
        self.scenario("contract", [{"sh": f"python3 {self.hook} && {copy}", "out": harness.result(harness.CONTRACT)}])
        self.tick()
        self.wait_rc(1, 1)
        self.assertEqual(self.sql("SELECT compacted FROM loop_units WHERE loop=1 AND seq=1"), [(0,)])
        cache = os.path.join(self.cache_root(), "L1", "u1")
        left = os.path.join(cache, "tmp", "copy")
        self.assertEqual(stat.S_IMODE(os.stat(left).st_mode) & 0o222, 0, left)
        self.tick()
        self.assertFalse(os.path.exists(cache), cache)
        self.assertEqual(self.sql("SELECT compacted FROM loop_units WHERE loop=1 AND seq=1"), [(1,)])
        self.assertEqual(self.compacted(), ["u1 contract"])

    def test_red_marker_in_hidden_tmp(self):
        self.start(1, "red", "--set", "loop.tdd=on")
        self.scenario("red", [{"sh": f"python3 {self.hook}", "out": harness.result({"status": "done"})}, {"hang": True}])
        self.tick()
        self.wait_rc(1, 1)
        tmp = os.path.join(self.hidden_root(), "L1", ".tmp")
        self.assertTrue(os.path.exists(os.path.join(tmp, ".ork-compacted")))
        self.tick()
        self.assertEqual(self.sql("SELECT seq, compacted FROM loop_units WHERE loop=1 ORDER BY seq"), [(1, 1), (2, 0)])
        self.assertEqual(self.compacted(), ["u1 red"])
        self.assertFalse(os.path.exists(os.path.join(tmp, ".ork-compacted")))


class AgentFiles(harness.Rounds):
    """V-L3b: a worktree holding CLAUDE.local.md, .mcp.json or .claude/ content not in the base commit -> the
    round is refused (no launch, loop parked)."""

    def put_file(self, rel, text="x\n"):
        p = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def test_refused(self):
        for i, rel in enumerate(("CLAUDE.local.md", ".mcp.json", os.path.join(".claude", "settings.local.json")),
                                start=1):
            with self.subTest(rel=rel):
                self.ork("task-add", "j", str(i + 1), "--title", f"t{i + 1}", "--accept", "true")
                self.put_file(rel)
                lid = self.start(i + 1)
                self.tick()
                self.assertEqual([c for c in self.calls("systemd_run") if "-L0-" not in c["unit"]], [])
                self.assertEqual(self.loop_row(lid)[1:3], ("parked", "loop-error"))
                [(detail,)] = self.sql("SELECT detail FROM events WHERE ref=? AND kind='parked'", f"L{lid}")
                self.assertIn(rel, detail)
                self.assertIn("not in the base commit", detail)
                os.remove(os.path.join(self.repo, rel))

    def test_base_commit_files_pass_and_changes_refused(self):
        self.put_file(os.path.join(".claude", "settings.json"), "{}\n")
        harness.run("git", "-C", self.repo, "add", ".claude")
        harness.run("git", "-C", self.repo, "commit", "-qm", "claude settings")
        self.start()
        self.tick()
        self.wait_rc(1, 1)
        self.assertEqual(len(self.calls("systemd_run")), 1)
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.put_file(os.path.join(".claude", "settings.json"), '{"hooks": {}}\n')
        lid = self.start(2)
        self.tick()
        self.assertEqual(self.loop_row(lid)[1:3], ("parked", "loop-error"))


class AgentAuthority(harness.Rounds):
    """V-S2b: a round's own ork calls against its state dir exit 3 and change nothing; against another state dir
    they work."""

    CMDS = (("say", "loop say L1 x"), ("claim", "claim approve 1"), ("config", "config-set loop.parallel none"),
            ("drain", "loop drain"), ("loops", "loops"))

    def snapshot(self):
        counts = {t: self.sql(f"SELECT COUNT(*) FROM {t}")[0][0] for (t,) in self.sql(
            "SELECT name FROM sqlite_master WHERE type='table'") if t not in ("events", "loop_units", "loops")}
        conf = hashlib.sha256(json.dumps(self.sql("SELECT * FROM config ORDER BY key")).encode()).hexdigest()
        return counts, conf

    def script(self):
        py = sys.executable
        return "; ".join(f'{py} {harness.ORK} {cmd} >/dev/null 2>&1; echo "{k}=$?"' for k, cmd in self.CMDS)

    def test_refused_against_own_state(self):
        before = self.snapshot()
        self.scenario("contract", [{"sh": self.script(), "out": harness.result(harness.CONTRACT)}])
        self.start()
        self.tick()
        self.wait_rc(1, 1)
        with open(os.path.join(self.udir(1, 1), "err.log")) as f:
            got = dict(x.split("=") for x in f.read().split())
        self.assertEqual(got, {"say": "3", "claim": "3", "config": "3", "drain": "3", "loops": "0"})
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(os.path.join(self.env["ORK_STATE"], "loops", "drain")))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind IN ('drained', 'note')"), [(0,)])

    def test_other_state_dir_unaffected(self):
        self.start()
        self.tick()
        self.wait_rc(1, 1)
        env = dict(self.calls("bwrap")[-1]["setenv"])
        other = os.path.join(self.d, "other-state")
        plain = dict(self.env, ORK_STATE=other)
        def ork(e, *a):
            return subprocess.run([sys.executable, harness.ORK, *a], env=e, capture_output=True, text=True)
        for a in (("plan-new", "Other", "--id", "j"), ("task-add", "j", "1", "--title", "t", "--accept", "true"),
                  ("loop", "enqueue", "j", "1")):
            p = ork(plain, *a)
            self.assertEqual(p.returncode, 0, p.stderr)
        env.update(ORK_STATE=other, PATH=os.environ.get("PATH", os.defpath))
        for cmd in ("loop say L1 x", "config-set loop.parallel none", "loop drain"):
            p = ork(env, *cmd.split())
            self.assertEqual(p.returncode, 0, (cmd, p.stderr))
        env["ORK_STATE"] = self.env["ORK_STATE"]
        p = ork(env, "config-set", "loop.parallel", "none")
        self.assertEqual(p.returncode, 3, p.stderr)
        self.assertIn("REFUSED", p.stderr)


class Issue223AgentFileRules(harness.Rounds):
    """Issue #223: the CLI matches Edit rules for its Write and Edit tools alike and never matches a Write(path)
    rule, so every role's deny list carries Edit rules for CLAUDE.local.md and .mcp.json beside .git and .claude."""

    settings_of = harness.SettingsOf.settings_of

    @staticmethod
    def edit_matches(rule_list, path):
        for r in rule_list:
            m = re.fullmatch(r"Edit\((.*)\)", r)
            if m and m.group(1).startswith("//") and fnmatch.fnmatchcase(path, m.group(1)[1:]):
                return True
        return False

    def round_settings(self, n, role):
        if n > 1:
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
        lid = self.start(n, role, *(["--set", "loop.tdd=on"] if role == "red" else []))
        self.tick()
        self.wait_rc(lid, 1)
        settings = self.settings_of(lid)
        self.ork("loop", "cancel", f"L{lid}")
        return settings

    def agent_rules(self):
        return (f"Edit(/{self.repo}/CLAUDE.local.md)", f"Edit(/{self.repo}/.mcp.json)")

    def test_red_and_green_deny_agent_files_by_edit_rule(self):
        repo = self.repo
        agent = [f"{repo}/CLAUDE.local.md", f"{repo}/.mcp.json", f"{repo}/.git", f"{repo}/.claude/settings.local.json"]
        src = f"{repo}/src/x.py"
        for n, role in enumerate(("red", "green"), start=1):
            with self.subTest(role=role):
                settings = self.round_settings(n, role)
                deny, allow = settings["permissions"]["deny"], settings["permissions"]["allow"]
                for rule in (*self.agent_rules(), f"Edit(/{repo}/.git)", f"Edit(/{repo}/.claude/**)"):
                    self.assertIn(rule, deny)
                self.assertEqual(settings["sandbox"]["filesystem"]["denyWrite"],
                                 [f"{repo}/.git", f"{repo}/.claude", f"{repo}/CLAUDE.local.md", f"{repo}/.mcp.json"])
                for path in agent:
                    self.assertTrue(self.edit_matches(deny, path), path)
                self.assertTrue(self.edit_matches(allow, src))
                self.assertFalse(self.edit_matches(deny, src))

    def test_read_only_role_denies_agent_files_by_edit_rule(self):
        deny = self.round_settings(1, "contract")["permissions"]["deny"]
        for rule in self.agent_rules():
            self.assertIn(rule, deny)
        for name in ("CLAUDE.local.md", ".mcp.json"):
            self.assertTrue(self.edit_matches(deny, f"{self.repo}/{name}"), name)


if __name__ == "__main__":
    unittest.main()
