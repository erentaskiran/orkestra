#!/usr/bin/env python3
"""More cases of `ork loop end-command`: the rest of the line, a background command with the same line, the printed
start of a queued call, what cannot be told for certain, and the round guard.
Run: python3 -I cli/tests/loop/test_control_end_command_cases.py -v"""
import calendar
import glob
import json
import os
import re
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import fakelib
from orkloop import cli

HANGS = "tail -f /dev/null"
SAME = "tail -n 1 -f /dev/null"
QUEUED_S = 4
STARTED = re.compile(r"\bstarted (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\.(\d{3})Z")
AGENT = r'''#!/usr/bin/env python3
import datetime, json, os, shlex, signal, subprocess, sys, time

home, session = os.environ["CLAUDE_CONFIG_DIR"], sys.argv[sys.argv.index("--session-id") + 1]
with open(__file__ + ".json") as f:
    plan = json.load(f)
os.makedirs(os.path.join(home, "projects", "-work"))
seen = {"agent": os.getpid(), "shells": [], "began": [], "exits": []}


def line(kind, content):
    at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    with open(os.path.join(home, "projects", "-work", session + ".jsonl"), "a") as f:
        f.write(json.dumps({"type": kind, "timestamp": at, "message": {"role": kind, "content": content}}) + "\n")


def ask(n, command, **more):
    line("assistant", [{"type": "tool_use", "id": f"toolu_{n}", "name": "Bash", "input": {"command": command, **more}}])


def answer(n):
    line("user", [{"type": "tool_result", "tool_use_id": f"toolu_{n}", "content": ""}])


def note():
    with open(os.path.join(home, "seen.new"), "w") as f:
        json.dump(seen, f)
    os.replace(os.path.join(home, "seen.new"), os.path.join(home, "seen.json"))


def shell(command):
    seen["began"].append(time.time())
    p = subprocess.Popen(["/bin/sh", "-c", f"eval {shlex.quote(command)} && pwd -P >/dev/null"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, start_new_session=True)
    seen["shells"].append(p.pid)
    return p


if plan["background"]:
    ask("b", plan["background"], run_in_background=True)
    shell(plan["background"])
    time.sleep(0.1)
    answer("b")
    time.sleep(0.1)
for n, command in enumerate(plan["commands"]):
    ask(n, command)
for n, command in enumerate(plan["commands"]):
    p = shell(command)
    note()
    seen["exits"].append(p.wait())
    answer(n)
    note()
signal.pause()
'''


class Cases(harness.Rounds):
    def setUp(self):
        super().setUp()
        self.agent = os.path.join(self.d, "agent", "cli.py")
        os.mkdir(os.path.dirname(self.agent))
        with open(self.agent, "w") as f:
            f.write(AGENT)
        os.chmod(self.agent, 0o755)
        self.orks(["config-set", "loop.contract.cmd", self.agent])

    def begin(self, commands, background=None):
        """A round whose agent waits for the first of the commands."""
        with open(self.agent + ".json", "w") as f:
            json.dump({"commands": commands, "background": background}, f)
        self.start(1)
        self.tick()
        return self.until(self.seen, "the agent")

    def seen(self):
        return json.loads(harness.read_file(os.path.join(self.d, "sess", "L1", "u1", "seen.json")) or "null")

    def once(self, what, ready):
        return self.until(lambda: ready(self.seen()) and self.seen(), what)

    def whole(self, pid, count):
        self.until(lambda: len(fakelib.tree(pid)) == count, f"the {count} processes of {pid}")

    def living(self, mine):
        return {pid for root in [mine["agent"], *mine["shells"]] for pid in fakelib.tree(root) if not self.gone(pid)}

    def noted(self):
        return self.sql("SELECT loop, text FROM dossier ORDER BY id")

    def test_nothing_of_the_rest_of_the_line_starts(self):
        marker = os.path.join(self.d, "marker")
        mine = self.begin([f"{HANGS}; touch {marker}", "printf next"])
        self.whole(mine["shells"][-1], 2)
        self.ork("loop", "end-command", "L1", "--yes")
        self.assertNotEqual(self.once("the agent to go on", lambda s: len(s["exits"]) == 2)["exits"][0], 0)
        self.assertFalse(os.path.exists(marker))

    def test_a_background_command_with_the_same_line_lives(self):
        mine = self.begin([SAME], background=SAME)
        for pid in mine["shells"]:
            self.whole(pid, 2)
        background, command = (set(fakelib.tree(pid)) for pid in mine["shells"])
        before = self.living(mine)
        self.ork("loop", "end-command", "L1", "--yes")
        self.assertEqual([pid for pid in background if self.gone(pid)], [])
        self.assertEqual(self.living(mine), before - command)

    def test_the_start_is_that_of_the_process_not_of_the_call(self):
        self.begin([f"sleep {QUEUED_S}", HANGS])
        mine = self.once("the second command", lambda s: len(s["shells"]) == 2)
        self.whole(mine["shells"][-1], 2)
        said = self.ork("loop", "end-command", "L1")
        found = STARTED.search(said)
        started = calendar.timegm(time.strptime(found[1], "%Y-%m-%dT%H:%M:%S")) + int(found[2]) / 1000
        self.assertLess(abs(started - mine["began"][-1]), QUEUED_S / 2, said)

    def test_what_cannot_be_told_ends_nothing(self):
        mine = self.begin([HANGS])
        self.whole(mine["shells"][-1], 2)
        [session] = glob.glob(os.path.join(self.d, "sess", "L1", "u1", "projects", "*", "*.jsonl"))
        good, before = harness.read_file(session), self.living(mine)
        for case, text in (("not JSON", "{\n" + good), ("another text in the call", good.replace(HANGS, "tail -f x")),
                           ("no session file", None)):
            with self.subTest(case):
                if text is None:
                    os.remove(session)
                else:
                    with open(session, "w") as f:
                        f.write(text)
                said = self.ork("loop", "end-command", "L1", "--yes", code=3)
                self.assertNotIn("Traceback", said)
                self.assertEqual((self.living(mine), self.noted()), (before, []), said)

    def test_an_agent_in_a_round_cannot_run_it(self):
        self.env.update(ORK_ROUND="token", ORK_ROUND_STATE=self.env["ORK_STATE"])
        self.assertIn("from an agent round", self.ork("loop", "end-command", "L1", "--yes", code=3))
        self.assertNotIn("loop end-command", cli.ROUND_READ_ONLY)


if __name__ == "__main__":
    unittest.main()
