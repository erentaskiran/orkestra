#!/usr/bin/env python3
"""Tests for doubles/orkfork.
Run: python3 -I tests/doubles/test_orkfork.py -v"""
import ast
import glob
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import textwrap
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
import orkfork


PRELUDE = f"""import json, os, signal, subprocess, sys, threading, time
sys.dont_write_bytecode = True
sys.path.insert(0, {harness.HERE!r}); sys.path.insert(0, {os.path.join(harness.HERE, 'bin')!r})
import orkfork
"""
PROBE = r'''import sys
FIRST = sorted(sys.modules)
import atexit, json, os, time
COUNT = globals().get("COUNT", 0) + 1
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from orkloop import part
a = sys.argv[1:]
if a == ["first"]:
    print(json.dumps(FIRST))
elif a == ["shape"]:
    print(list(sys.flags), os.getpgrp(), sys.path[0] == os.path.dirname(os.path.abspath(__file__)), __file__,
          part.__file__, part.__spec__.name, sys.stdin.read() == "", sys.stdout.encoding, sys.stderr.errors)
elif a == ["count"]:
    part.COUNT += 1
    print(COUNT, part.COUNT, part.WORD)
elif a == ["env"]:
    print(sorted(os.environ), os.getcwd())
elif a == ["tz"]:
    print(time.tzname, time.localtime(0)[:5])
elif a == ["text"]:
    print("out"); sys.exit("text")
elif a == ["code"]:
    sys.exit(300)
elif a == ["raise"]:
    print("before"); {}["key"]
elif a == ["break"]:
    raise KeyboardInterrupt
elif a == ["atexit"]:
    atexit.register(lambda: print("bye", COUNT)); print("hi")
elif a == ["file"]:
    HELD = open("held", "w"); HELD.write("kept"); part.HELD = open("held2", "w"); part.HELD.write("kept too")
elif a == ["surrogate"]:
    print("bad \udcff", file=sys.stderr)
elif a == ["full"]:
    sys.stdout = open("/dev/full", "w"); print("lost")
elif a == ["sleep"]:
    with open("runs", "a") as f:
        f.write("x")
    with open("pid", "w") as f:
        f.write(f"{os.getpid()} {os.getppid()}")
    time.sleep(60)
elif a[:1] == ["span"]:
    start = time.monotonic(); time.sleep(0.2); print(start, time.monotonic()); sys.exit(int(a[1]))
'''
PART = 'COUNT = 0\nWORD = "one"\n'
SAME = ("shape", "count", "env", "text", "code", "raise", "break", "atexit", "surrogate")
STARTS = re.compile(r"(^|[\s/])ork\.py(\s|$)")


def is_script(x):
    """Whether an expression is the path of ork.py: ORK, harness.ORK, copy_script or os.path.join(..., "ork.py")."""
    if isinstance(x, ast.Name):
        return x.id in ("ORK", "copy_script")
    if isinstance(x, ast.Attribute):
        return x.attr == "copy_script" or x.attr == "ORK" and ast.unparse(x.value) == "harness"
    return (isinstance(x, ast.Call) and ast.unparse(x.func) == "os.path.join" and bool(x.args)
            and isinstance(x.args[-1], ast.Constant) and x.args[-1].value == "ork.py")


def direct_starts(source):
    """How often the script stands in a command: in a list or tuple, beside sys.executable in a call, in an f-string."""
    n = 0
    for x in ast.walk(ast.parse(source)):
        if isinstance(x, (ast.List, ast.Tuple)):
            n += sum(is_script(y) for y in x.elts)
        elif isinstance(x, ast.Call) and any(ast.unparse(y) == "sys.executable" for y in x.args):
            n += sum(is_script(y) for y in x.args)
        elif isinstance(x, ast.JoinedStr):
            n += sum(is_script(y.value) if isinstance(y, ast.FormattedValue) else bool(STARTS.search(y.value))
                     for y in x.values)
    return n


class Forked(harness.Sim):
    """Runs test processes of their own as scripts, with ORK_TEST_SPAWN removed."""

    def setUp(self):
        super().setUp()
        self.env.pop("ORK_TEST_SPAWN", None)
        self.scripts = os.path.join(self.d, "scripts")
        os.makedirs(os.path.join(self.scripts, "orkloop"))
        for name, text in (("ork.py", PROBE), ("orkloop/__init__.py", ""), ("orkloop/part.py", PART)):
            self.write(name, text)
        self.probe = os.path.join(self.scripts, "ork.py")

    def write(self, name, text):
        with open(os.path.join(self.scripts, name), "w") as f:
            f.write(text)

    def script(self, text, probe=True):
        return PRELUDE + (f"orkfork.ORK = {self.probe!r}\n" if probe else "") + textwrap.dedent(text)

    def process(self, text, probe=True, **env):
        """The JSON a test process prints last."""
        p = subprocess.run([sys.executable, "-I", "-c", self.script(text, probe)], env=dict(self.env, **env), cwd=self.d,
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout.splitlines()[-1])


@unittest.skipUnless(hasattr(os, "pidfd_open"), "the helpers use cold starts here")
class Issue332ForkServer(Forked):
    def test_helpers_share_one_server(self):
        started = self.process("""
            seen = []
            sys.addaudithook(lambda e, a: seen.append([str(x) for x in a[1]]) if e == "subprocess.Popen" else None)
            import harness
            for cls in (harness.LoopJob, harness.Base, harness.Rounds):
                case = cls("setUp")
                case.setUp()
                for _ in range(3):
                    case.ork("plans")
                case.tearDown()
                case.doCleanups()
            print(json.dumps([c for c in seen if any(x.endswith("ork.py") for x in c)]))
            """, probe=False)
        self.assertEqual([c[1:] for c in started], [[os.path.join(harness.HERE, "bin", "orkfork.py"), "--serve", harness.ORK]])

    def test_override_keeps_its_time_limit(self):
        case = harness.WorktreeLocks("setUp")
        case.env = {}
        with mock.patch.object(orkfork, "run", return_value=subprocess.CompletedProcess([], 0, "o", "e")) as run:
            self.assertEqual(case.ork("plans"), "oe")
        self.assertEqual(run.call_args, mock.call(("plans",), {}, timeout=180))

    def test_ork_calls_equal_cold_ones(self):
        calls = (("plan-new", "Job", "--id", "j"), ("task-add", "j", "1", "--title", "t", "--accept", "true"),
                 ("config-set", "loop.max_rounds", "4"), ("config-show",), ("loops", "--json"), ("status",),
                 ("no-such-command",), ("task-set", "j", "1", "--loop", "budget.daily_usd=1"), ("--help",))
        got = []
        for way in ("cold", "forked"):
            home = os.path.join(self.d, way)
            os.mkdir(home)
            env = dict(self.env, ORK_STATE=os.path.join(home, "state"), ORK_NOW="2026-01-02 03:04")
            env.pop("ORK_TEST_SPAWN", None)
            out = []
            for call in calls:
                p = orkfork.run(call, env) if way == "forked" else subprocess.run(
                    [sys.executable, harness.ORK, *call], env=env, capture_output=True, text=True)
                out.append([p.returncode, p.stdout.replace(home, "H"), p.stderr.replace(home, "H")])
            c = sqlite3.connect(os.path.join(home, "state", "ork.db"))
            tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            out.append({t: c.execute(f"SELECT * FROM {t}").fetchall() for t in tables})
            c.close()
            got.append(out)
        self.assertEqual([x[0] for x in got[0][:-1]], [0, 0, 0, 0, 0, 0, 2, 3, 0])
        for call, cold, forked in zip([*calls, "tables"], *got):
            with self.subTest(call=call):
                self.assertEqual(forked, cold)

    def test_probe_calls_equal_cold_ones(self):
        rows = self.process(f"""
            os.environ["ONLY_HERE"] = "1"
            def both(arg, env, cwd="."):
                os.chdir(cwd)
                ways = [subprocess.run([sys.executable, orkfork.ORK, arg], env=env, stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True), orkfork.run([arg], env)]
                return [arg] + [[p.returncode, p.stdout, p.stderr] for p in ways]
            env = {{k: v for k, v in os.environ.items() if k != "ONLY_HERE"}}
            rows = [both(a, env) for a in {SAME!r} * 2] + [both("tz", dict(env, TZ="IST-5:30")), both("env", env, "src")]
            rows.append(["server", orkfork.CLIENT.server.poll()])
            print(json.dumps(rows))
            """ if os.makedirs(os.path.join(self.d, "src")) is None else "")
        self.assertEqual(rows.pop(), ["server", None])
        for arg, cold, forked in rows:
            with self.subTest(arg=arg):
                self.assertEqual(forked, cold)
        by = {r[0]: r[2] for r in rows}
        self.assertEqual(by["count"][1], "1 1 one\n")
        self.assertEqual([by[a][0] for a in ("text", "code", "raise", "break")], [1, 300 & 0xFF, 1, -signal.SIGINT])
        self.assertEqual(by["tz"][1], "('IST', 'IST') (1970, 1, 1, 5, 30)\n")

    def test_output_that_cannot_be_written_gives_120(self):
        rows = self.process("""
            env = dict(os.environ)
            ways = [subprocess.run([sys.executable, orkfork.ORK, "full"], env=env, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True), orkfork.run(["full"], env)]
            print(json.dumps([[p.returncode, p.stdout, bool(p.stderr)] for p in ways]))
            """)
        self.assertEqual(rows, [[120, "", True]] * 2)

    def test_files_held_in_globals_are_written(self):
        self.process('orkfork.run(["file"], dict(os.environ)); print(0)')
        with open(os.path.join(self.d, "held")) as f, open(os.path.join(self.d, "held2")) as g:
            self.assertEqual((f.read(), g.read()), ("kept", "kept too"))

    def test_changed_and_broken_modules_take_effect(self):
        rows = self.process(f"""
            part = {os.path.join(self.scripts, "orkloop", "part.py")!r}
            rows = []
            for text in ("COUNT = 0\\nWORD = 'three'\\n", "COUNT = (\\n", "COUNT = 5\\nWORD = 'five'\\n"):
                orkfork.run(["count"], dict(os.environ))
                with open(part, "w") as f:
                    f.write(text)
                p = orkfork.run(["count"], dict(os.environ))
                rows.append([p.returncode, p.stdout, "SyntaxError" in p.stderr])
            print(json.dumps(rows))
            """)
        self.assertEqual(rows, [[0, "1 1 three\n", False], [1, "", True], [0, "1 6 five\n", False]])

    def test_start_up_variables_make_a_call_cold(self):
        rows = self.process("""
            rows = []
            for extra in ({}, {"LC_ALL": "C"}, {"PYTHONIOENCODING": "latin-1"}, {"PYTHONHASHSEED": "1"}, {"OTHER": "x"}):
                env = dict(os.environ, **extra)
                orkfork.run(["count"], env)
                rows.append(orkfork.CLIENT.cold(env))
            print(json.dumps(rows))
            """)
        self.assertEqual(rows, [False, True, True, True, False])

    def test_server_adds_no_module_flag_thread_or_group(self):
        code = f"import sys; sys.path.insert(0, {os.path.dirname(harness.ORK)!r}); import ork; print(*sys.modules)"
        cold = set(subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True,
                                  check=True).stdout.split())
        row = self.process("""
            env = dict(os.environ)
            orkfork.run(["count"], env)
            server = orkfork.CLIENT.server.pid
            tasks = [len(os.listdir(f"/proc/{server}/task"))]
            call = threading.Thread(target=orkfork.run, args=(["span", "0"], env))
            call.start(); time.sleep(0.1)
            tasks.append(len(os.listdir(f"/proc/{server}/task")))
            call.join()
            p = subprocess.run([sys.executable, orkfork.ORK, "shape"], env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True)
            print(json.dumps([json.loads(orkfork.run(["first"], env).stdout), tasks,
                              orkfork.run(["shape"], env).stdout == p.stdout, os.getpgid(server) == os.getpgrp()]))
            """)
        self.assertEqual(sorted(set(row[0]) - cold - {"__main__"}), [],
                         "ork no longer loads these: remove them from PRELOAD in tests/bin/orkfork.py")
        self.assertEqual([m for m in row[0] if m.startswith("orkloop")], [])
        self.assertEqual(row[1:], [[1, 1], True, True])

    def test_switch_is_read_from_the_test_process(self):
        rows = self.process("""
            env = dict(os.environ)
            os.environ["ORK_TEST_SPAWN"] = "1"
            rows = [orkfork.run(["count"], env).stdout, orkfork.CLIENT.server is None]
            del os.environ["ORK_TEST_SPAWN"]
            rows += [orkfork.run(["count"], dict(env, ORK_TEST_SPAWN="1")).stdout, orkfork.CLIENT.server is None]
            print(json.dumps(rows))
            """)
        self.assertEqual(rows, ["1 1 one\n", True, "1 1 one\n", False])

    def test_helper_contract(self):
        self.assertIn("unknown key", self.ork("config-set", "loop.nonsense", "1", code=2))
        with self.assertRaises(AssertionError) as e:
            self.ork("config-set", "loop.nonsense", "1")
        self.assertIn("ork config-set loop.nonsense 1\n", str(e.exception))
        self.assertIn("unknown key loop.nonsense", str(e.exception))

    def test_calls_of_threads_come_one_after_another(self):
        rows = self.process("""
            rows, gate = [], threading.Barrier(4)
            def call(n):
                gate.wait()
                p = orkfork.run(["span", str(n)], dict(os.environ))
                rows.append([n, p.returncode, *map(float, p.stdout.split())])
            threads = [threading.Thread(target=call, args=(n,)) for n in range(4)]
            for t in threads: t.start()
            for t in threads: t.join()
            print(json.dumps(sorted(rows, key=lambda r: r[2])))
            """)
        self.assertEqual([r[0] for r in rows], [r[1] for r in rows])
        self.assertEqual(len(rows), 4)
        for a, b in zip(rows, rows[1:]):
            self.assertLessEqual(a[3], b[2])

    def pids(self):
        def read():
            with open(os.path.join(self.d, "pid")) as f:
                return [int(x) for x in f.read().split()]
        return self.until(lambda: os.path.exists(os.path.join(self.d, "pid")) and read(), "the probe's pid file")

    def assert_gone(self, pids):
        end = time.time() + 5
        while time.time() < end and not all(self.gone(p) for p in pids):
            time.sleep(0.05)
        self.assertEqual([p for p in pids if not self.gone(p)], [])

    def test_server_ends_with_its_test_process(self):
        for how in ("idle", "in a call", "normal end"):
            with self.subTest(how=how):
                with open(os.path.join(self.d, "pid"), "w"):
                    pass
                last = {"idle": "time.sleep(60)", "normal end": "pass",
                        "in a call": 'orkfork.run(["sleep"], dict(os.environ))'}[how]
                p = subprocess.Popen([sys.executable, "-I", "-c", self.script(f"""
                    orkfork.run(["count"], dict(os.environ))
                    print(orkfork.CLIENT.server.pid, flush=True)
                    {last}
                    """)], env=self.env, cwd=self.d, stdout=subprocess.PIPE, text=True)
                pids = [int(p.stdout.readline())]
                if how == "in a call":
                    pids += self.pids()
                if how != "normal end":
                    p.kill()
                p.wait()
                p.stdout.close()
                self.assert_gone(pids)

    def test_time_limit_ends_server_and_call(self):
        code = self.script("""
            orkfork.run(["count"], dict(os.environ))
            try:
                orkfork.run(["sleep"], dict(os.environ), timeout=1)
            except subprocess.TimeoutExpired as e:
                print(e.timeout, orkfork.run(["count"], dict(os.environ)).stdout, flush=True)
            time.sleep(60)
            """)
        p = subprocess.Popen([sys.executable, "-I", "-c", code], env=self.env, cwd=self.d, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline(), "1 1 1 one\n")
            self.assert_gone(self.pids())
            self.assertIsNone(p.poll())
        finally:
            p.kill()
            p.wait()
            p.stdout.close()

    def test_calls_after_an_exception_and_a_fork(self):
        rows = self.process("""
            env, rows = dict(os.environ), []
            def stop(*a):
                raise RuntimeError("stopped")
            signal.signal(signal.SIGALRM, stop)
            signal.setitimer(signal.ITIMER_REAL, 0.5)
            try:
                orkfork.run(["sleep"], env)
            except RuntimeError as e:
                rows.append(str(e))
            rows.append(orkfork.run(["span", "7"], env).returncode)
            server = orkfork.CLIENT.server.pid
            pid = os.fork()
            if pid == 0:
                ok = orkfork.run(["span", "8"], env).returncode == 8 and orkfork.CLIENT.server.pid != server
                orkfork.CLIENT.stop()
                os._exit(0 if ok else 1)
            rows.append(os.waitpid(pid, 0)[1])
            rows += [orkfork.run(["span", "9"], env).returncode, orkfork.CLIENT.server.pid == server]
            print(json.dumps(rows))
            """)
        self.assertEqual(rows, ["stopped", 7, 0, 9, True])

    def test_fork_during_a_call_of_another_thread(self):
        status = self.process("""
            env = dict(os.environ)
            orkfork.run(["count"], env)
            call = threading.Thread(target=orkfork.run, args=(["span", "0"], env))
            call.start(); time.sleep(0.1)
            pid = os.fork()
            if pid == 0:
                signal.alarm(20)
                orkfork.run(["count"], env)
                orkfork.CLIENT.stop()
                os._exit(0)
            call.join()
            print(os.waitpid(pid, 0)[1])
            """)
        self.assertEqual(status, 0)

    def test_call_is_not_sent_again_when_the_server_dies(self):
        rows = self.process("""
            env, rows = dict(os.environ), []
            orkfork.run(["count"], env)
            def call():
                try:
                    orkfork.run(["sleep"], env)
                except RuntimeError as e:
                    rows.append("ended during a call" in str(e))
            thread = threading.Thread(target=call)
            thread.start()
            while not (os.path.exists("pid") and open("pid").read().count(" ")):
                time.sleep(0.02)
            os.kill(orkfork.CLIENT.server.pid, signal.SIGKILL)
            thread.join()
            os.kill(int(open("pid").read().split()[0]), signal.SIGKILL)
            print(json.dumps(rows + [open("runs").read(), orkfork.run(["span", "7"], env).returncode]))
            """)
        self.assertEqual(rows, [True, "x", 7])


@unittest.skipUnless(hasattr(os, "pidfd_open"), "the helpers use cold starts here")
class Issue332ColdStartGuards(unittest.TestCase):
    """Cold starts of ork.py cost most of the suite's CPU. Use self.ork. A test that needs a cold start changes DIRECT
    and gives the reason in its commit."""
    DIRECT = {
        "attempt/test_landing.py": 1,
        "doubles/test_live.py": 1,
        "forge/test_gitea.py": 2,
        "harness.py": 1,
        "live/scenarios.py": 2,
        "loop/test_service.py": 2,
        "plan/test_watch.py": 3,
        "round/test_dirs.py": 2,
        "round/test_launch.py": 2,
        "state/test_core.py": 2,
        "state/test_integrity.py": 1,
    }

    def cold_setup_starts(self, cls):
        """The commands with scripts/ork.py that one setUp, tearDown and clean-up of cls start, the server left out."""
        starts, on = [], [True]

        def hook(event, args):
            if on[0] and event == "subprocess.Popen":
                words = [str(x) for x in args[1]] if isinstance(args[1], (list, tuple)) else [str(args[1])]
                if "--serve" not in words and any(w.endswith("scripts/ork.py") for w in words):
                    starts.append(words)
        sys.addaudithook(hook)
        with mock.patch.dict(os.environ):
            os.environ.pop("ORK_TEST_SPAWN", None)
            case = cls("setUp")
            try:
                case.setUp()
            finally:
                case.tearDown()
                case.doCleanups()
                on[0] = False
        return starts

    def test_setup_starts_nothing_cold(self):
        for cls in (harness.LoopJob, harness.Rounds, harness.Base):
            with self.subTest(cls=cls.__name__):
                self.assertEqual(self.cold_setup_starts(cls), [])

    def test_setup_guard_sees_a_cold_start(self):
        class Cold(harness.LoopJob):
            def setUp(self):
                super().setUp()
                subprocess.run([sys.executable, harness.ORK, "plans"], env=self.env, capture_output=True)
        self.assertEqual(self.cold_setup_starts(Cold), [[sys.executable, harness.ORK, "plans"]])

    def test_direct_starts_are_the_known_ones(self):
        got = {}
        for path in sorted(glob.glob(os.path.join(harness.HERE, "*.py")) + glob.glob(os.path.join(harness.HERE, "*", "test_*.py")) + glob.glob(os.path.join(harness.HERE, "live", "*.py"))):
            if path != os.path.abspath(__file__):
                with open(path, encoding="utf-8") as f:
                    n = direct_starts(f.read())
                if n:
                    got[os.path.relpath(path, harness.HERE)] = n
        self.assertEqual(got, self.DIRECT, "a test file starts ork.py directly more or less often than DIRECT says: "
                                           "use self.ork, or change DIRECT and say why in the commit")

    def test_source_guard_counts_starts_only(self):
        for source, n in (('run([sys.executable, ORK, "plans"])', 1), ('f"{py} {ORK} loops"', 1),
                          ('f"{py} {SCRIPTS}/ork.py loops"', 1), ('self.spawn(sys.executable, self.copy_script, "loops")', 1),
                          ('[py, os.path.join(SCRIPTS, "ork.py")]', 1), ('[py, harness.ORK]', 1),
                          ("sys.path.insert(0, os.path.dirname(ORK))", 0), ('landing.ORK["x"]', 0),
                          ('"tests/test_ork.py"', 0), ('f"{HERE}/test_ork.py"', 0)):
            with self.subTest(source=source):
                self.assertEqual(direct_starts(source), n)


if __name__ == "__main__":
    unittest.main()
