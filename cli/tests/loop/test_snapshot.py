#!/usr/bin/env python3
"""Tests for cli/orkloop/loop/snapshot.py.
Run: python3 -I cli/tests/loop/test_snapshot.py -v"""
import calendar
import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.loop import phase, snapshot, store
from orkloop.sandbox import check
from orkloop.state import core, schema


NOW = calendar.timegm((2026, 6, 15, 12, 0, 0))
ZONE = "UTC-3"
LOOP = {"id", "job", "repo", "title", "short", "issue", "issue_url", "state", "phase", "stage", "stages", "step", "created",
        "started", "ended", "since", "usd", "rounds", "wait", "pr", "pr_url", "spans",
        "failing", "failing_more", "ended_why", "findings"}
STOP = {"reason", "detail", "questions", "choices", "about", "wants", "command"}
OVERVIEW = {"format", "now", "version", "health", "limits", "spend", "today_usd", "loops", "recent", "claims",
            "lessons", "promises", "held", "paused"}
KEYS_MESSAGE = ("the keys of the answer changed: snapshot.FORMAT goes up when a key goes away or changes its meaning; "
                "it does not go up when a key is added")


def utc(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def local(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


class Snapshot(harness.LoopJob):
    def setUp(self):
        super().setUp()
        self.env.update(TZ=ZONE, ORK_CLOCK=str(NOW), ORK_GITEA_ENV=os.path.join(self.home, ".config", "gitea.env"))
        self.env.pop("ORK_ROUND", None)
        self.env.pop("ORK_ROUND_STATE", None)
        zone = mock.patch.dict(os.environ, {"TZ": ZONE})
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        self.sql("UPDATE jobs SET repo=?, landing='pr' WHERE id='j'", self.repo)

    @contextlib.contextmanager
    def inside(self):
        try:
            with mock.patch.dict(os.environ, self.env, clear=True):
                time.tzset()
                core.load_env(core.ORK_SCRIPT)
                yield
        finally:
            time.tzset()
            core.load_env(core.ORK_SCRIPT)

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with self.inside(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["snapshot", *args])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def snap(self, *args):
        code, out, err = self.call(*args)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("\n"), 1)
        return json.loads(out)

    def fails(self, want, *args):
        code, out, err = self.call(*args)
        self.assertEqual((code, out), (want, ""), err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(err.strip().count("\n"), 0, err)
        return err

    def insert(self, table, **row):
        self.sql(f"INSERT INTO {table}({', '.join(row)}) VALUES({', '.join('?' * len(row))})", *row.values())

    def loop(self, lid, **over):
        row = dict(id=lid, job="j", n=1, phase="green", state="running", usd=1.5, total_rounds=2, config="{}",
                   created=local(NOW - 7200), updated=local(NOW - 3600))
        self.insert("loops", **{**row, **over})

    def unit(self, lid, seq, **over):
        row = dict(loop=lid, seq=seq, kind="round", role="green", phase="green", model="m", dir=self.unit_dir(lid, seq),
                   started=utc(NOW - 600), ended=utc(NOW - 500), outcome="ok", usd=0.5)
        self.insert("loop_units", **{**row, **over})

    def unit_dir(self, lid, seq):
        return os.path.join(self.d, "units", f"L{lid}u{seq}")

    def config(self, key, value):
        self.sql("INSERT OR REPLACE INTO config(key, value) VALUES(?,?)", key, value)

    def event(self, ref, kind, detail, ts=None):
        self.insert("events", ts=ts or local(NOW - 100), job="j", ref=ref, kind=kind, detail=detail)

    def by_id(self, out):
        return {x["id"]: x for x in out["loops"] + out["recent"]}

    def put_file(self, path, text, mode=0o600):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def origin_url(self, url, repo=None):
        harness.run("git", "-C", repo or self.repo, "config", "remote.origin.url", url)


class SnapshotState(Snapshot):
    def test_keys_and_format(self):
        self.loop(1)
        self.loop(2, state="parked", park_reason="question")
        self.unit(1, 1, ended=None)
        self.insert("claims", loop=1, kind="task", title="t", body="b", state="proposed", ts=local(NOW))
        self.sql("INSERT INTO specs(id, repo, title) VALUES('s', 'r', 't')")
        self.insert("promises", id="s.1", spec="s", n=1, text="p", why="w", state="new", ask="add", ask_why="because")
        out = self.snap()
        self.assertEqual(set(out), OVERVIEW, KEYS_MESSAGE)
        loops = self.by_id(out)
        self.assertEqual(set(loops[1]), LOOP | {"limits"}, KEYS_MESSAGE)
        self.assertEqual(set(loops[2]), LOOP | {"limits", "stop"}, KEYS_MESSAGE)
        self.assertEqual(set(loops[2]["stop"]), STOP, KEYS_MESSAGE)
        self.assertEqual(set(loops[1]["stages"]["build"]), {"work_s", "usd", "from", "to"}, KEYS_MESSAGE)
        self.assertEqual(set(loops[1]["step"]), {"role", "model", "since", "can_end"}, KEYS_MESSAGE)
        self.assertEqual(set(out["health"]), {"runner", "runner_since", "check", "check_failed", "drain", "notify"},
                         KEYS_MESSAGE)
        self.assertEqual(set(out["limits"]), {"parallel", "heavy", "daily_usd", "min_mem_gb", "min_disk_gb"},
                         KEYS_MESSAGE)
        self.assertEqual(set(out["spend"][0]), {"day", "usd"}, KEYS_MESSAGE)
        self.assertEqual(set(out["claims"][0]), {"id", "kind", "state", "title", "body", "evidence", "loop", "at"},
                         KEYS_MESSAGE)
        self.assertEqual(out["promises"], [{"id": "s.1", "text": "p", "ask": "add", "why": "because"}])
        one = self.snap("L1")
        self.assertEqual(set(one), LOOP | {"limits", "format", "now", "held", "paused", "units", "notes", "request"},
                         KEYS_MESSAGE)
        self.assertEqual(set(one["units"][0]), {"seq", "kind", "role", "stage", "model", "started", "ended", "outcome",
                                               "usd", "error"}, KEYS_MESSAGE)
        self.assertEqual((out["format"], one["format"], out["now"]), (1, 1, NOW))
        self.assertEqual(self.snap("--days", "3")["format"], 1)
        with open(os.path.join(core.CHECKOUT, "VERSION")) as f:
            self.assertEqual(out["version"], f.read().strip())

    def test_names_for_the_next_parts(self):
        with self.inside():
            self.assertEqual(store.epoch("2026-06-15 15:00"), NOW)
            self.assertEqual(store.epoch("2026-06-15T12:00:00Z"), NOW)
            for bad in (None, "", "soon", "2026-13-01 10:00", 5):
                self.assertIsNone(store.epoch(bad))
            self.assertIsNone(store.since("x", [None]))
            snapshot.connect().close()

    def test_every_phase_has_a_stage(self):
        self.assertEqual(set(phase.STAGES), set(phase.LOOP_PHASES),
                         "add the new phase of LOOP_PHASES to STAGES in cli/orkloop/loop/phase.py")
        want = {"plan": "start brief challenge contract", "build": "red green", "check": "verify",
                "review": "review judge acceptance", "merge": "land sync distill done"}
        self.assertEqual(phase.STAGES, {p: stage for stage, names in want.items() for p in names.split()})

    def test_which_loops_and_their_order(self):
        yesterday = utc(NOW - 86400)
        self.loop(3)
        self.loop(2, state="queued")
        self.loop(4, state="done", updated=local(NOW - 100))
        self.loop(5, state="cancelled", updated=local(NOW - 50 * 60))
        self.loop(6, state="done", updated=local(NOW - 86400), created=local(NOW - 90000))
        self.unit(6, 1, started=yesterday, ended=yesterday)
        self.unit(4, 1, ended=None)
        out = self.snap()
        self.assertEqual([x["id"] for x in out["loops"]], [2, 3])
        self.assertEqual([x["id"] for x in out["recent"]], [4, 5])
        self.assertIsNone(out["recent"][0]["step"])
        self.assertEqual([x["id"] for x in self.snap("--days", "2")["recent"]], [4, 5, 6])

    def test_since_and_times(self):
        self.loop(1, state="parked", park_reason="policy", updated=local(NOW - 3600))
        self.unit(1, 1, started=utc(NOW - 5000), ended=utc(NOW - 100))
        self.loop(2, updated=local(NOW - 60))
        self.unit(2, 1, ended=utc(NOW - 500))
        self.loop(3, state="done", updated=local(NOW - 60))
        self.loop(4)
        out = self.by_id(self.snap())
        self.assertEqual((out[1]["since"], out[2]["since"]), (NOW - 100, NOW - 60))
        self.assertEqual(self.snap("L1")["since"], NOW - 100)
        self.assertEqual(self.by_id(self.snap())[1]["since"], NOW - 100)
        self.assertEqual((out[1]["ended"], out[3]["ended"]), (None, NOW - 60))
        self.assertEqual((out[1]["started"], out[4]["started"]), (NOW - 5000, None))
        self.assertEqual(out[1]["created"], NOW - 7200)

    def test_stages(self):
        self.loop(1, phase="verify")
        self.unit(1, 1, phase="contract", started=utc(NOW - 1000), ended=utc(NOW - 900), usd=1)
        self.unit(1, 2, phase="red", started=utc(NOW - 800), ended=utc(NOW - 700), usd=2)
        self.unit(1, 3, phase="green", started=utc(NOW - 600), ended=utc(NOW - 550), usd=None)
        self.unit(1, 4, phase="verify", kind="step", role="verify", model=None, started=utc(NOW - 40), ended=None,
                  usd=None)
        [loop] = self.snap()["loops"]
        self.assertEqual(loop["stage"], "check")
        self.assertEqual(loop["stages"]["build"], {"work_s": 150, "usd": 2.0, "from": NOW - 800, "to": NOW - 550})
        self.assertEqual(loop["stages"]["plan"], {"work_s": 100, "usd": 1.0, "from": NOW - 1000, "to": NOW - 900})
        self.assertEqual(loop["stages"]["check"], {"work_s": 40, "usd": 0.0, "from": NOW - 40, "to": NOW})
        self.assertEqual(loop["step"], {"role": "verify", "model": None, "since": NOW - 40, "can_end": True})

    def runner(self, pid, tick):
        self.sql("DELETE FROM events WHERE kind='runner-start'")
        if pid:
            self.event("runner", "runner-start", f"build x; pid {pid}", local(NOW - 600))
        path = os.path.join(self.env["ORK_STATE"], "loops", "runner-tick")
        if tick is None:
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)
        else:
            self.put_file(path, str(tick))
        health = self.snap()["health"]
        return health["runner"], health["runner_since"]

    def test_runner(self):
        dead = subprocess.Popen(["true"])
        dead.wait()
        for tick in (NOW - 10, NOW - 360):
            self.assertEqual(self.runner(os.getpid(), tick), (True, NOW - 600))
        for pid, tick in ((dead.pid, NOW - 10), (os.getpid(), NOW - 361), (os.getpid(), None), (None, NOW)):
            self.assertEqual(self.runner(pid, tick), (False, 0))
        self.config("loop.tick_s", "200")
        self.assertEqual(self.runner(os.getpid(), NOW - 361), (True, NOW - 600))

    def test_check_drain_and_notify(self):
        gate = mock.patch.object(check, "gate", side_effect=AssertionError("gate"))
        gate.start()
        self.addCleanup(gate.stop)
        health = self.snap()["health"]
        self.assertEqual([health[k] for k in ("check", "check_failed", "drain", "notify")], [False, [], False, "off"])
        path = os.path.join(self.env["ORK_STATE"], "runner-check.json")
        self.put_file(path, json.dumps({"ok": True, "failed": []}))
        self.put_file(os.path.join(self.env["ORK_STATE"], "loops", "drain"), "x")
        self.config("notify.cmd", "notify-send hi")
        health = self.snap()["health"]
        self.assertEqual([health[k] for k in ("check", "check_failed", "drain", "notify")], [True, [], True, "on"])
        self.put_file(path, json.dumps({"ok": False, "failed": ["bwrap"]}))
        tries = {"why": "exit 1", "since": utc(NOW), "at": utc(NOW)}
        self.insert("outbox", kind="notify", loop=1, state="pending", payload=json.dumps({"tries": tries}))
        health = self.snap()["health"]
        self.assertEqual([health[k] for k in ("check", "check_failed", "notify")], [False, ["bwrap"], "failing"])

    def test_limits_and_spend(self):
        out = self.snap()
        self.assertEqual(out["limits"], {"parallel": None, "heavy": 1, "daily_usd": None, "min_mem_gb": 6,
                                         "min_disk_gb": 20})
        self.config("loop.max_heavy", "none")
        self.config("loop.parallel", "0")
        self.config("budget.daily_usd", "0")
        for day, usd in (("2026-06-15", 3.5), ("2026-06-02", 1.0), ("2026-06-01", 9.0)):
            self.insert("spend", day=day, usd=usd)
        out = self.snap()
        self.assertEqual(out["limits"], {"parallel": 0, "heavy": None, "daily_usd": 0, "min_mem_gb": 6,
                                         "min_disk_gb": 20})
        self.assertEqual([x["day"] for x in out["spend"]], [f"2026-06-{d:02}" for d in range(2, 16)])
        self.assertEqual([x["usd"] for x in out["spend"]], [1.0] + [0] * 12 + [3.5])
        self.assertEqual(out["today_usd"], 3.5)

    def test_issue_title_wait_and_repo(self):
        self.sql("DELETE FROM tasks")
        for n, title in enumerate(("#7: seven", "step (part of #8)", "plain", "stored"), 1):
            self.insert("tasks", job="j", n=n, title=title, brief_text="brief")
        self.insert("issue_runs", job="j", n=4, repo="r", number=9, text="issue text", hash="h")
        self.insert("jobs", id="bare")
        for n in (1, 2, 3, 4):
            self.loop(n, n=n, state="waiting:merge" if n == 1 else "running")
        self.loop(5, job="bare")
        out = self.by_id(self.snap())
        self.assertEqual([(out[i]["issue"], out[i]["title"]) for i in (1, 2, 3, 4)],
                         [(7, "seven"), (8, "step (part of #8)"), (None, "plain"), (9, "stored")])
        self.assertEqual((out[1]["wait"], out[2]["wait"]), ("merge", None))
        self.assertEqual((out[1]["repo"], out[5]["repo"]), (os.path.basename(self.repo), "bare"))
        self.assertEqual(self.snap("L4")["request"], "issue text")
        self.assertEqual(self.snap("L3")["request"], "brief")

    def test_links(self):
        def job(name, landing, url):
            repo = os.path.join(self.d, name)
            harness.run("git", "init", "-q", repo)
            self.origin_url(url, repo)
            self.insert("jobs", id=name, repo=repo, landing=landing)
            return repo
        job("hub", "pr", "git@github.com:o/r.git")
        job("tea", "gitea", "ssh://git@git.example.org/o/r.git")
        job("other", "gitea", "https://other.example.org/o/r.git")
        job("plain", "local", "https://git.example.org/o/r.git")
        shutil.rmtree(job("gone", "gitea", "https://git.example.org/o/r.git"))
        for lid, name in enumerate(("hub", "tea", "other", "plain", "gone"), 1):
            self.insert("tasks", job=name, n=1, title="#3: x")
            self.insert("attempts", id=f"a{lid}", pr=4)
            self.loop(lid, job=name, attempt=f"a{lid}")
        self.put_file(self.env["ORK_GITEA_ENV"], "GITEA_URL=https://bob:pw@git.example.org/sub/\n")
        out = self.by_id(self.snap())
        links = {i: (out[i]["issue_url"], out[i]["pr_url"]) for i in out}
        self.assertEqual(links[1], ("https://github.com/o/r/issues/3", "https://github.com/o/r/pull/4"))
        base = "https://git.example.org/sub/o/r"
        self.assertEqual(links[2], (f"{base}/issues/3", f"{base}/pulls/4"))
        other = "https://other.example.org/o/r"
        self.assertEqual(links[3], (f"{other}/issues/3", f"{other}/pulls/4"))
        self.assertEqual((links[4], links[5]), ((None, None), (None, None)))
        self.assertEqual(out[1]["pr"], 4)

    def test_stop_and_questions(self):
        self.loop(1, state="parked", park_reason="question")
        self.unit(1, 1)
        self.event("L1", "parked", "question: old")
        self.event("L1", "parked", "question: which colour?")
        self.insert("dossier", loop=1, section="Open questions", author="a", text="an older note")
        result = {"structured_output": {"status": "question", "questions": ["which colour?"]}}
        self.put_file(os.path.join(self.unit_dir(1, 1), "out.json"), json.dumps(result))
        [loop] = self.snap()["loops"]
        self.assertEqual(loop["stop"], {"reason": "question", "detail": "which colour?",
                                        "questions": ["which colour?"], "choices": [None], "about": "unknown",
                                        "wants": [],
                                        "command": None})
        shutil.rmtree(self.unit_dir(1, 1))
        gone = self.snap("L1")["stop"]
        self.assertEqual((gone["questions"], gone["choices"]), ([], []))

    def test_claims_and_lessons(self):
        for kind, state in (("issue", "confirmed-pending"), ("issue", "proposed"), ("task", "proposed"),
                            ("task", "confirmed-pending"), ("task", "queued")):
            self.insert("claims", loop=1, kind=kind, title=f"{kind} {state}", state=state, ts=local(NOW))
        for state in ("proposed", "proposed", "accepted"):
            self.insert("memory_entries", state=state, text="x")
        out = self.snap()
        self.assertEqual([x["title"] for x in out["claims"]], ["task proposed", "issue confirmed-pending"])
        self.assertEqual((out["claims"][0]["at"], out["lessons"]), (NOW, 2))

    def test_detail_units_and_notes(self):
        long = "long text " * 800
        self.loop(1)
        self.unit(1, 2, phase="review", error=long)
        self.unit(1, 1, phase="red")
        self.sql("UPDATE tasks SET brief_text=? WHERE job='j'", long)
        self.insert("dossier", id=1, loop=1, section="Ruled out", author="a", text="old")
        self.insert("dossier", id=2, loop=1, section="Ruled out", author="b", text=long, replaces=1)
        one = self.snap("L1")
        self.assertEqual([(u["seq"], u["stage"]) for u in one["units"]], [(1, "build"), (2, "review")])
        self.assertEqual(one["notes"], [{"section": "Ruled out", "author": "b", "text": long}])
        self.assertEqual((one["request"], one["units"][1]["error"]), (long, long))


class SnapshotSecrets(Snapshot):
    def setUp(self):
        super().setUp()
        self.token_file = os.path.join(self.home, ".config", "agent-token")
        self.gitea = self.env["ORK_GITEA_ENV"]
        self.cmd = "curl https://ntfy.example/MARK-notify"
        self.hexes = "0123456789abcdef" * 2
        self.ghp = "ghp_" + "A1" * 15
        self.put_file(self.token_file, "MARK-agent-token-value\n")
        self.put_file(self.gitea, "GITEA_URL=https://git.example.org\nGITEA_TOKEN=MARK-gitea-token-value\n")
        self.config("loop.auth_token_file", "~/.config/agent-token")
        self.config("notify.cmd", self.cmd)

    def test_no_answer_holds_a_secret(self):
        marks = ["MARK-agent-token-value", "MARK-gitea-token-value", self.cmd, self.ghp, self.hexes,
                 "~/.config/agent-token", self.token_file, self.gitea]
        quoted = " | ".join([*marks, f"tok_{self.hexes}"])
        self.loop(1, state="parked", park_reason="policy")
        self.unit(1, 1, error=quoted, token="MARK-unit-token")
        self.insert("hidden", loop=1, path="MARK-hidden-path", sha="MARK-hidden-sha", test_ids="MARK-hidden-ids")
        self.insert("dossier", loop=1, section="Ruled out", author="a", text=quoted)
        self.event("L1", "parked", f"policy: {quoted}")
        self.insert("claims", loop=1, kind="task", title=quoted, body=quoted, evidence=quoted, state="proposed")
        statements = []
        real = snapshot.connect

        def traced():
            c = real()
            c.set_trace_callback(statements.append)
            return c
        with mock.patch.object(snapshot, "connect", traced):
            answers = [self.call(), self.call("L1")]
        for code, out, err in answers:
            self.assertEqual(code, 0, err)
            for mark in [*marks, "MARK-unit-token", "MARK-hidden"]:
                self.assertNotIn(mark, out)
            self.assertIn("[redacted]", out)
        for q in statements:
            self.assertNotRegex(q, r"\btoken\b|\bhidden\b|SELECT \*")

    def test_missing_and_refused_token_files(self):
        self.loop(1)
        os.chmod(self.gitea, 0o644)
        self.config("loop.auth_token_file", "/etc/hostname")
        self.snap()
        self.snap("L1")
        os.remove(self.gitea)
        self.config("loop.auth_token_file", "~/.config/none")
        self.snap()
        self.snap("L1")

    def test_a_round_is_refused(self):
        self.env.update(ORK_ROUND="x", ORK_ROUND_STATE=self.env["ORK_STATE"])
        code, out, _ = self.call()
        self.assertEqual((code, out), (3, ""))


class SnapshotDamage(Snapshot):
    def db(self):
        return os.path.join(self.env["ORK_STATE"], "ork.db")

    def bytes(self):
        with open(self.db(), "rb") as f:
            return f.read()

    def test_usage(self):
        self.loop(1)
        for args in (["L9"], ["x"], ["L99999999999999999999"], ["--days", "0"], ["--days", "-1"], ["--days", "3651"],
                     ["--days", "two"]):
            self.fails(2, *args)
        self.snap("--days", "1")
        self.snap("--days", "3650")

    def test_nothing_is_written(self):
        self.loop(1)
        self.sql("PRAGMA journal_mode=DELETE")
        before = self.bytes()
        with mock.patch.object(schema, "db", side_effect=AssertionError("schema.db")):
            self.snap()
            self.snap("L1")
        self.assertEqual(self.bytes(), before)

    def test_missing_table_is_not_added(self):
        self.sql("DROP TABLE spend")
        before = self.sql("SELECT sql FROM sqlite_master")
        self.assertIn("run `ork loops` once", self.fails(1))
        self.assertEqual(self.sql("SELECT sql FROM sqlite_master"), before)

    def test_missing_column(self):
        self.sql("DROP TABLE jobs")
        self.sql("CREATE TABLE jobs(id TEXT)")
        self.loop(1)
        self.assertIn("run `ork loops` once", self.fails(1))

    def test_no_database(self):
        os.remove(self.db())
        self.assertIn("there is no", self.fails(1))
        self.assertFalse(os.path.exists(self.db()))

    def test_empty_beside_a_copy(self):
        open(self.db(), "w").close()
        self.put_file(os.path.join(self.env["ORK_STATE"], "backup", "ork-2026-06-14.db"), "x")
        err = self.fails(1)
        self.assertIn("run no ork command", err)
        self.assertIn("section 9", err)

    def test_damaged(self):
        with open(self.db(), "wb") as f:
            f.write(b"not a database at all " * 500)
        for name in (self.db() + "-wal", self.db() + "-shm"):
            with contextlib.suppress(FileNotFoundError):
                os.remove(name)
        self.assertIn("run `ork loops` and follow its steps", self.fails(1))

    def test_other_error_has_its_text(self):
        os.chmod(self.db(), 0)
        self.assertIn("unable to open database file", self.fails(1))

    def test_state_path_that_needs_quoting(self):
        odd = os.path.join(self.d, "st ?#%41")
        shutil.copytree(self.env["ORK_STATE"], odd)
        self.env["ORK_STATE"] = odd
        self.assertEqual(self.snap()["loops"], [])

    def test_one_moment(self):
        self.loop(1, state="parked", park_reason="policy")
        real = snapshot.connect

        def resume(statement):
            if "FROM loop_units" in statement and not written:
                written.append(True)
                self.sql("UPDATE loops SET state='running', park_reason=NULL")
                self.event("L1", "parked", "policy: later")
        written = []

        def traced():
            c = real()
            c.set_trace_callback(resume)
            return c
        with mock.patch.object(snapshot, "connect", traced):
            [loop] = self.snap()["loops"]
        self.assertTrue(written)
        self.assertEqual((loop["state"], loop["stop"]["detail"]), ("parked", ""))

    def test_bad_rows_spoil_only_their_field(self):
        self.loop(1)
        self.unit(1, 1)
        self.loop(2, job="nojob", n=5, attempt="none", created="soon", updated="", usd="much", phase="odd")
        self.unit(2, 1, phase=None, started="x", ended="y", usd="?")
        self.sql("UPDATE loop_units SET role=CAST(X'ff' AS TEXT) WHERE loop=2")
        out = self.by_id(self.snap())
        bad = out[2]
        self.assertEqual([bad[k] for k in ("title", "created", "started", "since", "stage", "usd", "pr", "stages")],
                         [None, None, None, None, None, 0.0, None, {}])
        self.assertEqual((bad["job"], bad["repo"], bad["state"]), ("nojob", "nojob", "running"))
        self.assertEqual((out[1]["usd"], out[1]["stage"], out[1]["title"]), (1.5, "build", "t"))
        self.assertIsNone(self.snap("L2")["units"][0]["stage"])


class SnapshotSpans(Snapshot):
    def test_spans_of_a_running_and_an_ended_loop(self):
        for lid, state in ((1, "running"), (2, "done")):
            self.loop(lid, state=state, updated=local(NOW - 60))
            self.unit(lid, 1, started=utc(NOW - 3600), ended=utc(NOW - 3500))
            self.event(f"L{lid}", "unit-start", "u1 green m session s")
            self.event(f"L{lid}", "unit-end", "u1 green ok")
            self.event(f"L{lid}", "parked", "question: which?", ts=local(NOW - 3480))
        out = self.snap()
        self.assertEqual(out["format"], 1)
        for lid, shown, end in ((1, out["loops"], None), (2, out["recent"], NOW - 60)):
            [loop] = shown
            self.assertEqual([(s["kind"], s["why"]) for s in loop["spans"]],
                             [("queue", None), ("build", None), ("person", "question")])
            self.assertEqual((loop["spans"][0]["start"], loop["spans"][-1]["end"], loop["ended"]),
                             (loop["created"], end, end))
            self.assertEqual(self.snap(f"L{lid}")["spans"], loop["spans"])


class SnapshotCost(Snapshot):
    def measured(self):
        statements, programs = [], []
        real, popen = snapshot.connect, subprocess.Popen

        def traced():
            c = real()
            c.set_trace_callback(statements.append)
            return c

        def spy(cmd, *args, **kwargs):
            programs.append(cmd)
            return popen(cmd, *args, **kwargs)
        with mock.patch.object(snapshot, "connect", traced), mock.patch.object(subprocess, "Popen", spy):
            out = self.snap()
        return len(statements), programs, len(out["loops"])

    def test_statements_and_git_calls_do_not_grow(self):
        self.loop(1)
        self.loop(2, state="parked", park_reason="question")
        few = self.measured()
        for lid in range(3, 401):
            self.loop(lid)
            self.unit(lid, 1)
        many = self.measured()
        self.assertEqual((few[2], many[2]), (2, 400))
        self.assertEqual(few[0], many[0])
        self.assertEqual([p[0] for p in many[1]], ["git"])


if __name__ == "__main__":
    unittest.main()
