#!/usr/bin/env python3
"""Tests for cli/orkloop/round/dirs.py.
Run: python3 -I cli/tests/round/test_dirs.py -v"""
import json
import os
import re
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.claims import claimflow
from orkloop.round import dirs, settings as settings_mod
from orkloop.state import config, core

COLD_STARTS = 2, "refusals of loop runner are checked on stderr alone and any exit code but 0, which self.ork cannot do"


class Issue114UnitTag(harness.Rounds):
    def setUp(self):
        super().setUp()
        self.env.pop("ORK_UNIT_TAG")

    def units_mod(self):
        harness.load_ork()

    def name(self, state, **env):
        self.units_mod()
        with mock.patch.object(core, "STATE", state), mock.patch.dict(os.environ, env):
            if "ORK_UNIT_TAG" not in env:
                os.environ.pop("ORK_UNIT_TAG", None)
            return dirs.unit_name("L1-u1")

    def digest(self, state):
        import hashlib
        return hashlib.sha256(os.path.realpath(state).encode()).hexdigest()[:6]

    def test_default_state_has_no_tag(self):
        self.assertEqual(self.name(os.path.expanduser("~/.local/state/orkestra")), "ork-L1-u1")

    def test_non_default_state_hashes_realpath(self):
        self.assertEqual(self.name("/x/y"), f"ork-{self.digest('/x/y')}-L1-u1")
        self.assertNotEqual(self.name("/x/y"), self.name("/x/z"))

    def test_empty_env_means_no_tag(self):
        self.assertEqual(self.name("/x/y", ORK_UNIT_TAG=""), "ork-L1-u1")

    def test_env_tag_wins(self):
        self.assertEqual(self.name("/x/y", ORK_UNIT_TAG="ab12"), "ork-ab12-L1-u1")
        self.assertEqual(self.name(os.path.expanduser("~/.local/state/orkestra"), ORK_UNIT_TAG="ab12"),
                         "ork-ab12-L1-u1")
        self.assertEqual(self.name("/x/y", ORK_UNIT_TAG="a" * 12), f"ork-{'a' * 12}-L1-u1")

    def test_bad_env_tag_is_usage(self):
        self.units_mod()
        for bad in ("Bad!", "AB", "a" * 13, "a-b"):
            with self.assertRaises(core.Usage, msg=bad):
                self.name("/x/y", ORK_UNIT_TAG=bad)

    def test_round_launch_uses_tagged_name(self):
        tagged = f"ork-{self.digest(self.env['ORK_STATE'])}-L1-u1"
        self.assertEqual(self.start(), 1)
        self.scenario("contract", [{"out": harness.result({"status": "done", "criteria": [], "deps": []})}])
        self.tick()
        self.wait_rc(1, 1)
        [s] = self.calls("systemd_run")
        self.assertIn(f"--unit={tagged}", s["argv"])
        self.assertEqual(self.sql("SELECT unit FROM loop_units WHERE loop=1 AND seq=1"), [(tagged,)])

    def test_runner_units_carry_tag(self):
        self.assertNotIn("ORK_UNIT_TAG", self.ork("loop", "runner", "--units"))
        self.env["ORK_UNIT_TAG"] = "ab12"
        self.assertIn("\nEnvironment=ORK_UNIT_TAG=ab12\n", self.ork("loop", "runner", "--units"))


class Issue93InstancePaths(harness.Rounds):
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
                p = self.sh(sys.executable, harness.ORK, "loop", "runner", "--units")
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
            harness.load_ork()
            return claimflow.verify_paths(1, 2, 3)[2]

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


class Issue302StoreGuards(harness.CheckRounds):
    """#302: ORK_HIDDEN is refused when it overlaps STATE, the sessions dir, the agent-cache root, the loop's worktree
    or git common dir, or lies inside a loop.step_ro_paths entry; ORK_AGENT_CACHE is refused when it lies inside
    STATE, the sessions dir, the hidden root, the loop's worktree or git common dir. The launch check runs for every
    round that builds its settings (loop, claim-verify, probe) and whether or not the env vars are set. Siblings
    stay accepted."""

    def units_cmd(self):
        return self.sh(sys.executable, harness.ORK, "loop", "runner", "--units")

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
        self.assertTrue(dirs.path_within(root, root))
        self.assertTrue(dirs.path_within(os.path.join(root, "a"), root))
        self.assertTrue(dirs.path_within(os.path.join(link, "a"), root))
        self.assertFalse(dirs.path_within(root + "-hidden", root))
        self.assertFalse(dirs.path_within(root + "x", root))
        self.assertFalse(dirs.path_within(self.d, root))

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
        harness.run("git", "clone", "-q", self.repo, main)
        harness.run("git", "-C", main, "worktree", "add", "-q", wt)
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


class Issue96TmpWorktreeReadable(harness.CheckRounds):
    """#96: the blanket Read deny of /tmp, /var/tmp and /dev/shm is dropped for the dir that holds a path the round
    may read, and kept for every other dir."""

    ALL = ["Read(//tmp/**)", "Read(//var/tmp/**)", "Read(//dev/shm/**)"]

    def test_helper_keeps_all_three_outside_the_dirs(self):
        self.assertEqual(settings_mod.tmp_denies(["/srv/wt", "/tmpfoo/wt", "/var/tmpx/c", "/dev/shmem/x"]), self.ALL)
        self.assertEqual(settings_mod.tmp_denies([]), self.ALL)

    def test_helper_drops_the_rule_of_the_containing_dir(self):
        self.assertEqual(settings_mod.tmp_denies(["/tmp/x/wt"]), ["Read(//var/tmp/**)", "Read(//dev/shm/**)"])
        self.assertEqual(settings_mod.tmp_denies(["/var/tmp/c"]), ["Read(//tmp/**)", "Read(//dev/shm/**)"])
        self.assertEqual(settings_mod.tmp_denies(["/dev/shm/a"]), ["Read(//tmp/**)", "Read(//var/tmp/**)"])
        self.assertNotIn("Read(//tmp/**)", settings_mod.tmp_denies(["/tmp"]))
        self.assertEqual(settings_mod.tmp_denies(["/srv/wt", "/tmp/x/wt", "/var/tmp/c"]), ["Read(//dev/shm/**)"])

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


class Issue233StateOutsideHome(harness.CheckRounds):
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
        self.assertEqual(len(kernel), len(config.LOOP_ROLES))
        rounds = [c for c in calls if (self.cli_argv(c["command"]) or [])[:1] == [self.bin("claude")]]
        self.assertTrue(rounds)
        for c in steps + kernel + rounds:
            self.assertMasked(c["options"], state)


class Issue299RoundTmpTooLong(harness.CheckRounds):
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
        self.assert_blocked(["round-tmp", *(f"round {r}" for r in config.LOOP_ROLES)])

    def test_b_long_hidden_root_closes_the_gate(self):
        self.sealed()
        hidden = os.path.join(self.home, "h" * 80)
        self.env["ORK_HIDDEN"] = hidden
        out = self.check(1)
        ln = self.line(out, "FAIL")
        self.assertIn(os.path.join(hidden, "L99999", ".tmp"), ln)
        self.assertIn("ORK_HIDDEN", ln)
        self.assert_blocked(["round-tmp", *(f"round {r}" for r in config.LOOP_ROLES)])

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

    def test_c2_a_probe_needs_no_longer_tmpdir_than_a_round(self):
        """Else the check fails for a user whose home has a long path, although their rounds would run; round-tmp judges
        the longest path of a round, so it covers the probes too."""
        self.sealed()
        self.env["ORK_TEST_TMPDIR_MAX"] = "4096"
        self.check(0)
        used = {c["role"]: c["env"]["CLAUDE_CODE_TMPDIR"] for c in self.calls("claude") if "PROBE " in c["prompt"]}
        self.assertEqual(set(used), {f"probe-{role}" for role in config.LOOP_ROLES})
        for role, path in used.items():
            root, longest = ((self.hidden_root(), "L99999/.tmp/cli") if role == "probe-red" else
                             (self.cache_root(), "L99999/claim99999-99/cli"))
            self.assertTrue(path.startswith(root + os.sep), path)
            self.assertLessEqual(self.blen(path), self.blen(os.path.join(root, longest)), role)
        self.assertEqual([p for p in map(os.path.dirname, used.values()) if os.path.exists(p)], [])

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
        self.scenario("contract", [{"out": harness.result(harness.CONTRACT)}])
        self.ork("task-add", "j", "2", "--title", "t2", "--accept", "true")
        lid = self.start(2)
        self.tick()
        self.wait_rc(lid, 1)
        self.assertEqual(len([c for c in self.calls("systemd_run") if "-L0-" not in c["unit"]]), 1)
        self.assertTrue(os.path.exists(self.udir(lid, 1)))

    def test_e_pure_functions(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("ORK_TEST_TMPDIR_MAX", None)
            self.assertEqual(dirs.BRIDGE_SOCKET_MAX, 108)
            self.assertEqual(dirs.TMPDIR_MAX, 73)
            self.assertEqual(dirs.tmpdir_max(), 73)
            self.assertIsNone(dirs.round_tmp_problem("/" + "a" * 68))
            long = "/" + "a" * 69
            msg = dirs.round_tmp_problem(long)
            for want in ("74 bytes", "73", long + "/cli", "claude-socks-", "ORK_AGENT_CACHE", "ORK_HIDDEN"):
                self.assertIn(want, msg)
            self.assertIn("74 bytes", dirs.round_tmp_problem("/" + "\u015f" * 34 + "a"))
            for v, want in (("4096", 4096), ("80", 80), ("", 73), ("-1", 73), ("7a", 73), (" 80", 73),
                            ("8.0", 73), ("\u0668", 73)):
                os.environ["ORK_TEST_TMPDIR_MAX"] = v
                self.assertEqual(dirs.tmpdir_max(), want, v)


if __name__ == "__main__":
    unittest.main()
