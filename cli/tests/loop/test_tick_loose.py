#!/usr/bin/env python3
"""Tests for ork loose and for the runner's part of it: which changed pieces of a merged loop no test holds (#757).
Run: python3 -I cli/tests/loop/test_tick_loose.py -v"""
import glob
import json
import os
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.loop import places

COLD_STARTS = 1, "a command of the trial asks for a place while self.ork waits for that trial"
PROBE = """import json, os, signal, subprocess, sys
top, clock, *report = sys.argv[1:]
def text(name):
    try:
        with open(name, encoding="latin-1") as f:
            return f.read()
    except FileNotFoundError:
        return ""
code = text("src/calc.py").splitlines()
name = text("src/name.py")
there = {"five": "v5 = 50" in code, "twenty": "v20 = 200" in code, "gone": "v35 = 35" not in code, "extra": text("src/docs/needs.txt"),
         "name": name != 'NAME = "\\xe9"\\n',
         "left out": "# why" in code and "" in code and text("src/a.md") and text("tests/test_k1.py"),
         "damage": {"v5 = 5", "v5 = 50"} & set(code) and {"v20 = 20", "v20 = 200"} & set(code) and "v60 = 60" in code
         and code[:3] == ["t1 = 1", "t2 = 2", "t3 = 3"] and name in ('NAME = "\\xe9"\\n', 'NAME = "e"\\n')
         and ("v5 = 50" in code) == ("v8 = 8" not in code)}
missing = [name for name, found in there.items() if not found]
plan = json.loads(text(os.path.join(top, "plan")))
does = plan.get(",".join(missing), "pass")
if report and does != "no report":
    with open(report[0], "w") as f:
        f.write(f'<testsuite><testcase classname="tests.test_k1" name="test_add">{"<failure/>" * (does == "red")}</testcase></testsuite>')
if report:
    sys.exit(does in ("red", "no report"))
used, ready = (os.path.join(os.environ["TMPDIR"], name) for name in ("used", "ready"))
asked = subprocess.run(plan["asks"], env=plan["env"]).returncode if "asks" in plan and not missing else None
with open(os.path.join(top, "runs"), "a") as f:
    f.write(json.dumps({"missing": missing, "cwd": os.getcwd(), "fresh": os.path.exists(ready) and not os.path.exists(used),
                        "nice": os.nice(0), "asked": asked}) + "\\n")
open(used, "w").close()
later = 3601 if does == "hang" else plan.get("seconds", 0)
if later:
    with open(clock + ".new", "w") as f:
        f.write(str(float(text(clock)) + later))
    os.replace(clock + ".new", clock)
if does == "block":
    with open(os.path.join(top, "blocked"), "w") as f:
        f.write(f"{os.getpid()}\\n")
if does in ("block", "hang"):
    signal.pause()
sys.exit(does == "fail")
"""
MOVED = ["t1 = 1", "t2 = 2", "t3 = 3"]
OLD = [f"v{n} = {n}" for n in range(1, 61)]
NEW = [*OLD[:4], "v5 = 50", *OLD[5:7], *OLD[8:19], "v20 = 200", *OLD[20:34], *OLD[35:45], "# why", *OLD[45:55], "", *OLD[55:]]
CHANGE = {"src/calc.py": "\n".join(NEW) + "\n", "src/docs/needs.txt": "EXTRA = 1\nMORE = 2\n", "src/name.py": 'NAME = "e"\n',
          "tests/test_k1.py": "x = 1\n"}
PIECES = [("src/calc.py", [8, 10]), ("src/calc.py", [22, 22]), ("src/calc.py", [36, 36]), ("src/docs/needs.txt", [1, 2]), ("src/name.py", [1, 1])]


class Issue757(harness.MergeClock, harness.SyncBase):
    def setUp(self):
        super().setUp()
        self.push_other("src/calc.py", "")
        with open(self.path("other/src/name.py"), "wb") as f:
            f.write(b'NAME = "\xe9"\n')
        self.push_other("src/calc.py", "\n".join(OLD) + "\n")
        self.probe = self.path("probe.py")
        with open(self.probe, "w") as f:
            f.write(PROBE)
        self.accept = shlex.join([sys.executable, "-I", self.probe, self.d, self.env["ORK_CLOCK"]])
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1", self.accept)
        self.orks(["config-set", "loop.loose_max_min", "525600"], ["config-set", "loop.max_heavy", "1"])

    def path(self, name):
        return os.path.join(self.d, name)

    def plan(self, **does):
        with open(self.path("plan"), "w") as f:
            json.dump(does, f)

    def started(self, *plan_loop):
        at = super().started(*plan_loop)
        for name, text in CHANGE.items():
            os.makedirs(os.path.dirname(os.path.join(at[1], name)), exist_ok=True)
            with open(os.path.join(at[1], name), "w") as f:
                f.write(text)
        return at

    def approved(self, *change):
        """The base moves before the merge: another change puts three lines above those of the loop."""
        at = super().approved(*change)
        self.push_other("src/calc.py", "\n".join([*MOVED, *OLD]) + "\n")
        return at

    def runs(self):
        return [json.loads(line) for line in harness.read_file(self.path("runs")).splitlines()]

    def undone(self):
        return [r["missing"] for r in self.runs() if r["missing"]]

    def loose(self, *flags):
        found, _ = json.JSONDecoder().raw_decode(self.ork("loose", "L1", *flags))
        self.assertEqual((found["loop"], found["done"]), (1, found["done"] is True), found)
        self.assertFalse(found["done"] and None in [p["result"] for p in found["pieces"]], found)
        for p in found["pieces"] or ():
            self.assertEqual((bool(p["tests"]), bool(p["why"])), (p["result"] == "held", p["result"] in ("unclear", "left-out")), p)
        return found

    def assert_results(self, found, *want):
        self.assertTrue(found["done"], found)
        got = [p["result"] for p in found["pieces"]]
        self.assertEqual([(p["file"], p["lines"]) for p in found["pieces"]], PIECES)
        self.assertEqual([result for result, one in zip(got, want) if one], [one for one in want if one], found)

    def facts(self):
        git = lambda *a: harness.run("git", "-C", self.repo, *a)
        rows = [self.sql(f"SELECT * FROM {table}") for table in ("loops", "attempts", "tasks", "spend")]
        return rows, git("status", "--porcelain"), git("for-each-ref"), git("worktree", "list"), len(self.calls("claude"))

    def assert_sandboxed(self, wt):
        """Every run of the probe was a command in the step sandbox with the limits of a step, in a new worktree after SETUP."""
        runs, mine = self.runs(), lambda name: [x for x in self.calls(name) if any(self.probe in w for w in x["command"])]
        self.assertEqual([r for r in runs if not r["fresh"] or r["cwd"] in (self.repo, os.path.realpath(self.repo), wt)], [])
        self.assertEqual(len([b for b in mine("bwrap") if any(self.accept in w and ".xml" not in w for w in b["command"])]), len(runs))
        self.assertEqual([b["options"] for b in mine("bwrap") if ["--unshare-net"] not in b["options"]], [])
        limits = [(x["slice"], x["properties"]["MemoryMax"], int(x["properties"]["RuntimeMaxSec"])) for x in mine("systemd_run")]
        self.assertEqual([x for x in limits if x[:2] != ("ork.slice", "25%") or x[2] > 3660], [])

    def test_on_request(self):
        self.ork("config-set", "loop.loose_check", "yes", code=2)
        self.ork("plan-set", "j", "--setup", "test ! -d .ork-tmp || touch .ork-tmp/ready")
        self.plan()
        _, wt, head = self.approved("src/a.md", "text\n", f"loop.suite_junit_cmd={self.accept} {{junit}}")
        self.ork("loose", "L1", "--run", code=3)
        self.drive()
        self.assertEqual(len(self.events("merged")), 1)
        self.red_round(head)
        for _ in range(2):
            self.tick(post=False)
        self.assertEqual((self.loose()["pieces"], self.sql("SELECT role FROM loop_units WHERE loop IS NULL")), (None, []))
        before = self.facts()
        os.rename(self.origin, self.origin + ".away")
        heavy = {"asks": [sys.executable, harness.ORK, "heavy", "--wait-max", "0", "--", "true"], "env": self.env}
        cases = (({"five": "fail", "gone": "red", "extra": "hang", **heavy}, "50", "525600", ("held", "loose", "held", "unclear"), range(4, 6)),
                 ({"": "fail", "five": "fail"}, "50", "525600", ("unclear",) * 5, range(6)),
                 ({"five": "no report"}, "1", "525600", ("unclear", *["left-out"] * 4), range(1, 2)),
                 ({"five": "fail", "seconds": 25}, "50", "1", ("held", None, *["left-out"] * 3), range(1, 3)))
        for does, most, minutes, want, count in cases:
            with self.subTest(want=want, most=most, minutes=minutes):
                self.plan(**does)
                self.ork("config-set", "loop.loose_max_pieces", most)
                self.ork("config-set", "loop.loose_max_min", minutes)
                earlier, tried = len(self.runs()), len(self.undone())
                found = self.loose("--run")
                self.assert_results(found, *want)
                self.assertEqual(self.loose(), found)
                first = self.runs()[earlier]
                self.assertEqual((first["missing"], first["asked"]), ([], 75 if "asks" in does else None), "a trial holds a place")
                named = {p["lines"][0]: p["tests"] for p in found["pieces"] if p["result"] == "held"}
                self.assertEqual([at for at, test in ((8, self.accept), (36, "tests.test_k1.test_add"))
                                  if at in named and test not in named[at]], [], named)
                self.assertIn(len(self.undone()) - tried, count, self.undone())
                self.assertEqual(self.facts(), before)
        self.assertEqual([m for m in self.undone() if m not in (["five"], ["twenty"], ["gone"], ["extra"], ["name"])], [])
        self.assert_sandboxed(wt)

    def red_round(self, head):
        """The merged loop had a red round, whose visible test is in the report of loop.suite_junit_cmd."""
        os.makedirs(self.udir(1, 90))
        with open(os.path.join(self.udir(1, 90), "out.json"), "w") as f:
            json.dump(harness.result({"tests": harness.TESTS}), f)
        self.sql("INSERT INTO loop_units(loop, seq, kind, role, dir, started, ended, outcome) SELECT 1, 90, 'round', 'red', ?,"
                 " created, created, 'ok' FROM loops WHERE id=1", self.udir(1, 90))
        self.sql("UPDATE loops SET red_head=? WHERE id=1", head)

    def _open_launches(self):
        """Also the units without a loop: a clock that goes on before a unit is known to the fake systemd makes it a lost one."""
        return self.sql("SELECT unit, dir FROM loop_units WHERE ended IS NULL AND unit IS NOT NULL")

    def ticks(self, sign, what):
        for _ in range(4):
            self.advance(40)
            self.tick(post=False)
        self.until(sign, what)

    def blocked(self):
        """The runner's trial has come to the piece at which the probe blocks: the process id of the probe."""
        self.ticks(lambda: harness.read_file(self.path("blocked")).endswith("\n"), "the trial at its second piece")
        pid = int(harness.read_file(self.path("blocked")))
        os.remove(self.path("blocked"))
        return pid

    def heavy_waits(self):
        """A person's ork heavy, in this process, waits for a place: the path of its entry."""
        path = os.path.join(self.env["ORK_STATE"], "heavy", "0-1.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump({"boot": places.boot(), "pid": os.getpid(), "pid_start": places.pid_start(os.getpid()), "name": "make",
                       "unit": "ork-heavy-x", "state": "waiting", "asked": 0, "order": 1, "until": 2_000_000, "started": None}, f)
        return path

    def finish(self):
        self.ticks(lambda: ["extra"] in self.undone(), "the trial at its last piece")
        for _ in range(4):
            self.until(lambda: not any(u.get("ActiveState") == "active" for u in self.state("units.json").values()), "no unit runs")
            self.tick(post=False)
            found = self.loose()
            if found["done"]:
                return found
        self.fail(f"the trial does not end: {found}")

    def test_by_the_runner(self):
        self.orks(["config-set", "loop.loose_check", "on"], ["plan-new", "Other", "--id", "k"], ["plan-set", "k", "--repo", self.repo, "--landing",
                   "pr", "--suite", "true", "--done", "true", "--done-cond", "done", "--loop", "loop.suite_junit_cmd=true {junit}"],
                  ["plan-move", "k", "next"], *(["task-add", job, "2", "--title", "t", "--accept", "true"] for job in ("j", "k")))
        self.plan(five="fail", twenty="block", extra="fail")
        self.approved("src/a.md", "text\n")
        self.drive()
        for job, wants, free_gb in (("k", "a loop for a place", 24), (None, "ork heavy", 24), ("j", "a loop for memory", 4)):
            pid, found = self.blocked(), self.loose()
            self.assertEqual((found["done"], [p["result"] for p in found["pieces"]]), (False, ["held", *[None] * 4]))
            self.set_mem(free_gb)
            lid = int(self.ork("loop", "start", job, "2").split()[0][1:]) if job else self.heavy_waits()
            self.tick(post=False)
            self.assertTrue(self.gone(pid), f"the trial still runs beside {wants}")
            self.plan(five="fail", extra="fail", **{} if job == "j" else {"twenty": "block"})
            self.set_mem(24)
            self.advance(40)
            self.tick(post=False)
            if job:
                self.assertNotEqual(self.sql("SELECT role FROM loop_units WHERE loop=?", lid), [])
                self.ork("loop", "cancel", f"L{lid}")
            else:
                os.remove(lid)
        self.assert_results(self.finish(), "held", "loose", "loose", "held")
        self.assertEqual([self.undone().count([name]) for name in ("five", "twenty", "gone", "extra")], [1, 4, 1, 1])
        weights = {x["properties"].get("CPUWeight") for x in self.calls("systemd_run") if any(self.probe in w for w in x["command"])}
        self.assertTrue({r["nice"] for r in self.runs() if r["missing"]} == {19} or weights <= {"1", "idle"}, "not at the lowest priority")
        count = len(self.runs())
        for _ in range(2):
            self.advance(40)
            self.tick(post=False)
        self.assertEqual(len(self.runs()), count)


class Issue757Docs(unittest.TestCase):
    def test_one_page_explains_it(self):
        words = ("ork loose L<id>", "--run", "loop.loose_check", "loop.loose_max_pieces", "loop.loose_max_min", "`held`", "`loose`",
                 "`unclear`", "`left-out`", "`pieces`", "`done`")
        pages = {p: harness.read_file(p) for p in glob.glob(os.path.join(harness.ROOT, "docs", "*.md"))}
        lacks = {os.path.basename(p): [w for w in words if w not in text] for p, text in pages.items()}
        self.assertIn([], lacks.values(), lacks)


if __name__ == "__main__":
    unittest.main()
