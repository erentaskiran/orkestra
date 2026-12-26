#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/needs.py.
Run: python3 -I cli/tests/loop/test_needs.py -v"""
import calendar
import contextlib
import io
import json
import os
import shutil
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.loop import needs, service
from orkloop.sandbox import check, probe
from orkloop.state import core, schema
from orkloop.state.config import LOOP_KEYS, LOOP_ROLES


NOW = calendar.timegm((2026, 6, 15, 12, 0, 0))
IDS = ["git", "bwrap", "userns", "socat", "timeout", "systemd", "claude", "identity", "curl", "memory", "disk"]
TOP = {"format", "version", "path", "needs", "token", "github", "runner", "budget", "queued", "repos", "live"}
NEED = {"id", "ok", "text", "fix"}
TOKEN = {"set", "since", "refused", "text"}
GITHUB = {"gh", "login", "text", "fix"}
RUNNER = {"on", "check", "failed", "other", "check_rounds", "check_round_usd"}
BUDGET = {"round_usd", "loop_usd", "daily_usd"}
REPO = {"job", "repo", "landing", "suite", "setup", "ready"}
KEYS_MESSAGE = ("the keys of the answer changed: needs.FORMAT goes up when a key goes away or changes its meaning; "
                "it does not go up when a key is added")
IDENTITY = 'git config --global user.name "Your Name"\ngit config --global user.email "you@example.com"'
APPARMOR = """{
sudo tee /etc/apparmor.d/bwrap >/dev/null <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap>
}
EOF
if [ -e /etc/apparmor.d/bwrap-userns-restrict ]; then
  sudo mkdir -p /etc/apparmor.d/disable
  sudo ln -sfn /etc/apparmor.d/bwrap-userns-restrict /etc/apparmor.d/disable/bwrap-userns-restrict
  sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict
fi
sudo apparmor_parser -r /etc/apparmor.d/bwrap
}"""
APT = "sudo apt install git bubblewrap socat gh curl"
DNF = "sudo dnf install git bubblewrap socat gh curl"
PACMAN = "sudo pacman -S --needed git bubblewrap socat github-cli curl"
SECRET = "sk-test-" + "q" * 30


class Setup(harness.Sim):
    def setUp(self):
        super().setUp()
        self.bins = os.path.join(self.d, "only")
        os.makedirs(self.bins)
        for name in ("python3", "true"):
            os.symlink(sys.executable if name == "python3" else shutil.which(name), os.path.join(self.bins, name))
        self.env.update(PATH=self.bins, ORK_GH=os.path.join(self.bins, "gh"), ORK_CLOCK=str(NOW),
                        ORK_GITEA_ENV=os.path.join(self.home, ".config", "gitea.env"))
        for name in ("ORK_ROUND", "ORK_ROUND_STATE", "ORK_SOCAT"):
            self.env.pop(name, None)
        self.os_release("ID=debian\n")
        key = "loop.step_path"
        patch = mock.patch.dict(LOOP_KEYS, {key: (self.bins, *LOOP_KEYS[key][1:])})
        patch.start()
        self.addCleanup(patch.stop)

    def os_release(self, text):
        path = os.path.join(self.d, "os-release")
        with open(path, "w") as f:
            f.write(text)
        patch = mock.patch.object(needs, "OS_RELEASE", path)
        patch.start()
        self.addCleanup(patch.stop)

    def stub(self, name, body):
        path = os.path.join(self.bins, name)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, 0o755)

    def programs(self, git="2.43.0"):
        self.stub("git", f"""if [ "$1" = --version ]; then echo 'git version {git}'; exit 0; fi
echo 'user.name A B'; echo 'user.email a@b'""")
        for name in ("socat", "claude", "gh"):
            self.stub(name, "exit 0")

    @contextlib.contextmanager
    def inside(self):
        try:
            with mock.patch.dict(os.environ, self.env, clear=True):
                core.load_env(core.ORK_SCRIPT)
                yield
        finally:
            core.load_env(core.ORK_SCRIPT)

    def call(self):
        out, err = io.StringIO(), io.StringIO()
        with self.inside(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["setup"])
        return code or 0, out.getvalue(), err.getvalue()

    def answer(self):
        code, out, err = self.call()
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("\n"), 1)
        return json.loads(out)

    def rows(self, out):
        self.assertEqual([x["id"] for x in out["needs"]], IDS)
        return {x["id"]: x for x in out["needs"]}

    def fails(self):
        code, out, err = self.call()
        self.assertEqual((code, out), (1, ""), err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(err.strip().count("\n"), 0, err)


class SetupNew(Setup):
    def test_no_database_and_no_programs(self):
        self.env.update(ORK_BWRAP="bwrap", ORK_SYSTEMCTL=os.path.join(self.bins, "systemctl"))
        self.env["ORK_DISK_FREE_GB"] = "100"
        out = self.answer()
        rows = self.rows(out)
        self.assertEqual([x for x in IDS if rows[x]["ok"]], (["timeout"] if os.access("/usr/bin/timeout", os.X_OK)
                                                             else []) + ["memory", "disk"])
        self.assertTrue(all(x["text"] for x in rows.values()))
        self.assertEqual(rows["claude"]["fix"], "curl -fsSL https://claude.ai/install.sh | bash")
        self.assertEqual(rows["identity"]["fix"], IDENTITY)
        self.assertEqual(out["github"], {"gh": False, "login": False, "text": None, "fix": APT})
        self.assertEqual(out["budget"], {"round_usd": 5, "loop_usd": 20, "daily_usd": None})
        self.assertEqual((out["queued"], out["repos"], out["runner"]["on"]), (0, [], False))
        self.assertFalse(os.path.exists(self.env["ORK_STATE"]))

    def test_programs_there(self):
        self.programs()
        self.env["ORK_DISK_FREE_GB"] = "100"
        rows = self.rows(self.answer())
        for name, x in rows.items():
            if name != "timeout":
                self.assertEqual((name, x["ok"], x["fix"]), (name, True, None), x["text"])
            self.assertTrue(x["text"])
        self.assertFalse(os.path.exists(self.env["ORK_STATE"]))

    def test_old_git_and_no_identity(self):
        self.programs()
        self.stub("git", """if [ "$1" = --version ]; then echo 'git version 2.30.9'; exit 0; fi
exit 1""")
        rows = self.rows(self.answer())
        self.assertEqual((rows["git"]["ok"], rows["git"]["fix"]), (False, APT))
        self.assertEqual((rows["identity"]["ok"], rows["identity"]["fix"]), (False, IDENTITY))

    def test_families(self):
        self.env.update(ORK_BWRAP="bwrap")
        for text, want in (("ID=ubuntu\n", APT), ("ID=fedora\n", DNF), ('ID="rhel"\n', DNF), ("ID=arch\n", PACMAN),
                           ('ID=mine\nID_LIKE="other debian"\n', APT), ("ID=nobara\nID_LIKE=fedora\n", DNF),
                           ("ID=plan9\n", None)):
            with self.subTest(text):
                self.os_release(text)
                out = self.answer()
                rows = self.rows(out)
                self.assertEqual([rows[x]["fix"] for x in ("git", "bwrap", "socat")] + [out["github"]["fix"]],
                                 [want] * 4)


class SetupState(Setup):
    def setUp(self):
        super().setUp()
        self.programs()
        with self.inside():
            os.makedirs(core.STATE, exist_ok=True)
            schema.db().close()

    def sql(self, q, *args):
        return harness.LoopJob.sql(self, q, *args)

    def insert(self, table, **row):
        self.sql(f"INSERT INTO {table}({', '.join(row)}) VALUES({', '.join('?' * len(row))})", *row.values())

    def config(self, key, value):
        self.sql("INSERT OR REPLACE INTO config(key, value) VALUES(?,?)", key, value)

    def put_file(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def token_file(self, text=SECRET):
        path = os.path.join(self.home, ".config", "token")
        self.put_file(path, text + "\n")
        os.utime(path, (NOW - 1000, NOW - 1000))
        self.config("loop.auth_token_file", path)
        return path

    def round_ended(self, at, error):
        self.insert("loop_units", loop=1, seq=1, kind="round", error=error,
                    ended=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)))

    def test_keys_and_format(self):
        self.insert("jobs", id="a", state="open", repo=self.repo, created="2026-01-01 10:00")
        out = self.answer()
        for got, want in ((out, TOP), (out["token"], TOKEN), (out["github"], GITHUB), (out["runner"], RUNNER),
                          (out["budget"], BUDGET), (out["repos"][0], REPO), *((x, NEED) for x in out["needs"])):
            self.assertEqual(set(got), want, KEYS_MESSAGE)
        self.assertEqual((out["format"], out["path"]), (1, os.path.realpath(core.ORK_SCRIPT)))
        self.assertEqual((out["runner"]["check_rounds"], out["runner"]["check_round_usd"]),
                         (len(LOOP_ROLES), float(probe.PROBE_USD)))

    def test_unreadable(self):
        db = os.path.join(self.env["ORK_STATE"], "ork.db")
        for name in ("ork.db-wal", "ork.db-shm"):
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(self.env["ORK_STATE"], name))
        self.put_file(db, "garbage " * 200)
        self.fails()
        self.put_file(db, "")
        self.put_file(os.path.join(self.env["ORK_STATE"], "backup", "ork-2026-06-14.db"), "x")
        self.fails()

    def test_userns(self):
        self.env["ORK_BWRAP"] = "bwrap"
        row = self.rows(self.answer())["userns"]
        self.assertEqual((row["ok"], row["fix"]), (False, None))
        self.assertIn("not known yet", row["text"])
        self.stub("bwrap","echo 'bwrap: no permission' >&2; exit 1")
        row = self.rows(self.answer())["userns"]
        self.assertEqual((row["ok"], row["fix"]), (False, None))
        self.assertIn("no permission", row["text"])
        self.put_file(os.path.join(self.env["ORK_PROC_ROOT"], "sys", "kernel",
                                   "apparmor_restrict_unprivileged_userns"), "1\n")
        self.assertEqual(self.rows(self.answer())["userns"]["fix"], APPARMOR)

    def test_github(self):
        self.assertEqual(self.answer()["github"], {"gh": True, "login": True, "text": None, "fix": None})
        self.stub("gh", "echo 'not logged in'; exit 1")
        out = self.answer()
        self.assertEqual(out["github"], {"gh": True, "login": False, "text": "not logged in", "fix": None})
        self.assertNotIn("gh", self.rows(out))
        os.remove(os.path.join(self.bins, "gh"))
        self.assertEqual(self.answer()["github"], {"gh": False, "login": False, "text": None, "fix": APT})

    def test_token(self):
        self.assertEqual(self.answer()["token"], {"set": False, "since": None, "refused": False, "text": None})
        path = self.token_file()
        self.assertEqual(self.answer()["token"], {"set": True, "since": NOW - 1000, "refused": False, "text": None})
        self.round_ended(NOW - 500, "loop.auth_token_file needs a new token, the provider refuses this one (401)")
        self.assertTrue(self.answer()["token"]["refused"])
        os.utime(path, (NOW - 100, NOW - 100))
        self.assertFalse(self.answer()["token"]["refused"])
        os.utime(path, (NOW - 1000, NOW - 1000))
        self.round_ended(NOW - 200, None)
        self.assertFalse(self.answer()["token"]["refused"])
        for text in ("", None):
            if text is None:
                os.remove(path)
            else:
                self.put_file(path, text)
            token = self.answer()["token"]
            self.assertEqual((token["set"], token["since"]), (False, None))
            self.assertTrue(token["text"])

    def test_runner(self):
        self.config("loop.step_path", self.bins)
        with self.inside():
            identity = check.cli_identity({k: self.bins if k == "loop.step_path" else v[0]
                                           for k, v in LOOP_KEYS.items()})
        state = os.path.join(self.env["ORK_STATE"], "runner-check.json")
        other = {k: "/elsewhere/claude 1 1" for k in identity}
        for ok, cli_, failed, want in ((True, identity, [], True), (True, other, [], False),
                                       (False, identity, ["bwrap"], False)):
            self.put_file(state, json.dumps({"ok": ok, "cli": cli_, "failed": failed}))
            runner = self.answer()["runner"]
            self.assertEqual((runner["check"], runner["failed"], runner["on"]), (want, failed, False))
        self.insert("events", ts="2026-06-15 10:00", ref="runner", kind="runner-start",
                    detail=f"build x; pid {os.getpid()}")
        with mock.patch("orkloop.loop.alive.last_tick", return_value=NOW):
            self.assertTrue(self.answer()["runner"]["on"])

    def test_other(self):
        self.assertIsNone(self.answer()["runner"]["other"])
        with self.inside():
            unit = os.path.join(self.home, ".config", "systemd", "user", service.runner_unit())
        name = os.path.basename(core.ORK_SCRIPT)
        elsewhere = os.path.join("/elsewhere", "cli", name)
        for script, want in ((os.path.join(core.CHECKOUT, "scripts", name), None), (core.ORK_SCRIPT, None),
                             (elsewhere, elsewhere)):
            self.put_file(unit, f"[Service]\nExecStart=/usr/bin/python3 {script} loop runner\n")
            self.assertEqual(self.answer()["runner"]["other"], want)

    def test_queued_and_budget(self):
        for i, state in enumerate(("queued", "running", "waiting:provider", "done", "cancelled", "parked", "paused")):
            self.insert("loops", id=i + 1, state=state)
        self.config("budget.daily_usd", "12.5")
        self.config("budget.loop_usd", "none")
        out = self.answer()
        self.assertEqual(out["queued"], 3)
        self.assertEqual(out["budget"], {"round_usd": 5, "loop_usd": None, "daily_usd": 12.5})

    def test_repos(self):
        for i, (job, state, repo) in enumerate((("draft", "draft", "r"), ("good", "open", "r"), ("bad", "next", "r"),
                                                ("new", "open", "r"), ("shut", "closed", "r"),
                                                ("none", "open", None))):
            self.insert("jobs", id=job, state=state, repo=repo, created=f"2026-01-0{i + 1} 10:00")
        for job, ok in (("draft", 1), ("good", 0), ("good", 1), ("bad", 1), ("bad", 0)):
            self.insert("checks", job=job, kind="preflight", ok=ok)
        self.assertEqual([(x["job"], x["ready"]) for x in self.answer()["repos"]],
                         [("draft", False), ("good", True), ("bad", False), ("new", False)])

    def test_secret_hidden(self):
        self.token_file()
        self.insert("jobs", id="a", state="open", repo="r", suite=f"TOKEN={SECRET} make")
        self.stub("gh", f"echo 'bad token {SECRET}'; exit 1")
        code, out, err = self.call()
        self.assertEqual(code, 0, err)
        self.assertNotIn(SECRET, out)
        self.assertEqual(out.count("[redacted]"), 2)


if __name__ == "__main__":
    unittest.main()
