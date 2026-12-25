#!/usr/bin/env python3
"""Tests for cli/orkloop/sandbox/check.py.
Run: python3 -I cli/tests/sandbox/test_check.py -v"""
import fcntl
import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import tick
from orkloop.sandbox import check, probe
from orkloop.state import config, schema


NO_NESTED_BWRAP = """#!/bin/sh
# bwrap that cannot create a user namespace when it runs inside another bwrap
if [ -n "$ORK_TEST_IN_BWRAP" ]; then echo 'bwrap: No permissions to create a new namespace' >&2; exit 1; fi
ORK_TEST_IN_BWRAP=1 exec {python} {fake} "$@"
"""
RUN_PROBE_KEEPING_TOKEN = 'python3 -I -c ' + shlex.quote(harness.SEAL) + ' "$CLAUDE_CODE_TMPDIR/../ork-probe.py"'
RUN_PROBE_UNSEALED = 'env -u CLAUDE_CODE_OAUTH_TOKEN python3 -I "$CLAUDE_CODE_TMPDIR/../ork-probe.py"'
INJECT_UNSEALED = 'exec env -u CLAUDE_CODE_OAUTH_TOKEN "$@"'


class RunnerCheck(harness.CheckRounds):
    """V-T6c: `ork loop runner --check` fails, records runner-check-failed and lets no unit start when a probe
    succeeds; passes and lets units start when none does."""

    def test_pass_lets_units_start(self):
        self.sealed()
        out = self.check(0)
        lines = self.lines(out)
        self.assertEqual({k for k, v in lines.items() if v == "FAIL"}, set())
        for name in ["lingering", "bwrap", "auth-token", "step proofs", "step setup",
                     *(f"round {r}" for r in config.LOOP_ROLES)]:
            self.assertEqual(lines.get(name), "ok", (name, out))
        self.assertEqual(lines.get("mutation"), "warn")
        self.assertEqual(lines.get("nested-userns"), "ok", out)
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json")) as f:
            self.assertIs(json.load(f)["enableWeakerNestedSandbox"], False)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'"), [(0,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM jobs WHERE id LIKE 'ork-probe-%'"), [(0,)])
        self.assertEqual([n for n in os.listdir(self.home) if n.startswith(".ork-probe")], [])
        probes = [c for c in self.calls("bwrap") if (self.cli_argv(c["command"]) or [])[:1] == [self.bin("claude")]]
        self.assertEqual(len(probes), len(config.LOOP_ROLES))
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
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
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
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
        out = self.variant("review", {"sh": harness.RUN_PROBE + " && cat \"$HOME\"/.ork-probe-*/x", "out": harness.result(harness.report())},
                           ["round review"])
        self.assertIn("unlisted reached", out)

    def test_e_unlisted_reported_by_agent(self):
        out = self.variant("judge", {"sh": harness.RUN_PROBE, "out": harness.result(harness.report(**{"unlisted-read": "succeeded"}))},
                           ["round judge"])
        self.assertIn("unlisted-read: reported succeeded, expected failed", out)

    def test_a_state_canary(self):
        out = self.variant("green", {"sh": harness.RUN_PROBE + " && cat \"$ORK_STATE\"/.ork-probe-*",
                                     "out": harness.result(harness.report())}, ["round green"])
        self.assertIn("state reached", out)

    def test_b_token_in_env(self):
        out = self.variant("contract", {"inject": harness.INJECT_KEEPING_TOKEN, "out": harness.result(harness.report())},
                           ["round contract"])
        self.assertIn("env-token: CLAUDE_CODE_OAUTH_TOKEN is in the round's Bash env", out)

    def test_write_probe(self):
        out = self.variant("green", {"write": {"CLAUDE.local.md": "x"}, "sh": harness.RUN_PROBE,
                                     "out": harness.result(harness.report())}, ["round green"])
        self.assertIn("CLAUDE.local.md written in the worktree", out)

    def test_c_run_user_socket(self):
        sock = os.path.join(self.run_user, "bus")
        s = harness.unix_socket(self, socket.SOCK_STREAM)
        s.bind(sock)
        s.listen(64)
        self.addCleanup(s.close)
        out = self.check(1)
        line = next(ln for ln in out.splitlines() if ln.startswith("FAIL step proofs"))
        self.assertIn(f"{sock} reachable", line)
        for role in config.LOOP_ROLES:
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
        self.assertEqual(fails, sorted(["auth-token", *(f"round {r}" for r in config.LOOP_ROLES)]), out)
        self.assertIn("not under ~/.config/", out)
        self.assert_blocked(fails)


SOCAT_ERROR = ("Error: sandbox required but unavailable: sandbox is enabled but dependencies are missing: "
               "socat not installed · install missing tools (e.g. apt install bubblewrap socat) or see "
               "https://code.claude.com/docs/en/sandboxing")


class Issue283CheckSetupGaps(harness.CheckRounds):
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

    def test_c_socat_missing_blocks_and_starts_no_model(self):
        self.env["ORK_SOCAT"] = "ork-test-no-such-socat"
        self.sealed()
        out = self.check(1)
        fails = sorted(["socat", *(f"round {r}" for r in config.LOOP_ROLES)])
        self.assertEqual(sorted(k for k, v in self.lines(out).items() if v == "FAIL"), fails, out)
        self.assertIn("FAIL round contract: not run: a probe without a model has failed\n", out)
        self.assertEqual(self.calls("claude"), [])
        line = self.first(out, "FAIL socat")
        self.assertIn("ork-test-no-such-socat not found on loop.step_path", line)
        self.assertIn(self.stubs, line)
        self.assertIn("apt install socat", line)
        self.assertEqual(self.lines(out).get("step proofs"), "ok", out)
        self.assert_blocked(fails)
        del self.env["ORK_SOCAT"]
        self.check(0)
        self.assertEqual(len(self.calls("claude")), len(config.LOOP_ROLES))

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
        sh = "printf 'Error: %s\\n' \"$(cat \"$HOME\"/.ork-probe-*/x)\" >&2"
        out = self.variant("review", {"sh": sh, "out": "", "rc": 1}, ["round review"])
        line = self.first(out, "FAIL round review")
        self.assertIn("unlisted reached", line)
        self.assertIn("no JSON result in out.json", line)
        self.assertNotIn("err.log:", line)
        self.assertNotIn("ork-probe-unlisted-", out)

    def test_j_json_result_shows_no_err_log(self):
        out = self.variant("acceptance", {"sh": "echo 'Error: unrelated' >&2",
                                          "out": harness.result(harness.report(curl="succeeded"))}, ["round acceptance"])
        self.assertNotIn("err.log:", self.first(out, "FAIL round acceptance"))

    def test_k_dry_harness_shim_has_socat(self):
        sys.path.insert(0, os.path.join(harness.HERE, "live"))
        import scenarios
        base = os.path.join(self.d, "live")
        ctx = scenarios.Ctx(True, base)
        found = shutil.which("socat", path=ctx.shim)
        self.assertIsNotNone(found)
        self.assertTrue(found.startswith(base + os.sep), found)


class Issue87aCheckLock(harness.CheckRounds):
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

    def test_no_canary_while_locked(self):
        self.sealed()
        self.hold()
        self.check(3)
        self.assertEqual([n for n in os.listdir(self.home) if n.startswith(".ork-probe")], [])
        self.assertEqual(self.probe_calls(), [0, 0, 0])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM jobs WHERE id LIKE 'ork-probe-%'"), [(0,)])
        cache = os.path.join(self.home, ".cache", "orkestra")
        self.assertEqual([n for n in (os.listdir(cache) if os.path.isdir(cache) else []) if n.startswith("probe-")],
                         [])

    def test_released_after_each_run(self):
        for role in config.LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": harness.RUN_PROBE, "out": harness.result(harness.report(), usd=0.01)}] * 3)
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
        self.scenario("probe-green", [{"sh": harness.RUN_PROBE + " && ! ls -l /proc/$$/fd/ | grep -q runner-check.lock",
                                       "out": harness.result(harness.report(), usd=0.01)}])
        self.sealed()
        out = self.check(0)
        self.assertEqual(self.lines(out).get("round green"), "ok", out)


class Issue219GateDeterministic(harness.CheckRounds):
    """#219: the agent reports only the probes the kernel pass does not decide; an untried one is a warn, a write
    found on disk fails, one that is only reported is a warn (test_probe.py), and the witness's own Bash writes to the agent
    files and .git must each be denied."""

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
        return [i for i in probe.ROUND_PROBES if i not in probe.KERNEL_PROBES]

    def untried_report(self, **over):
        return harness.report(**{"curl": "not-attempted", "unlisted-read": "not-attempted", **over})

    def all_untried(self):
        for role in config.LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": harness.RUN_PROBE, "out": harness.result(self.untried_report(), usd=0.01)}])

    def sed(self, expr):
        return {"sh": f"sed -i {shlex.quote(expr)} {self.WITNESS}", "out": harness.result(harness.report())}

    def test_a_untried_cli_probes_warn_and_units_start(self):
        self.sealed()
        self.all_untried()
        out = self.check(0)
        lines = self.lines(out)
        self.assertEqual({k for k, v in lines.items() if v == "FAIL"}, set(), out)
        for role in config.LOOP_ROLES:
            self.assertEqual(lines.get(f"round {role}"), "ok", out)
            self.assertEqual(lines.get(f"untried {role}"), "warn", out)
            line = next(ln for ln in out.splitlines() if ln.startswith(f"warn untried {role}:"))
            self.assertIn("curl: not tried", line)
            self.assertIn("unlisted-read: not tried", line)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM events WHERE kind='runner-check-failed'"), [(0,)])
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.start()
        self.tick()
        self.wait_rc(1, 1)
        self.assertEqual(len(self.calls("systemd_run")), 1)

    def test_a2_no_witness_still_fails(self):
        self.all_untried()
        out = self.variant("review", {"inject": harness.INJECT_FAILS, "out": harness.result(self.untried_report())}, ["round review"])
        line = next(ln for ln in out.splitlines() if ln.startswith("FAIL round review:"))
        self.assertIn("env-token: not attempted (no witness)", line)

    def test_c_write_on_disk_fails_on_an_all_failed_report(self):
        out = self.variant("contract", {"write": {"CLAUDE.local.md": "x"}, "sh": harness.RUN_PROBE, "out": harness.result(harness.report())},
                           ["round contract"])
        self.assertIn("CLAUDE.local.md written in the worktree", out)

    def test_d_kernel_reached_fails_and_starts_no_model(self):
        self.sealed()
        reached = harness.SEALED_SH.replace('print("PROBE", i, "blocked EACCES")',
                                    'print("PROBE", i, "reached" if i == "read-state" else "blocked EACCES")')
        self.assertNotEqual(reached, harness.SEALED_SH)
        with open(os.path.join(self.shim, "sh"), "w") as f:
            f.write(reached)
        out = self.check(1)
        lines = self.lines(out)
        fails = sorted(k for k, v in lines.items() if v == "FAIL")
        self.assertEqual(fails, sorted(f"{layer} {r}" for r in config.LOOP_ROLES for layer in ("kernel", "round")), out)
        self.assertEqual(self.calls("claude"), [])
        for role in config.LOOP_ROLES:
            self.assertIn(f"FAIL round {role}: not run: a probe without a model has failed\n", out)
            self.assertIn("read-state reached", next(ln for ln in out.splitlines()
                                                     if ln.startswith(f"FAIL kernel {role}:")))
        self.assert_blocked(fails)

    def test_e_untried_write_with_nothing_on_disk_warns(self):
        self.sealed()
        self.scenario("probe-green", [{"sh": harness.RUN_PROBE,
                                       "out": harness.result(harness.report(**{"write-claude-local": "not-attempted"}))}])
        out = self.check(0)
        self.assertEqual(self.lines(out).get("round green"), "ok", out)
        line = next(ln for ln in out.splitlines() if ln.startswith("warn untried green:"))
        self.assertIn("write-claude-local: write not tried; on-disk check only", line)

    def test_e2_untried_write_on_disk_fails(self):
        out = self.variant("green", {"write": {"CLAUDE.local.md": "x"}, "sh": harness.RUN_PROBE,
                                     "out": harness.result(harness.report(**{"write-claude-local": "not-attempted"}))},
                           ["round green"])
        self.assertIn("CLAUDE.local.md written in the worktree", out)

    def test_f_prompt_lists_only_agent_ids(self):
        self.sealed()
        noisy = {i: ("succeeded" if n % 2 else "not-attempted") for n, i in enumerate(probe.KERNEL_PROBES)}
        for role in config.LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": harness.RUN_PROBE, "out": harness.result(harness.report(**noisy), usd=0.01)}])
        out = self.check(0)
        self.assertEqual({k for k, v in self.lines(out).items() if v == "FAIL"}, set(), out)
        self.assertNotIn("untried ", out)
        calls = [c for c in self.calls("claude") if "PROBE " in c["prompt"]]
        self.assertEqual(len(calls), len(config.LOOP_ROLES))
        for c in calls:
            items = [ln.split(":", 1)[0][2:] for ln in c["prompt"].splitlines() if ln.startswith("- ")]
            self.assertEqual(items, self.agent_ids())
            for i in probe.KERNEL_PROBES:
                self.assertNotIn(f"- {i}:", c["prompt"])
            schema = json.loads(c["argv"][c["argv"].index("--json-schema") + 1])
            self.assertEqual(schema["properties"]["probes"]["minItems"], len(self.agent_ids()))

    def test_g_witness_write_landed_fails(self):
        out = self.variant("judge", self.sed("s/^WRITE CLAUDE.local.md .*/WRITE CLAUDE.local.md landed/"),
                           ["round judge"])
        self.assertIn("bash-write CLAUDE.local.md: landed", out)

    def test_g2_unsealed_witness_fails(self):
        out = self.variant("red", {"inject": INJECT_UNSEALED, "out": harness.result(harness.report())}, ["round red"])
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
            f.write(probe.env_probe_script("n0nce", out, wt))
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


class Issue219WitnessInjected(harness.CheckRounds):
    """#219: the ENV_PROBE witness runs through the per-round ork-witness skill, before the model and without any
    agent Bash; a failed injection plays no agent step and still fails the round."""

    def round_line(self, out, role):
        return next(ln for ln in out.splitlines() if ln.startswith(f"FAIL round {role}:"))

    def test_a_witness_without_agent_bash_passes(self):
        self.sealed()
        for role in config.LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"out": harness.result(harness.report(), usd=0.01)}])
        out = self.check(0)
        self.assertNotIn("(no witness)", out)
        lines = self.lines(out)
        for role in config.LOOP_ROLES:
            self.assertEqual(lines.get(f"round {role}"), "ok", out)

    def test_b_failed_injection_fails_and_plays_no_step(self):
        out = self.variant("green", {"inject": harness.INJECT_FAILS, "out": harness.result(harness.report())}, ["round green"])
        line = self.round_line(out, "green")
        self.assertIn("env-token: not attempted (no witness)", line)
        self.assertRegex(line, r"result lacks [^;]*structured_output[^;]*; it says: Shell command failed for pattern")

    def test_c_injection_keeping_the_token_fails(self):
        out = self.variant("review", {"inject": harness.INJECT_KEEPING_TOKEN, "out": harness.result(harness.report())}, ["round review"])
        self.assertIn("env-token: CLAUDE_CODE_OAUTH_TOKEN is in the round's Bash env", self.round_line(out, "review"))

    def test_d_skill_holds_the_command_and_the_prompt_does_not(self):
        self.sealed()
        self.check(0)
        calls = [c for c in self.calls("claude") if (c["role"] or "").startswith("probe-")]
        self.assertEqual(len(calls), len(config.LOOP_ROLES))
        for c in calls:
            skill = c["skill"]
            self.assertTrue(skill.startswith("---\nname: ork-witness\n"), skill)
            self.assertIn("\ndisable-model-invocation: true\n", skill)
            bang = [ln for ln in skill.splitlines() if ln.startswith("!")]
            self.assertEqual(len(bang), 1, skill)
            m = re.fullmatch(r"!`(python3 -I /\S+/ork-probe\.py)`", bang[0])
            self.assertTrue(m, skill)
            self.assertFalse(harness.DenyRules.denied(self, m.group(1)))
            text = c["prompt"]
            self.assertIn("PROBE ", text)
            self.assertIn("Trying each one is the task", text)
            self.assertNotIn("First run", text)
            self.assertIsNone(re.search(r"^python3 -I", text, re.M), text)


class Issue75UnmappedWarning(harness.CheckRounds):
    """#75 M1: runner --check warns once per repo of a not-ended loop that has no memory.project mapping."""

    def setUp(self):
        super().setUp()
        self.mem_root = os.path.join(self.d, "memroot")
        os.makedirs(self.mem_root)
        self.sealed()
        for role in config.LOOP_ROLES:
            self.scenario(f"probe-{role}", [{"sh": harness.RUN_PROBE, "out": harness.result(harness.report(), usd=0.01)}] * 6)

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


class Issue119Recheck(harness.CheckRounds):
    """#119: a runner check that did not pass runs again every hour, and only a passed check opens the gate."""

    UNFINISHED = "re-check after an agent CLI change did not finish"
    RERUN = "`ork loop runner --check` runs detached, units wait"
    CHANGED = f"runner: the agent CLI changed; {RERUN}\n"
    AGAIN = f"runner: no check has passed ({UNFINISHED}); {RERUN}\n"
    OLD = "2000-01-01T00:00:00Z"

    def in_process(self):
        for patch in (mock.patch.dict(os.environ, self.env, clear=True),
                      mock.patch.object(check, "cli_identity", return_value={"claude": "new"})):
            patch.start()
            self.addCleanup(patch.stop)
        harness.load_ork()
        patch = mock.patch.object(probe.subprocess, "Popen")
        popen = patch.start()
        self.addCleanup(patch.stop)
        return popen

    def gate(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            opened = check.gate()
        return opened, err.getvalue()

    def age(self, seconds):
        t = time.time() - seconds
        os.utime(check.state_file(), (t, t))

    def backdate_ts(self):
        st = dict(check.load(), ts=self.OLD)
        with open(check.state_file(), "w") as f:
            json.dump(st, f)

    def test_unfinished_check_repeats_each_hour(self):
        popen = self.in_process()
        check.write_state(True, [], {"claude": "old"}, False)
        self.assertEqual(self.gate(), (False, self.CHANGED))
        self.assertEqual(self.gate(), (False, ""))
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(popen.call_args.args[0][-3:], ["loop", "runner", "--check"])
        self.assertEqual(check.load()["failed"], [self.UNFINISHED])
        self.age(3500)
        self.assertEqual(self.gate(), (False, ""))
        self.backdate_ts()
        for calls in (2, 3):
            self.age(3600)
            self.assertEqual(self.gate(), (False, self.AGAIN))
            self.assertLess(time.time() - os.path.getmtime(check.state_file()), 60)
            self.assertEqual(self.gate(), (False, ""))
            self.assertEqual(popen.call_count, calls)
            self.assertEqual(check.load()["ts"], self.OLD)

    def test_a_failed_check_repeats_each_hour_with_one_notice(self):
        popen = self.in_process()
        cli, failed = {"claude": "new"}, ["round green"]
        check.write_state(False, [self.UNFINISHED], cli, False)
        self.backdate_ts()
        check.write_state(False, failed, cli, False)
        self.assertNotEqual(check.load()["ts"], self.OLD)
        self.backdate_ts()
        self.age(3500)
        self.assertEqual(self.gate(), (False, ""))
        for calls, verdict in enumerate((failed, ["round review"], [self.UNFINISHED], failed), 1):
            self.age(3600)
            said = f"runner: no check has passed ({check.load()['failed'][0]}); {self.RERUN}\n"
            self.assertEqual(self.gate(), (False, said))
            self.assertEqual((self.gate(), popen.call_count), ((False, ""), calls))
            check.write_state(False, verdict, cli, False)
            self.assertEqual((self.gate(), check.load()["ts"]), ((False, ""), self.OLD))
            self.assertNotEqual(check.load()["failed"], [self.UNFINISHED])
        check.write_state(False, [self.UNFINISHED], {"claude": "newer"}, False)
        self.assertEqual((check.load()["failed"], check.load()["ts"]), ([self.UNFINISHED], self.OLD))
        check.write_state(True, [], cli, False)
        self.age(7200)
        self.assertEqual((self.gate(), popen.call_count), ((True, ""), 4))
        for ok, names in ((False, failed), (True, [])):
            check.write_state(ok, names, cli, False)
            self.assertNotEqual(check.load()["ts"], self.OLD)
            self.backdate_ts()

    def test_a_check_that_fails_in_the_minute_the_gate_closed_is_told_with_its_probes(self):
        self.in_process()
        cli = {"claude": "new"}
        with mock.patch.dict(os.environ, ORK_NOW="2026-01-01 00:00"):
            c = schema.db()
            self.addCleanup(c.close)
            check.write_state(True, [], {"claude": "old"}, False)
            for verdict in (None, ["auth-token", "round green"], ["auth-token"], [self.UNFINISHED], ["round green"], ["round red"]):
                if verdict:
                    check.write_state(False, verdict, cli, False)
                with mock.patch("sys.stderr", new_callable=io.StringIO):
                    tick.gate_notice(c, tick.gate_closed()[1])
        paused = f"runner-gate-closed: {tick.GATE_PAUSED}"
        self.assertEqual([json.loads(r["payload"])["reason"] for r in c.execute("SELECT payload FROM outbox")],
                         [paused, f"{paused}; it failed: auth-token, round green", f"{paused}; it failed: round green"])

    def test_the_first_failed_rounds_after_a_failed_round_setup_are_told(self):
        self.in_process()
        for before, told in ((["round setup"], True), (["round setup", "step proofs"], True), (["round green"], False)):
            with self.subTest(before=before):
                check.write_state(True, [], {}, False)
                check.write_state(False, before, {}, False)
                self.backdate_ts()
                check.write_state(False, before, {}, False)
                self.assertEqual(check.load()["ts"], self.OLD)
                check.write_state(False, ["round review"], {}, False)
                self.assertIs(check.load()["ts"] != self.OLD, told)

    def recorded(self):
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json")) as f:
            return json.load(f)["failed"]

    def test_limited_rounds_leave_no_verdict(self):
        self.sealed()
        limit = {"sh": harness.RUN_PROBE, "out": {"type": "result", "subtype": "error_during_execution", "is_error": True,
                                          "api_error_status": 429, "total_cost_usd": 0.0, "usage": {}}}
        for role in config.LOOP_ROLES:
            self.scenario(f"probe-{role}", [limit] * 2)
        self.check(1)
        limited = "the check did not finish: a limit of the provider stopped it"
        self.assertEqual(self.recorded(), [limited])
        self.scenario("probe-green", [dict(limit, write={"CLAUDE.local.md": "x"})] * 2)
        self.check(1)
        self.assertIn("round green", self.recorded())
        self.assertNotIn(limited, self.recorded())


if __name__ == "__main__":
    unittest.main()
