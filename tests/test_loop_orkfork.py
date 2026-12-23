#!/usr/bin/env python3
"""Tests for tests/bin/orkfork.py (#332): the helpers' calls run in a child forked from a prepared process and look
like a cold start, and guards that keep cold starts out of the suite. Run: python3 -I tests/test_loop_orkfork.py -v"""
import ast, glob, json, os, re, shutil, signal, sqlite3, subprocess, sys, tempfile, textwrap, time, unittest
from unittest import mock
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_loop, test_loop_admit, test_loop_steps, test_ork
from test_loop import ORK, Sim, orkfork

PRELUDE = f"""import json, os, signal, subprocess, sys, threading, time
sys.dont_write_bytecode = True
sys.path.insert(0, {HERE!r}); sys.path.insert(0, {os.path.join(HERE, 'bin')!r})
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
    """Whether an expression is the path of ork.py: ORK, test_loop.ORK, copy_script or os.path.join(..., "ork.py")."""
    if isinstance(x, ast.Name):
        return x.id in ("ORK", "copy_script")
    if isinstance(x, ast.Attribute):
        return x.attr == "copy_script" or x.attr == "ORK" and ast.unparse(x.value) == "test_loop"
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


class Forked(Sim):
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
            import test_loop, test_ork
            for cls in (test_loop.ConfigErrors, test_ork.Base, test_ork.Issue314WorktreeLock):
                case = cls("setUp")
                case.setUp()
                for _ in range(3):
                    case.ork("plans")
                case.tearDown()
                case.doCleanups()
            print(json.dumps([c for c in seen if any(x.endswith("ork.py") for x in c)]))
            """, probe=False)
        self.assertEqual([c[1:] for c in started], [[os.path.join(HERE, "bin", "orkfork.py"), "--serve", ORK]])

    def test_override_keeps_its_time_limit(self):
        case = test_ork.Issue314WorktreeLock("setUp")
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
                    [sys.executable, ORK, *call], env=env, capture_output=True, text=True)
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
        code = (f"import sys; sys.path.insert(0, {os.path.dirname(ORK)!r}); import ork, argparse, gc; "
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
        "test_loop_integrity.py": 1,
        "test_loop_land.py": 1,
        "test_loop_live.py": 1,
        "test_loop_queue.py": 3,
        "test_loop_sandbox.py": 4,
        "test_ork.py": 7,
        "live/scenarios.py": 2,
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
        for cls in (test_loop.LoopJob, test_loop.Rounds, test_ork.Base):
            with self.subTest(cls=cls.__name__):
                self.assertEqual(self.cold_setup_starts(cls), [])

    def test_setup_guard_sees_a_cold_start(self):
        class Cold(test_loop.LoopJob):
            def setUp(self):
                super().setUp()
                subprocess.run([sys.executable, ORK, "plans"], env=self.env, capture_output=True)
        self.assertEqual(self.cold_setup_starts(Cold), [[sys.executable, ORK, "plans"]])

    def test_direct_starts_are_the_known_ones(self):
        got = {}
        for path in sorted(glob.glob(os.path.join(HERE, "*.py")) + glob.glob(os.path.join(HERE, "live", "*.py"))):
            if path != os.path.abspath(__file__):
                with open(path, encoding="utf-8") as f:
                    n = direct_starts(f.read())
                if n:
                    got[os.path.relpath(path, HERE)] = n
        self.assertEqual(got, self.DIRECT, "a test file starts ork.py directly more or less often than DIRECT says: "
                                           "use self.ork, or change DIRECT and say why in the commit")

    def test_source_guard_counts_starts_only(self):
        for source, n in (('run([sys.executable, ORK, "plans"])', 1), ('f"{py} {ORK} loops"', 1),
                          ('f"{py} {SCRIPTS}/ork.py loops"', 1), ('self.spawn(sys.executable, self.copy_script, "loops")', 1),
                          ('[py, os.path.join(SCRIPTS, "ork.py")]', 1), ('[py, test_loop.ORK]', 1),
                          ("sys.path.insert(0, os.path.dirname(ORK))", 0), ('landing.ORK["x"]', 0),
                          ('"tests/test_ork.py"', 0), ('f"{HERE}/test_ork.py"', 0)):
            with self.subTest(source=source):
                self.assertEqual(direct_starts(source), n)


class Issue344CheapCalls(Forked):
    """#344: a forked call costs what ork does, not what the server holds; helper texts and set-up calls are forked."""
    ROLES = ("contract", "red", "green", "review", "acceptance", "judge", "distill")
    COLD_IDENTITY = """import json, sys
sys.path.insert(0, sys.argv[1])
import ork
from orkloop import check
print(json.dumps(check.cli_identity(check.profile_cfg(ork.db()))))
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
        self.assertGreater(frozen, 10 * own, "a call pays for what the server holds: warm() in tests/bin/orkfork.py "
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
        files = {self.probe, part, os.path.join(self.scripts, "orkloop", "__init__.py")}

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
        for cls, most in ((test_loop.Rounds, 2), (test_loop_steps.Steps, 3), (test_loop_admit.Admit, 3)):
            with self.subTest(cls=cls.__name__):
                self.assertLessEqual(self.case(cls)[1], most, "set-up pays for single calls of ork: put them in one "
                                                              "self.orks(...)")

    def test_set_up_leaves_the_state_of_single_calls(self):
        case, _ = self.case(test_loop.Rounds)
        want = {"loop.auth_token_file": case.token, "loop.timeout_bin": case.bin("fake_timeout.py"),
                "loop.max_heavy": "none", "admission.max_starts_per_tick": "100", "admission.min_disk_gb": "0",
                "admission.reserve_gb": "0", **{f"loop.{role}.cmd": case.bin("claude") for role in self.ROLES}}
        self.assertEqual(dict(case.sql("SELECT key, value FROM config")), want)
        self.assertEqual(case.sql("SELECT id, repo FROM jobs"), [("j", case.repo)])
        self.assertEqual(case.sql("SELECT job, n, title, accept FROM tasks"), [("j", 1, "t", "true")])
        case, _ = self.case(test_loop_steps.Steps)
        self.assertEqual(case.sql("SELECT id, repo, suite, done_cmd, done_cond, landing, state FROM jobs"),
                         [("j", case.repo, "true", "true", "done", "local", "next")])
        case, _ = self.case(test_loop_admit.Admit)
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
        case, _ = self.case(test_loop.Rounds)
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
        case, _ = self.case(test_loop.Rounds)
        tools = os.path.join(case.home, "tools")
        os.mkdir(tools)
        shutil.copy(case.bin("claude"), os.path.join(tools, "only-at-home"))
        case.orks(["config-set", "loop.step_path", "~/tools:/usr/bin"], ["config-set", "loop.judge.cmd", "only-at-home"])
        before = dict(os.environ)
        self.assertNotEqual(before.get("HOME"), case.home)
        got = case.cli_identity()
        self.assertEqual(dict(os.environ), before)
        p = subprocess.run([sys.executable, "-I", "-c", self.COLD_IDENTITY, os.path.dirname(ORK)], env=case.env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(got, json.loads(p.stdout))
        self.assertTrue(got["only-at-home"].startswith(os.path.realpath(tools)), got)


if __name__ == "__main__":
    unittest.main()
