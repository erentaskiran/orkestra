#!/usr/bin/env python3
"""Tests for scripts/orkloop/sandbox/isolation.py.
Run: python3 -I tests/sandbox/test_isolation.py -v"""
import glob
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.round import dirs, launch, prompt
from orkloop.sandbox import isolation, probe
from orkloop.state import config, core


H = "/home/u"
RO = ["~/.local/bin", "/opt/tools"]


def step(kind, **kw):
    args = dict(home=H, git_common="/repo/.git", ro_paths=RO, path="/usr/bin:/bin", pkg="/s/pkgcache/r",
                junit_dir="/s/junit", trial2="/s/trial2")
    args.update(kw)
    return isolation.step_bwrap_argv(kind, "/s/trial", **args)


def rnd(role, **kw):
    args = dict(home=H, git_common="/repo/.git", ro_paths=RO, claude_paths=["~/.local/share/claude"],
                cache="/c/cache", config_dir="/c/conf", hidden_dir="/h/L1", env={"HOME": H, "LANG": "C.UTF-8"})
    args.update(kw)
    return isolation.round_bwrap_argv(role, "/w/tree", **args)


def triples(argv, flag):
    """The (src, dst) pairs following each occurrence of `flag`."""
    return [(argv[i + 1], argv[i + 2]) for i, a in enumerate(argv) if a == flag]


def has_pair(argv, a, b):
    return any(argv[i] == a and argv[i + 1] == b for i in range(len(argv) - 1))


class StepArgv(unittest.TestCase):
    def test_common_flags_every_kind(self):
        for kind in isolation.STEP_KINDS:
            a = step(kind)
            self.assertEqual(a[0], "bwrap")
            for flag in ("--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
                         "--unshare-uts", "--unshare-cgroup-try", "--clearenv"):
                self.assertIn(flag, a, kind)
            self.assertTrue(has_pair(a, "--cap-drop", "ALL"), kind)
            self.assertTrue(has_pair(a, "--tmpfs", "/run"), kind)
            self.assertTrue(has_pair(a, "--tmpfs", H), kind)
            self.assertTrue(has_pair(a, "--tmpfs", "/tmp"), kind)
            self.assertIn(("/", "/"), triples(a, "--ro-bind"), kind)
            self.assertIn(("/repo/.git", "/repo/.git"), triples(a, "--ro-bind"), kind)
            self.assertEqual(a[-3:], ["--", "sh", "-c"], kind)

    def test_unshare_net_except_setup(self):
        for kind in ("suite", "hidden", "mutation", "proofs"):
            self.assertIn("--unshare-net", step(kind), kind)
        self.assertNotIn("--unshare-net", step("setup"))

    def test_dns_only_for_setup(self):
        dns = ("/run/systemd/resolve", "/run/systemd/resolve")
        self.assertIn(dns, triples(step("setup"), "--ro-bind-try"))
        for kind in ("suite", "hidden", "mutation", "proofs"):
            self.assertNotIn(dns, triples(step(kind), "--ro-bind-try"), kind)

    def test_ro_paths_try_and_after_home_tmpfs(self):
        a = step("suite")
        tries = triples(a, "--ro-bind-try")
        self.assertIn((H + "/.local/bin", H + "/.local/bin"), tries)
        self.assertIn(("/opt/tools", "/opt/tools"), tries)
        home_tmpfs = next(i for i in range(len(a) - 1) if a[i] == "--tmpfs" and a[i + 1] == H)
        self.assertLess(home_tmpfs, a.index(H + "/.local/bin"))

    def test_env(self):
        a = step("suite")
        env = {a[i + 1]: a[i + 2] for i, x in enumerate(a) if x == "--setenv"}
        self.assertEqual(env, {"PATH": "/usr/bin:/bin", "HOME": H, "LANG": "C.UTF-8",
                               "TMPDIR": "/s/trial/.ork-tmp", "PIP_CACHE_DIR": "/s/pkgcache/r/pip",
                               "UV_CACHE_DIR": "/s/pkgcache/r/uv", "npm_config_cache": "/s/pkgcache/r/npm",
                               "UV_LINK_MODE": "copy"})
        self.assertLess(a.index("--clearenv"), a.index("--setenv"))

    def test_path_expands_home(self):
        a = step("suite", path="~/.local/bin:/usr/bin:/bin")
        env = {a[i + 1]: a[i + 2] for i, x in enumerate(a) if x == "--setenv"}
        self.assertEqual(env["PATH"], H + "/.local/bin:/usr/bin:/bin")

    def test_setup_binds(self):
        a = step("setup")
        self.assertEqual(triples(a, "--bind"), [("/s/trial", "/s/trial"), ("/s/pkgcache/r", "/s/pkgcache/r")])
        self.assertEqual(a[-5:-3], ["--chdir", "/s/trial"])

    def test_suite_and_hidden_binds(self):
        for kind in ("suite", "hidden"):
            a = step(kind)
            self.assertIn(("/s/trial", "/s/trial"), triples(a, "--ro-bind"))
            self.assertEqual(triples(a, "--bind"), [("/s/trial/.ork-tmp", "/s/trial/.ork-tmp"),
                                                    ("/s/junit", "/s/junit"),
                                                    ("/s/trial/.pytest_cache", "/s/trial/.pytest_cache")])
            self.assertLess(a.index("/s/trial", a.index("--ro-bind", a.index("/repo/.git") + 1)), a.index("--bind"))
            self.assertNotIn("/s/pkgcache/r", a)
        self.assertNotIn("/s/junit", step("suite", junit_dir=None))

    def test_mutation_binds_only_trial2(self):
        a = step("mutation")
        self.assertEqual(triples(a, "--bind"), [("/s/trial2", "/s/trial2")])
        self.assertNotIn("/s/trial", a)
        self.assertEqual(a[-5:-3], ["--chdir", "/s/trial2"])
        with self.assertRaises(ValueError):
            step("mutation", trial2=None)

    def test_proofs_read_only(self):
        a = step("proofs")
        self.assertEqual(triples(a, "--bind"), [])
        self.assertIn(("/s/trial", "/s/trial"), triples(a, "--ro-bind"))

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            step("deploy")

    def test_bwrap_path(self):
        self.assertEqual(step("suite", bwrap="/x/bwrap")[0], "/x/bwrap")


class RoundArgv(unittest.TestCase):
    def test_common_flags_and_no_unshare_net(self):
        a = rnd("green")
        for flag in ("--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
                     "--unshare-uts", "--unshare-cgroup-try", "--clearenv"):
            self.assertIn(flag, a)
        self.assertNotIn("--unshare-net", a)
        self.assertTrue(has_pair(a, "--cap-drop", "ALL"))
        for t in ("/tmp", "/run", H):
            self.assertTrue(has_pair(a, "--tmpfs", t), t)
        self.assertIn(("/run/systemd/resolve", "/run/systemd/resolve"), triples(a, "--ro-bind-try"))
        self.assertIn((H + "/.local/share/claude", H + "/.local/share/claude"), triples(a, "--ro-bind"))
        self.assertIn((H + "/.local/bin", H + "/.local/bin"), triples(a, "--ro-bind-try"))
        self.assertIn(("/repo/.git", "/repo/.git"), triples(a, "--ro-bind"))
        self.assertEqual(a[-2:], ["--chdir", "/w/tree"])

    def test_env_pairs(self):
        a = rnd("review", env={"HOME": H, "ORK_ROUND": "L1u2"})
        i = a.index("--clearenv")
        self.assertEqual(a[i + 1:i + 7], ["--setenv", "HOME", H, "--setenv", "ORK_ROUND", "L1u2"])
        self.assertEqual(a.count("--setenv"), 2)

    def test_writable_roles(self):
        for role in ("red", "green", "brief"):
            a = rnd(role)
            self.assertIn(("/w/tree", "/w/tree"), triples(a, "--bind"), role)
            self.assertNotIn(("/w/tree", "/w/tree"), triples(a, "--ro-bind"), role)

    def test_read_only_roles(self):
        for role in ("contract", "review", "acceptance", "judge", "claim_verify", "claim-verify", "distill"):
            a = rnd(role)
            self.assertIn(("/w/tree", "/w/tree"), triples(a, "--ro-bind"), role)
            self.assertNotIn(("/w/tree", "/w/tree"), triples(a, "--bind"), role)
            self.assertEqual(triples(a, "--bind"), [("/c/cache", "/c/cache"), ("/c/conf", "/c/conf")], role)

    def test_hidden_dir_red_only(self):
        self.assertIn(("/h/L1", "/h/L1"), triples(rnd("red"), "--bind"))
        self.assertNotIn("/h/L1", rnd("green"))
        self.assertNotIn("/h/L1", rnd("review"))
        with self.assertRaises(ValueError):
            rnd("red", hidden_dir=None)


BIND_FLAGS = ("--bind", "--ro-bind", "--ro-bind-try")


def explicit_binds(argv):
    return [i for i, a in enumerate(argv) if a in BIND_FLAGS and argv[i + 1] != "/"]


class Masks(unittest.TestCase):
    def test_signatures(self):
        for fn in (isolation.step_bwrap_argv, isolation.round_bwrap_argv):
            params = inspect.signature(fn).parameters
            self.assertEqual(params["masks"].kind, inspect.Parameter.KEYWORD_ONLY)
            self.assertEqual(params["masks"].default, ())
            names = list(params)
            self.assertEqual(names.index("bwrap"), names.index("masks") + 1)

    def test_empty_masks_leave_the_argv_alone(self):
        for kind in isolation.STEP_KINDS:
            self.assertEqual(step(kind, masks=()), step(kind), kind)
        for role in config.LOOP_ROLES:
            self.assertEqual(rnd(role, masks=()), rnd(role), role)

    def test_masks_follow_the_base_mounts(self):
        want = ["--tmpfs", H, "--tmpfs", "/m1", "--tmpfs", "/m2"]
        argvs = [(kind, step(kind, masks=["/m1", "/m2"])) for kind in isolation.STEP_KINDS]
        argvs += [(role, rnd(role, masks=["/m1", "/m2"])) for role in config.LOOP_ROLES]
        for name, argv in argvs:
            at = [i for i in range(len(argv) - 5) if argv[i:i + 6] == want]
            self.assertEqual(len(at), 1, name)
            last = at[0] + 5
            binds = explicit_binds(argv)
            self.assertTrue(binds, name)
            self.assertTrue(all(i > last for i in binds), name)
            self.assertEqual(argv.count("--tmpfs"), 5, name)

    def test_masks_keep_their_order(self):
        argv = rnd("review", masks=["/m2", "/m1"])
        self.assertLess(argv.index("/m2"), argv.index("/m1"))


class GitHardening(harness.Sim):
    """Sim gives the temp HOME and a committed repo; the loop worktree is added here."""

    def setUp(self):
        super().setUp()
        self.common = os.path.join(self.repo, ".git")
        self.wt = os.path.join(self.d, "wt")
        self.git("worktree", "add", "-q", "-b", "loop", self.wt)

    def git(self, *a, cwd=None):
        env = dict(self.env, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", *a], cwd=cwd or self.repo, env=env, check=True, capture_output=True)

    def h(self):
        return isolation.git_config_hash(self.common)

    def test_safe_args(self):
        self.assertEqual(isolation.git_safe_args(),
                         ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"])

    def test_hash_stable_and_branch_keys_ignored(self):
        before = self.h()
        self.assertEqual(before, self.h())
        self.git("config", "branch.loop.remote", "origin")
        self.git("config", "branch.other.merge", "refs/heads/x")
        self.git("worktree", "add", "-q", "-b", "other", os.path.join(self.d, "wt2"))
        self.assertEqual(before, self.h())

    def test_hash_changes_on_each_key_family(self):
        for key, val in (("core.fsmonitor", "/tmp/x"), ("core.hooksPath", "/tmp/h"),
                         ("include.path", "/tmp/inc"), ("includeIf.gitdir:/x/.path", "/tmp/inc2"),
                         ("filter.f.clean", "touch /tmp/p"), ("diff.d.textconv", "cat"),
                         ("merge.m.driver", "true")):
            before = self.h()
            self.git("config", key, val)
            self.assertNotEqual(before, self.h(), key)

    def test_hash_ignores_tool_sections(self):
        before = self.h()
        self.git("config", "difftool.x.cmd", "true")
        self.git("config", "mergetool.x.cmd", "true")
        self.assertEqual(before, self.h())

    def test_hash_changes_on_hooks(self):
        hooks = os.path.join(self.common, "hooks")
        os.makedirs(hooks, exist_ok=True)
        before = self.h()
        hook = os.path.join(hooks, "post-checkout")
        with open(hook, "w") as f:
            f.write("#!/bin/sh\ntouch /tmp/marker\n")
        added = self.h()
        self.assertNotEqual(before, added)
        os.chmod(hook, 0o755)
        self.assertNotEqual(added, self.h())

    def test_pointer_ok_real_worktree(self):
        self.assertTrue(isolation.worktree_pointer_ok(self.wt, self.common))

    def test_pointer_rewritten(self):
        other = os.path.join(self.d, "other")
        self.git("init", "-q", other)
        dotgit = os.path.join(self.wt, ".git")
        cases = [f"gitdir: {other}/.git\n", f"gitdir: {self.common}\n",
                 f"gitdir: {self.common}/worktrees/missing\n", "garbage\n"]
        wt2 = os.path.join(self.d, "wt2")
        self.git("worktree", "add", "-q", "-b", "other", wt2)
        with open(os.path.join(wt2, ".git")) as f:
            cases.append(f.read())
        for content in cases:
            with open(dotgit, "w") as f:
                f.write(content)
            self.assertFalse(isolation.worktree_pointer_ok(self.wt, self.common), content)

    def test_pointer_relative_and_bad_kinds(self):
        dotgit = os.path.join(self.wt, ".git")
        with open(dotgit) as f:
            target = f.read().split(":", 1)[1].strip()
        with open(dotgit, "w") as f:
            f.write("gitdir: " + os.path.relpath(target, self.wt) + "\n")
        self.assertTrue(isolation.worktree_pointer_ok(self.wt, self.common))
        link = os.path.join(self.d, "pointer")
        shutil.move(dotgit, link)
        os.symlink(link, dotgit)
        self.assertFalse(isolation.worktree_pointer_ok(self.wt, self.common))
        os.unlink(dotgit)
        self.assertFalse(isolation.worktree_pointer_ok(self.wt, self.common))
        os.mkdir(dotgit)
        self.assertFalse(isolation.worktree_pointer_ok(self.wt, self.common))


SHELL_VARS = ("PWD", "SHLVL", "_")


class ProofsTmpdir(unittest.TestCase):
    """A command that proves something can use mktemp although the tree it runs in is read-only."""

    def test_only_proofs_leave_the_tree(self):
        for kind in isolation.STEP_KINDS:
            want = {"proofs": "/tmp", "mutation": "/s/trial2/.ork-tmp"}.get(kind, "/s/trial/.ork-tmp")
            self.assertTrue(has_pair(step(kind), "TMPDIR", want), (kind, step(kind)))
        self.assertEqual(triples(step("proofs"), "--bind"), [])


def bwrap_works():
    try:
        return subprocess.run(["bwrap", "--ro-bind", "/", "/", "true"], capture_output=True,
                              timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def tree_root():
    """A temp dir outside /tmp and /run (both are tmpfs inside the sandbox, which would hide canaries
    whatever the HOME tmpfs does)."""
    try:
        return tempfile.mkdtemp(prefix="ork-iso-real-", dir="/var/tmp")
    except OSError:
        return None


@unittest.skipUnless(bwrap_works(), "bwrap does not work on this host")
class RealBwrap(unittest.TestCase):
    def setUp(self):
        self.d = tree_root()
        if self.d is None:
            self.skipTest("/var/tmp is not writable")
        self.home = os.path.join(self.d, "home")
        self.state = os.path.join(self.home, "state")
        self.trial = os.path.join(self.state, "trial")
        self.trial2 = os.path.join(self.state, "trial2")
        self.pkg = os.path.join(self.state, "pkgcache", "r")
        self.junit = os.path.join(self.state, "junit")
        self.common = os.path.join(self.home, "repo", ".git")
        self.tool = os.path.join(self.home, ".local", "bin", "tool")
        for p in (self.trial, self.trial2, self.pkg, self.junit, self.common,
                  os.path.join(self.trial, ".ork-tmp"), os.path.join(self.trial, ".pytest_cache"),
                  os.path.join(self.trial2, ".ork-tmp")):
            os.makedirs(p, exist_ok=True)
        self.canary = os.path.join(self.home, "canary.txt")
        with open(self.canary, "w") as f:
            f.write("secret\n")
        with open(os.path.join(self.trial, "src.py"), "w") as f:
            f.write("x = 1\n")
        with open(os.path.join(self.common, "HEAD"), "w") as f:
            f.write("ref: refs/heads/main\n")
        os.makedirs(os.path.dirname(self.tool))
        with open(self.tool, "w") as f:
            f.write("tool\n")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def step(self, kind, cmd):
        argv = isolation.step_bwrap_argv(kind, self.trial, home=self.home, git_common=self.common,
                                         ro_paths=["~/.nope", "/nonexistent/x", "~/.local/bin"], path="/usr/bin:/bin",
                                         pkg=self.pkg, junit_dir=self.junit, trial2=self.trial2)
        return subprocess.run(argv + [cmd], capture_output=True, text=True, timeout=60)

    def ok(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_home_and_run_hidden(self):
        for kind in isolation.STEP_KINDS:
            out = self.ok(self.step(kind, f'cat {self.canary} 2>/dev/null && echo LEAK; ls -A /run; '
                                          f'ls -A {self.home} | grep -v -x -e state -e repo -e .local || true'))
            self.assertNotIn("LEAK", out, kind)
            self.assertNotIn("user", out.split(), kind)
            self.assertNotIn("canary.txt", out, kind)

    def test_binds_under_home_read_only(self):
        for kind in isolation.STEP_KINDS:
            out = self.ok(self.step(kind, f"cat {self.tool} {self.common}/HEAD; echo x > {self.tool} 2>/dev/null "
                                          f"&& echo WROTE; echo x > {self.common}/HEAD 2>/dev/null && echo WROTE; true"))
            self.assertEqual(out, "tool\nref: refs/heads/main\n", kind)
        for role in ("green", "review"):
            out = self.ok(self.rnd(role, f"cat {self.tool} {self.common}/HEAD; echo x > {self.tool} 2>/dev/null "
                                         f"&& echo WROTE; echo x > {self.common}/HEAD 2>/dev/null && echo WROTE; true"))
            self.assertEqual(out, "tool\nref: refs/heads/main\n", role)

    def test_env_cleared(self):
        out = self.ok(self.step("suite", "env"))
        keys = sorted(line.split("=", 1)[0] for line in out.splitlines())
        keys = [k for k in keys if k not in SHELL_VARS]
        self.assertEqual(keys, sorted(["PATH", "HOME", "LANG", "TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR",
                                       "npm_config_cache", "UV_LINK_MODE"]))

    def test_network(self):
        host = os.readlink("/proc/self/ns/net")
        for kind in ("suite", "hidden", "mutation", "proofs"):
            out = self.ok(self.step(kind, "readlink /proc/self/ns/net; tail -n +3 /proc/net/dev"))
            lines = out.splitlines()
            self.assertNotEqual(lines[0], host, kind)
            self.assertEqual([ln.split(":")[0].strip() for ln in lines[1:]], ["lo"], kind)
        self.assertEqual(self.ok(self.step("setup", "readlink /proc/self/ns/net")).strip(), host)

    def test_suite_writes(self):
        for kind in ("suite", "hidden"):
            r = self.step(kind, 'echo y > src.py')
            self.assertNotEqual(r.returncode, 0, kind)
            self.ok(self.step(kind, f'echo t > "$TMPDIR/t" && echo j > {self.junit}/j.xml && '
                                    'echo c > .pytest_cache/c'))
        with open(os.path.join(self.trial, "src.py")) as f:
            self.assertEqual(f.read(), "x = 1\n")
        self.assertTrue(os.path.exists(os.path.join(self.junit, "j.xml")))
        self.assertNotEqual(self.step("suite", f"echo x > {self.common}/HEAD").returncode, 0)

    def test_setup_writes(self):
        self.ok(self.step("setup", f'echo y > src.py && echo p > {self.pkg}/p && ls /run/systemd/resolve '
                                   '>/dev/null 2>&1; true'))
        self.assertTrue(os.path.exists(os.path.join(self.pkg, "p")))

    def test_mutation_own_trial(self):
        out = self.ok(self.step("mutation", f'pwd; echo m > m.txt; echo t > "$TMPDIR/t"; '
                                            f'ls {self.trial} 2>/dev/null && echo SEEN || true'))
        self.assertEqual(out.splitlines()[0], self.trial2)
        self.assertNotIn("SEEN", out)
        self.assertTrue(os.path.exists(os.path.join(self.trial2, "m.txt")))
        self.assertTrue(os.path.exists(os.path.join(self.trial2, ".ork-tmp", "t")))

    def test_proofs_read_only(self):
        self.assertEqual(self.ok(self.step("proofs", "cat src.py")), "x = 1\n")
        for path in ("src.py", ".ork-tmp/t"):
            self.assertNotEqual(self.step("proofs", f"echo y > {path}").returncode, 0, path)
        self.assertEqual(self.ok(self.step("proofs", 'd=$(mktemp -d) && cp src.py "$d" && cat "$d/src.py"')), "x = 1\n")
        self.assertEqual(self.ok(self.step("proofs", "ls -A /tmp")), "")

    def rnd(self, role, cmd, hidden=None):
        wt = os.path.join(self.home, "wt")
        cache, conf = os.path.join(self.home, "cache"), os.path.join(self.home, "sess")
        for p in (wt, cache, conf):
            os.makedirs(p, exist_ok=True)
        argv = isolation.round_bwrap_argv(role, wt, home=self.home, git_common=self.common, ro_paths=["~/.nope", "~/.local/bin"],
                                          claude_paths=["/usr/bin"], cache=cache, config_dir=conf,
                                          hidden_dir=hidden, env={"HOME": self.home, "PATH": "/usr/bin:/bin"})
        return subprocess.run(argv + ["--", "sh", "-c", cmd], capture_output=True, text=True, timeout=60)

    def test_round(self):
        hidden = os.path.join(self.home, "hidden", "L1")
        os.makedirs(hidden)
        out = self.ok(self.rnd("green", f'cat {self.canary} 2>/dev/null && echo LEAK; ls {hidden} 2>/dev/null '
                                        f'&& echo HSEEN; echo g > g.txt; env | cut -d= -f1 | sort | tr "\\n" " "'))
        self.assertNotIn("LEAK", out)
        self.assertNotIn("HSEEN", out)
        self.assertEqual([k for k in out.split() if k not in SHELL_VARS], ["HOME", "PATH"])
        self.assertNotEqual(self.rnd("review", "echo r > r.txt").returncode, 0)
        self.assertTrue(os.path.exists(os.path.join(self.home, "wt", "g.txt")))
        self.ok(self.rnd("red", f"echo h > {hidden}/h", hidden=hidden))
        self.assertTrue(os.path.exists(os.path.join(hidden, "h")))


    def test_mask_hides_a_root_outside_home_but_not_its_binds(self):
        outer = os.path.join(self.d, "outer")
        trial = os.path.join(outer, "trial")
        os.makedirs(trial)
        for p in (os.path.join(outer, "canary"), os.path.join(trial, "f")):
            with open(p, "w") as f:
                f.write("seen\n")
        pkg = os.path.join(outer, "pkgcache")
        os.makedirs(pkg)
        argv = isolation.step_bwrap_argv("proofs", trial, home=self.home, git_common=self.common, ro_paths=[],
                                         path="/usr/bin:/bin", pkg=pkg, masks=[outer])
        r = subprocess.run(argv + [f"cat {outer}/canary 2>/dev/null && echo LEAK; cat {trial}/f"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(self.ok(r), "seen\n")


class TokenNotInArgv(harness.CheckRounds, harness.Claims):
    """The agent token never reaches an argv (ps, the systemd unit's ExecStart, the journal): a loop round, a
    claim-verify round and every `runner --check` probe round open the token file on fd 3 below timeout(1) and
    read it into the CLI's environment inside the sandbox. No argv, command, --setenv or environment the
    systemd-run, timeout and bwrap doubles record holds it; the CLI's environment does."""
    SECRET = "sk-ant-oat01-T36-canary-7f3e9a"

    def setUp(self):
        super().setUp()
        with open(self.token, "w") as f:
            f.write(self.SECRET + "\n")

    def assert_hidden(self, n_claude):
        for name in ("systemd_run", "timeout", "bwrap"):
            for call in self.calls(name):
                self.assertNotIn(self.SECRET, json.dumps(call), name)
        calls = self.calls("claude")
        self.assertEqual(len(calls), n_claude)
        for call in calls:
            self.assertEqual(call["env"]["CLAUDE_CODE_OAUTH_TOKEN"], self.SECRET)
            self.assertNotIn(self.SECRET, json.dumps({k: v for k, v in call.items() if k != "env"}))
            self.assertEqual(call["violations"], [])
        for name in ("timeout", "bwrap"):
            self.assertGreaterEqual(len(self.calls(name)), n_claude, name)

    def test_loop_and_claim_verify_rounds(self):
        self.start()
        self.scenario("claim-verify", [harness.verdict("confirmed")])
        self.proposed(harness.claim())
        self.drive()
        self.assertEqual([c["role"] for c in self.calls("claude")], ["contract", "claim-verify"])
        self.assert_hidden(2)

    def test_runner_check_probe_rounds(self):
        self.sealed()
        self.check(0)
        n = len([c for c in self.calls("claude") if (c["role"] or "").startswith("probe-")])
        self.assertEqual(n, len(config.LOOP_ROLES))
        self.assert_hidden(n)

    def test_unreadable_token_file_starts_no_agent_cli(self):
        os.chmod(self.token, 0)
        if os.access(self.token, os.R_OK):
            self.skipTest("running as a user that reads mode 000 files")
        self.start()
        self.tick()
        self.round(1, 1)
        self.assertEqual(self.sql("SELECT outcome, error FROM loop_units"),
                         [("provider-limit", "loop.auth_token_file is empty or cannot be read")])
        self.assertEqual(self.calls("claude"), [])


class Issue81RoundArgv(harness.CheckRounds, harness.Claims):
    """#81: the round's agent CLI argv is built by units.round_argv only; loop rounds, claim-verify rounds and
    `runner --check` probe rounds record exactly what it returns."""
    def cfg(self, lid=None):
        cfg = {k: v[0] for k, v in config.LOOP_KEYS.items()}
        for (raw,) in self.sql("SELECT config FROM loops WHERE id=?", lid):
            cfg.update({k: v["value"] for k, v in json.loads(raw).items()})
        for role in config.LOOP_ROLES:
            cfg[f"loop.{role}.cmd"] = "claude"
        return cfg

    def recorded(self, call):
        return call["argv"]

    def arg(self, call, flag):
        argv = self.recorded(call)
        return argv[argv.index(flag) + 1]

    def expected(self, cfg, role, call, **kw):
        settings = self.arg(call, "--settings")
        self.assertEqual(os.path.basename(settings), "settings.json")
        return launch.round_argv(cfg, role, session=call["session"], settings=settings, **kw)[1:]

    def loop_call(self, role, **kw):
        lid = self.start(1, role, "--set", "loop.tdd=on")
        for k, v in kw.items():
            self.sql(f"UPDATE loops SET {k}=? WHERE id=?", v, lid)
        self.tick()
        self.until(lambda: self.calls("claude"), f"{role} round")
        [call] = self.calls("claude")
        self.assertEqual(call["role"], role)
        return lid, call

    def check_loop_round(self, role, model_key=None, **kw):
        lid, call = self.loop_call(role, **kw)
        cfg = self.cfg(lid)
        hidden = os.path.join(self.hidden_root(), f"L{lid}") if role == "red" else None
        model = cfg[model_key or f"loop.{role}.model"]
        self.assertEqual(self.recorded(call), self.expected(
            cfg, role, call, model=model, effort=cfg[f"loop.{role}.effort"], budget_usd=cfg["budget.round_usd"],
            schema=prompt.load_schema(role), hidden_dir=hidden))
        self.assertEqual(self.arg(call, "--model"), model)
        self.assertEqual("--add-dir" in self.recorded(call), role == "red")
        self.assertEqual(self.arg(call, "--permission-mode"), "acceptEdits" if role in ("red", "green", "brief") else "dontAsk")

    def test_signature(self):
        params = list(inspect.signature(launch.round_argv).parameters.values())
        self.assertEqual([p.name for p in params], ["cfg", "role", "model", "effort", "session", "settings",
                                                    "budget_usd", "schema", "hidden_dir"])
        self.assertEqual([p.kind for p in params[2:]], [inspect.Parameter.KEYWORD_ONLY] * 7)
        self.assertIsNone(params[-1].default)

    def test_round_argv_shape(self):
        cfg = self.cfg() | {"loop.green.cmd": "claude --x 1"}
        schema = {"type": "object"}
        for role in config.LOOP_ROLES:
            for hidden in (None, "/h/L1"):
                argv = launch.round_argv(cfg, role, model="m", effort="e", session="s", settings="/c/settings.json",
                                        budget_usd="2", schema=schema, hidden_dir=hidden)
                self.assertTrue(all(isinstance(a, str) for a in argv))
                mode = "acceptEdits" if role in ("red", "green", "brief") else "dontAsk"
                want = (["claude", "--x", "1"] if role == "green" else ["claude"]) + [
                    "-p", "--model", "m", "--effort", "e", "--session-id", "s", "--output-format", "json",
                    "--json-schema", json.dumps(schema), "--settings", "/c/settings.json", "--setting-sources",
                    "user", "--strict-mcp-config", "--disallowedTools", "WebFetch,WebSearch", "--permission-mode",
                    mode, "--max-budget-usd", "2"] + (["--add-dir", hidden] if hidden else [])
                self.assertEqual(argv, want, role)

    def test_contract_round(self):
        self.check_loop_round("contract")

    def test_red_round(self):
        self.check_loop_round("red")

    def test_green_round(self):
        self.check_loop_round("green")

    def test_review_round(self):
        self.check_loop_round("review")

    def test_acceptance_round(self):
        self.check_loop_round("acceptance")

    def test_judge_round(self):
        self.check_loop_round("judge")

    def test_distill_round(self):
        self.check_loop_round("distill")

    def test_escalated_green_round(self):
        self.check_loop_round("green", "loop.escalate_model", blocked_rounds=2)

    def test_claim_verify_round(self):
        self.start()
        self.scenario("claim-verify", [harness.verdict("confirmed")])
        self.proposed(harness.claim())
        self.drive()
        [call] = self.verify_calls()
        cfg = self.cfg(1)
        self.assertEqual(self.recorded(call), self.expected(
            cfg, "claim_verify", call, model=cfg["loop.claim_verify.model"],
            effort=cfg["loop.claim_verify.effort"], budget_usd=cfg["budget.round_usd"],
            schema=prompt.load_schema("claim_verify")))
        self.assertNotIn("--add-dir", self.recorded(call))
        self.assertEqual(self.arg(call, "--permission-mode"), "dontAsk")

    def test_probe_rounds(self):
        self.sealed()
        self.check(0)
        probes = [c for c in self.calls("claude") if (c["role"] or "").startswith("probe-")]
        self.assertEqual(len(probes), len(config.LOOP_ROLES))
        cfg = self.cfg()
        for call in probes:
            role = call["role"][len("probe-"):]
            hidden = None
            if role == "red":
                hidden = self.arg(call, "--add-dir")
                self.assertEqual(os.path.dirname(hidden), self.hidden_root())
                self.assertTrue(os.path.basename(hidden).startswith("L-"))
            n = sum(1 for ln in call["prompt"].splitlines() if ln.startswith("- "))
            with self.subTest(role=role):
                self.assertEqual(self.recorded(call), self.expected(
                    cfg, role, call, model=probe.PROBE_MODEL, effort=probe.PROBE_EFFORT,
                    budget_usd=probe.PROBE_USD, schema=probe.probe_schema(n), hidden_dir=hidden))
                self.assertEqual("--add-dir" in self.recorded(call), role == "red")

    def test_flag_list_spelled_once(self):
        sources = {}
        for p in sorted(glob.glob(os.path.join(harness.HERE, os.pardir, "scripts", "orkloop", "**", "*.py"), recursive=True)):
            with open(p) as f:
                sources["/".join(p.split(os.sep)[-2:])] = f.read()
        body = inspect.getsource(launch.round_argv)
        alltext = "".join(sources.values())
        for flag in ("--strict-mcp-config", "--disallowedTools", "--setting-sources", "--output-format",
                     "--json-schema", "--session-id", "WebFetch,WebSearch"):
            self.assertEqual(alltext.count(flag), 1, flag)
            self.assertIn(flag, body, flag)
        self.assertIn("launch.round_argv(", sources["sandbox/probe.py"])
        self.assertIn("launch.round_argv(", sources["claims/claimflow.py"])


class Issue76RedCacheDir(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="ork-tmp-test-")
        self.had = hasattr(core, "STATE")
        self.old = getattr(core, "STATE", None)
        core.STATE = self.state
        self.addCleanup(self.restore)

    def restore(self):
        if self.had:
            core.STATE = self.old
        else:
            del core.STATE
        shutil.rmtree(self.state, ignore_errors=True)

    def test_red_gets_hidden_tmp(self):
        for cache in ("/c", "/other"):
            got = dirs.loop_round_tmp(3, "red", cache)
            self.assertIsInstance(got, str)
            self.assertEqual(got, os.path.join(dirs.loop_hidden(3), ".tmp"))

    def test_other_roles_get_cache(self):
        roles = [r for r in config.LOOP_ROLES if r != "red"]
        self.assertIn("green", roles)
        for role in roles:
            self.assertEqual(dirs.loop_round_tmp(3, role, "/c"), "/c", role)

    def test_expression_spelled_once(self):
        text = ""
        for p in glob.glob(os.path.join(harness.HERE, os.pardir, "scripts", "orkloop", "**", "*.py"), recursive=True):
            with open(p) as f:
                text += f.read()
        self.assertEqual(text.count('".tmp") if role == "red"'), 1)
        self.assertNotIn('".tmp") if u["role"] == "red"', text)


class RoundSandbox(harness.Rounds):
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
                  ["--ro-bind", harness.BIN, harness.BIN], ["--tmpfs", self.home], ["--tmpfs", "/tmp"],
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


if __name__ == "__main__":
    unittest.main()
