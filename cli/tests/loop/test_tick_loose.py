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

PROBE = """import json, os, signal, sys
top, clock = sys.argv[1:]
def text(name):
    try:
        with open(name) as f:
            return f.read()
    except FileNotFoundError:
        return ""
code = text("src/calc.py").splitlines()
there = {"five": "v5 = 50" in code, "twenty": "v20 = 200" in code, "gone": "v35 = 35" not in code, "extra": text("src/extra.py"),
         "left out": "# why" in code and "" in code and text("docs/a.md") and text("tests/test_calc.py"),
         "damage": {"v5 = 5", "v5 = 50"} & set(code) and {"v20 = 20", "v20 = 200"} & set(code) and "v60 = 60" in code}
missing = [name for name, found in there.items() if not found]
used = os.path.join(os.environ["TMPDIR"], "used")
with open(os.path.join(top, "runs"), "a") as f:
    f.write(json.dumps({"missing": missing, "cwd": os.getcwd(), "used": os.path.exists(used), "nice": os.nice(0)}) + "\\n")
open(used, "w").close()
plan = json.loads(text(os.path.join(top, "plan")))
does = plan.get(",".join(missing), "pass")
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
OLD = [f"v{n} = {n}" for n in range(1, 61)]
NEW = [*OLD[:4], "v5 = 50", *OLD[5:19], "v20 = 200", *OLD[20:34], *OLD[35:45], "# why", *OLD[45:55], "", *OLD[55:]]
CHANGE = {"src/calc.py": "\n".join(NEW) + "\n", "docs/a.md": "text\n", "tests/test_calc.py": "x = 1\n"}
PIECES = [("src/calc.py", [5, 5]), ("src/calc.py", [20, 20]), ("src/calc.py", [34, 34]), ("src/extra.py", [1, 2])]


class Issue757(harness.MergeClock, harness.SyncBase):
    def setUp(self):
        super().setUp()
        self.push_other("src/calc.py", "\n".join(OLD) + "\n")
        self.probe = self.path("probe.py")
        with open(self.probe, "w") as f:
            f.write(PROBE)
        self.sql("UPDATE tasks SET accept=? WHERE job='j' AND n=1",
                 shlex.join([sys.executable, "-I", self.probe, self.d, self.env["ORK_CLOCK"]]))
        self.ork("config-set", "loop.loose_max_min", "525600")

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

    def runs(self):
        return [json.loads(line) for line in harness.read_file(self.path("runs")).splitlines()]

    def undone(self):
        return [r["missing"] for r in self.runs() if r["missing"]]

    def loose(self, *flags):
        found, _ = json.JSONDecoder().raw_decode(self.ork("loose", "L1", *flags))
        self.assertEqual((found["loop"], found["done"]), (1, found["done"] is True), found)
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
        """Every run of the probe was a command in the step sandbox with the limits of a step, in a new worktree."""
        runs, mine = self.runs(), lambda name: [x for x in self.calls(name) if any(self.probe in w for w in x["command"])]
        self.assertEqual([r for r in runs if r["used"] or r["cwd"] in (self.repo, os.path.realpath(self.repo), wt)], [])
        self.assertEqual(len(mine("bwrap")), len(runs))
        self.assertEqual([b["options"] for b in mine("bwrap") if ["--unshare-net"] not in b["options"]], [])
        limits = [(x["slice"], x["properties"]["MemoryMax"], int(x["properties"]["RuntimeMaxSec"])) for x in mine("systemd_run")]
        self.assertEqual([x for x in limits if x[:2] != ("ork.slice", "25%") or x[2] > 3660], [])

    def test_on_request(self):
        self.plan()
        wt = self.approved("src/extra.py", "EXTRA = 1\nMORE = 2\n")[1]
        self.ork("loose", "L1", "--run", code=3)
        self.drive()
        self.assertEqual(len(self.events("merged")), 1)
        for _ in range(2):
            self.tick(post=False)
        self.assertEqual((self.loose()["pieces"], self.sql("SELECT role FROM loop_units WHERE loop IS NULL")), (None, []))
        before = self.facts()
        os.rename(self.origin, self.origin + ".away")
        cases = (({"five": "fail", "gone": "fail", "extra": "hang"}, "50", "525600", ("held", "loose", "held", "unclear"), range(4, 5)),
                 ({"": "fail", "five": "fail"}, "50", "525600", ("unclear",) * 4, range(5)),
                 ({"five": "fail"}, "1", "525600", ("held", "left-out", "left-out", "left-out"), range(1, 2)),
                 ({"five": "fail", "seconds": 25}, "50", "1", ("held", None, "left-out", "left-out"), range(1, 3)))
        for does, most, minutes, want, count in cases:
            with self.subTest(does=does, most=most, minutes=minutes):
                self.plan(**does)
                self.ork("config-set", "loop.loose_max_pieces", most)
                self.ork("config-set", "loop.loose_max_min", minutes)
                earlier, tried = len(self.runs()), len(self.undone())
                found = self.loose("--run")
                self.assert_results(found, *want)
                self.assertEqual(self.loose(), found)
                self.assertEqual(self.runs()[earlier]["missing"], [])
                self.assertIn(len(self.undone()) - tried, count, self.undone())
                self.assertEqual(self.facts(), before)
        self.assertEqual([m for m in self.undone() if m not in (["five"], ["twenty"], ["gone"], ["extra"])], [])
        self.assert_sandboxed(wt)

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
        self.orks(["config-set", "loop.loose_check", "on"], ["config-set", "loop.max_heavy", "1"], ["plan-new", "Other", "--id", "k"],
                  ["plan-set", "k", "--repo", self.repo, "--landing", "pr", "--suite", "true", "--done", "true", "--done-cond", "done",
                   "--loop", "loop.suite_junit_cmd=true {junit}"],
                  ["plan-move", "k", "next"], *(["task-add", job, "2", "--title", "t", "--accept", "true"] for job in ("j", "k")))
        self.plan(five="fail", twenty="block", extra="fail")
        self.approved("src/extra.py", "EXTRA = 1\nMORE = 2\n")
        self.drive()
        for job, wants, free_gb, then in (("k", "place", 24, {"twenty": "block"}), ("j", "memory", 4, {})):
            with self.subTest(wants=wants):
                pid = self.blocked()
                self.assertFalse(self.loose()["done"])
                self.set_mem(free_gb)
                lid = int(self.ork("loop", "start", job, "2").split()[0][1:])
                self.tick(post=False)
                self.assertTrue(self.gone(pid), "the trial still runs while a loop waits")
                self.plan(five="fail", extra="fail", **then)
                self.set_mem(24)
                self.advance(40)
                self.tick(post=False)
                self.assertNotEqual(self.sql("SELECT role FROM loop_units WHERE loop=?", lid), [])
                self.ork("loop", "cancel", f"L{lid}")
        self.assert_results(self.finish(), "held", "loose", "loose", "held")
        self.assertEqual([self.undone().count([name]) for name in ("five", "twenty", "gone", "extra")], [1, 3, 1, 1])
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
