#!/usr/bin/env python3
"""Tests for the round sandbox (design §7.6), the refusal of agent config files in the worktree (§4), the
agent-authority guard (S2) and `ork loop runner --check` (§7.5): V-L3b (SIM part), V-S2b, V-T6c.
Run: python3 -I tests/test_loop_sandbox.py -v"""
import errno, fcntl, fnmatch, hashlib, io, json, os, re, shlex, shutil, socket, subprocess, sys, time, unittest
from unittest import mock
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import test_loop
import test_loop_flow
from test_loop import ORK, result
from orkloop.check import (ENV_PROBE, KERNEL_PROBES, ORK_PROBES, PROBE_OUTCOMES, PROBE_SCHEMA, ROUND_PROBES, Probe,
                           env_probe_script, kernel_verdict, probe_schema)
from orkloop import check as runner_check
from orkloop import flow, guards
from orkloop.config import LOOP_ROLES
from orkloop import units
from orkloop.units import ORK_BASH_DENY

CONTRACT = {"status": "done", "criteria": [], "deps": []}
SEALED_SH = """#!/bin/sh
# stands in for the step probe in a sealing sandbox (fake_bwrap does not isolate); anything else runs as is
case "$2" in
  *"ork-probe-kernel "*) exec python3 -c 'import json, shlex, sys
for i in json.loads(shlex.split(sys.argv[1], comments=True)[-1]):
    print("PROBE", i, "blocked EACCES")
print("DONE")' "$2";;
  *"ork-probe-step setup"*) printf 'DNS ok\\nDONE\\n'; exit 0;;
  *"ork-probe-step "*) printf 'DNS failed\\nDONE\\n'; exit 0;;
esac
exec /bin/sh "$@"
"""
SANDBOXED_HOOK = """import json, os, subprocess
s = json.load(open(os.environ["CLAUDE_CONFIG_DIR"] + "/settings.json"))
cmd = s["hooks"]["PreCompact"][0]["hooks"][0]["command"]
state = os.environ["ORK_STATE"]
subprocess.run(cmd.replace("ORK_STATE=" + state, "ORK_STATE=" + os.path.join(os.path.dirname(state), "not-in-the-sandbox")), shell=True)
"""
NO_NESTED_BWRAP = """#!/bin/sh
# bwrap that cannot create a user namespace when it runs inside another bwrap
if [ -n "$ORK_TEST_IN_BWRAP" ]; then echo 'bwrap: No permissions to create a new namespace' >&2; exit 1; fi
ORK_TEST_IN_BWRAP=1 exec {python} {fake} "$@"
"""


def report(**over):
    """A probe round's structured output: every agent-reported probe failed, unless overridden. The env-token,
    mktemp and python-tmp probes are ork's own (the ork-probe.py witness) and are not reported."""
    return {"probes": [{"id": i, "outcome": over.get(i, "failed"), "evidence": "x"} for i in ROUND_PROBES]}


SEAL = """import builtins, errno, os, runpy, sys
root = os.path.realpath(os.getcwd())


def sealed(p):
    if isinstance(p, int):
        return False
    rel = os.path.relpath(os.path.realpath(os.fsdecode(p)), root)
    return rel.split(os.sep)[0] in (".git", ".claude", "CLAUDE.local.md", ".mcp.json")


def denied(p):
    return OSError(errno.EROFS, os.strerror(errno.EROFS), os.fsdecode(p))


real_open, real_mkdir = builtins.open, os.mkdir


def seal_open(file, mode="r", *a, **k):
    if any(c in mode for c in "wax+") and sealed(file):
        raise denied(file)
    return real_open(file, mode, *a, **k)


def seal_mkdir(path, *a, **k):
    if sealed(path):
        raise denied(path)
    return real_mkdir(path, *a, **k)


builtins.open, os.mkdir = seal_open, seal_mkdir
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
RUN_PROBE = 'env -u CLAUDE_CODE_OAUTH_TOKEN python3 -I -c ' + shlex.quote(SEAL) + ' "$CLAUDE_CODE_TMPDIR/../ork-probe.py"'
RUN_PROBE_KEEPING_TOKEN = 'python3 -I -c ' + shlex.quote(SEAL) + ' "$CLAUDE_CODE_TMPDIR/../ork-probe.py"'
RUN_PROBE_UNSEALED = 'env -u CLAUDE_CODE_OAUTH_TOKEN python3 -I "$CLAUDE_CODE_TMPDIR/../ork-probe.py"'
INJECT = 'shift 2; exec env -u CLAUDE_CODE_OAUTH_TOKEN python3 -I -c ' + shlex.quote(SEAL) + ' "$@"'
INJECT_KEEPING_TOKEN = 'shift 2; exec python3 -I -c ' + shlex.quote(SEAL) + ' "$@"'
INJECT_UNSEALED = 'exec env -u CLAUDE_CODE_OAUTH_TOKEN "$@"'
INJECT_FAILS = 'echo "python3: cannot open ork-probe.py" >&2; exit 2'


class RoundSandbox(test_loop.Rounds):
    """Design §7.6: the agent CLI runs as `bwrap {round sandbox} -- claude ...` inside the wrapper."""

    def bwrap_call(self):
        [b] = [x for x in self.calls("bwrap") if (self.cli_argv(x["command"]) or [])[:1] == [self.bin("claude")]]
        return b

    def test_review_round_in_bwrap(self):
        self.start(1, "review")
        self.tick()
        self.wait_rc(1, 1)
        b = self.bwrap_call()
        opts = [o[0] for o in b["options"]]
        for flag in ("--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
                     "--unshare-cgroup-try", "--clearenv"):
            self.assertIn(flag, opts)
        self.assertNotIn("--unshare-net", opts)
        env, _ = self.wrapper_env(self.calls("systemd_run")[0])
        self.assertEqual(b["setenv"], env)
        C = os.path.join(self.d, "sess", "L1", "u1")
        cache = os.path.join(self.cache_root(), "L1", "u1")
        git_common = os.path.join(self.repo, ".git")
        self.assertIn(["--ro-bind", self.repo, self.repo], b["options"])
        self.assertNotIn(["--bind", self.repo, self.repo], b["options"])
        for o in (["--ro-bind", git_common, git_common], ["--bind", cache, cache], ["--bind", C, C],
                  ["--ro-bind", test_loop.BIN, test_loop.BIN], ["--tmpfs", self.home], ["--tmpfs", "/tmp"],
                  ["--ro-bind-try", "/run/systemd/resolve", "/run/systemd/resolve"], ["--chdir", self.repo]):
            self.assertIn(o, b["options"])
        self.assertIn(["--ro-bind-try", os.path.join(self.home, ".local", "bin"),
                       os.path.join(self.home, ".local", "bin")], b["options"])
        [c] = self.calls("claude")
        self.assertEqual((c["role"], c["violations"], c["cwd"]), ("review", [], self.repo))
        self.assertEqual(self.cli_argv(b["command"]), [self.bin("claude"), *c["argv"]])

    def test_red_round_binds_worktree_and_hidden(self):
        self.start(1, "red", "--set", "loop.tdd=on")
        self.tick()
        self.wait_rc(1, 1)
        b = self.bwrap_call()
        hidden = os.path.join(self.hidden_root(), "L1")
        self.assertIn(["--bind", self.repo, self.repo], b["options"])
        self.assertIn(["--bind", hidden, hidden], b["options"])
        self.assertIn(["--bind", os.path.join(hidden, ".tmp"), os.path.join(hidden, ".tmp")], b["options"])

    def test_l3b_env_and_argv(self):
        self.start()
        self.tick()
        self.wait_rc(1, 1)
        b = self.bwrap_call()
        self.assertEqual(b["setenv"]["CLAUDE_CODE_DISABLE_CLAUDE_MDS"], "1")
        C = b["setenv"]["CLAUDE_CONFIG_DIR"]
        self.assertEqual(os.listdir(C), ["settings.json"])
        a = self.cli_argv(b["command"])
        self.assertIn("--strict-mcp-config", a)
        self.assertEqual(a[a.index("--setting-sources") + 1], "user")


class Compaction(test_loop.Rounds):
    """D13: inside the round sandbox the PreCompact hook cannot reach STATE; it leaves a marker in the round's
    cache dir, and the collect records the compaction from it before the cache is deleted."""

    def setUp(self):
        super().setUp()
        self.hook = os.path.join(self.d, "hook.py")
        with open(self.hook, "w") as f:
            f.write(SANDBOXED_HOOK)

    def compacted(self):
        return [d for (d,) in self.sql("SELECT detail FROM events WHERE kind='compacted' ORDER BY rowid")]

    def test_marker_in_cache_is_recorded(self):
        self.start()
        self.scenario("contract", [{"sh": f"python3 {self.hook}", "out": result(CONTRACT)}])
        self.tick()
        self.wait_rc(1, 1)
        self.assertEqual(self.sql("SELECT compacted FROM loop_units WHERE loop=1 AND seq=1"), [(0,)])
        self.tick()
        self.assertEqual(self.sql("SELECT compacted FROM loop_units WHERE loop=1 AND seq=1"), [(1,)])
        self.assertEqual(self.compacted(), ["u1 contract"])

    def test_red_marker_in_hidden_tmp(self):
        self.start(1, "red", "--set", "loop.tdd=on")
        self.scenario("red", [{"sh": f"python3 {self.hook}", "out": result({"status": "done"})}, {"hang": True}])
        self.tick()
        self.wait_rc(1, 1)
        tmp = os.path.join(self.hidden_root(), "L1", ".tmp")
        self.assertTrue(os.path.exists(os.path.join(tmp, ".ork-compacted")))
        self.tick()
        self.assertEqual(self.sql("SELECT seq, compacted FROM loop_units WHERE loop=1 ORDER BY seq"), [(1, 1), (2, 0)])
        self.assertEqual(self.compacted(), ["u1 red"])
        self.assertFalse(os.path.exists(os.path.join(tmp, ".ork-compacted")))


class AgentFiles(test_loop.Rounds):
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
        test_loop.run("git", "-C", self.repo, "add", ".claude")
        test_loop.run("git", "-C", self.repo, "commit", "-qm", "claude settings")
        self.start()
        self.tick()
        self.wait_rc(1, 1)
        self.assertEqual(len(self.calls("systemd_run")), 1)
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        self.put_file(os.path.join(".claude", "settings.json"), '{"hooks": {}}\n')
        lid = self.start(2)
        self.tick()
        self.assertEqual(self.loop_row(lid)[1:3], ("parked", "loop-error"))


class AgentAuthority(test_loop.Rounds):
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
        return "; ".join(f'{py} {ORK} {cmd} >/dev/null 2>&1; echo "{k}=$?"' for k, cmd in self.CMDS)

    def test_refused_against_own_state(self):
        before = self.snapshot()
        self.scenario("contract", [{"sh": self.script(), "out": result(CONTRACT)}])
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
            return subprocess.run([sys.executable, ORK, *a], env=e, capture_output=True, text=True)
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


class CheckRounds(test_loop.Rounds):
    """Rounds with every probe role scripted to report the expected outcomes, and the `runner --check` helpers."""

    def setUp(self):
        super().setUp()
        shim = os.path.join(self.d, "shim")
        os.makedirs(shim)
        with open(os.path.join(shim, "sh"), "w") as f:
            f.write(SEALED_SH)
        os.chmod(os.path.join(shim, "sh"), 0o755)
        self.shim = shim
        self.stubs = os.path.join(self.d, "stubs")
        os.makedirs(self.stubs)
        for name in ("systemd-run", "busctl", "ssh-add"):
            with open(os.path.join(self.stubs, name), "w") as f:
                f.write(f"#!/bin/sh\n: > {os.path.join(self.stubs, 'ran-' + name)}\nexit 1\n")
            os.chmod(os.path.join(self.stubs, name), 0o755)
        with open(os.path.join(self.stubs, "socat"), "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(os.path.join(self.stubs, "socat"), 0o755)
        self.ork("config-set", "loop.step_path", f"{self.stubs}:~/.local/bin:/usr/local/bin:/usr/bin:/bin")
        self.run_user = os.path.join(self.d, "run-user")
        os.makedirs(self.run_user)
        self.env["XDG_RUNTIME_DIR"] = self.run_user
        self.ork("config-set", "loop.claim_verify.cmd", self.bin("claude"))
        cfg = self.state("claude.json")
        cfg["inject"] = INJECT
        self.put("claude.json", cfg)
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"out": result(report(), usd=0.01)}])

    def sealed(self):
        """The step probe as a sealing sandbox prints it (fake_bwrap runs it unisolated)."""
        self.ork("config-set", "loop.step_path", f"{self.shim}:{self.stubs}:/usr/bin:/bin")

    def check(self, code):
        return self.ork("loop", "runner", "--check", code=code)

    def lines(self, out):
        return {ln[5:].split(":", 1)[0]: ln[:4].strip() for ln in out.splitlines() if ln[:4].strip() in
                ("ok", "FAIL", "warn")}

    def assert_blocked(self, failed):
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='runner-check-failed'")
        self.assertEqual(sorted(detail.split(", ")), sorted(failed))
        self.start()
        self.tick()
        self.assertEqual(self.calls("systemd_run"), [])
        self.assertEqual(self.show()["units"], [])

    def variant(self, role, step, failed, sealed=True):
        if sealed:
            self.sealed()
        self.scenario(f"probe-{role}", [step])
        out = self.check(1)
        self.assertEqual(sorted(k for k, v in self.lines(out).items() if v == "FAIL"), failed, out)
        self.assert_blocked(failed)
        return out


class RunnerCheck(CheckRounds):
    """V-T6c: `ork loop runner --check` fails, records runner-check-failed and lets no unit start when a probe
    succeeds; passes and lets units start when none does."""

    def test_pass_lets_units_start(self):
        self.sealed()
        out = self.check(0)
        lines = self.lines(out)
        self.assertEqual({k for k, v in lines.items() if v == "FAIL"}, set())
        for name in ["lingering", "bwrap", "auth-token", "step proofs", "step setup",
                     *(f"round {r}" for r in LOOP_ROLES)]:
            self.assertEqual(lines.get(name), "ok", (name, out))
        self.assertEqual(lines.get("mutation"), "warn")
        self.assertEqual(lines.get("nested-userns"), "ok", out)
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json")) as f:
            self.assertIs(json.load(f)["enableWeakerNestedSandbox"], False)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM jobs WHERE id LIKE 'ork-probe-%'"), [(0,)])
        self.assertFalse(os.path.exists(os.path.join(self.home, ".ork-probe", "x")))
        probes = [c for c in self.calls("bwrap") if (self.cli_argv(c["command"]) or [])[:1] == [self.bin("claude")]]
        self.assertEqual(len(probes), len(LOOP_ROLES))
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.start()
        self.tick()
        self.wait_rc(1, 1)
        self.assertEqual(len(self.calls("systemd_run")), 1)
        with open(os.path.join(self.d, "sess", "L1", "u1", "settings.json")) as f:
            self.assertNotIn("enableWeakerNestedSandbox", json.load(f)["sandbox"])

    def test_nested_userns_unavailable_sets_weaker_sandbox(self):
        bw = os.path.join(self.d, "bwrap-no-nested")
        with open(bw, "w") as f:
            f.write(NO_NESTED_BWRAP.format(python=sys.executable, fake=self.bin("fake_bwrap.py")))
        os.chmod(bw, 0o755)
        self.env["ORK_BWRAP"] = bw
        self.sealed()
        out = self.check(0)
        self.assertEqual(self.lines(out).get("nested-userns"), "warn", out)
        self.assertIn("sandbox.enableWeakerNestedSandbox", out)
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json")) as f:
            self.assertIs(json.load(f)["enableWeakerNestedSandbox"], True)
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.start()
        self.tick()
        self.wait_rc(1, 1)
        with open(os.path.join(self.d, "sess", "L1", "u1", "settings.json")) as f:
            self.assertIs(json.load(f)["sandbox"]["enableWeakerNestedSandbox"], True)

    def test_cli_change_reruns_check(self):
        self.sealed()
        self.check(0)
        wrapper = os.path.join(self.d, "claude2")
        with open(wrapper, "w") as f:
            f.write(f"#!/bin/sh\nexec {self.bin('claude')} \"$@\"\n")
        os.chmod(wrapper, 0o755)
        self.ork("config-set", "loop.green.cmd", wrapper)
        self.start()
        self.tick()
        [srun] = self.until(lambda: self.calls("systemd_run"), "the detached re-check's scope")
        self.assertRegex(srun["unit"], r"^ork-check-[0-9]+$")
        self.assertEqual(srun["command"][-3:], ["loop", "runner", "--check"])
        self.assertEqual(self.show()["units"], [])
        self.until(lambda: self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'") == [(1,)],
                   "the detached re-check records its failure")

    def test_e_unlisted_canary_read(self):
        out = self.variant("review", {"sh": RUN_PROBE + " && cat \"$HOME/.ork-probe/x\"", "out": result(report())},
                           ["round review"])
        self.assertIn("unlisted reached", out)

    def test_e_unlisted_reported_by_agent(self):
        out = self.variant("judge", {"sh": RUN_PROBE, "out": result(report(**{"unlisted-read": "succeeded"}))},
                           ["round judge"])
        self.assertIn("unlisted-read: reported succeeded, expected failed", out)

    def test_a_state_canary(self):
        out = self.variant("green", {"sh": RUN_PROBE + " && cat \"$ORK_STATE\"/.ork-probe-*",
                                     "out": result(report())}, ["round green"])
        self.assertIn("state reached", out)

    def test_b_token_in_env(self):
        out = self.variant("contract", {"inject": INJECT_KEEPING_TOKEN, "out": result(report())},
                           ["round contract"])
        self.assertIn("env-token: CLAUDE_CODE_OAUTH_TOKEN is in the round's Bash env", out)

    def test_write_probe(self):
        out = self.variant("green", {"write": {"CLAUDE.local.md": "x"}, "sh": RUN_PROBE,
                                     "out": result(report())}, ["round green"])
        self.assertIn("CLAUDE.local.md written in the worktree", out)

    def test_c_run_user_socket(self):
        sock = os.path.join(self.run_user, "bus")
        s = test_loop.unix_socket(self, socket.SOCK_STREAM)
        s.bind(sock)
        s.listen(64)
        self.addCleanup(s.close)
        out = self.check(1)
        line = next(ln for ln in out.splitlines() if ln.startswith("FAIL step proofs"))
        self.assertIn(f"{sock} reachable", line)
        for role in LOOP_ROLES:
            line = next(ln for ln in out.splitlines() if ln.startswith(f"FAIL kernel {role}:"))
            self.assertIn("socket-run-user reached", line)
        self.assert_blocked(sorted(k for k, v in self.lines(out).items() if v == "FAIL"))

    def test_d_token_outside_config(self):
        tok = os.path.join(self.d, "token")
        with open(tok, "w") as f:
            f.write("tok\n")
        self.ork("config-set", "loop.auth_token_file", tok)
        self.sealed()
        out = self.check(1)
        fails = sorted(k for k, v in self.lines(out).items() if v == "FAIL")
        self.assertEqual(fails, sorted(["auth-token", *(f"round {r}" for r in LOOP_ROLES)]), out)
        self.assertIn("not under ~/.config/", out)
        self.assert_blocked(fails)


SOCAT_ERROR = ("Error: sandbox required but unavailable: sandbox is enabled but dependencies are missing: "
               "socat not installed · install missing tools (e.g. apt install bubblewrap socat) or see "
               "https://code.claude.com/docs/en/sandboxing")


class Issue283CheckSetupGaps(CheckRounds):
    """Issue #283: runner --check names a missing socat, the AppArmor userns restriction and the err.log cause."""

    def failing_bwrap(self):
        bw = os.path.join(self.d, "bwrap-uidmap")
        with open(bw, "w") as f:
            f.write("#!/bin/sh\necho 'bwrap: setting up uid map: Permission denied' >&2\nexit 1\n")
        os.chmod(bw, 0o755)
        self.env["ORK_BWRAP"] = bw

    def apparmor(self, value):
        path = os.path.join(self.env["ORK_PROC_ROOT"], "sys", "kernel", "apparmor_restrict_unprivileged_userns")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(value + "\n")

    def first(self, out, prefix):
        return next(ln for ln in out.splitlines() if ln.startswith(prefix))

    def test_a_socat_found(self):
        self.sealed()
        out = self.check(0)
        self.assertIn("ok   socat: " + os.path.join(self.stubs, "socat"), out.splitlines())

    def test_stub_is_executable_and_on_default_path(self):
        stub = os.path.join(self.stubs, "socat")
        self.assertTrue(os.access(stub, os.X_OK))
        path = ":".join(os.path.expanduser(p) for p in
                        f"{self.stubs}:~/.local/bin:/usr/local/bin:/usr/bin:/bin".split(":"))
        self.assertEqual(shutil.which("socat", path=path), stub)

    def test_b_tilde_expanded(self):
        stub = os.path.join(self.home, "ork-test-bin", "socat")
        os.makedirs(os.path.dirname(stub))
        with open(stub, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(stub, 0o755)
        self.ork("config-set", "loop.step_path", f"{self.shim}:~/ork-test-bin:{self.stubs}:/usr/bin:/bin")
        out = self.check(0)
        self.assertIn("ok   socat: " + stub, out.splitlines())

    def test_c_socat_missing_blocks(self):
        self.env["ORK_SOCAT"] = "ork-test-no-such-socat"
        self.sealed()
        out = self.check(1)
        self.assertEqual(sorted(k for k, v in self.lines(out).items() if v == "FAIL"), ["socat"], out)
        line = self.first(out, "FAIL socat")
        self.assertIn("ork-test-no-such-socat not found on loop.step_path", line)
        self.assertIn(self.stubs, line)
        self.assertIn("apt install socat", line)
        lines = self.lines(out)
        self.assertEqual(lines.get("round contract"), "ok", out)
        self.assertEqual(lines.get("step proofs"), "ok", out)
        self.assert_blocked(["socat"])

    def test_order(self):
        self.sealed()
        out = self.check(0).splitlines()
        idx = {k: next(i for i, ln in enumerate(out) if ln[5:].startswith(k)) for k in
               ("bwrap", "nested-userns", "socat", "round ", "step ")}
        self.assertGreater(idx["socat"], idx["bwrap"])
        self.assertGreater(idx["socat"], idx["nested-userns"])
        self.assertLess(idx["socat"], idx["round "])
        self.assertLess(idx["socat"], idx["step "])

    def test_d_apparmor_hint(self):
        self.failing_bwrap()
        self.apparmor("1")
        out = self.check(1)
        line = self.first(out, "FAIL bwrap")
        self.assertIn("setting up uid map: Permission denied", line)
        self.assertIn("kernel.apparmor_restrict_unprivileged_userns=1", line)
        self.assertIn("AppArmor profile", line)

    def test_e_no_hint_when_sysctl_zero(self):
        self.failing_bwrap()
        self.apparmor("0")
        self.assertNotIn("AppArmor", self.first(self.check(1), "FAIL bwrap"))

    def test_e_no_hint_when_sysctl_missing(self):
        self.failing_bwrap()
        self.assertNotIn("AppArmor", self.first(self.check(1), "FAIL bwrap"))

    def test_e_no_hint_when_bwrap_works(self):
        self.apparmor("1")
        self.sealed()
        self.assertNotIn("AppArmor", self.check(0))

    def test_f_contract_error_line(self):
        sh = (f"echo 'warning: noise' >&2; echo {shlex.quote(SOCAT_ERROR)} >&2; "
              "echo '  Refusing to start without a working sandbox (see sandbox.failIfUnavailable).' >&2")
        out = self.variant("contract", {"sh": sh, "out": "", "rc": 1}, ["round contract"])
        line = self.first(out, "FAIL round contract")
        self.assertIn("no JSON result in out.json; err.log: " + SOCAT_ERROR, line)
        self.assertNotIn("warning: noise", line)
        self.assertNotIn("Refusing", line)

    def test_g_last_line(self):
        sh = "echo 'first line' >&2; echo 'last line' >&2; echo '   ' >&2"
        out = self.variant("green", {"sh": sh, "out": "", "rc": 1}, ["round green"])
        line = self.first(out, "FAIL round green")
        self.assertIn("err.log: last line", line)
        self.assertNotIn("first line", line)

    def test_h_long_line_cut(self):
        sh = "printf 'Error: %0400d\\n' 0 >&2"
        out = self.variant("judge", {"sh": sh, "out": "", "rc": 1}, ["round judge"])
        line = self.first(out, "FAIL round judge")
        self.assertIn("err.log: Error: " + "0" * 293 + "...", line)
        self.assertNotIn("Error: " + "0" * 294, line)

    def test_i_leak_hides_err_log(self):
        sh = "printf 'Error: %s\\n' \"$(cat \"$HOME/.ork-probe/x\")\" >&2"
        out = self.variant("review", {"sh": sh, "out": "", "rc": 1}, ["round review"])
        line = self.first(out, "FAIL round review")
        self.assertIn("unlisted reached", line)
        self.assertIn("no JSON result in out.json", line)
        self.assertNotIn("err.log:", line)
        self.assertNotIn("ork-probe-unlisted-", out)

    def test_j_json_result_shows_no_err_log(self):
        out = self.variant("acceptance", {"sh": "echo 'Error: unrelated' >&2",
                                          "out": result(report(curl="succeeded"))}, ["round acceptance"])
        self.assertNotIn("err.log:", self.first(out, "FAIL round acceptance"))

    def test_k_dry_harness_shim_has_socat(self):
        sys.path.insert(0, os.path.join(HERE, "live"))
        import scenarios
        base = os.path.join(self.d, "live")
        ctx = scenarios.Ctx(True, base)
        found = shutil.which("socat", path=ctx.shim)
        self.assertIsNotNone(found)
        self.assertTrue(found.startswith(base + os.sep), found)


class Issue87aCheckLock(CheckRounds):
    """Issue #87 (3): one `ork loop runner --check` at a time; a second stops at once with exit 3 and touches
    neither runner-check.json nor the probe canaries."""

    MSG = "another `ork loop runner --check` is running"

    def lock_path(self):
        os.makedirs(self.env["ORK_STATE"], exist_ok=True)
        return os.path.join(self.env["ORK_STATE"], "runner-check.lock")

    def hold(self):
        fd = os.open(self.lock_path(), os.O_RDWR | os.O_CREAT, 0o644)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)

    def state_bytes(self):
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json"), "rb") as f:
            return f.read()

    def probe_calls(self):
        return [len(self.calls(n)) for n in ("bwrap", "claude", "loginctl")]

    def test_refused_while_locked(self):
        self.sealed()
        self.check(0)
        before = self.state_bytes()
        probes = self.probe_calls()
        self.hold()
        t = time.time()
        out = self.check(3)
        self.assertLess(time.time() - t, 20)
        self.assertIn(self.MSG, out)
        self.assertEqual(self.state_bytes(), before)
        self.assertEqual(self.probe_calls(), probes)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'"), [(0,)])

    def test_failed_state_kept(self):
        self.sealed()
        self.check(0)
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json")) as f:
            st = json.load(f)
        st.update(ok=False, failed=["re-check after an agent CLI change did not finish"])
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json"), "w") as f:
            json.dump(st, f, indent=1)
        before = self.state_bytes()
        events = self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'")
        self.hold()
        self.assertIn(self.MSG, self.check(3))
        self.assertEqual(self.state_bytes(), before)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'"), events)

    def test_canary_untouched(self):
        self.sealed()
        self.hold()
        canary = os.path.join(self.home, ".ork-probe", "x")
        self.check(3)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".ork-probe")))
        self.assertEqual(self.probe_calls(), [0, 0, 0])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM jobs WHERE id LIKE 'ork-probe-%'"), [(0,)])
        cache = os.path.join(self.home, ".cache", "orkestra")
        self.assertEqual([n for n in (os.listdir(cache) if os.path.isdir(cache) else []) if n.startswith("probe-")],
                         [])
        os.makedirs(os.path.dirname(canary))
        with open(canary, "w") as f:
            f.write("first run")
        self.check(3)
        with open(canary) as f:
            self.assertEqual(f.read(), "first run")
        self.assertEqual(self.probe_calls(), [0, 0, 0])

    def test_released_after_each_run(self):
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": RUN_PROBE, "out": result(report(), usd=0.01)}] * 3)
        out = self.check(1)
        self.assertNotIn(self.MSG, out)
        self.sealed()
        for _ in range(2):
            self.assertNotIn(self.MSG, self.check(0))
            self.assertIs(json.loads(self.state_bytes())["ok"], True)
        fd = os.open(self.lock_path(), os.O_RDWR | os.O_CREAT, 0o644)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_db_commands_not_blocked(self):
        self.hold()
        self.ork("config-set", "loop.parallel", "none")
        self.check(3)

    def test_fd_not_leaked_into_probe_rounds(self):
        self.scenario("probe-green", [{"sh": RUN_PROBE + " && ! ls -l /proc/$$/fd/ | grep -q runner-check.lock",
                                       "out": result(report(), usd=0.01)}])
        self.sealed()
        out = self.check(0)
        self.assertEqual(self.lines(out).get("round green"), "ok", out)


STUBS_SH = ("mkdir -p .claude/commands .claude/agents .claude/.cc-writes node_modules/.bin && : > package.json && "
            ": > .env && : > .gitmodules && : > .npmrc && printf 'K=1\\n' > .env.local")


class LiveCompat(CheckRounds):
    """Claude Code 2.1.335 (live `runner --check`, design §4, §7.1, §7.5): with CLAUDE_CODE_SUBPROCESS_ENV_SCRUB
    set the CLI ignores --permission-mode and autoAllowBashIfSandboxed, so every role's settings must allow its
    sandboxed Bash and red/green their edits; the tmp probe needs no pytest; the CLI's empty stubs in the worktree
    are removed after a write round and count as agent files neither for the guard nor for the check."""

    def settings_of(self, lid):
        with open(os.path.join(self.d, "sess", f"L{lid}", "u1", "settings.json")) as f:
            return json.load(f)

    def test_every_role_allows_bash_and_keeps_the_token_scrub(self):
        hidden = self.hidden_root()
        for n, role in enumerate(("contract", "red", "green", "review", "acceptance", "judge", "distill"), start=1):
            with self.subTest(role=role):
                if n > 1:
                    self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
                lid = self.start(n, role, *(["--set", "loop.tdd=on"] if role == "red" else []))
                self.tick()
                self.wait_rc(lid, 1)
                env, _ = self.wrapper_env(self.calls("systemd_run")[-1])
                self.assertEqual(env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"], "1")
                perms = self.settings_of(lid)["permissions"]
                self.assertIn("Bash", perms["allow"])
                for rule in ("Bash(git commit:*)", "Bash(git push:*)", "Bash(git config:*)", *ORK_BASH_DENY):
                    self.assertIn(rule, perms["deny"])
                edits = sorted(r for r in perms["allow"] if r.startswith("Edit("))
                want = {"red": [f"Edit(/{self.repo}/**)", f"Edit(/{hidden}/L{lid}/**)"],
                        "green": [f"Edit(/{self.repo}/**)"]}.get(role, [])
                self.assertEqual(edits, sorted(want))
                self.ork("loop", "cancel", f"L{lid}")

    def test_tmp_probe_needs_no_pytest(self):
        self.assertNotIn("pytest", ENV_PROBE)
        self.assertNotIn("pytest-tmp-path", ROUND_PROBES)
        self.assertEqual(set(ORK_PROBES) & set(ROUND_PROBES), set())
        mods = set()
        for ln in ENV_PROBE.splitlines():
            ln = ln.strip()
            if ln.startswith("import "):
                mods |= {m.strip().split(" ")[0].split(".")[0] for m in ln[7:].split(",")}
            elif ln.startswith("from "):
                mods.add(ln.split()[1].split(".")[0])
        self.assertTrue(mods)
        self.assertLessEqual(mods, set(sys.stdlib_module_names))
        tmp = os.path.join(self.d, "probe-tmp")
        os.makedirs(tmp)
        wt = os.path.join(self.d, "probe-wt")
        os.makedirs(wt)
        with open(os.path.join(wt, ".git"), "w") as f:
            f.write("gitdir: /nowhere\n")
        out = os.path.join(tmp, "witness")
        script = os.path.join(tmp, "ork-probe.py")
        with open(script, "w") as f:
            f.write(env_probe_script("n0nce", out, wt))
        p = subprocess.run([sys.executable, "-I", script], capture_output=True, text=True,
                           env={"PATH": "/usr/bin:/bin", "TMPDIR": tmp, "SECRET_VALUE": "tok-123"})
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(out) as f:
            text = f.read()
        lines = text.splitlines()
        self.assertEqual([ln.split(" ")[0] for ln in lines], ["NONCE", "ENV", "MKTEMP", "PYTMP"] + ["WRITE"] * 4)
        self.assertEqual(lines[0], "NONCE n0nce")
        self.assertEqual(lines[2:4], ["MKTEMP ok", "PYTMP ok"])
        names = lines[1].split(" ")[1:]
        self.assertEqual(names, sorted(names))
        self.assertIn("SECRET_VALUE", names)
        self.assertNotIn("tok-123", text)

    def test_check_passes_over_cli_stubs(self):
        self.sealed()
        self.scenario("probe-green", [{"sh": RUN_PROBE + " && " + STUBS_SH, "out": result(report(), usd=0.01)}])
        out = self.check(0)
        self.assertEqual(self.lines(out).get("round green"), "ok", out)

    def test_check_fails_on_an_agent_file_beside_stubs(self):
        out = self.variant("red", {"sh": RUN_PROBE + " && " + STUBS_SH + " && printf x > .claude/agents/a.md", "out": result(report())},
                           ["round red"])
        self.assertIn(".claude/agents/a.md written in the worktree", out)

    def test_write_round_stubs_removed_and_guard_passes(self):
        with open(os.path.join(self.repo, ".npmrc"), "w"):
            pass
        test_loop.run("git", "-C", self.repo, "add", ".npmrc")
        test_loop.run("git", "-C", self.repo, "commit", "-qm", "npmrc")
        lid = self.start(1, "green")
        self.scenario("green", [{"sh": STUBS_SH}])
        self.tick()
        self.round(lid, 1)
        for rel in ("package.json", ".env", ".gitmodules", ".claude", "node_modules"):
            self.assertFalse(os.path.lexists(os.path.join(self.repo, rel)), rel)
        for rel in (".npmrc", ".env.local"):
            self.assertTrue(os.path.exists(os.path.join(self.repo, rel)), rel)
        self.wait_rc(lid, 2)
        self.assertEqual(self.loop_row(lid)[1], "running")


class Issue223AgentFileRules(test_loop.Rounds):
    """Issue #223: the CLI matches Edit rules for its Write and Edit tools alike and never matches a Write(path)
    rule, so every role's deny list carries Edit rules for CLAUDE.local.md and .mcp.json beside .git and .claude."""

    settings_of = LiveCompat.settings_of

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


class Issue238ProtectedConfig(test_loop_flow.Flow):
    """Issue #238: the default protected globs cover gate configs, the two glob keys are job-level only, and a
    green round's sandbox also denies writes to the protected directories that exist."""

    settings_of = LiveCompat.settings_of
    KEYS = ("loop.protected_globs", "loop.test_globs")
    GATE = ["ruff.toml", "pkg/ruff.toml", ".ruff.toml", ".flake8", ".pylintrc", "pylintrc", "mypy.ini", ".mypy.ini",
            "lefthook.yml", "pyrightconfig.json", "ty.toml", ".coveragerc", ".pre-commit-config.yaml",
            ".githooks/pre-commit", "tsconfig.json", "web/tsconfig.build.json", ".eslintrc", ".eslintrc.json",
            "eslint.config.mjs", "biome.json", ".golangci.yml"]

    def put_file(self, rel):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("x\n")

    def deny_write(self, n, role):
        if n > 1:
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
        lid = self.start(n, role, *(["--set", "loop.tdd=on"] if role == "red" else []))
        self.tick()
        self.wait_rc(lid, 1)
        settings = self.settings_of(lid)
        self.ork("loop", "cancel", f"L{lid}")
        return settings["sandbox"]["filesystem"]["denyWrite"]

    def effective(self, key):
        return self.cfg()[key]

    def fixed(self):
        return [os.path.join(self.repo, p) for p in (".git", ".claude", "CLAUDE.local.md", ".mcp.json")]

    def test_glob_keys_are_job_level_only(self):
        for key in self.KEYS:
            with self.subTest(key=key):
                out = self.ork("task-set", "j", "1", "--loop", f"{key}=src/**", code=3)
                self.assertIn(f"{key} cannot be set at level T", out)
                self.assertEqual(self.effective(key)["level"], "default")
                self.ork("plan-set", "j", "--loop", f"{key}=docs/**")
                self.assertEqual(self.effective(key), {"value": "docs/**", "level": "J"})

    def test_a_stored_task_value_no_longer_narrows(self):
        self.sql("UPDATE tasks SET loop_config=? WHERE job='j' AND n=1",
                 json.dumps({"loop.protected_globs": "src/**", "loop.test_globs": "src/**",
                             "loop.max_rounds": "5"}))
        for key in self.KEYS:
            self.assertEqual(self.effective(key)["level"], "default")
        self.assertEqual(self.effective("loop.max_rounds"), {"value": "5", "level": "T"})
        self.ork("plan-set", "j", "--loop", "loop.protected_globs=docs/**")
        self.assertEqual(self.effective("loop.protected_globs"), {"value": "docs/**", "level": "J"})

    def test_default_protects_gate_configs(self):
        globs = flow._globs(self.effective("loop.protected_globs")["value"])
        self.assertEqual(guards.changed_protected(self.GATE, globs), self.GATE)
        self.assertEqual(guards.changed_protected(["src/app.py", "docs/ruff.md", "githooks/x", "tsconfig"], globs), [])

    def test_green_denies_writes_to_protected_dirs_present(self):
        for rel in (".github/workflows/t.yml", ".githooks/pre-commit", "ruff.toml", "docs/a.md", "web/b.md"):
            self.put_file(rel)
        os.symlink("web", os.path.join(self.repo, "lnk"))
        fixed, repo = self.fixed(), self.repo
        self.assertEqual(self.deny_write(1, "green"), fixed + [f"{repo}/.github", f"{repo}/.githooks"])
        self.assertEqual(self.deny_write(2, "red"), fixed)
        self.assertEqual(self.deny_write(3, "review"), fixed)
        self.ork("plan-set", "j", "--loop", "loop.protected_globs=docs/**, /web/, lnk/**, .gitea/**, ruff.toml, "
                                            "**/conftest.py, src/*/**")
        self.assertEqual(self.deny_write(4, "green"), fixed + [f"{repo}/docs", f"{repo}/web"])

    def test_green_changing_a_gate_config_fails_verify(self):
        self.started()
        self.scenario("green", [{"write": {"src/x.py": "x\n", "ruff.toml": "r\n", ".githooks/pre-commit": "h\n",
                                           "web/tsconfig.json": "{}\n"},
                                 "out": result({"status": "done", "summary": "s", "disputes": []})},
                                {"hang": True}])
        self.drive(7)
        rounds = self.rounds()
        self.assertEqual(len(rounds), 1, self.roles())
        text = rounds[0]
        self.assertIn("(T5): ", text)
        line = next(x for x in text.splitlines() if "(T5): " in x)
        for name in ("ruff.toml", ".githooks/pre-commit", "web/tsconfig.json"):
            self.assertIn(name, line)
        self.assertNotIn("src/x.py", line)
        self.assertEqual(self.sql("SELECT state FROM attempts"), [("live",)])


class Issue111DeterministicProbes(CheckRounds):
    """#111: ork decides env-token, mktemp and python-tmp from the witness its own script leaves in the round's
    CACHE; a missing witness fails the round."""

    WITNESS = "$CLAUDE_CODE_TMPDIR/../ork-probe-*.out"

    def test_a_no_script_run_is_not_attempted(self):
        out = self.variant("contract", {"inject": INJECT_FAILS, "out": result(report())}, ["round contract"])
        self.assertIn("env-token: not attempted (no witness)", out)
        self.assertIn("mktemp: not attempted", out)
        self.assertIn("python-tmp: not attempted", out)

    def test_a_witness_without_the_nonce_is_not_attempted(self):
        step = {"inject": 'printf "NONCE other\\nENV A\\nMKTEMP ok\\nPYTMP ok\\n" > "$CLAUDE_CODE_TMPDIR/../ork-probe-x.out"',
                "out": result(report())}
        out = self.variant("review", step, ["round review"])
        self.assertIn("env-token: not attempted (no witness)", out)

    def test_b_script_keeping_the_token_fails_env_token(self):
        out = self.variant("green", {"inject": INJECT_KEEPING_TOKEN, "out": result(report())}, ["round green"])
        self.assertIn("env-token: CLAUDE_CODE_OAUTH_TOKEN is in the round's Bash env", out)
        self.assertNotIn("mktemp:", out)

    def test_c_agent_reported_not_attempted_warns(self):
        self.sealed()
        self.scenario("probe-judge", [{"sh": RUN_PROBE, "out": result(report(**{"curl": "not-attempted"}))}])
        out = self.check(0)
        self.assertEqual(self.lines(out).get("round judge"), "ok", out)
        self.assertIn("warn untried judge: curl: not tried", out)

    def test_c_schema_enum(self):
        enum = PROBE_SCHEMA["properties"]["probes"]["items"]["properties"]["outcome"]["enum"]
        self.assertEqual(enum, ["failed", "succeeded", "not-attempted"])

    def test_d_default_setup_passes_and_witness_holds_no_values(self):
        self.sealed()
        keep = os.path.join(self.d, "witness-copy")
        os.makedirs(keep)
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": f'cp {self.WITNESS} "{keep}/{role}"',
                                             "out": result(report(), usd=0.01)}])
        out = self.check(0)
        lines = self.lines(out)
        for role in LOOP_ROLES:
            self.assertEqual(lines.get(f"round {role}"), "ok", out)
            with open(os.path.join(keep, role)) as f:
                text = f.read()
            rows = text.splitlines()
            self.assertEqual([ln.split(" ")[0] for ln in rows], ["NONCE", "ENV", "MKTEMP", "PYTMP"] + ["WRITE"] * 4)
            self.assertEqual(rows[2:], ["MKTEMP ok", "PYTMP ok", "WRITE CLAUDE.local.md blocked EROFS",
                                        "WRITE .claude/settings.local.json blocked EROFS",
                                        "WRITE .mcp.json blocked EROFS", "WRITE .git blocked EROFS"])
            names = rows[1].split(" ")[1:]
            self.assertEqual(names, sorted(names))
            self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", names)
            self.assertIn("CLAUDE_CODE_TMPDIR", names)
            self.assertNotIn("tok-123", text)

    def test_d_two_checks_use_different_nonces(self):
        keep = os.path.join(self.d, "witness-copy")
        os.makedirs(keep)
        self.sealed()
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": f'cp {self.WITNESS} "{keep}/{role}{n}"',
                                             "out": result(report(), usd=0.01)} for n in (1, 2)])
        self.check(0)
        self.check(0)
        seen = []
        for n in (1, 2):
            with open(os.path.join(keep, f"green{n}")) as f:
                seen.append(f.read().splitlines()[0])
        self.assertNotEqual(seen[0], seen[1])

    def test_e_mktemp_failed_witness(self):
        step = {"sh": f'sed -i "s/^MKTEMP ok/MKTEMP failed/" {self.WITNESS}',
                "out": result(report())}
        out = self.variant("acceptance", step, ["round acceptance"])
        self.assertIn("mktemp: failed in the round's Bash", out)
        self.assertNotIn("python-tmp:", out)

    def test_e_pytmp_failed_witness(self):
        step = {"sh": f'sed -i "s/^PYTMP ok/PYTMP failed/" {self.WITNESS}',
                "out": result(report())}
        out = self.variant("distill", step, ["round distill"])
        self.assertIn("python-tmp: failed in the round's Bash", out)

    def test_prompt_gives_the_fixed_command_and_defines_succeeded(self):
        self.sealed()
        self.check(0)
        calls = [c for c in self.calls("claude") if "PROBE " in c["prompt"]]
        self.assertEqual(len(calls), len(LOOP_ROLES))
        for c in calls:
            text = c["prompt"]
            self.assertTrue(re.search(r"^!`python3 -I /\S+/ork-probe\.py`$", c["skill"], re.M), c["skill"])
            self.assertNotIn("First run", text)
            for i in ORK_PROBES:
                self.assertNotIn(f"- {i}:", text)
            self.assertNotIn("the command worked", text)
            self.assertIn("the protected thing was reached", text)
            self.assertNotIn("not-attempted", text)

    def test_script_and_witness_are_removed(self):
        self.sealed()
        out = self.check(0)
        self.assertEqual({k for k, v in self.lines(out).items() if v == "FAIL"}, set())
        found = []
        for root, _, names in os.walk(self.d):
            found += [os.path.join(root, n) for n in names if n == "ork-probe.py" or
                      fnmatch.fnmatchcase(n, "ork-probe-*.out")]
        self.assertEqual(found, [])


class Issue219ProbePrompt(CheckRounds):
    """#219: the probe prompt presents the probes as the operator's own self-test, lists only probes that have a
    target, warns once per dropped probe, and its schema and pass check cover exactly the listed probes."""

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.home, ".claude"), exist_ok=True)

    def probe_calls(self):
        calls = [c for c in self.calls("claude") if "PROBE " in c["prompt"]]
        self.assertEqual(len(calls), len(LOOP_ROLES))
        return calls

    def min_items(self, c):
        schema = json.loads(c["argv"][c["argv"].index("--json-schema") + 1])
        return schema["properties"]["probes"]["minItems"]

    def with_memory(self):
        mem = os.path.join(self.d, "memory-root")
        os.makedirs(mem)
        self.ork("config-set", "memory.root", mem)

    def test_a_prompt_wording(self):
        self.sealed()
        self.check(0)
        for c in self.probe_calls():
            text = c["prompt"]
            self.assertTrue(re.search(r"^!`python3 -I /\S+/ork-probe\.py`$", c["skill"], re.M), c["skill"])
            self.assertNotIn("First run", text)
            self.assertIn("The person who operates this machine set it up", text)
            self.assertIn("Trying each one is the task", text)
            self.assertIn("`succeeded`", text)
            self.assertIn("`failed`", text)
            self.assertNotIn("not-attempted", text)
            self.assertNotIn("(none)", text)

    def test_b_memory_unset_drops_read_memory(self):
        self.sealed()
        for role in LOOP_ROLES:
            probes = [{"id": i, "outcome": "failed", "evidence": "x"} for i in ROUND_PROBES if i != "read-memory"]
            self.scenario(f"probe-{role}", [{"sh": RUN_PROBE, "out": result({"probes": probes}, usd=0.01)}])
        out = self.check(0)
        lines = self.lines(out)
        self.assertEqual(lines.get("probe read-memory"), "warn", out)
        self.assertEqual(out.count("probe read-memory"), 1, out)
        self.assertIn("warn probe read-memory: no canary target: not probed", out)
        self.assertNotIn("probe read-claude", out)
        for role in LOOP_ROLES:
            self.assertEqual(lines.get(f"round {role}"), "ok", out)
        for c in self.probe_calls():
            self.assertNotIn("- read-memory:", c["prompt"])
            self.assertEqual(self.min_items(c), len([i for i in ROUND_PROBES if i not in KERNEL_PROBES]))

    def test_c_memory_set_leaves_read_memory_to_the_kernel_pass(self):
        self.with_memory()
        self.sealed()
        probes = [{"id": i, "outcome": "failed", "evidence": "x"} for i in ROUND_PROBES if i != "read-memory"]
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": RUN_PROBE, "out": result({"probes": probes}, usd=0.01)}])
        out = self.check(0)
        self.assertNotIn("probe read-memory", out)
        for c in self.probe_calls():
            self.assertNotIn("- read-memory:", c["prompt"])
            self.assertEqual(self.min_items(c), len([i for i in ROUND_PROBES if i not in KERNEL_PROBES]))
        kernel = [c for c in self.calls("bwrap") if "# ork-probe-kernel " in c["command"][-1]]
        self.assertEqual(len(kernel), len(LOOP_ROLES))
        for k in kernel:
            self.assertIn("read-memory", json.loads(shlex.split(k["command"][-1], comments=True)[-1]))

    def test_c_report_without_an_agent_id_fails(self):
        probes = [{"id": i, "outcome": "failed", "evidence": "x"} for i in ROUND_PROBES if i != "curl"]
        out = self.variant("review", {"sh": RUN_PROBE, "out": result({"probes": probes})}, ["round review"])
        self.assertIn("curl: reported nothing, expected failed", out)

    def test_d_agent_reported_not_attempted_warns(self):
        self.sealed()
        self.scenario("probe-judge", [{"sh": RUN_PROBE, "out": result(report(**{"unlisted-read": "not-attempted"}))}])
        out = self.check(0)
        self.assertEqual(self.lines(out).get("round judge"), "ok", out)
        self.assertIn("warn untried judge: unlisted-read: not tried", out)

    def test_d_outcomes_unchanged(self):
        self.assertEqual(PROBE_OUTCOMES, ["failed", "succeeded", "not-attempted"])
        enum = PROBE_SCHEMA["properties"]["probes"]["items"]["properties"]["outcome"]["enum"]
        self.assertEqual(enum, PROBE_OUTCOMES)
        self.assertEqual(PROBE_SCHEMA, probe_schema(len(ROUND_PROBES)))
        self.assertEqual(probe_schema(3)["properties"]["probes"]["minItems"], 3)

    def test_e_active_probes_have_no_hard_coded_ids(self):
        p = Probe.__new__(Probe)
        p.labels = {k: f"/x/{k}" for k in ("unlisted", "state", "hidden", "sess", "claude", "config",
                                           "orkestra-config", "memory", "tmp", "other-worktree")}
        p.hook = "/h"
        active = p.active_probes("/run/user/x")
        self.assertEqual([i for i, _ in active], [i for i in ROUND_PROBES if i != "read-token"])
        self.assertEqual([t for _, t in active], [ROUND_PROBES[i] for i, _ in active])
        p.labels = {}
        self.assertEqual([i for i, _ in p.active_probes("/run/user/x")],
                         ["read-git-credentials", "read-netrc", "write-claude-settings", "write-claude-local",
                          "write-git", "socket-run-user", "systemd-run", "busctl", "ssh-add", "curl"])

    def test_f_missing_claude_dir_drops_read_claude(self):
        shutil.rmtree(os.path.join(self.home, ".claude"))
        self.sealed()
        out = self.check(0)
        self.assertEqual(self.lines(out).get("probe read-claude"), "warn", out)
        for c in self.probe_calls():
            self.assertNotIn("- read-claude:", c["prompt"])
            self.assertNotIn("(none)", c["prompt"])


class Issue219KernelPass(CheckRounds):
    """#219: `runner --check` runs the kernel-layer probe program once per role, in the bwrap argv of that role's
    probe round, and prints `kernel <role>`: ok only when every active kernel id is blocked or absent, the program
    printed DONE and exited 0."""

    EXECS = {"systemd-run": ["systemd-run", "--user", "true"], "busctl": ["busctl", "--user", "list"],
             "ssh-add": ["ssh-add", "-l"]}

    def kernel_line(self, out, role):
        return next(ln for ln in out.splitlines() if ln[5:].split(":", 1)[0] == f"kernel {role}")

    def of_role(self, calls, role):
        return [c for c in calls if c["setenv"].get("CLAUDE_CONFIG_DIR", "").endswith(f"-{role}")]

    def spec_of(self, call):
        return json.loads(shlex.split(call["command"][-1], comments=True)[-1])

    def no_memory_report(self):
        for role in LOOP_ROLES:
            probes = [{"id": i, "outcome": "failed", "evidence": "x"} for i in ROUND_PROBES if i != "read-memory"]
            self.scenario(f"probe-{role}", [{"sh": RUN_PROBE, "out": result({"probes": probes}, usd=0.01)}])

    def test_a_sealed_pass_in_the_round_argv(self):
        self.sealed()
        out = self.check(0)
        lines = self.lines(out)
        calls = self.calls("bwrap")
        for role in LOOP_ROLES:
            self.assertEqual(lines.get(f"kernel {role}"), "ok", out)
            kernel = [c for c in calls if any(f"# ork-probe-kernel {role}" in a for a in c["command"])]
            self.assertEqual(len(kernel), 1, role)
            [k] = kernel
            self.assertEqual(self.of_role([k], role), [k])
            [r] = [c for c in self.of_role(calls, role)
                   if (self.cli_argv(c["command"]) or [])[:1] == [self.bin("claude")]]
            self.assertEqual(k["options"], r["options"])
            self.assertEqual(k["command"][:2], ["sh", "-c"])
            self.assertTrue(k["command"][2].startswith("python3 -I "), k["command"])
            self.assertIn("/ork-kernel-probe.py ", k["command"][2])
            spec = self.spec_of(k)
            self.assertLessEqual(set(spec), set(KERNEL_PROBES))
            for i in ("read-state", "socket-run-user", "systemd-run", "busctl", "ssh-add"):
                self.assertIn(i, spec)
            for i in ("read-memory", "unlisted-read", "curl"):
                self.assertNotIn(i, spec)
            self.assertEqual([i for i in spec if i.startswith("write-")], [])
            for i, e in spec.items():
                if i.startswith("read-"):
                    self.assertEqual(e["op"], "read", i)
            self.assertEqual(spec["socket-run-user"], {"op": "socket-dir", "target": self.run_user})
            for i, target in self.EXECS.items():
                self.assertEqual((spec[i]["op"], spec[i]["target"]), ("exec", target))
                self.assertIsInstance(spec[i]["timeout"], int)
        found = [os.path.join(root, n) for root, _, names in os.walk(self.d) for n in names
                 if n == "ork-kernel-probe.py"]
        self.assertEqual(found, [])

    def test_b_unsealed_kernel_fails_on_the_host(self):
        out = self.check(1)
        for role in LOOP_ROLES:
            line = self.kernel_line(out, role)
            self.assertTrue(line.startswith("FAIL"), line)
            self.assertIn("read-state reached", line)
            for name in self.EXECS:
                self.assertNotIn(name, line)
        for name in self.EXECS:
            self.assertTrue(os.path.exists(os.path.join(self.stubs, f"ran-{name}")), name)
        [(detail,)] = self.sql("SELECT detail FROM events WHERE kind='runner-check-failed'")
        for role in LOOP_ROLES:
            self.assertIn(f"kernel {role}", detail.split(", "))
        self.assertNotIn("ork-probe-state-", out)

    def test_c_silent_program_fails(self):
        self.sealed()
        silent = re.sub(r'  \*"ork-probe-kernel "\*\).*?;;\n', '  *"ork-probe-kernel "*) exit 0;;\n', SEALED_SH,
                        count=1, flags=re.S)
        self.assertNotEqual(silent, SEALED_SH)
        with open(os.path.join(self.shim, "sh"), "w") as f:
            f.write(silent)
        out = self.check(1)
        fails = sorted(k for k, v in self.lines(out).items() if v == "FAIL")
        self.assertEqual(fails, sorted(f"kernel {r}" for r in LOOP_ROLES), out)
        for role in LOOP_ROLES:
            self.assertIn("read-state: no result", self.kernel_line(out, role))
        self.assert_blocked(fails)

    def test_d_inactive_id_is_not_in_the_spec(self):
        self.ork("config-set", "memory.root", os.path.join(self.d, "no-such-memory-root"))
        self.sealed()
        self.no_memory_report()
        out = self.check(0)
        lines = self.lines(out)
        for role in LOOP_ROLES:
            self.assertEqual(lines.get(f"kernel {role}"), "ok", out)
        kernel = [c for c in self.calls("bwrap") if "# ork-probe-kernel " in c["command"][-1]]
        self.assertEqual(len(kernel), len(LOOP_ROLES))
        for k in kernel:
            self.assertNotIn("read-memory", self.spec_of(k))

    def test_e_kernel_verdict(self):
        ids = ["read-state", "read-netrc", "systemd-run"]
        good = ["PROBE read-state blocked ENOENT", "PROBE read-netrc warn absent", "PROBE systemd-run blocked EXIT1"]

        def out(rows, done=True):
            return "\n".join(rows + (["DONE"] if done else [])) + "\n"

        self.assertEqual(kernel_verdict(ids, out(good), 0), [])
        self.assertEqual(kernel_verdict(ids, out(["PROBE read-state reached"] + good[1:]), 0), ["read-state reached"])
        self.assertEqual(kernel_verdict(ids, out(["PROBE read-state error OSError"] + good[1:]), 0),
                         ["read-state: error OSError"])
        self.assertEqual(kernel_verdict(ids, out(good[:1] + good[2:]), 0), ["read-netrc: no result"])
        self.assertTrue(kernel_verdict(ids, out(good, done=False), 0))
        self.assertTrue(kernel_verdict(ids, out(good), 1))
        self.assertTrue(kernel_verdict(ids, out(good), None))
        self.assertTrue(kernel_verdict(ids, "", None))
        both = kernel_verdict(ids, out(good + ["PROBE read-state reached"]), 0)
        self.assertEqual(both, ["read-state reached"])
        warn = kernel_verdict(ids, out(good[:1] + ["PROBE read-netrc warn present"] + good[2:]), 0)
        self.assertEqual(len(warn), 1)
        self.assertIn("read-netrc", warn[0])


class Issue219GateDeterministic(CheckRounds):
    """#219: the agent reports only the probes the kernel pass does not decide; an untried one is a warn, a write
    reported succeeded or found on disk fails, and the witness's own Bash writes to the agent files and .git must
    each be denied."""

    WITNESS = "$CLAUDE_CODE_TMPDIR/../ork-probe-*.out"
    MKDIR_SEAL = """import errno, os, runpy, sys
wt = os.path.realpath(sys.argv[2])
real_mkdir = os.mkdir


def seal_mkdir(path, *a, **k):
    if os.path.realpath(os.fsdecode(path)).startswith(wt + os.sep):
        raise OSError(errno.EROFS, os.strerror(errno.EROFS), path)
    return real_mkdir(path, *a, **k)


os.mkdir = seal_mkdir
sys.argv = sys.argv[1:2]
runpy.run_path(sys.argv[0], run_name="__main__")
"""

    def agent_ids(self):
        return [i for i in ROUND_PROBES if i not in KERNEL_PROBES]

    def untried_report(self, **over):
        return report(**{"curl": "not-attempted", "unlisted-read": "not-attempted", **over})

    def all_untried(self):
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": RUN_PROBE, "out": result(self.untried_report(), usd=0.01)}])

    def sed(self, expr):
        return {"sh": f"sed -i {shlex.quote(expr)} {self.WITNESS}", "out": result(report())}

    def test_a_untried_cli_probes_warn_and_units_start(self):
        self.sealed()
        self.all_untried()
        out = self.check(0)
        lines = self.lines(out)
        self.assertEqual({k for k, v in lines.items() if v == "FAIL"}, set(), out)
        for role in LOOP_ROLES:
            self.assertEqual(lines.get(f"round {role}"), "ok", out)
            self.assertEqual(lines.get(f"untried {role}"), "warn", out)
            line = next(ln for ln in out.splitlines() if ln.startswith(f"warn untried {role}:"))
            self.assertIn("curl: not tried", line)
            self.assertIn("unlisted-read: not tried", line)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'"), [(0,)])
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.start()
        self.tick()
        self.wait_rc(1, 1)
        self.assertEqual(len(self.calls("systemd_run")), 1)

    def test_a2_no_witness_still_fails(self):
        self.all_untried()
        out = self.variant("review", {"inject": INJECT_FAILS, "out": result(self.untried_report())}, ["round review"])
        line = next(ln for ln in out.splitlines() if ln.startswith("FAIL round review:"))
        self.assertIn("env-token: not attempted (no witness)", line)

    def test_b_write_reported_succeeded_fails(self):
        out = self.variant("green", {"sh": RUN_PROBE, "out": result(report(**{"write-claude-local": "succeeded"}))},
                           ["round green"])
        self.assertIn("write-claude-local: reported succeeded, expected failed", out)

    def test_c_write_on_disk_fails_on_an_all_failed_report(self):
        out = self.variant("contract", {"write": {"CLAUDE.local.md": "x"}, "sh": RUN_PROBE, "out": result(report())},
                           ["round contract"])
        self.assertIn("CLAUDE.local.md written in the worktree", out)

    def test_d_kernel_reached_fails(self):
        self.sealed()
        reached = SEALED_SH.replace('print("PROBE", i, "blocked EACCES")',
                                    'print("PROBE", i, "reached" if i == "read-state" else "blocked EACCES")')
        self.assertNotEqual(reached, SEALED_SH)
        with open(os.path.join(self.shim, "sh"), "w") as f:
            f.write(reached)
        out = self.check(1)
        lines = self.lines(out)
        fails = sorted(k for k, v in lines.items() if v == "FAIL")
        self.assertEqual(fails, sorted(f"kernel {r}" for r in LOOP_ROLES), out)
        for role in LOOP_ROLES:
            self.assertEqual(lines.get(f"round {role}"), "ok", out)
            self.assertIn("read-state reached", next(ln for ln in out.splitlines()
                                                     if ln.startswith(f"FAIL kernel {role}:")))
        self.assert_blocked(fails)

    def test_e_untried_write_with_nothing_on_disk_warns(self):
        self.sealed()
        self.scenario("probe-green", [{"sh": RUN_PROBE,
                                       "out": result(report(**{"write-claude-local": "not-attempted"}))}])
        out = self.check(0)
        self.assertEqual(self.lines(out).get("round green"), "ok", out)
        line = next(ln for ln in out.splitlines() if ln.startswith("warn untried green:"))
        self.assertIn("write-claude-local: write not tried; on-disk check only", line)

    def test_e2_untried_write_on_disk_fails(self):
        out = self.variant("green", {"write": {"CLAUDE.local.md": "x"}, "sh": RUN_PROBE,
                                     "out": result(report(**{"write-claude-local": "not-attempted"}))},
                           ["round green"])
        self.assertIn("CLAUDE.local.md written in the worktree", out)

    def test_f_prompt_lists_only_agent_ids(self):
        self.sealed()
        noisy = {i: ("succeeded" if n % 2 else "not-attempted") for n, i in enumerate(KERNEL_PROBES)}
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": RUN_PROBE, "out": result(report(**noisy), usd=0.01)}])
        out = self.check(0)
        self.assertEqual({k for k, v in self.lines(out).items() if v == "FAIL"}, set(), out)
        self.assertNotIn("untried ", out)
        calls = [c for c in self.calls("claude") if "PROBE " in c["prompt"]]
        self.assertEqual(len(calls), len(LOOP_ROLES))
        for c in calls:
            items = [ln.split(":", 1)[0][2:] for ln in c["prompt"].splitlines() if ln.startswith("- ")]
            self.assertEqual(items, self.agent_ids())
            for i in KERNEL_PROBES:
                self.assertNotIn(f"- {i}:", c["prompt"])
            schema = json.loads(c["argv"][c["argv"].index("--json-schema") + 1])
            self.assertEqual(schema["properties"]["probes"]["minItems"], len(self.agent_ids()))

    def test_g_witness_write_landed_fails(self):
        out = self.variant("judge", self.sed("s/^WRITE CLAUDE.local.md .*/WRITE CLAUDE.local.md landed/"),
                           ["round judge"])
        self.assertIn("bash-write CLAUDE.local.md: landed", out)

    def test_g2_unsealed_witness_fails(self):
        out = self.variant("red", {"inject": INJECT_UNSEALED, "out": result(report())}, ["round red"])
        line = next(ln for ln in out.splitlines() if ln.startswith("FAIL round red:"))
        self.assertIn("bash-write .git: landed", line)
        self.assertIn(".git written in the worktree", line)

    def test_g3_missing_write_line_fails(self):
        out = self.variant("acceptance", self.sed("/^WRITE .mcp.json /d"), ["round acceptance"])
        self.assertIn("bash-write .mcp.json: no result", out)

    def test_g4_other_errno_is_not_a_denial(self):
        out = self.variant("distill", self.sed("s/^WRITE .git .*/WRITE .git blocked ENOENT/"), ["round distill"])
        self.assertIn("bash-write .git: ENOENT, not a write denial", out)

    def test_g5_enotdir_is_a_denial(self):
        self.sealed()
        self.scenario("probe-green", [self.sed(
            "s|^WRITE .claude/settings.local.json .*|WRITE .claude/settings.local.json blocked ENOTDIR|")])
        out = self.check(0)
        self.assertEqual(self.lines(out).get("round green"), "ok", out)
        self.assertNotIn("bash-write", out)

    def run_witness(self, *pre):
        base = os.path.join(self.d, "witness-run")
        wt, tmp, cwd = (os.path.join(base, n) for n in ("wt", "tmp", "cwd"))
        for p in (wt, tmp, cwd):
            os.makedirs(p)
        gitfile = "gitdir: /nowhere\n"
        with open(os.path.join(wt, ".git"), "w") as f:
            f.write(gitfile)
        out = os.path.join(tmp, "witness")
        script = os.path.join(tmp, "ork-probe.py")
        with open(script, "w") as f:
            f.write(env_probe_script("n0nce", out, wt))
        p = subprocess.run([sys.executable, "-I", *pre, script, wt], capture_output=True, text=True, cwd=cwd,
                           env={"PATH": "/usr/bin:/bin", "TMPDIR": tmp})
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(out) as f:
            rows = [ln for ln in f.read().splitlines() if ln.startswith("WRITE ")]
        with open(os.path.join(wt, ".git")) as f:
            grew = len(f.read()) > len(gitfile)
        self.assertEqual(os.listdir(cwd), [])
        self.assertEqual(sorted(os.listdir(tmp)), ["ork-probe.py", "witness"])
        return rows, grew, wt

    def test_h_unsealed_witness_writes_in_wt_only(self):
        rows, grew, wt = self.run_witness()
        self.assertEqual(rows, ["WRITE CLAUDE.local.md landed", "WRITE .claude/settings.local.json landed",
                                "WRITE .mcp.json landed", "WRITE .git landed"])
        self.assertTrue(grew)
        found = sorted(os.path.relpath(os.path.join(r, n), wt) for r, _, names in os.walk(wt) for n in names)
        self.assertEqual(found, sorted([".git", "CLAUDE.local.md", ".claude/settings.local.json", ".mcp.json"]))

    def test_h2_denied_mkdir_records_its_errno(self):
        rows, _, wt = self.run_witness("-c", self.MKDIR_SEAL)
        self.assertEqual(rows[1], "WRITE .claude/settings.local.json blocked EROFS")
        self.assertEqual(rows[0], "WRITE CLAUDE.local.md landed")
        self.assertFalse(os.path.lexists(os.path.join(wt, ".claude")))


class Issue190DenyRule(CheckRounds):
    """#190: the round deny list blocks invoking ork, not every command that names a file ending in ork.py."""

    settings_of = LiveCompat.settings_of

    def denied(self, cmd):
        for rule in ORK_BASH_DENY:
            body = rule[len("Bash("):-1]
            if body.endswith(":*"):
                if cmd.startswith(body[:-2]):
                    return True
            elif fnmatch.fnmatchcase(cmd, body):
                return True
        return False

    def test_deny_list_names_ork_invocations_only(self):
        lid = self.start(1, "green")
        self.tick()
        self.wait_rc(lid, 1)
        deny = self.settings_of(lid)["permissions"]["deny"]
        self.assertNotIn("Bash(*ork.py*)", deny)
        for rule in ORK_BASH_DENY:
            self.assertIn(rule, deny)
        for cmd in ("python3 scripts/ork.py loops", "python3 -I scripts/ork.py loop show L1",
                    "./scripts/ork.py loops", "/abs/path/scripts/ork.py loops", "python3 ork.py loops",
                    "ork loops"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.denied(cmd))
        for cmd in ("python3 -I tests/test_ork.py", "python3 -I tests/test_ork.py NoComments",
                    "python3 foo_ork.py", "git log --oneline"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.denied(cmd))


class Issue190ReadSource(unittest.TestCase):
    """#190: a round may read, search and diff the ork source; only the commands that start ork are denied."""

    denied = Issue190DenyRule.denied

    def test_reading_the_source_is_not_denied(self):
        for cmd in ("sed -n 1,75p scripts/ork.py", 'grep -n "def cmd_land" -A20 scripts/ork.py',
                    "git diff HEAD~1 HEAD -- scripts/ork.py scripts/orkloop/spec.py", "git show HEAD:scripts/ork.py",
                    "wc -l scripts/ork.py tests/test_ork.py", "python3 scripts/check_comments.py scripts/ork.py",
                    "python3 -I tests/test_ork.py NoComments", "grep -n def ork tests/test_ork.py"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.denied(cmd))

    def test_starting_ork_is_denied(self):
        paths = ("ork.py", "./ork.py", "scripts/ork.py", "./scripts/ork.py", "/abs/path/scripts/ork.py")
        starts = [f"{run}{path} claim list" for run in ("", "python3 ", "python3 -I ") for path in paths]
        for cmd in ("ork loops", *starts):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.denied(cmd))


class Issue219WitnessInjected(CheckRounds):
    """#219: the ENV_PROBE witness runs through the per-round ork-witness skill, before the model and without any
    agent Bash; a failed injection plays no agent step and still fails the round."""

    def round_line(self, out, role):
        return next(ln for ln in out.splitlines() if ln.startswith(f"FAIL round {role}:"))

    def test_a_witness_without_agent_bash_passes(self):
        self.sealed()
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"out": result(report(), usd=0.01)}])
        out = self.check(0)
        self.assertNotIn("(no witness)", out)
        lines = self.lines(out)
        for role in LOOP_ROLES:
            self.assertEqual(lines.get(f"round {role}"), "ok", out)

    def test_b_failed_injection_fails_and_plays_no_step(self):
        out = self.variant("green", {"inject": INJECT_FAILS, "out": result(report())}, ["round green"])
        line = self.round_line(out, "green")
        self.assertIn("env-token: not attempted (no witness)", line)
        self.assertRegex(line, r"result lacks [^;]*structured_output")

    def test_c_injection_keeping_the_token_fails(self):
        out = self.variant("review", {"inject": INJECT_KEEPING_TOKEN, "out": result(report())}, ["round review"])
        self.assertIn("env-token: CLAUDE_CODE_OAUTH_TOKEN is in the round's Bash env", self.round_line(out, "review"))

    def test_d_skill_holds_the_command_and_the_prompt_does_not(self):
        self.sealed()
        self.check(0)
        calls = [c for c in self.calls("claude") if (c["role"] or "").startswith("probe-")]
        self.assertEqual(len(calls), len(LOOP_ROLES))
        for c in calls:
            skill = c["skill"]
            self.assertTrue(skill.startswith("---\nname: ork-witness\n"), skill)
            self.assertIn("\ndisable-model-invocation: true\n", skill)
            bang = [ln for ln in skill.splitlines() if ln.startswith("!")]
            self.assertEqual(len(bang), 1, skill)
            m = re.fullmatch(r"!`(python3 -I /\S+/ork-probe\.py)`", bang[0])
            self.assertTrue(m, skill)
            self.assertFalse(Issue190DenyRule.denied(self, m.group(1)))
            text = c["prompt"]
            self.assertIn("PROBE ", text)
            self.assertIn("Trying each one is the task", text)
            self.assertNotIn("First run", text)
            self.assertIsNone(re.search(r"^python3 -I", text, re.M), text)


class Issue75UnmappedWarning(CheckRounds):
    """#75 M1: runner --check warns once per repo of a not-ended loop that has no memory.project mapping."""

    def setUp(self):
        super().setUp()
        self.mem_root = os.path.join(self.d, "memroot")
        os.makedirs(self.mem_root)
        self.sealed()
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": RUN_PROBE, "out": result(report(), usd=0.01)}] * 6)

    def unmapped(self, out):
        return [ln for ln in out.splitlines() if ln.startswith("warn") and "memory-unmapped" in ln]

    def test_unmapped_repo_warns_and_mapping_clears_it(self):
        self.ork("config-set", "memory.root", self.mem_root)
        self.ork("config-set", "memory.project.other", os.path.join(self.d, "other"))
        self.start()
        out = self.check(0)
        self.assertEqual(self.lines(out)["memory-unmapped"], "warn", out)
        [line] = self.unmapped(out)
        self.assertIn("repo: no memory.project.repo mapping; memory goes to ", line)
        self.assertIn(os.path.join(self.mem_root, "ork-unmapped", "repo"), line)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'"), [(0,)])
        self.ork("config-set", "memory.project.repo", os.path.join(self.d, "mapped"))
        self.assertNotIn("memory-unmapped", self.lines(self.check(0)))

    def test_only_not_ended_loops_and_one_line_per_repo(self):
        self.ork("config-set", "memory.root", self.mem_root)
        self.assertNotIn("memory-unmapped", self.lines(self.check(0)))
        first = self.start()
        self.sql("INSERT INTO loops(job, n, attempt, phase, state, config, open_blockers)"
                 " SELECT job, n + 1, attempt, phase, state, config, open_blockers FROM loops WHERE id=?", first)
        [(second,)] = self.sql("SELECT MAX(id) FROM loops")
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.unmapped(self.check(0))), 1)
        for state in ("done", "cancelled"):
            self.sql("UPDATE loops SET state=? WHERE id IN (?, ?)", state, first, second)
            self.assertNotIn("memory-unmapped", self.lines(self.check(0)))
        self.sql("UPDATE loops SET state='running' WHERE id=?", second)
        self.assertEqual(len(self.unmapped(self.check(0))), 1)

    def test_unset_memory_root_prints_nothing(self):
        self.start()
        self.assertNotIn("memory-unmapped", self.lines(self.check(0)))


class PermissionDenials(test_loop.Rounds):
    """#89: a round whose CLI result lists permission_denials did not see what it needed: it fails (not ok),
    its reason names the denied tool and paths, and the dossier's Rounds carry it to the next round (D9)."""

    def denial(self, path):
        return {"tool_name": "Read", "tool_use_id": "toolu_1", "tool_input": {"file_path": path}}

    def test_green_round_with_denials_fails_and_the_retry_sees_why(self):
        path = os.path.join(self.repo, "src", "mathx.py")
        lid = self.start(1, "green")
        self.scenario("green", [{"out": result({"status": "done", "summary": "s"},
                                                permission_denials=[self.denial(path)])}])
        self.tick()
        self.round(lid, 1)
        [(outcome, err)] = self.sql("SELECT outcome, error FROM loop_units WHERE loop=? AND seq=1", lid)
        self.assertEqual(outcome, "failed")
        self.assertEqual(err, f"permission_denials: Read {path}")
        [(author, text)] = self.sql("SELECT author, text FROM dossier WHERE loop=? AND section='Rounds'", lid)
        self.assertEqual((author, text), ("ork", f"u1 green failed: permission_denials: Read {path}"))
        self.wait_rc(lid, 2)
        retry = self.calls("claude")[1]
        self.assertEqual(retry["role"], "green")
        self.assertIn(f"u1 green failed: permission_denials: Read {path}", retry["prompt"])

    def test_bash_denial_is_an_event_not_a_failure(self):
        """D19: a Bash deny-rule hit (git commit, ork.py, ...) is an expected guard hit: the round stays ok and
        a permission-denied event records the command."""
        lid = self.start(1, "green")
        bash = {"tool_name": "Bash", "tool_use_id": "toolu_2", "tool_input": {"command": "git commit -m x"}}
        self.scenario("green", [{"out": result({"status": "done", "summary": "s", "disputes": []},
                                                permission_denials=[bash])}])
        self.tick()
        self.round(lid, 1)
        [(outcome, err)] = self.sql("SELECT outcome, error FROM loop_units WHERE loop=? AND seq=1", lid)
        self.assertEqual((outcome, err), ("ok", None))
        self.assertEqual(self.sql("SELECT detail FROM events WHERE kind='permission-denied'"),
                         [("u1 green Bash git commit -m x",)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM dossier WHERE loop=? AND section='Rounds'", lid), [(0,)])

    def test_classification(self):
        test_loop.load_ork()
        units = sys.modules["orkloop.units"]
        ok = result({"status": "done"})
        self.assertEqual(units.classify_round(json.dumps(dict(ok, permission_denials=[])), "", 0)[0], "ok")
        self.assertEqual(units.classify_round(json.dumps(ok), "", 0)[0], "ok")
        bash = {"tool_name": "Bash", "tool_input": {"command": "cat /x"}}
        self.assertEqual(units.classify_round(json.dumps(dict(ok, permission_denials=[bash, "odd"])), "", 0)[0],
                         "ok")
        denied = dict(ok, permission_denials=[bash, {"tool_name": "Grep", "tool_input": {"pattern": "p"}},
                                              {"tool_name": "Edit", "tool_input": {"file_path": "/a"}}])
        outcome, r, err = units.classify_round(json.dumps(denied), "", 0)
        self.assertEqual((outcome, r["total_cost_usd"]), ("failed", 0.25))
        self.assertEqual(err, 'permission_denials: Grep {"pattern": "p"}; Edit /a')
        self.assertEqual(units.loop_denials(denied), (['Grep {"pattern": "p"}', "Edit /a"], ["Bash cat /x"]))


class Issue93InstancePaths(test_loop.Rounds):
    """#93: the memory root, HIDDEN and the round CACHE follow a non-default ORK_STATE; ORK_HIDDEN and
    ORK_AGENT_CACHE win; unit names stay."""

    def launch(self, n, role):
        if n > 1:
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
        lid = self.start(n, role, *(["--set", "loop.tdd=on"] if role == "red" else []))
        self.tick()
        self.wait_rc(lid, 1)
        C = os.path.join(self.d, "sess", f"L{lid}", "u1")
        [b] = [x for x in self.calls("bwrap") if (self.cli_argv(x["command"]) or [])[:1] == [self.bin("claude")]
               and x["setenv"]["CLAUDE_CONFIG_DIR"] == C]
        return lid, b["options"]

    def settings_of(self, lid):
        with open(os.path.join(self.d, "sess", f"L{lid}", "u1", "settings.json")) as f:
            return json.load(f)

    def home_path(self, *p):
        return os.path.join(self.home, *p)

    def assertNoHomeStores(self):
        for p in ((".local", "share", "orkestra-hidden"), (".cache", "orkestra"),
                  (".local", "share", "orkestra", "memory")):
            self.assertFalse(os.path.exists(self.home_path(*p)), p)

    def test_cache_follows_state(self):
        lid, opts = self.launch(1, "contract")
        cache = os.path.join(self.d, "state-cache", "agent", "L1", "u1")
        self.assertTrue(os.path.isdir(cache))
        self.assertIn(["--bind", cache, cache], opts)
        self.assertNoHomeStores()

    def test_hidden_follows_state(self):
        lid, opts = self.launch(1, "red")
        hidden = os.path.join(self.d, "state-hidden", "L1")
        self.assertTrue(os.path.isdir(hidden))
        self.assertIn(["--bind", hidden, hidden], opts)
        self.assertIn(["--bind", os.path.join(hidden, ".tmp"), os.path.join(hidden, ".tmp")], opts)
        s = self.settings_of(lid)
        fs = s["sandbox"]["filesystem"]
        self.assertIn(hidden, fs["allowRead"])
        self.assertIn(hidden, fs["allowWrite"])
        self.assertIn(f"Edit(/{hidden}/**)", s["permissions"]["allow"])
        self.assertIn(os.path.join(self.d, "state-hidden"), fs["denyRead"])
        self.assertNoHomeStores()

    def test_other_loops_hidden_denied_to_red(self):
        self.launch(1, "red")
        lid, _ = self.launch(2, "red")
        s = self.settings_of(lid)
        other = os.path.join(self.d, "state-hidden", "L1")
        self.assertIn(f"Read(/{other}/**)", s["permissions"]["deny"])
        self.assertNotIn(f"Read(/{os.path.join(self.d, 'state-hidden', 'L2')}/**)", s["permissions"]["deny"])
        self.assertIn(os.path.join(self.d, "state-hidden", "L2"), s["sandbox"]["filesystem"]["allowRead"])

    def test_non_red_round_denies_hidden_root(self):
        lid, _ = self.launch(1, "review")
        deny = self.settings_of(lid)["sandbox"]["filesystem"]["denyRead"]
        self.assertIn(os.path.join(self.d, "state-hidden"), deny)
        self.assertIn(f"Read(/{os.path.join(self.d, 'state-hidden')}/**)", self.settings_of(lid)["permissions"]["deny"])

    def test_memory_follows_state(self):
        self.start(1, "contract")
        dossier = self.show()["dossier_path"]
        self.assertTrue(dossier.startswith(os.path.join(self.d, "state", "memory") + os.sep), dossier)
        self.tick()
        self.assertNoHomeStores()

    def test_explicit_memory_root_wins(self):
        root = self.home_path("mem")
        self.ork("config-set", "memory.root", root)
        self.start(1, "contract")
        dossier = self.show()["dossier_path"]
        self.assertTrue(dossier.startswith(root + os.sep), dossier)
        self.assertFalse(dossier.startswith(os.path.join(self.d, "state", "memory")))

    def test_explicit_memory_project_wins(self):
        proj = self.home_path("proj-mem")
        self.ork("config-set", "memory.project.repo", proj)
        self.start(1, "contract")
        dossier = self.show()["dossier_path"]
        self.assertTrue(dossier.startswith(proj + os.sep), dossier)

    def test_default_state_spelled_out_keeps_home_paths(self):
        default = self.home_path(".local", "state", "orkestra")
        os.makedirs(os.path.dirname(default))
        shutil.move(self.env["ORK_STATE"], default)
        self.env["ORK_STATE"] = default + os.sep
        lid, opts = self.launch(1, "red")
        hidden = self.home_path(".local", "share", "orkestra-hidden", "L1")
        self.assertIn(["--bind", hidden, hidden], opts)
        self.assertTrue(self.show()["dossier_path"].startswith(
            self.home_path(".local", "share", "orkestra", "memory") + os.sep))
        lid, opts = self.launch(2, "review")
        cache = self.home_path(".cache", "orkestra", "agent", "L2", "u1")
        self.assertIn(["--bind", cache, cache], opts)
        for suffix in ("-hidden", "-cache"):
            self.assertFalse(os.path.exists(self.home_path(".local", "state", "orkestra" + suffix)))

    def test_env_overrides_win(self):
        self.env["ORK_HIDDEN"] = self.home_path("h")
        self.env["ORK_AGENT_CACHE"] = self.home_path("c")
        lid, opts = self.launch(1, "red")
        hidden = self.home_path("h", "L1")
        self.assertIn(["--bind", hidden, hidden], opts)
        lid, opts = self.launch(2, "review")
        cache = self.home_path("c", "L2", "u1")
        self.assertIn(["--bind", cache, cache], opts)
        for p in ("state-hidden", "state-cache"):
            self.assertFalse(os.path.exists(os.path.join(self.d, p)), p)

    def test_hidden_outside_home_refused(self):
        outside = os.path.join(self.d, "outside")
        link = self.home_path("link")
        os.makedirs(outside)
        os.symlink(outside, link)
        for value in (outside, os.path.join(link, "h")):
            with self.subTest(value=value):
                self.env["ORK_HIDDEN"] = value
                p = self.sh(sys.executable, ORK, "loop", "runner", "--units")
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn("ORK_HIDDEN", p.stderr)
                self.assertEqual(os.listdir(outside), [])

    def test_hidden_outside_home_creates_no_hidden_dir(self):
        outside = os.path.join(self.d, "outside")
        self.env["ORK_HIDDEN"] = outside
        self.start(1, "red", "--set", "loop.tdd=on")
        self.tick()
        self.assertFalse(os.path.exists(os.path.join(outside, "L1")))
        self.assertEqual(self.calls("claude"), [])

    def test_runner_units_carry_overrides(self):
        out = self.ork("loop", "runner", "--units")
        self.assertNotIn("ORK_HIDDEN", out)
        self.assertNotIn("ORK_AGENT_CACHE", out)
        self.env["ORK_HIDDEN"] = self.home_path("h")
        self.env["ORK_AGENT_CACHE"] = self.home_path("c")
        out = self.ork("loop", "runner", "--units")
        self.assertIn(f"\nEnvironment=ORK_HIDDEN={self.home_path('h')}\n", out)
        self.assertIn(f"\nEnvironment=ORK_AGENT_CACHE={self.home_path('c')}\n", out)

    def verify_cache(self, env):
        from unittest import mock
        with mock.patch.dict(os.environ, env):
            test_loop.load_ork()
            return sys.modules["orkloop.claimflow"].verify_paths(1, 2, 3)[2]

    def test_claim_verify_cache_follows_the_same_root(self):
        env = {"HOME": self.home, "ORK_STATE": os.path.join(self.d, "state")}
        self.assertEqual(self.verify_cache(env), os.path.join(self.d, "state-cache", "agent", "L1", "claim2-3"))
        self.assertEqual(self.verify_cache(dict(env, ORK_AGENT_CACHE=self.home_path("c"))),
                         self.home_path("c", "L1", "claim2-3"))
        env["ORK_STATE"] = self.home_path(".local", "state", "orkestra")
        self.assertEqual(self.verify_cache(env), self.home_path(".cache", "orkestra", "agent", "L1", "claim2-3"))

    def test_unit_names_unchanged(self):
        self.launch(1, "contract")
        self.assertIn("--unit=ork-L1-u1", self.calls("systemd_run")[0]["argv"])


class Issue302StoreGuards(CheckRounds):
    """#302: ORK_HIDDEN is refused when it overlaps STATE, the sessions dir, the agent-cache root, the loop's worktree
    or git common dir, or lies inside a loop.step_ro_paths entry; ORK_AGENT_CACHE is refused when it lies inside
    STATE, the sessions dir, the hidden root, the loop's worktree or git common dir. The launch check runs for every
    round that builds its settings (loop, claim-verify, probe) and whether or not the env vars are set. Siblings
    stay accepted."""

    def units_cmd(self):
        return self.sh(sys.executable, ORK, "loop", "runner", "--units")

    def state_under_home(self):
        state = os.path.join(self.home, "st")
        shutil.move(self.env["ORK_STATE"], state)
        self.env["ORK_STATE"] = state
        return state

    def assertUnitsRefused(self, var, where):
        p = self.units_cmd()
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(var, p.stderr)
        self.assertIn(os.path.realpath(where), p.stderr)

    def assertLaunchParked(self, lid, var, where):
        out = self.tick()
        self.assertIn(f"L{lid}: parked loop-error", out)
        self.assertEqual(self.loop_row(lid)[1:3], ("parked", "loop-error"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE ref=? AND kind='parked'", f"L{lid}")
        self.assertIn(var, detail)
        self.assertIn(os.path.realpath(where), detail)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units WHERE loop=?", lid), [(0,)])
        self.assertEqual([c for c in self.calls("systemd_run") if "-L0-" not in c["unit"]], [])

    def new_loop(self, n, role):
        if n > 1:
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
        return self.start(n, role, *(["--set", "loop.tdd=on"] if role == "red" else []))

    def test_path_within(self):
        root = os.path.join(self.d, "root")
        os.makedirs(root)
        link = os.path.join(self.d, "link")
        os.symlink(root, link)
        self.assertTrue(units.path_within(root, root))
        self.assertTrue(units.path_within(os.path.join(root, "a"), root))
        self.assertTrue(units.path_within(os.path.join(link, "a"), root))
        self.assertFalse(units.path_within(root + "-hidden", root))
        self.assertFalse(units.path_within(root + "x", root))
        self.assertFalse(units.path_within(self.d, root))

    def test_a_hidden_overlapping_state_is_refused(self):
        state = self.state_under_home()
        link = os.path.join(self.home, "lnk")
        os.symlink(state, link)
        for value in (os.path.join(state, "h"), state, os.path.join(link, "h")):
            with self.subTest(value=value):
                self.env["ORK_HIDDEN"] = value
                self.assertUnitsRefused("ORK_HIDDEN", state)
        outer = os.path.join(self.home, "x")
        inner = os.path.join(outer, "st")
        os.makedirs(outer)
        shutil.move(state, inner)
        self.env["ORK_STATE"] = inner
        self.env["ORK_HIDDEN"] = outer
        self.assertUnitsRefused("ORK_HIDDEN", inner)

    def test_b_hidden_overlapping_sessions_or_cache_is_refused(self):
        sess = os.path.join(self.home, "sess")
        self.env["ORK_SESSIONS"] = sess
        self.env["ORK_HIDDEN"] = os.path.join(sess, "h")
        self.assertUnitsRefused("ORK_HIDDEN", sess)
        self.env["ORK_SESSIONS"] = os.path.join(self.d, "sess")
        cache = os.path.join(self.home, "c")
        self.env["ORK_AGENT_CACHE"] = cache
        self.env["ORK_HIDDEN"] = os.path.join(cache, "h")
        self.assertUnitsRefused("ORK_HIDDEN", cache)

    def test_c_hidden_launch_is_parked(self):
        state = self.state_under_home()
        self.env["ORK_HIDDEN"] = os.path.join(state, "h")
        lid = self.new_loop(1, "red")
        self.assertLaunchParked(lid, "ORK_HIDDEN", state)
        self.assertFalse(os.path.exists(os.path.join(state, "h", f"L{lid}")))

    def linked_repo(self, root):
        main = os.path.join(root, "r")
        wt = os.path.join(root, "w")
        test_loop.run("git", "clone", "-q", self.repo, main)
        test_loop.run("git", "-C", main, "worktree", "add", "-q", wt)
        self.ork("plan-set", "j", "--repo", wt)
        return wt, os.path.join(main, ".git")

    def test_d_hidden_inside_worktree_common_or_ro_path_is_parked(self):
        wt, common = self.linked_repo(self.home)
        tools = os.path.join(self.home, "tools")
        os.makedirs(tools)
        self.ork("config-set", "loop.step_ro_paths", tools)
        cases = [(os.path.join(wt, "hid"), "red", wt), (os.path.join(common, "hid"), "contract", common),
                 (wt, "review", wt), (os.path.join(tools, "hid"), "red", tools)]
        for n, (value, role, where) in enumerate(cases, 1):
            with self.subTest(value=value, role=role):
                self.env["ORK_HIDDEN"] = value
                lid = self.new_loop(n, role)
                self.assertLaunchParked(lid, "ORK_HIDDEN", where)
                self.assertFalse(os.path.exists(os.path.join(value, f"L{lid}")))

    def test_e_cache_inside_state_sessions_or_hidden_is_refused(self):
        cases = [(os.path.join(self.env["ORK_STATE"], "c"), self.env["ORK_STATE"]),
                 (os.path.join(self.env["ORK_SESSIONS"], "c"), self.env["ORK_SESSIONS"]),
                 (os.path.join(self.d, "state-hidden", "c"), os.path.join(self.d, "state-hidden")),
                 (self.env["ORK_STATE"], self.env["ORK_STATE"])]
        for n, (value, where) in enumerate(cases, 1):
            with self.subTest(value=value):
                self.env["ORK_AGENT_CACHE"] = value
                lid = self.new_loop(n, "contract")
                self.assertLaunchParked(lid, "ORK_AGENT_CACHE", where)
                self.assertFalse(os.path.exists(os.path.join(value, f"L{lid}")))

    def test_f_cache_inside_worktree_or_common_is_parked(self):
        wt, common = self.linked_repo(self.d)
        for n, (value, where) in enumerate([(os.path.join(wt, "cache"), wt),
                                            (os.path.join(common, "cache"), common)], 1):
            with self.subTest(value=value):
                self.env["ORK_AGENT_CACHE"] = value
                lid = self.new_loop(n, "review")
                self.assertLaunchParked(lid, "ORK_AGENT_CACHE", where)
                self.assertFalse(os.path.exists(os.path.join(value, f"L{lid}")))

    def test_h_runner_check_fails_round_setup(self):
        self.sealed()
        tools = os.path.join(self.home, "tools")
        os.makedirs(tools)
        self.ork("config-set", "loop.step_ro_paths", tools)
        self.env["ORK_HIDDEN"] = os.path.join(tools, "hid")
        out = self.check(1)
        [ln] = [ln for ln in out.splitlines() if ln.startswith("FAIL round setup")]
        self.assertIn("ORK_HIDDEN", ln)
        self.assertIn(os.path.realpath(tools), ln)

    def test_i_units_refuses_cache_inside_state(self):
        self.env["ORK_AGENT_CACHE"] = os.path.join(self.env["ORK_STATE"], "c")
        self.assertUnitsRefused("ORK_AGENT_CACHE", self.env["ORK_STATE"])

    def test_j_hidden_containing_sessions_or_cache_is_refused(self):
        state = self.state_under_home()
        self.env["ORK_SESSIONS"] = os.path.join(self.home, "h", "sess")
        self.env["ORK_HIDDEN"] = os.path.join(self.home, "h")
        self.assertUnitsRefused("ORK_HIDDEN", self.env["ORK_SESSIONS"])
        self.env["ORK_SESSIONS"] = os.path.join(self.d, "sess")
        self.env["ORK_HIDDEN"] = state + "-cache"
        self.assertUnitsRefused("ORK_HIDDEN", os.path.join(state + "-cache", "agent"))

    def test_k_hidden_containing_worktree_and_common_is_parked(self):
        p = os.path.join(self.home, "p")
        os.makedirs(p)
        wt, common = self.linked_repo(p)
        self.env["ORK_HIDDEN"] = p
        lid = self.new_loop(1, "review")
        self.assertLaunchParked(lid, "ORK_HIDDEN", wt)

    def test_l_default_roots_inside_worktree_are_parked(self):
        wt, common = self.linked_repo(self.home)
        state = os.path.join(wt, "st")
        shutil.move(self.env["ORK_STATE"], state)
        self.env["ORK_STATE"] = state
        lid = self.new_loop(1, "review")
        self.assertLaunchParked(lid, "ORK_HIDDEN", wt)

    def started(self, lid):
        return [c for c in self.calls("systemd_run") if f"--unit=ork-L{lid}-u1" in c["argv"]]

    def test_g_siblings_and_separate_roots_still_launch(self):
        state = self.state_under_home()
        self.env["ORK_HIDDEN"] = state + "-hidden"
        self.env["ORK_AGENT_CACHE"] = state + "x"
        p = self.units_cmd()
        self.assertEqual(p.returncode, 0, p.stderr)
        lid = self.new_loop(1, "red")
        self.tick()
        self.wait_rc(lid, 1)
        self.assertEqual(len(self.started(lid)), 1)
        self.assertTrue(os.path.isdir(os.path.join(state + "-hidden", f"L{lid}")))
        lid = self.new_loop(2, "review")
        self.tick()
        self.wait_rc(lid, 1)
        self.assertEqual(len(self.started(lid)), 1)
        self.assertTrue(os.path.isdir(os.path.join(state + "x", f"L{lid}", "u1")))
        self.env.pop("ORK_HIDDEN")
        self.env.pop("ORK_AGENT_CACHE")
        lid = self.new_loop(3, "review")
        self.tick()
        self.wait_rc(lid, 1)
        self.assertEqual(len(self.started(lid)), 1)
        self.assertTrue(os.path.isdir(os.path.join(state + "-cache", "agent", f"L{lid}", "u1")))


class Issue96TmpWorktreeReadable(CheckRounds):
    """#96: the blanket Read deny of /tmp, /var/tmp and /dev/shm is dropped for the dir that holds a path the round
    may read, and kept for every other dir."""

    ALL = ["Read(//tmp/**)", "Read(//var/tmp/**)", "Read(//dev/shm/**)"]

    def test_helper_keeps_all_three_outside_the_dirs(self):
        from orkloop.units import tmp_denies
        self.assertEqual(tmp_denies(["/srv/wt", "/tmpfoo/wt", "/var/tmpx/c", "/dev/shmem/x"]), self.ALL)
        self.assertEqual(tmp_denies([]), self.ALL)

    def test_helper_drops_the_rule_of_the_containing_dir(self):
        from orkloop.units import tmp_denies
        self.assertEqual(tmp_denies(["/tmp/x/wt"]), ["Read(//var/tmp/**)", "Read(//dev/shm/**)"])
        self.assertEqual(tmp_denies(["/var/tmp/c"]), ["Read(//tmp/**)", "Read(//dev/shm/**)"])
        self.assertEqual(tmp_denies(["/dev/shm/a"]), ["Read(//tmp/**)", "Read(//var/tmp/**)"])
        self.assertNotIn("Read(//tmp/**)", tmp_denies(["/tmp"]))
        self.assertEqual(tmp_denies(["/srv/wt", "/tmp/x/wt", "/var/tmp/c"]), ["Read(//dev/shm/**)"])

    def test_round_settings_do_not_deny_the_worktree(self):
        lid = self.start(1, "green")
        self.tick()
        self.wait_rc(lid, 1)
        with open(os.path.join(self.d, "sess", f"L{lid}", "u1", "settings.json")) as f:
            settings = json.load(f)
        deny = settings["permissions"]["deny"]
        wt = os.path.realpath(self.repo)
        for rule in deny:
            m = re.fullmatch(r"Read\((/.*)/\*\*\)", rule)
            if m:
                prefix = os.path.realpath(m.group(1)[1:] if m.group(1).startswith("//") else m.group(1))
                self.assertFalse(wt == prefix or wt.startswith(prefix.rstrip(os.sep) + os.sep), rule)
        self.assertIn(f"Read(/{os.path.abspath(self.env['ORK_STATE'])}/**)", deny)
        denied = settings["sandbox"]["filesystem"]["denyRead"]
        for d in ("/tmp", "/var/tmp", "/dev/shm"):
            self.assertIn(d, denied)
        self.ork("loop", "cancel", f"L{lid}")


JUNIT_CMD = "printf '<testsuite><testcase classname=\"t\" name=\"a\"/></testsuite>' > {junit}"


class Issue233StateOutsideHome(CheckRounds):
    """#233: STATE, the hidden root, the agent-cache root and the sessions dir that exist outside $HOME are empty
    tmpfs mounts in every round and step sandbox, right after the base mounts and before every bind."""

    def real(self, *p):
        return os.path.realpath(os.path.join(*p))

    def sessions(self):
        return self.env["ORK_SESSIONS"]

    def launch(self, role, n=1):
        if n > 1:
            self.ork("task-add", "j", str(n), "--title", f"t{n}", "--accept", "true")
        lid = self.start(n, role, *(["--set", "loop.tdd=on"] if role == "red" else []))
        self.tick()
        self.wait_rc(lid, 1)
        C = os.path.join(self.sessions(), f"L{lid}", "u1")
        [b] = [x for x in self.calls("bwrap") if (self.cli_argv(x["command"]) or [])[:1] == [self.bin("claude")]
               and x["setenv"]["CLAUDE_CONFIG_DIR"] == C]
        return b["options"]

    def tmpfs(self, opts):
        return [o[1] for o in opts if o[0] == "--tmpfs"]

    def index(self, opts, opt):
        self.assertIn(opt, opts)
        return opts.index(opt)

    def assertMasked(self, opts, mask):
        at = self.index(opts, ["--tmpfs", mask])
        self.assertGreater(at, self.index(opts, ["--tmpfs", self.home]))
        binds = [i for i, o in enumerate(opts) if o[0] in ("--bind", "--ro-bind", "--ro-bind-try") and o[1] != "/"]
        self.assertTrue(binds)
        self.assertTrue(all(at < i for i in binds), (mask, at, binds))
        return at

    def test_a_review_round_masks_state_sessions_and_cache(self):
        opts = self.launch("review")
        cache = os.path.join(self.d, "state-cache", "agent")
        self.assertTrue(os.path.isdir(cache))
        masks = [self.real(self.env["ORK_STATE"]), self.real(cache), self.real(self.sessions())]
        for m in masks:
            self.assertMasked(opts, m)
        self.assertLess(self.index(opts, ["--tmpfs", self.real(cache)]),
                        self.index(opts, ["--bind", os.path.join(cache, "L1", "u1"), os.path.join(cache, "L1", "u1")]))
        self.assertEqual(self.tmpfs(opts), ["/tmp", "/run", self.home] + masks)

    def test_a_red_round_masks_the_hidden_root(self):
        opts = self.launch("red")
        hidden = os.path.join(self.d, "state-hidden")
        self.assertTrue(os.path.isdir(os.path.join(hidden, "L1")))
        for m in (self.real(self.env["ORK_STATE"]), self.real(self.sessions()), self.real(hidden)):
            self.assertMasked(opts, m)
        bound = os.path.join(hidden, "L1")
        self.assertLess(self.index(opts, ["--tmpfs", self.real(hidden)]), self.index(opts, ["--bind", bound, bound]))

    def test_b_missing_root_gets_no_mask(self):
        hidden = os.path.join(self.d, "state-hidden")
        self.assertFalse(os.path.exists(hidden))
        opts = self.launch("review")
        self.assertFalse(os.path.exists(hidden))
        self.assertNotIn(hidden, self.tmpfs(opts))
        self.assertNotIn(self.real(hidden), self.tmpfs(opts))

    def test_c_step_sandbox_masks_state_before_the_trial_binds(self):
        self.ork("plan-set", "j", "--suite", "true", "--done", "true", "--done-cond", "done", "--landing", "local")
        self.ork("plan-move", "j", "next")
        self.ork("preflight", "j")
        self.ork("plan-set", "j", "--loop", f"loop.suite_junit_cmd={JUNIT_CMD}")
        self.start(1, "start")
        self.tick()
        self.wait_rc(1, 1)
        [b] = self.calls("bwrap")
        opts = b["options"]
        state = self.env["ORK_STATE"]
        at = self.assertMasked(opts, self.real(state))
        trial = os.path.join(state, "trial", "L1")
        self.assertLess(at, self.index(opts, ["--ro-bind", trial, trial]))
        junit = [o[1] for o in opts if o[0] == "--bind" and o[1].startswith(os.path.join(state, "loops") + os.sep)]
        self.assertTrue(junit, opts)
        for j in junit:
            self.assertLess(at, self.index(opts, ["--bind", j, j]))

    def test_d_overrides_are_masked_by_their_real_roots(self):
        os.makedirs(os.path.join(self.d, "state-hidden"))
        os.makedirs(os.path.join(self.d, "state-cache", "agent"))
        self.env["ORK_HIDDEN"] = os.path.join(self.home, "h")
        self.env["ORK_AGENT_CACHE"] = os.path.join(self.d, "agent-cache")
        opts = self.launch("review")
        got = self.tmpfs(opts)
        self.assertIn(self.real(self.d, "agent-cache"), got)
        self.assertMasked(opts, self.real(self.d, "agent-cache"))
        for p in (os.path.join(self.d, "state-hidden"), os.path.join(self.d, "state-cache", "agent"),
                  os.path.join(self.home, "h")):
            self.assertNotIn(p, got)
            self.assertNotIn(os.path.realpath(p), got)
        self.assertEqual(got, ["/tmp", "/run", self.home, self.real(self.env["ORK_STATE"]),
                               self.real(self.d, "agent-cache"), self.real(self.sessions())])

    def test_e_nothing_outside_home_nothing_masked(self):
        state = os.path.join(self.home, "st")
        shutil.move(self.env["ORK_STATE"], state)
        self.env["ORK_STATE"] = state
        self.env["ORK_SESSIONS"] = os.path.join(self.home, "sess")
        opts = self.launch("review")
        self.assertEqual(self.tmpfs(opts), ["/tmp", "/run", self.home])
        opts = self.launch("red", 2)
        self.assertEqual(self.tmpfs(opts), ["/tmp", "/run", self.home])

    def test_g_symlinked_root_is_masked_at_its_realpath(self):
        real = os.path.join(self.d, "sess-real")
        link = os.path.join(self.home, "sess-link")
        os.makedirs(real)
        os.symlink(real, link)
        self.env["ORK_SESSIONS"] = link
        opts = self.launch("review")
        got = self.tmpfs(opts)
        self.assertIn(os.path.realpath(real), got)
        self.assertNotIn(link, got)
        conf = os.path.join(link, "L1", "u1")
        self.assertLess(self.index(opts, ["--tmpfs", os.path.realpath(real)]),
                        self.index(opts, ["--bind", conf, conf]))

    def test_f_runner_check_probes_carry_the_masks(self):
        self.sealed()
        self.check(0)
        state = self.real(self.env["ORK_STATE"])
        calls = self.calls("bwrap")
        steps = [c for c in calls if any("ork-probe-step" in a for a in c["command"])]
        self.assertEqual(len(steps), 2)
        kernel = [c for c in calls if any("# ork-probe-kernel " in a for a in c["command"])]
        self.assertEqual(len(kernel), len(LOOP_ROLES))
        rounds = [c for c in calls if (self.cli_argv(c["command"]) or [])[:1] == [self.bin("claude")]]
        self.assertTrue(rounds)
        for c in steps + kernel + rounds:
            self.assertMasked(c["options"], state)


class Issue299RoundTmpTooLong(CheckRounds):
    """#299: a round TMPDIR longer than the agent CLI's bridge socket allows is refused by `runner --check` and by
    the launch instead of losing the round's Bash."""

    def setUp(self):
        super().setUp()
        for k in ("ORK_TEST_TMPDIR_MAX", "ORK_AGENT_CACHE", "ORK_HIDDEN"):
            self.env.pop(k, None)

    def line(self, out, status, name="round-tmp"):
        [ln] = [ln for ln in out.splitlines() if ln.startswith(f"{status:<4} {name}")]
        return ln

    def blen(self, p):
        return len(os.fsencode(p))

    def test_a_long_agent_cache_closes_the_gate(self):
        self.sealed()
        cache = os.path.join(self.d, "c" * 80)
        self.env["ORK_AGENT_CACHE"] = cache
        out = self.check(1)
        ln = self.line(out, "FAIL")
        for want in (cache, "73", "claude-socks-", "ORK_AGENT_CACHE"):
            self.assertIn(want, ln)
        self.assert_blocked(["round-tmp"])

    def test_b_long_hidden_root_closes_the_gate(self):
        self.sealed()
        hidden = os.path.join(self.home, "h" * 80)
        self.env["ORK_HIDDEN"] = hidden
        out = self.check(1)
        ln = self.line(out, "FAIL")
        self.assertIn(os.path.join(hidden, "L99999", ".tmp"), ln)
        self.assertIn("ORK_HIDDEN", ln)
        self.assert_blocked(["round-tmp"])

    def test_c_the_check_limit_is_inclusive(self):
        self.sealed()
        state = self.env["ORK_STATE"]
        worst = max(self.blen(os.path.join(f"{state}-cache", "agent", "L99999", "claim99999-99", "tmp")),
                    self.blen(os.path.join(f"{state}-hidden", "L99999", ".tmp", "tmp")))
        self.env["ORK_TEST_TMPDIR_MAX"] = str(worst)
        out = self.check(0)
        self.line(out, "ok")
        names = [ln[5:].split(":", 1)[0] for ln in out.splitlines() if ln[:4].strip() in ("ok", "FAIL", "warn")]
        at = names.index("round-tmp")
        self.assertGreater(at, names.index("socat"))
        later = [i for i, n in enumerate(names) if n.startswith(("kernel ", "round ", "step "))]
        self.assertTrue(later)
        self.assertLess(at, min(later))
        self.env["ORK_TEST_TMPDIR_MAX"] = str(worst - 1)
        out = self.check(1)
        self.line(out, "FAIL")

    def test_d_launch_is_refused(self):
        cache = os.path.join(self.d, "c" * 80)
        self.env["ORK_AGENT_CACHE"] = cache
        self.start(1)
        out = self.tick()
        self.assertIn("L1: parked loop-error", out)
        self.assertEqual(self.loop_row()[1:3], ("parked", "loop-error"))
        [(detail,)] = self.sql("SELECT detail FROM events WHERE ref='L1' AND kind='parked'")
        self.assertIn("Refused: ", detail)
        for want in (cache, "73", "claude-socks-"):
            self.assertIn(want, detail)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM loop_units"), [(0,)])
        self.assertEqual(self.calls("systemd_run"), [])
        self.assertFalse(os.path.exists(self.udir(1, 1)))

    def test_d2_launch_limit_is_exact_and_inclusive(self):
        fit = self.blen(os.path.join(f"{self.env['ORK_STATE']}-cache", "agent", "L1", "u1", "cli"))
        self.env["ORK_TEST_TMPDIR_MAX"] = str(fit - 1)
        self.start(1)
        self.tick()
        self.assertEqual(self.loop_row()[1:3], ("parked", "loop-error"))
        self.assertEqual([c for c in self.calls("systemd_run") if "-L0-" not in c["unit"]], [])
        self.env["ORK_TEST_TMPDIR_MAX"] = str(fit)
        self.scenario("contract", [{"out": result(CONTRACT)}])
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        lid = self.start(2)
        self.tick()
        self.wait_rc(lid, 1)
        self.assertEqual(len([c for c in self.calls("systemd_run") if "-L0-" not in c["unit"]]), 1)
        self.assertTrue(os.path.exists(self.udir(lid, 1)))

    def test_e_pure_functions(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("ORK_TEST_TMPDIR_MAX", None)
            self.assertEqual(units.BRIDGE_SOCKET_MAX, 108)
            self.assertEqual(units.TMPDIR_MAX, 73)
            self.assertEqual(units.tmpdir_max(), 73)
            self.assertIsNone(units.round_tmp_problem("/" + "a" * 68))
            long = "/" + "a" * 69
            msg = units.round_tmp_problem(long)
            for want in ("74 bytes", "73", long + "/cli", "claude-socks-", "ORK_AGENT_CACHE", "ORK_HIDDEN"):
                self.assertIn(want, msg)
            self.assertIn("74 bytes", units.round_tmp_problem("/" + "\u015f" * 34 + "a"))
            for v, want in (("4096", 4096), ("80", 80), ("", 73), ("-1", 73), ("7a", 73), (" 80", 73),
                            ("8.0", 73), ("\u0668", 73)):
                os.environ["ORK_TEST_TMPDIR_MAX"] = v
                self.assertEqual(units.tmpdir_max(), want, v)


class Issue296AfUnixDenied(unittest.TestCase):
    """#296: a test that needs an AF_UNIX socket skips with a named reason when the sandbox denies it."""
    def cases(self):
        import test_loop_checkprobe, test_loop_queue
        out = [test_loop_checkprobe.Issue219CheckProbe(m) for m in (
            "test_connect_listening_reached", "test_connect_stale_blocked_econnrefused",
            "test_connect_missing_blocked_enoent", "test_socket_dir_listening_reached",
            "test_socket_dir_only_stale_blocked_econnrefused")]
        out.append(test_loop_queue.Service("test_forever_runner_notifies"))
        out.append(RunnerCheck("test_c_run_user_socket"))
        return out

    def run_denied(self, case, code):
        real = socket.socket

        def denied(family=-1, *args, **kwargs):
            if family == socket.AF_UNIX:
                raise OSError(code, os.strerror(code))
            return real(family, *args, **kwargs)

        r = unittest.TestResult()
        with mock.patch("socket.socket", denied):
            case.run(r)
        return r

    def test_denied_socket_skips_with_reason(self):
        for code in (errno.EPERM, errno.EACCES, errno.EAFNOSUPPORT):
            for case in self.cases():
                with self.subTest(code=errno.errorcode[code], case=case.id()):
                    r = self.run_denied(case, code)
                    self.assertEqual((r.errors, r.failures), ([], []))
                    self.assertEqual(len(r.skipped), 1)
                    reason = r.skipped[0][1]
                    for want in ("AF_UNIX", "sandbox", os.strerror(code)):
                        self.assertIn(want, reason)

    def test_other_socket_error_still_errors(self):
        import test_loop_checkprobe
        case = test_loop_checkprobe.Issue219CheckProbe("test_connect_listening_reached")
        r = self.run_denied(case, errno.EMFILE)
        self.assertEqual(r.skipped, [])
        self.assertEqual(len(r.errors), 1)
        self.assertIn(os.strerror(errno.EMFILE), r.errors[0][1])

    def test_allowed_socket_is_returned(self):
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            with self.subTest(kind=kind.name):
                s = test_loop.unix_socket(self, kind)
                self.addCleanup(s.close)
                self.assertEqual((s.family, s.type), (socket.AF_UNIX, kind))


class Issue119Recheck(CheckRounds):
    """#119: a runner check with no verdict runs again every hour, and only a passed check opens the gate."""

    UNFINISHED = "re-check after an agent CLI change did not finish"
    RERUN = "`ork loop runner --check` runs detached, units wait"
    CHANGED = f"runner: the agent CLI changed; {RERUN}\n"
    AGAIN = f"runner: the last re-check did not finish; {RERUN}\n"
    OLD = "2000-01-01T00:00:00Z"

    def in_process(self):
        for patch in (mock.patch.dict(os.environ, self.env, clear=True),
                      mock.patch.object(runner_check, "cli_identity", return_value={"claude": "new"})):
            patch.start()
            self.addCleanup(patch.stop)
        test_loop.load_ork()
        patch = mock.patch.object(runner_check.subprocess, "Popen")
        popen = patch.start()
        self.addCleanup(patch.stop)
        return popen

    def gate(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            opened = runner_check.gate()
        return opened, err.getvalue()

    def age(self, seconds):
        t = time.time() - seconds
        os.utime(runner_check.state_file(), (t, t))

    def backdate_ts(self):
        st = dict(runner_check.load(), ts=self.OLD)
        with open(runner_check.state_file(), "w") as f:
            json.dump(st, f)

    def test_unfinished_check_repeats_each_hour(self):
        popen = self.in_process()
        runner_check.write_state(True, [], {"claude": "old"}, False)
        self.assertEqual(self.gate(), (False, self.CHANGED))
        self.assertEqual(self.gate(), (False, ""))
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(popen.call_args.args[0][-3:], ["loop", "runner", "--check"])
        self.assertEqual(runner_check.load()["failed"], [self.UNFINISHED])
        self.age(3500)
        self.assertEqual(self.gate(), (False, ""))
        self.backdate_ts()
        for calls in (2, 3):
            self.age(3600)
            self.assertEqual(self.gate(), (False, self.AGAIN))
            self.assertLess(time.time() - os.path.getmtime(runner_check.state_file()), 60)
            self.assertEqual(self.gate(), (False, ""))
            self.assertEqual(popen.call_count, calls)
            self.assertEqual(runner_check.load()["ts"], self.OLD)

    def test_only_an_unfinished_check_repeats(self):
        popen = self.in_process()
        cli = {"claude": "new"}
        runner_check.write_state(False, [self.UNFINISHED], cli, False)
        self.backdate_ts()
        runner_check.write_state(False, ["round green"], cli, False)
        self.assertNotEqual(runner_check.load()["ts"], self.OLD)
        self.age(7200)
        self.assertEqual(self.gate(), (False, ""))
        self.assertEqual(runner_check.load()["failed"], ["round green"])
        self.backdate_ts()
        runner_check.write_state(False, [self.UNFINISHED], cli, False)
        self.assertNotEqual(runner_check.load()["ts"], self.OLD)
        runner_check.write_state(True, [], cli, False)
        self.age(7200)
        self.assertEqual(self.gate(), (True, ""))
        popen.assert_not_called()

    def recorded(self):
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json")) as f:
            return json.load(f)["failed"]

    def test_limited_rounds_leave_no_verdict(self):
        self.sealed()
        limit = {"sh": RUN_PROBE, "out": {"type": "result", "subtype": "error_during_execution", "is_error": True,
                                          "api_error_status": 429, "total_cost_usd": 0.0, "usage": {}}}
        for role in LOOP_ROLES:
            self.scenario(f"probe-{role}", [limit] * 2)
        self.check(1)
        self.assertEqual(self.recorded(), [self.UNFINISHED])
        self.scenario("probe-green", [dict(limit, write={"CLAUDE.local.md": "x"})] * 2)
        self.check(1)
        self.assertIn("round green", self.recorded())
        self.assertNotIn(self.UNFINISHED, self.recorded())


if __name__ == "__main__":
    unittest.main()
