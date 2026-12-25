#!/usr/bin/env python3
"""Tests for doubles/orkfork.
Run: python3 -I cli/tests/doubles/test_orkfork.py -v"""
import ast
import glob
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "live"))
import harness
import orkfork
import scenarios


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


def said_starts(source):
    """The number in the top-level line COLD_STARTS = <number>, "<reason>": 0 without one, None for another form."""
    for x in ast.parse(source).body:
        if isinstance(x, ast.Assign) and [ast.unparse(y) for y in x.targets] == ["COLD_STARTS"]:
            v = [getattr(y, "value", None) for y in x.value.elts] if isinstance(x.value, ast.Tuple) else []
            good = len(v) == 2 and type(v[0]) is int and type(v[1]) is str and v[1].strip()
            return v[0] if good else None
    return 0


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
            for cls in (harness.LoopJob, harness.Base, harness.WorktreeLocks):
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
        code = (f"import sys; sys.path.insert(0, {os.path.dirname(harness.ORK)!r}); import ork, argparse, gc; "
                "argparse.ArgumentParser(prog='x').format_usage(); print(*sys.modules)")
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
        self.assertEqual(sorted(set(row[0]) - cold - {"__main__", "atexit"}), [],
                         "ork no longer loads these: remove them from PRELOAD in cli/tests/bin/orkfork.py")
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
    """Cold starts of ork.py cost most of the suite's CPU. Use self.ork; start ork.py as a process only when self.ork
    cannot do it. A file that does says so in one top-level line: COLD_STARTS = <number of starts>, "<reason>"."""

    def cold_setup_starts(self, cls):
        """The commands with cli/ork.py that one setUp, tearDown and clean-up of cls start, the server left out."""
        starts, on = [], [True]

        def hook(event, args):
            if on[0] and event == "subprocess.Popen":
                words = [str(x) for x in args[1]] if isinstance(args[1], (list, tuple)) else [str(args[1])]
                if "--serve" not in words and any(w.endswith("cli/ork.py") for w in words):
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
        wrong = []
        for path in sorted(glob.glob(os.path.join(harness.HERE, "*.py")) + glob.glob(os.path.join(harness.HERE, "*", "test_*.py")) + glob.glob(os.path.join(harness.HERE, "live", "*.py"))):
            if path != os.path.abspath(__file__):
                with open(path, encoding="utf-8") as f:
                    source = f.read()
                n, said = direct_starts(source), said_starts(source)
                if n != said:
                    wrong.append(f"{os.path.relpath(path, harness.HERE)}: starts {n}, "
                                 f"its line says {'no number with a reason' if said is None else said}")
        if wrong:
            self.fail("\n".join(["these test files start ork.py directly more or less often than they say:", *wrong,
                                 "Use self.ork unless it cannot do the job. A file that has to start ork.py says so in "
                                 'one top-level line: COLD_STARTS = <number of starts>, "<reason>"']))

    def test_source_guard_counts_starts_only(self):
        for source, n in (('run([sys.executable, ORK, "plans"])', 1), ('f"{py} {ORK} loops"', 1),
                          ('f"{py} {SCRIPTS}/ork.py loops"', 1), ('self.spawn(sys.executable, self.copy_script, "loops")', 1),
                          ('[py, os.path.join(SCRIPTS, "ork.py")]', 1), ('[py, harness.ORK]', 1),
                          ("sys.path.insert(0, os.path.dirname(ORK))", 0), ('landing.ORK["x"]', 0),
                          ('"tests/test_ork.py"', 0), ('f"{HERE}/test_ork.py"', 0)):
            with self.subTest(source=source):
                self.assertEqual(direct_starts(source), n)


class Issue344CheapCalls(Forked):
    """#344: a forked call costs what ork does, not what the server holds; helper texts and set-up calls are forked."""
    ROLES = ("contract", "red", "green", "review", "acceptance", "judge", "distill", "brief", "challenge")
    COLD_IDENTITY = """import json, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop.sandbox import check
from orkloop.state import schema
print(json.dumps(check.cli_identity(check.profile_cfg(schema.db()))))
"""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("ORK_TEST_SPAWN", None)

    def case(self, cls):
        """A case of cls after its setUp, and how often that called orkfork.run."""
        case = cls("setUp")
        self.addCleanup(case.doCleanups)
        with mock.patch.object(orkfork, "run", side_effect=orkfork.run) as run:
            case.setUp()
        self.addCleanup(case.tearDown)
        return case, run.call_count

    def test_code_calls_equal_cold_ones(self):
        texts = ("import sys; print(__name__, sys.argv, '__file__' in globals(), sys.stdin.read() == '')",
                 "import sys; sys.path.insert(0, sys.argv[1]); import ork; print(ork.COUNT, ork.__file__, ork.part.WORD)",
                 "import sys; print('a'); sys.exit('text')", "import sys; sys.exit(7)", "{}['key']")
        rows = self.process(f"""
            env, args, rows = dict(os.environ), [{self.scripts!r}, "x"], []
            for text in {texts!r}:
                ways = [subprocess.run([sys.executable, "-I", "-c", text, *args], env=env, stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True), orkfork.run(args, env, code=text)]
                rows.append([[p.returncode, p.stdout, p.stderr.splitlines()[-1:]] for p in ways])
            print(json.dumps(rows + [orkfork.CLIENT.server.poll()]))
            """)
        self.assertIsNone(rows.pop())
        for text, (cold, forked) in zip(texts, rows, strict=True):
            with self.subTest(text=text):
                self.assertEqual(forked, cold)
        self.assertEqual([forked[0] for _, forked in rows], [0, 0, 1, 7, 1])

    def test_a_cold_code_call_starts_no_server(self):
        row = self.process("""
            env, code = dict(os.environ), "import sys; print(sys.argv)"
            os.environ["ORK_TEST_SPAWN"] = "1"
            p = orkfork.run(["a"], env, code=code)
            print(json.dumps([p.args == [sys.executable, "-I", "-c", code, "a"], p.stdout, orkfork.CLIENT.server is None]))
            """)
        self.assertEqual(row, [True, "['-c', 'a']\n", True])

    def test_the_end_of_a_call_leaves_out_what_the_server_holds(self):
        p = orkfork.run([], self.env, code="import gc; print(gc.get_freeze_count(), len(gc.get_objects()))")
        frozen, own = map(int, p.stdout.split())
        self.assertGreater(frozen, 10 * own, "a call pays for what the server holds: warm() in cli/tests/bin/orkfork.py "
                                             "must end with gc.freeze()")

    def test_patterns_of_ork_are_compiled_once(self):
        self.write("orkloop/part.py", PART + "import re\nNAME = re.compile('only-in-part-[0-9]+')\n")
        text = textwrap.dedent("""
            import re, sys
            compiler = getattr(re, "_compiler", None) or re.sre_compile  # 3.10 has no re._compiler
            real, seen = compiler.compile, []
            def count(p, flags=0):
                seen.append(p)
                return real(p, flags)
            compiler.compile = count
            sys.path.insert(0, sys.argv[1])
            import ork
            re.compile("only-in-text")
            print(ork.part.NAME.pattern, seen.count(ork.part.NAME.pattern), seen.count("only-in-text"))
            """)
        out = self.process(f"print(json.dumps(orkfork.run([{self.scripts!r}], dict(os.environ), code={text!r}).stdout))")
        self.assertEqual(out, "only-in-part-[0-9]+ 0 1\n")

    def test_no_module_of_ork_is_loaded_at_the_start(self):
        text = "import sys; print([n for n in sys.modules if n.split('.')[0] in ('ork', 'orkloop')], sys.path.count({!r}))"
        out = self.process(f"print(json.dumps(orkfork.run([], dict(os.environ), code={text.format(self.scripts)!r}).stdout))")
        self.assertEqual(out, "[] 1\n")

    def test_files_held_in_the_imported_ork_are_written(self):
        text = "import sys; sys.path.insert(0, sys.argv[1]); import ork; ork.F = open('held', 'w'); ork.F.write('kept')"
        self.process(f"print(orkfork.run([{self.scripts!r}], dict(os.environ), code={text!r}).returncode)")
        with open(os.path.join(self.d, "held")) as f:
            self.assertEqual(f.read(), "kept")

    def test_refresh_loads_only_what_is_new_or_changed(self):
        part, seen = os.path.join(self.scripts, "orkloop", "part.py"), {}
        tests = os.path.realpath(harness.HERE)
        doubles = {*glob.glob(os.path.join(tests, "bin", "fake*.py")), os.path.join(tests, "fake_gh.py")}
        self.assertIn(os.path.join(tests, "bin", "fakelib.py"), doubles)
        files = {self.probe, part, os.path.join(self.scripts, "orkloop", "__init__.py")} | doubles

        def refresh():
            """(files loaded, files compiled) by one refresh."""
            with (mock.patch.dict(orkfork.KeptLoader.kept),
                  mock.patch.object(orkfork.SourceFileLoader, "get_code", autospec=True, return_value="code") as load,
                  mock.patch.object(orkfork, "compile", create=True, side_effect=compile) as comp):
                orkfork.refresh(self.probe, seen)
            return sorted(c.args[0].path for c in load.call_args_list), [c.args[1] for c in comp.call_args_list]
        self.assertEqual(refresh(), (sorted(files), []))
        self.assertEqual(set(seen), files)
        self.assertEqual(refresh(), ([], []))
        for text in ("COUNT = 10\n", "COUNT = (\n", PART):
            self.write("orkloop/part.py", text)
            self.assertEqual(refresh(), ([], [part]), text)
        self.assertEqual(refresh(), ([], []))

    def test_a_server_started_with_a_broken_ork_serves(self):
        self.write("orkloop/part.py", "COUNT = (\n")
        rows = self.process(f"""
            rows = []
            for text in (None, {PART!r}):
                if text:
                    with open({os.path.join(self.scripts, "orkloop", "part.py")!r}, "w") as f:
                        f.write(text)
                p = orkfork.run(["count"], dict(os.environ))
                rows.append([p.returncode, p.stdout, "SyntaxError" in p.stderr, orkfork.CLIENT.server.poll()])
                server = server if text else orkfork.CLIENT.server.pid
            print(json.dumps(rows + [server == orkfork.CLIENT.server.pid]))
            """)
        self.assertEqual(rows, [[1, "", True, None], [0, "1 1 one\n", False, None], True])

    def test_set_up_is_a_few_calls(self):
        for cls, most in ((harness.Rounds, 2), (harness.Steps, 3), (harness.Admit, 3)):
            with self.subTest(cls=cls.__name__):
                self.assertLessEqual(self.case(cls)[1], most, "set-up pays for single calls of ork: put them in one "
                                                              "self.orks(...)")

    def test_set_up_leaves_the_state_of_single_calls(self):
        case, _ = self.case(harness.Rounds)
        want = {"loop.auth_token_file": case.token, "loop.timeout_bin": case.bin("fake_timeout.py"),
                "loop.max_heavy": "none", "admission.max_starts_per_tick": "100", "admission.min_disk_gb": "0",
                "admission.reserve_gb": "0", **{f"loop.{role}.cmd": case.bin("claude") for role in self.ROLES}}
        self.assertEqual(dict(case.sql("SELECT key, value FROM config")), want)
        self.assertEqual(case.sql("SELECT id, repo FROM jobs"), [("j", case.repo)])
        self.assertEqual(case.sql("SELECT job, n, title, accept FROM tasks"), [("j", 1, "t", "true")])
        case, _ = self.case(harness.Steps)
        self.assertEqual(case.sql("SELECT id, repo, suite, done_cmd, done_cond, landing, state FROM jobs"),
                         [("j", case.repo, "true", "true", "done", "local", "next")])
        case, _ = self.case(harness.Admit)
        self.assertEqual(case.sql("SELECT n, title, accept FROM tasks ORDER BY n"),
                         [(1, "t", "true"), *((n, f"t{n}", "true") for n in range(2, 11))])
        self.assertEqual(case.sql("SELECT value FROM config WHERE key='admission.reserve_gb'"), [])

    def test_a_batch_is_one_call(self):
        with mock.patch.object(orkfork, "run", side_effect=orkfork.run) as run:
            self.orks(["plan-new", "First", "--id", "a"], ["plan-new", "Second", "--id", "b"])
        self.assertEqual(run.call_count, 1)
        out = self.ork("plans")
        self.assertIn("First", out)
        self.assertIn("Second", out)

    def test_a_failing_set_up_call_is_named(self):
        for bad in (["plan-show", "nope"], ["no-such-command"]):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(AssertionError, f"ork {' '.join(bad)} exited 2"):
                    self.orks(["plans"], bad, ["plan-new", "never", "--id", "n"])
                self.assertNotIn("never", self.ork("plans"))

    def test_identity_is_asked_again_when_the_profile_changes(self):
        case, _ = self.case(harness.Rounds)
        cli = os.path.join(case.d, "cli")
        shutil.copy(case.bin("claude"), cli)
        case.ork("config-set", "loop.green.cmd", cli)
        first = case.cli_identity()
        with mock.patch.object(orkfork, "run", side_effect=AssertionError("asked")):
            self.assertEqual(case.cli_identity(), first)
            with open(cli, "a") as f:
                f.write("\n")
            self.assertNotEqual(case.cli_identity()[cli], first[cli])
        case.ork("config-set", "loop.green.cmd", case.bin("claude"))
        self.assertNotIn(cli, case.cli_identity())

    def test_identity_equals_that_of_a_process_of_its_own(self):
        case, _ = self.case(harness.Rounds)
        tools = os.path.join(case.home, "tools")
        os.mkdir(tools)
        shutil.copy(case.bin("claude"), os.path.join(tools, "only-at-home"))
        case.orks(["config-set", "loop.step_path", "~/tools:/usr/bin"], ["config-set", "loop.judge.cmd", "only-at-home"])
        before = dict(os.environ)
        self.assertNotEqual(before.get("HOME"), case.home)
        got = case.cli_identity()
        self.assertEqual(dict(os.environ), before)
        p = subprocess.run([sys.executable, "-I", "-c", self.COLD_IDENTITY, os.path.dirname(harness.ORK)], env=case.env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(got, json.loads(p.stdout))
        self.assertTrue(got["only-at-home"].startswith(os.path.realpath(tools)), got)


FORKS = "see ForkPopen and its _execute_child in cli/tests/bin/orkfork.py"
SPY = """import json, os, subprocess, sys
class Reached(Exception):
    pass
def spy(*a, **k):
    raise Reached
subprocess.Popen.__mro__[1]._execute_child = spy
def way(args, **k):
    try:
        return "fork", subprocess.run(args, capture_output=True, **k).returncode
    except Reached:
        return "start", None
"""


class Issue344ForkedDoubles(harness.Sim):
    """#344: a double that a forked ork call starts is a fork that looks like an exec."""
    TEXT = """import json, os, signal, subprocess, sys
rows, seen = [], []
held = open("held", "w"); held.write("mine")
signal.signal(signal.SIGTERM, lambda *a: None)
for argv in json.loads(sys.argv[1]):
    for session in (False, True):
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             env=dict(os.environ, ONLY="here"), cwd="src", start_new_session=session, text=True)
        group = os.getpgid(p.pid)
        text = p.communicate()[0]
        names = {str(os.getsid(0)): "SESSION", str(os.getpgrp()): "GROUP", str(os.getpid()): "PARENT", str(p.pid): "PID"}
        rows.append([p.returncode, names.get(str(group)), [names.get(w, w) for w in text.split()]])
        seen.append(text)
held.close()
print(json.dumps([rows, open("held").read(), "mine" in "".join(seen), os.getpgrp() == os.getsid(0)]))
"""
    SHOW = ('echo "$ONLY" "$PWD"; set -- /proc/$$/fd/*; echo "fds=$#"; cut -d" " -f4-6 /proc/$$/stat; '
            'while read -r k v; do case $k in Sig[BIC]*) echo "$k" "$v";; esac; done < /proc/$$/status; exit 7')
    SHOW_PARENT = ('echo "$ONLY" "$PWD" of-the-double; cut -d" " -f4-6 /proc/$PPID/stat; '
                   'grep "Sig[IC]" /proc/$PPID/status; exit 7')

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("ORK_TEST_SPAWN", None)

    def in_dir(self, call):
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            return call()
        finally:
            os.chdir(cwd)

    def test_a_double_looks_like_an_exec(self):
        os.makedirs(os.path.join(self.d, "src"))
        argvs = [[self.bin("fake_bwrap.py"), "--", "/bin/sh", "-c", self.SHOW],
                 [self.bin("fake_timeout.py"), "60", "/bin/sh", "-c", self.SHOW_PARENT]]
        cmd = [sys.executable, "-I", "-c", self.TEXT, json.dumps(argvs)]
        got = []
        for call in (lambda: subprocess.run(cmd, env=self.env, capture_output=True, text=True),
                     lambda: orkfork.run([json.dumps(argvs)], self.env, code=self.TEXT)):
            p = self.in_dir(call)
            self.assertEqual(p.returncode, 0, p.stderr)
            got.append(json.loads(p.stdout))
        self.assertEqual(got[1], got[0], FORKS)
        rows, held, leaked, leader = got[1]
        self.assertEqual((held, leaked), ("mine", False))
        session = "GROUP" if leader else "SESSION"
        src = os.path.join(self.d, "src")
        for (code, group, words), own in zip(rows, (False, True) * 2, strict=True):
            self.assertEqual((code, group), (7, "PID" if own else "GROUP"))
            self.assertEqual(words[:2], ["here", src])
            self.assertEqual(words[3:6], ["PARENT", "PID", "PID"] if own else ["PARENT", "GROUP", session])
        for name in ("bwrap", "timeout"):
            logs = [{k: v for k, v in record.items() if k != "ts"} for record in self.calls(name)]
            self.assertEqual(len(logs), 4)
            self.assertEqual(logs[2:], logs[:2])
            self.assertEqual((logs[2]["env"]["ONLY"], logs[2]["cwd"]), ("here", src))

    def test_no_interpreter_starts_for_a_double(self):
        text = ("import subprocess, sys; p = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE); "
                "print(open(f'/proc/{p.pid}/cmdline').read().replace(chr(0), ' ')); p.communicate()")
        p = orkfork.run([self.bin("fake_timeout.py"), "5", "sleep", "0.3"], self.env, code=text)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("orkfork.py --serve", p.stdout, f"a double is a new interpreter: {FORKS}")
        self.assertNotIn("fake_timeout.py", p.stdout, f"a double is a new interpreter: {FORKS}")

    def test_a_session_is_there_when_popen_returns(self):
        text = """import json, os, subprocess, sys
bad = 0
for n in range(100):
    p = subprocess.Popen(sys.argv[1:], stdout=subprocess.DEVNULL, start_new_session=n % 2 == 0)
    bad += os.getpgid(p.pid) != (p.pid if n % 2 == 0 else os.getpgrp())
    p.wait()
print(bad)
"""
        p = orkfork.run([self.bin("fake_loginctl.py"), "show-user"], self.env, code=text)
        self.assertEqual((p.returncode, p.stdout), (0, "0\n"), p.stderr)

    def test_a_double_starts_the_next_one_by_a_fork(self):
        text = SPY + "print(json.dumps(way(sys.argv[1:])))"
        p = orkfork.run([self.bin("fake_timeout.py"), "60", self.bin("fake_timeout.py"), "60"], self.env, code=text)
        self.assertEqual((p.returncode, p.stdout), (0, '["fork", 125]\n'), p.stderr)
        self.assertEqual(len(self.calls("timeout")), 2)

    def test_what_a_fork_cannot_give_is_a_real_start(self):
        real, plain = self.bin("fake_loginctl.py"), os.path.join(self.d, "fake_plain.py")
        link = os.path.join(self.d, "linked")
        os.symlink(real, link)
        shutil.copy(real, plain)
        text = SPY + textwrap.dedent("""
            import threading
            real, plain, link, ork, missing = sys.argv[1:]
            rows = {"itself": way([real]), "link": way([link]), "tuple": way((real, "x")), "root": way([real], cwd="/")}
            for name, args in (("copy", [plain]), ("ork", [ork]), ("sh", ["/bin/sh", "-c", ":"]), ("no path", ["true"]),
                               ("relative", [os.path.relpath(real)]), ("text", real), ("absent", [real + "x"]),
                               ("null", [real, "a\\0b"]), ("number", [real, 1])):
                rows[name] = way(args)
            options = dict(shell=True, executable=real, preexec_fn=int, pass_fds=(1,), close_fds=False, umask=0o77,
                           user=os.getuid(), group=os.getgid(), extra_groups=[os.getgid()], cwd=missing,
                           env={"A": "a\\0b"})
            if sys.version_info >= (3, 11):
                options["process_group"] = 0
            for name, value in options.items():
                rows[name] = way([real], **{name: value})
            gate = threading.Event()
            thread = threading.Thread(target=gate.wait)
            thread.start()
            rows["thread"] = way([real])
            gate.set()
            thread.join()
            rows["again"] = way([real])
            print(json.dumps(rows))
            """)
        p = orkfork.run([real, plain, link, harness.ORK, os.path.join(self.d, "none")], self.env, code=text)
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = json.loads(p.stdout)
        forked = {"itself", "link", "tuple", "root", "again"}
        self.assertEqual({n for n, (way, _) in rows.items() if way == "fork"}, forked, FORKS)
        self.assertGreaterEqual(len(rows) - len(forked), 21)

    def test_a_real_start_keeps_its_effect(self):
        text = textwrap.dedent("""
            import json, os, subprocess, sys
            bwrap, missing = sys.argv[1:]
            umask = subprocess.run([bwrap, "--", "/bin/sh", "-c", "umask"], umask=0o27, capture_output=True, text=True)
            rows = [umask.stdout.strip()]
            for args, cwd in (([bwrap], missing), ([missing], None)):
                try:
                    subprocess.run(args, cwd=cwd)
                except OSError as e:
                    rows.append([type(e).__name__, e.filename])
            print(json.dumps(rows))
            """)
        missing = os.path.join(self.d, "none")
        p = orkfork.run([self.bin("fake_bwrap.py"), missing], self.env, code=text)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), ["0027", ["FileNotFoundError", missing], ["FileNotFoundError", missing]])

    def test_a_double_sees_the_environment_an_exec_gives(self):
        for extra in ({}, {"LC_CTYPE": "C.UTF-8"}, {"LANG": "C.UTF-8"}):
            with self.subTest(extra=extra):
                env = {"HOME": self.home, "PATH": self.env["PATH"], **extra}
                text = (f"import subprocess, sys; sys.exit(subprocess.run(sys.argv[1:], env={env!r}, "
                        "stdout=subprocess.DEVNULL).returncode)")
                before = len(self.calls("loginctl"))
                args = [self.bin("fake_loginctl.py"), "show-user"]
                self.assertEqual(orkfork.run(args, self.env, code=text).returncode, 0)
                self.assertEqual(subprocess.run(args, env=env, stdout=subprocess.DEVNULL).returncode, 0)
                forked, cold = self.calls("loginctl")[before:]
                self.assertEqual(forked["env"], env)
                self.assertEqual({**forked, "ts": 0}, {**cold, "ts": 0})


class Issue344ForkedSteps(harness.Sim):
    """#344: a loop step that a forked ork call starts is forks of the fork server down to `ork.py loop step`, with the
    session, environment and files that the real shell gives it."""
    HEAD = """import json, os, subprocess, sys, time
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import fakelib, ork
from orkloop.loop import systemd
from orkloop.round import launch as launch_mod
from orkloop.state import core
locked = core.locked
d, cwd, timeout_bin = sys.argv[3:6]
os.makedirs(d, exist_ok=True)
with open(os.path.join(d, "prompt.txt"), "w") as f:
    f.write("asked")
env = {k: v for k, v in os.environ.items() if k.startswith("ORK_") or k in ("HOME", "PATH")}
def wrapped(*argv, **more):
    return launch_mod.loop_wrapper(dict(env, LANG="C.UTF-8", **more), d, cwd, timeout_bin, 60, argv)
def launch(*argv):
    systemd.loop_spawn([os.environ["ORK_SYSTEMD_RUN"], "--user", "--scope", "--unit=u1", *wrapped(*argv)], d)
"""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("ORK_TEST_SPAWN", None)

    def text(self, unit, code, *args, cold=False, cwd=None):
        """Run HEAD and code with a unit dir of this name; (its result, the unit dir)."""
        d = os.path.join(self.d, unit)
        args = [os.path.dirname(harness.ORK), harness.BIN, d, cwd or self.repo, self.bin("fake_timeout.py"), *args]
        code = self.HEAD + textwrap.dedent(code)
        p = (subprocess.run([sys.executable, "-I", "-c", code, *args], env=self.env, capture_output=True, text=True)
             if cold else orkfork.run(args, self.env, code=code))
        self.assertEqual(p.returncode, 0, p.stderr)
        return p, d

    def ended(self, d):
        self.until(lambda: harness.read_file(os.path.join(d, "rc")) == "0\n", "the step's exit code 0")

    def test_wrapper_is_the_loops(self):
        p = orkfork.run([os.path.dirname(harness.ORK)], self.env,
                        code=('import sys; sys.path.insert(0, sys.argv[1]); import ork\n'
'from orkloop.round import launch; print(launch.LOOP_WRAPPER)'))
        self.assertEqual(p.stdout, orkfork.WRAPPER + "\n",
                         "copy the new text of LOOP_WRAPPER to WRAPPER in cli/tests/bin/orkfork.py and do in wrapper() what "
                         "it says; until then every step of the suite is a cold start")

    def test_a_step_is_forks_of_the_server_in_sessions_of_their_own(self):
        p, d = self.text("u1", """
            with locked():
                launch(sys.executable, ork.__file__, "plan-new", "x", "--id", "x")
                end, pids = time.time() + 20, []
                while len(pids) < 3 and time.time() < end:
                    time.sleep(0.02)
                    pids = sorted(fakelib.tree(fakelib.load("units.json").get("u1", {}).get("pgid")))
                rows = []
                for pid in pids:
                    with open(f"/proc/{pid}/cmdline") as f:
                        rows.append([f.read().split(chr(0))[1:3], os.getsid(pid) != os.getsid(0)])
            print(json.dumps(rows))
            """)
        self.assertEqual(json.loads(p.stdout), [[[orkfork.__file__, "--serve"], True]] * 3, p.stderr)
        self.ended(d)
        self.assertRegex(self.ork("plans"), r"\bx\b")

    def test_the_wrapper_leaves_what_the_shell_leaves(self):
        own = harness.read_file("/proc/self/cgroup").strip().split(":", 2)[2]
        commands = ((3, ["sh", "-c", "cat; echo err >&2; pwd; ulimit -c; exit 3"]), (137, ["sh", "-c", "kill -9 $$"]),
                    (127, ["no-such-program"]), (0, ["true"]))
        for root, peak in (("with peak", "77\n"), ("it's \"without\"", "")):
            self.env["ORK_CGROUP_ROOT"] = os.path.join(self.d, root)
            os.makedirs(self.env["ORK_CGROUP_ROOT"] + own, exist_ok=True)
            if peak:
                for name, text in (("peak", peak), ("max", "99\n"), ("events", "oom 1\noom_kill 1\n")):
                    with open(os.path.join(self.env["ORK_CGROUP_ROOT"] + own, f"memory.{name}"), "w") as f:
                        f.write(text)
            for rc, command in commands:
                with self.subTest(root=root, command=command):
                    got = []
                    for way in ("cold", "forked"):
                        p, d = self.text(f"{way}-{rc}-{len(peak)}", "print(subprocess.run(wrapped(*sys.argv[6:])).returncode)",
                                         *command, cold=way == "cold")
                        files = {}
                        for name in sorted(os.listdir(d)):
                            with open(os.path.join(d, name)) as f:
                                files[name] = f.read()
                        got.append([p.stdout, files])
                    self.assertEqual(got[1], got[0])
                    self.assertEqual(got[1][0], "0\n")
                    self.assertEqual((got[1][1]["rc"], got[1][1]["peak"]), (f"{rc}\n", peak))
                    self.assertEqual(got[1][1]["memory"], "99\noom 1\noom_kill 1\n" if peak else "")
                    if rc == 3:
                        self.assertEqual((got[1][1]["out.json"], got[1][1]["err.log"]), (f"asked{self.repo}\n0\n", "err\n"))

    def test_the_wrapper_without_a_prompt_or_a_timeout(self):
        """The exit code for a missing prompt is the shell's own for a failed redirection, 1 in bash and 2 in dash (sh on
        Ubuntu), and ork reads it only as not 0. So that case asks for a number other than 0 and compares no value."""
        for name, rc in (("prompt", "not 0"), ("timeout", "127\n"), ("directory", "126\n")):
            with self.subTest(missing=name):
                got = []
                for way in ("cold", "forked"):
                    p, d = self.text(f"{way}-{name}", """
                        if sys.argv[6] == "prompt":
                            os.unlink(os.path.join(d, "prompt.txt"))
                        else:
                            timeout_bin = os.path.join(d, "none") if sys.argv[6] == "timeout" else d
                        print(subprocess.run(wrapped("true")).returncode)
                        """, name, cold=way == "cold")
                    code = harness.read_file(os.path.join(d, "rc"))
                    if name == "prompt" and re.fullmatch(r"[1-9][0-9]*\n", code):
                        code = "not 0"
                    got.append([p.stdout, sorted(os.listdir(d)), code,
                                bool(harness.read_file(os.path.join(d, "err.log")))])
                self.assertEqual(got[1], got[0])
                self.assertEqual(got[1][2], rc)

    def test_the_environment_is_the_list_alone(self):
        self.env["ONLY_CALLER"] = "1"
        p, _ = self.text("u1", """
            words = wrapped("sh", "-c", 'echo "$BOTH-$ONLY_CALLER"', BOTH="a=b c")
            print(json.dumps([subprocess.run(words).returncode, dict(env, LANG="C.UTF-8", BOTH="a=b c")]))
            """)
        code, want = json.loads(p.stdout)
        self.assertEqual(code, 0)
        self.assertEqual([c["env"] for c in self.calls("timeout")], [want])
        self.assertNotIn("ONLY_CALLER", want)
        self.assertEqual(harness.read_file(os.path.join(self.d, "u1", "out.json")), "a=b c-\n")

    def test_only_the_known_text_in_a_known_place_is_forked(self):
        p, _ = self.text("u1", SPY + textwrap.dedent("""
            def changed(change):
                words = wrapped(timeout_bin, "60")
                at = words.index("-c") + 1
                words[at] = change(words[at])
                return words
            quoted = __import__("shlex").quote(os.environ["ORK_CGROUP_ROOT"])
            rows = {"itself": way(wrapped(timeout_bin, "60")), "same": way(changed(str))}
            for name, change in (("added", lambda t: t + "; true"), ("first", lambda t: "true; " + t),
                                 ("limit", lambda t: t.replace("30s", "31s")), ("other", lambda t: "true"),
                                 ("empty", lambda t: ""), ("root", lambda t: t.replace(quoted, quoted + " /x")),
                                 ("command", lambda t: t.replace(quoted, "$(pwd)")),
                                 ("open quote", lambda t: t.replace(quoted, "'")),
                                 ("no root", lambda t: t.replace(quoted, ""))):
                rows[name] = way(changed(change))
            rows["option"] = way(["env", "-i", "-u", "A", *wrapped("true")[2:]])
            rows["short"] = way(wrapped("true")[:-2])
            rows["not empty"] = way(["env", *wrapped("true")[2:]])
            rows["language"] = way(wrapped("true", LC_ALL="C"))
            rows["ork"] = way([sys.executable, ork.__file__, "plans"])
            cwd = os.path.join(d, "none")
            rows["no directory"] = way(wrapped("true"))
            print(json.dumps(rows))
            """))
        rows = json.loads(p.stdout)
        self.assertEqual({n: code for n, (way, code) in rows.items() if way == "fork"}, {"itself": 0, "same": 0}, FORKS)
        self.assertEqual(len(rows), 17)

    def test_a_start_with_other_outputs_stays_the_callers_child(self):
        p, _ = self.text("u1", """
            args = [os.environ["ORK_BWRAP"], "--", "/bin/sh", "-c", "cat; exit 7"]
            rows = {}
            os.chdir(d)
            with open("one", "a") as one, open("two", "a") as two:
                for name, stdin, out, err in (("null", None, subprocess.DEVNULL, subprocess.DEVNULL), ("two", None, one, two),
                                              ("pipe", None, subprocess.PIPE, subprocess.STDOUT), ("inherited", None, one, None),
                                              ("input", subprocess.PIPE, one, one)):
                    p = subprocess.Popen(args, stdin=stdin, stdout=out, stderr=err, start_new_session=True)
                    own = os.getpgid(p.pid) == p.pid
                    p.communicate(b"read" if stdin else None)
                    rows[name] = [p.returncode, own]
                p = subprocess.Popen(args, stdout=one, stderr=one)
                rows["no session"] = [p.wait(), True]
            with open("one") as f:
                print(json.dumps([rows, f.read()]))
            """)
        rows, text = json.loads(p.stdout)
        self.assertEqual(rows, dict.fromkeys(("null", "two", "pipe", "inherited", "input", "no session"), [7, True]))
        self.assertEqual(text, "read")

    WAITING = 'launch("sh", "-c", "until [ -e go ]; do sleep 0.02; done")'

    def go(self, d):
        self.assertFalse(os.path.exists(os.path.join(d, "rc")))
        with open(os.path.join(self.repo, "go"), "w"):
            pass
        self.ended(d)

    def test_a_call_does_not_wait_for_what_it_launched(self):
        _, d = self.text("u1", self.WAITING)
        unit = self.until(lambda: self.state("units.json").get("u1"), "the unit")
        self.assertEqual(orkfork.run([], self.env, code="print(1)").stdout, "1\n")
        parent = [unit["pgid"]]
        for _ in range(2):
            with open(f"/proc/{parent[-1]}/stat") as f:
                parent.append(int(f.read().rsplit(")", 1)[1].split()[1]))
        self.assertNotEqual(parent[1], orkfork.CLIENT.server.pid)
        self.assertNotIn(parent[2], (orkfork.CLIENT.server.pid, os.getpid()))
        self.go(d)

    def test_a_launch_outlives_a_server_that_ends_at_once(self):
        for n in range(3):
            _, d = self.text(f"u{n}", self.WAITING)
            orkfork.CLIENT.stop()
            self.until(lambda: harness.read_file(os.path.join(self.fake, "log", "timeout.jsonl")).count("\n") == n + 1,
                       "the launch")
            self.go(d)
            os.unlink(os.path.join(self.repo, "go"))

    def test_a_launch_leaves_no_file_behind(self):
        self.env["TMPDIR"] = os.path.join(self.d, "tmp")
        os.mkdir(self.env["TMPDIR"])
        _, d = self.text("u1", 'launch("true")')
        self.ended(d)
        self.assertEqual(os.listdir(self.env["TMPDIR"]), [])


class Issue344StartUpVariables(Forked):
    """#344: a double is forked only when an interpreter started with its variables would come up like the caller."""
    SETS = ({}, {"LC_CTYPE": "C.UTF-8"}, {"LANG": "C.UTF-8"}, {"LANG": "tr_TR.UTF-8"}, {"LC_ALL": "C"},
            {"LANGUAGE": "tr"}, {"PYTHONUTF8": "1"}, {"LANG": "C.UTF-8", "LC_CTYPE": "C.UTF-8"},
            {"LC_CTYPE": "C.UTF-8", "PYTHONUTF8": "1"})

    def rows(self, **started):
        """[which of SETS are forked, whether the caller's own environment is] for a caller started with started."""
        for name in orkfork.startup_vars(self.env):
            del self.env[name]
        text = SPY + textwrap.dedent("""
            base = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH")}
            rows = [[way(sys.argv[2:], env=dict(base, **x))[0] == "fork" for x in json.loads(sys.argv[1])]]
            print(json.dumps(rows + [way(sys.argv[2:])[0] == "fork"]))
            """)
        args = [json.dumps(self.SETS), self.bin("fake_loginctl.py"), "show-user"]
        return self.process(f"""
            for name in orkfork.startup_vars(os.environ):
                del os.environ[name]
            os.environ.update({started!r})
            p = orkfork.run({args!r}, dict(os.environ), code={text!r})
            print(p.stdout.strip() or json.dumps(p.stderr))
            """)

    def test_which_variables_fork(self):
        fine = [True] * 3 + [False] * 6
        self.assertEqual(self.rows(), [fine, True])
        self.assertEqual(self.rows(LANG="tr_TR.UTF-8"), [[True] * 4 + [False] * 5, True])
        self.assertEqual(self.rows(LC_ALL="C"), [[True] * 3 + [False, True] + [False] * 4, True])

    def test_a_caller_started_with_a_python_variable_forks_nothing(self):
        self.assertEqual(self.rows(PYTHONUTF8="1"), [[False] * 9, False])


class Issue344FakeGh(unittest.TestCase):
    """#344: `gh` is a link to fake_gh.py, which finds its state beside the link."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="ork-gh-test-")
        self.addCleanup(shutil.rmtree, self.d)
        self.gh = os.path.join(self.d, "gh")
        os.symlink(os.path.join(harness.HERE, "fake_gh.py"), self.gh)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_")}

    def call(self, *a, **env):
        p = subprocess.run([self.gh, *a], env=dict(self.env, **env), capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def save(self, name, **state):
        path = os.path.join(self.d, name)
        with open(path, "w") as f:
            json.dump({"n": 0, "prs": {}, **state}, f)
        return path

    def read(self, name):
        with open(os.path.join(self.d, name)) as f:
            return json.load(f)

    def test_state_and_origin_are_beside_the_link(self):
        self.save("gh.json", labels=["here"])
        self.assertEqual(self.call("label", "list"), (0, '[{"name": "here"}]\n', ""))
        self.assertEqual(self.call("label", "create", "new")[0], 0)
        self.assertEqual(self.read("gh.json")["labels"], ["here", "new"])
        heads = []
        for name in ("origin.git", "other.git"):
            origin, work = os.path.join(self.d, name), os.path.join(self.d, f"work-{name}")
            for a in (["init", "-q", "-b", "main", work],
                      ["-C", work, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name, "--allow-empty"],
                      ["clone", "-q", "--bare", work, origin]):
                subprocess.run(["git", *a], check=True, capture_output=True)
            heads.append(harness.run("git", "-C", work, "rev-parse", "HEAD"))
        self.assertNotEqual(*heads)
        self.save("gh.json", prs={"1": {"head": "main", "state": "OPEN"}})
        self.assertEqual(json.loads(self.call("pr", "view", "1")[1])["headRefOid"], heads[0])
        out = self.call("pr", "view", "1", FAKE_ORIGIN=os.path.join(self.d, "other.git"))[1]
        self.assertEqual(json.loads(out)["headRefOid"], heads[1])

    def test_variables_come_first(self):
        self.save("gh.json", labels=["here"])
        other = self.save("other.json", labels=["there"])
        env = {"FAKE_GH_STATE": other, "FAKE_ORIGIN": os.path.join(self.d, "other.git")}
        self.assertEqual(self.call("label", "create", "new", **env)[0], 0)
        self.assertEqual(self.read("other.json")["labels"], ["there", "new"])
        self.assertEqual(self.read("gh.json"), {"n": 0, "prs": {}, "labels": ["here"]})

    def test_a_broken_command(self):
        self.save("gh.json", prs={"1": {"head": "x", "state": "OPEN"}})
        before = self.read("gh.json")
        broken = os.path.join(self.d, "broken-pr-close")
        with open(broken, "w"):
            pass
        self.assertEqual(self.call("pr", "close", "1"), (1, "", "oops\n"))
        self.assertEqual(self.read("gh.json"), before)
        self.assertEqual(self.call("pr", "comment", "1", "--body", "b")[0], 0)
        os.unlink(broken)
        self.assertEqual(self.call("pr", "close", "1"), (0, "", ""))
        self.assertEqual(self.read("gh.json")["prs"]["1"]["state"], "CLOSED")


class Issue344Callers(unittest.TestCase):
    """#344: the set-ups' gh, the claude on PATH and the dry live harness start no interpreter they can do without."""

    def test_gh_of_the_set_ups_is_a_link_that_forks(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("ORK_TEST_SPAWN", None)
            for cls in (harness.Base, harness.Land, harness.Claims):
                with self.subTest(cls=cls.__name__):
                    case = cls("setUp")
                    try:
                        case.setUp()
                        gh = case.env["ORK_GH"]
                        self.assertTrue(os.path.islink(gh))
                        self.assertEqual(os.path.realpath(gh), os.path.join(os.path.realpath(harness.HERE), "fake_gh.py"))
                        p = orkfork.run([gh, "auth", "status"], case.env, code=SPY + "print(*way(sys.argv[1:]))")
                        self.assertEqual((p.returncode, p.stdout), (0, "fork 0\n"), p.stderr)
                    finally:
                        case.tearDown()
                        case.doCleanups()

    def test_claude_runs_the_fake_in_its_own_process(self):
        with open(os.path.join(harness.HERE, "bin", "claude")) as f:
            tree = ast.parse(f.read())
        calls = [ast.unparse(x) for x in ast.walk(tree) if isinstance(x, ast.Call)]
        self.assertIn("sys.exit(fake_claude.main(sys.argv[1:]))", calls)
        self.assertEqual([c for c in calls if re.search(r"exec|spawn|subprocess|system|popen", c)], [])

    def test_the_live_harness_forks_ork_only_when_dry(self):
        for dry in (True, False):
            with self.subTest(dry=dry):
                ctx = scenarios.Ctx.__new__(scenarios.Ctx)
                ctx.dry, ctx.env = dry, {"A": "b"}
                answer = subprocess.CompletedProcess([], 3, "said", "why")
                with (mock.patch.object(scenarios.orkfork, "run", return_value=answer) as forked,
                      mock.patch.object(scenarios, "run", return_value=answer) as cold):
                    self.assertIs(ctx.ork("loop", "show", code=3, timeout=7), answer)
                    self.assertIs(ctx.ork("loop", "show", code=None, timeout=7), answer)
                    with self.assertRaisesRegex(scenarios.Fail, "ork loop show exited 3: saidwhy"):
                        ctx.ork("loop", "show", timeout=7)
                if dry:
                    self.assertEqual(forked.call_args_list, [mock.call(("loop", "show"), ctx.env, 7)] * 3)
                    self.assertEqual(cold.call_count, 0)
                else:
                    words = [sys.executable, scenarios.ORK, "loop", "show"]
                    self.assertEqual(cold.call_args_list, [mock.call(words, env=ctx.env, timeout=7)] * 3)
                    self.assertEqual(forked.call_count, 0)


if __name__ == "__main__":
    unittest.main()
