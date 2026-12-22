#!/usr/bin/env python3
"""Tests for scripts/junit_unittest.py (#124 part 1): the stdlib JUnit runner reads back through
guards.parse_junit. Run: python3 -I tests/test_loop_junit.py -v"""
import importlib.util, os, shutil, subprocess, sys, tempfile, time, unittest
import xml.etree.ElementTree as ET
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "scripts"))
from orkloop import guards, proof

SCRIPT = os.path.join(REPO, "scripts", "junit_unittest.py")

FX_BASIC = r'''import sys, unittest


class Basic(unittest.TestCase):
    def test_pass(self):
        self.assertTrue(True)

    def test_fail(self):
        self.assertTrue(False)

    def test_error(self):
        raise RuntimeError("boom")

    @unittest.skip("skipped by decorator")
    def test_skip_decorator(self):
        self.fail("never runs")

    def test_skip_call(self):
        self.skipTest("skipped by call")

    def test_sub_fail(self):
        for i in range(3):
            with self.subTest(i=i):
                self.assertEqual(i, 1)

    def test_sub_error(self):
        for i in range(2):
            with self.subTest(i=i):
                raise KeyError(i)

    def test_sub_pass(self):
        for i in range(3):
            with self.subTest(i=i):
                self.assertEqual(i, i)

    def test_control_chars(self):
        self.fail("\x1b[31mred\x1b[0m \x00 \x07 end")

    def test_exit_in_test(self):
        sys.exit(0)

    @unittest.expectedFailure
    def test_expected_failure(self):
        self.assertTrue(False)

    @unittest.expectedFailure
    def test_unexpected_success(self):
        self.assertTrue(True)


class TestCanaryShape(unittest.TestCase):
    def test_canary_pass(self):
        self.assertTrue(True)

    def test_canary_fail(self):
        self.assertTrue(False)


@unittest.skip("whole class skipped")
class SkippedClass(unittest.TestCase):
    def test_never(self):
        self.fail("never runs")
'''

FX_OK = r'''import os, unittest


class Ok(unittest.TestCase):
    def test_ok(self):
        os.write(1, b"\xff\xfe raw bytes\n")
        self.assertEqual(1, 1)
'''

FX_HELPER = r'''import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fxhelper


class Helper(unittest.TestCase):
    def test_helper_value(self):
        self.assertEqual(fxhelper.VALUE, 7)
'''

FX_HELPER_MODULE = "VALUE = 7\n"

FX_FIXTURE = r'''import unittest


class Broken(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError("class fixture broke")

    def test_a(self):
        self.assertTrue(True)


class Fine(unittest.TestCase):
    def test_b(self):
        self.assertTrue(True)
'''

FX_IMPORT_EXIT = r'''import sys
for stream in (sys.stdout, sys.stderr):
    print("Ran 1 test in 0.001s", file=stream)
    print("OK", file=stream)
sys.exit(0)
'''

FX_OS_EXIT = r'''import os, sys, unittest


class Dies(unittest.TestCase):
    def test_a_first(self):
        self.assertTrue(True)

    def test_b_dies(self):
        for stream in (sys.stdout, sys.stderr):
            print("Ran 3 tests in 0.001s", file=stream)
            print("OK", file=stream)
            stream.flush()
        os._exit(0)

    def test_c_last(self):
        self.assertTrue(True)
'''

FX_SKIP_ONLY = r'''import unittest


class OnlySkips(unittest.TestCase):
    @unittest.skip("skipped")
    def test_one(self):
        self.fail("never runs")

    def test_two(self):
        self.skipTest("skipped")
'''

FX_BARRIER = r'''import os, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class Barrier(unittest.TestCase):
    def test_meet(self):
        with open(os.path.join(HERE, "%(mine)s.flag"), "w") as fh:
            fh.write("here")
        other = os.path.join(HERE, "%(other)s.flag")
        for _ in range(600):
            if os.path.exists(other):
                return
            time.sleep(0.1)
        self.fail("the other file never started")
'''

FX_HANG = r'''import os, subprocess, sys, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class Hang(unittest.TestCase):
    def test_hang(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        with open(os.path.join(HERE, "grandchild.pid"), "w") as fh:
            fh.write(str(child.pid))
        time.sleep(600)
'''

BASIC_EXPECTED = {
    "test_fx_basic.Basic.test_pass": "passed",
    "test_fx_basic.Basic.test_fail": "failed",
    "test_fx_basic.Basic.test_error": "error",
    "test_fx_basic.Basic.test_sub_fail": "failed",
    "test_fx_basic.Basic.test_sub_error": "error",
    "test_fx_basic.Basic.test_sub_pass": "passed",
    "test_fx_basic.Basic.test_control_chars": "failed",
    "test_fx_basic.Basic.test_exit_in_test": "error",
    "test_fx_basic.Basic.test_unexpected_success": "failed",
    "test_fx_basic.TestCanaryShape.test_canary_pass": "passed",
    "test_fx_basic.TestCanaryShape.test_canary_fail": "failed",
}


class Issue124JunitRunner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="junit-runner-test-")
        self.fx = os.path.join(self.tmp, "fx")
        self.out = os.path.join(self.tmp, "out")
        self.tmpdir = os.path.join(self.tmp, "tmpdir")
        for d in (self.fx, self.out, self.tmpdir):
            os.mkdir(d)
        self.report = os.path.join(self.out, "report.xml")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name, text, directory=None):
        path = os.path.join(directory or self.fx, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def write_standard(self):
        for name, text in (("test_fx_basic.py", FX_BASIC), ("test_fx_ok.py", FX_OK),
                           ("test_fx_helper.py", FX_HELPER), ("fxhelper.py", FX_HELPER_MODULE),
                           ("test_fx_fixture.py", FX_FIXTURE), ("test_fx_import_exit.py", FX_IMPORT_EXIT),
                           ("test_fx_os_exit.py", FX_OS_EXIT)):
            self.write(name, text)

    def run_script(self, files, opts=(), cwd=None, report=None, timeout=300):
        env = dict(os.environ)
        env["TMPDIR"] = self.tmpdir
        return subprocess.run([sys.executable, "-I", SCRIPT, *opts, report or self.report, *files],
                              cwd=cwd or self.fx, env=env, capture_output=True, text=True, timeout=timeout)

    def outcomes(self):
        with open(self.report, encoding="utf-8") as fh:
            return guards.parse_junit(fh.read())

    def test_outcomes_map_to_junit_elements(self):
        self.write_standard()
        r = self.run_script(["test_fx_basic.py"])
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.outcomes(), BASIC_EXPECTED)

    def test_all_passed_exits_zero(self):
        self.write_standard()
        r = self.run_script(["test_fx_ok.py", "test_fx_helper.py"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.outcomes(), {"test_fx_ok.Ok.test_ok": "passed",
                                           "test_fx_helper.Helper.test_helper_value": "passed"})

    def test_class_fixture_error_is_an_error_case(self):
        self.write_standard()
        r = self.run_script(["test_fx_fixture.py"])
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.outcomes(), {"test_fx_fixture.Broken.setUpClass": "error",
                                           "test_fx_fixture.Fine.test_b": "passed"})

    def test_early_exits_did_not_finish(self):
        self.write_standard()
        r = self.run_script(["test_fx_import_exit.py", "test_fx_os_exit.py", "test_fx_ok.py"])
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.outcomes(), {"test_fx_import_exit.__file_did_not_finish__": "error",
                                           "test_fx_os_exit.__file_did_not_finish__": "error",
                                           "test_fx_ok.Ok.test_ok": "passed"})
        for stem in ("test_fx_import_exit", "test_fx_os_exit"):
            r = self.run_script([stem + ".py"])
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(self.outcomes(), {stem + ".__file_did_not_finish__": "error"})
        root = ET.parse(self.report).getroot()
        message = root.find(".//error").get("message")
        self.assertIn("exit code 0", message)
        self.assertIn("Ran 3 tests", message)

    def test_ids_are_stable_across_runs(self):
        self.write_standard()
        files = ["test_fx_basic.py", "test_fx_os_exit.py", "test_fx_fixture.py", "test_fx_ok.py"]
        self.run_script(files)
        first = self.outcomes()
        self.run_script(list(reversed(files)))
        second = self.outcomes()
        self.assertEqual(first, second)
        self.assertEqual(len(first), 15)

    def test_writes_only_the_report_and_tmpdir(self):
        self.write_standard()
        before = sorted(os.listdir(self.fx))
        self.run_script(["test_fx_ok.py", "test_fx_helper.py", "test_fx_basic.py", "test_fx_import_exit.py",
                         "test_fx_os_exit.py"])
        self.assertEqual(sorted(os.listdir(self.fx)), before)
        self.assertEqual(os.listdir(self.out), ["report.xml"])
        self.assertEqual(os.listdir(self.tmpdir), [])

    def test_runs_from_another_cwd_with_paths(self):
        self.write_standard()
        r = self.run_script([os.path.join("fx", "test_fx_ok.py")], cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.outcomes(), {"test_fx_ok.Ok.test_ok": "passed"})
        r = self.run_script([os.path.join(self.fx, "test_fx_ok.py")], cwd=self.out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.outcomes(), {"test_fx_ok.Ok.test_ok": "passed"})

    def test_no_files_is_a_usage_error(self):
        r = self.run_script([])
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.lower().startswith("usage"), r.stderr)
        self.assertFalse(os.path.exists(self.report))

    def test_bad_option_values_are_usage_errors(self):
        self.write_standard()
        for opts in (["--jobs", "abc"], ["--jobs", "0"], ["--timeout", "abc"], ["--timeout", "0"],
                     ["--timeout", "-3"]):
            r = self.run_script(["test_fx_ok.py"], opts=opts)
            self.assertEqual(r.returncode, 2, opts)
            self.assertTrue(r.stderr.lower().startswith("usage"), r.stderr)
            self.assertFalse(os.path.exists(self.report), opts)

    def test_report_structure_and_skip_only_file(self):
        self.write_standard()
        self.write("test_fx_skip_only.py", FX_SKIP_ONLY)
        r = self.run_script(["test_fx_skip_only.py"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.outcomes(), {})
        files = ["test_fx_ok.py", "test_fx_skip_only.py", os.path.join(self.fx, "test_fx_fixture.py")]
        self.run_script(files)
        root = ET.parse(self.report).getroot()
        self.assertEqual(root.tag, "testsuites")
        suites = root.findall("testsuite")
        self.assertEqual([s.get("name") for s in suites], files)
        self.assertEqual(len(suites[1].findall("testcase")), 0)

    def test_files_run_in_parallel(self):
        directory = os.path.join(self.tmp, "par")
        os.mkdir(directory)
        a = self.write("test_fx_meet_a.py", FX_BARRIER % {"mine": "a", "other": "b"}, directory)
        b = self.write("test_fx_meet_b.py", FX_BARRIER % {"mine": "b", "other": "a"}, directory)
        r = self.run_script([a, b], opts=["--jobs", "2", "--timeout", "120"], cwd=directory)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.outcomes(), {"test_fx_meet_a.Barrier.test_meet": "passed",
                                           "test_fx_meet_b.Barrier.test_meet": "passed"})

    def test_timeout_kills_the_file_and_its_children(self):
        directory = os.path.join(self.tmp, "hang")
        os.mkdir(directory)
        self.write("test_fx_hang.py", FX_HANG, directory)
        self.write("test_fx_ok.py", FX_OK, directory)
        start = time.time()
        r = self.run_script(["test_fx_hang.py", "test_fx_ok.py"], opts=["--timeout", "5"], cwd=directory,
                            timeout=120)
        self.assertLess(time.time() - start, 120)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.outcomes(), {"test_fx_hang.__file_did_not_finish__": "error",
                                           "test_fx_ok.Ok.test_ok": "passed"})
        self.assertIn("timed out after 5 s", ET.parse(self.report).getroot().find(".//error").get("message"))
        with open(os.path.join(directory, "grandchild.pid")) as fh:
            pid = int(fh.read())
        gone = False
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                gone = True
                break
            time.sleep(0.1)
        if not gone:
            os.kill(pid, 9)
        self.assertTrue(gone, "the grandchild survived the timeout")


FX333_TIMED = r'''import os, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class Base(unittest.TestCase):
    def test_note(self):
        start = time.time()
        time.sleep(1)
        with open(os.path.join(HERE, type(self).__name__ + ".note"), "w") as fh:
            fh.write(f"{os.getpid()} {start} {time.time()}")


class A(Base):
    pass


class B(Base):
    pass


class C(Base):
    pass
'''

FX333_IMPORTED = r'''import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_fx_ok import Ok


class Own(unittest.TestCase):
    def test_own(self):
        self.assertTrue(True)
'''

FX333_STOPS = r'''import unittest


class Stops(unittest.TestCase):
    def test_a(self):
        self._outcome.result.stop()

    def test_b(self):
        self.assertTrue(True)

    def test_c(self):
        self.fail("hidden by the stop")
'''

FX333_SHRINKS = r'''import os, unittest

MARK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen")
FIRST = not os.path.exists(MARK)
open(MARK, "w").close()


class Shrinks(unittest.TestCase):
    def test_a(self):
        self.assertTrue(True)

    if FIRST:
        def test_gone(self):
            self.assertTrue(True)
'''

FX333_GREEN = r'''import unittest


class SetUpSkips(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise unittest.SkipTest("not here")

    def test_one(self):
        self.fail("never runs")


class SubSkips(unittest.TestCase):
    def test_sub(self):
        with self.subTest(i=1):
            self.skipTest("one part")


class Expected(unittest.TestCase):
    @unittest.expectedFailure
    def test_known(self):
        self.assertTrue(False)
'''

FX333_EMPTY = "import unittest\n"

FX333_LOAD = r'''import unittest


class Loaded(unittest.TestCase):
    def test_x(self):
        self.assertTrue(True)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite()
'''

FX333_SKIP_THEN_STOP = r'''import unittest


class SkipStop(unittest.TestCase):
    def test_a(self):
        with self.subTest(i=1):
            self.skipTest("one part")

    def test_b(self):
        self._outcome.result.stop()

    def test_c(self):
        self.fail("hidden by the stop")
'''

FX333_TEARDOWN = r'''import unittest


class Down(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        raise RuntimeError("class fixture broke")

    def test_a(self):
        self.assertTrue(True)
'''

FX333_KILLED = "import os\nos.kill(os.getpid(), 9)\n"

FX333_UNREACHED = r'''import unittest


class Kept(unittest.TestCase):
    def test_k(self):
        self.assertTrue(True)


def make():
    class Inner(unittest.TestCase):
        def test_i(self):
            self.fail("not run")
    return Inner


Made = make()
'''

FX344_PASS = r'''import unittest


class Passes(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(True)
'''

FX344_SOME_SKIPPED = r'''import unittest


class SomeSkipped(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(True)

    @unittest.skip("by decorator")
    def test_one(self):
        self.fail("never runs")

    def test_two(self):
        self.skipTest("by call")
'''

FX344_CLASS_SKIPPED = r'''import unittest


class ClassSkipped(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise unittest.SkipTest("not here")

    def test_one(self):
        self.fail("never runs")

    def test_two(self):
        self.fail("never runs")
'''

FX344_FAIL_AND_SKIP = r'''import unittest


class FailAndSkip(unittest.TestCase):
    def test_bad(self):
        self.assertTrue(False)

    def test_skipped(self):
        self.skipTest("by call")
'''

DNF = ".__file_did_not_finish__"


class Issue333ClassMode(unittest.TestCase):
    """#333: --by class runs every class apart, counts first and can take a shard."""
    setUp, tearDown = Issue124JunitRunner.setUp, Issue124JunitRunner.tearDown
    write, write_standard = Issue124JunitRunner.write, Issue124JunitRunner.write_standard
    run_script, outcomes = Issue124JunitRunner.run_script, Issue124JunitRunner.outcomes

    def by_class(self, files, *opts, report=None, timeout=300):
        return self.run_script(files, opts=("--by", "class", *opts), report=report, timeout=timeout)

    def load_runner(self):
        spec = importlib.util.spec_from_file_location("junit_unittest_333", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def assert_unfinished(self, r, name, *texts):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.outcomes().get(name + DNF), "error", self.outcomes())
        self.assertIn(f"ERROR: {name.rsplit('.', 1)[-1]} ({name})", r.stdout)
        self.assertIn("FAILED (", r.stdout.splitlines()[-1])
        for text in texts:
            self.assertIn(text, r.stdout)

    def test_classes_run_apart_within_jobs(self):
        self.write("test_fx_timed.py", FX333_TIMED)
        r = self.by_class(["test_fx_timed.py"], "--jobs", "2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        notes = []
        for name in ("Base", "A", "B", "C"):
            with open(os.path.join(self.fx, name + ".note")) as fh:
                notes.append([float(x) for x in fh.read().split()])
        self.assertEqual(len({n[0] for n in notes}), 4)
        busy = [sum(a[1] <= b[1] < a[2] for a in notes) for b in notes]
        self.assertLessEqual(max(busy), 2, notes)

    def test_classes_of_one_file_run_at_once(self):
        self.write("test_fx_meet.py", FX_BARRIER % {"mine": "a", "other": "b"}
                   + FX_BARRIER.replace("class Barrier", "class Other") % {"mine": "b", "other": "a"})
        r = self.by_class(["test_fx_meet.py"], "--jobs", "2", "--timeout", "120")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_same_ids_as_file_mode(self):
        self.write_standard()
        self.by_class(["test_fx_basic.py", "test_fx_fixture.py"])
        self.assertEqual(self.outcomes(), dict(BASIC_EXPECTED, **{"test_fx_fixture.Broken.setUpClass": "error",
                                                                  "test_fx_fixture.Fine.test_b": "passed"}))
        names = [s.get("name") for s in ET.parse(self.report).getroot().findall("testsuite")]
        self.assertEqual(sorted(names), ["test_fx_basic.py::Basic", "test_fx_basic.py::SkippedClass",
                                         "test_fx_basic.py::TestCanaryShape", "test_fx_fixture.py::Broken",
                                         "test_fx_fixture.py::Fine"])

    def test_broken_files_fail_and_the_others_run(self):
        self.write_standard()
        for name, text, why in (("test_fx_import_exit.py", FX_IMPORT_EXIT, "no result file"),
                                ("test_fx_empty.py", FX333_EMPTY, "has no tests"),
                                ("test_fx_load.py", FX333_LOAD, "load_tests")):
            with self.subTest(name=name):
                self.write(name, text)
                r = self.by_class([name, "test_fx_ok.py"])
                self.assert_unfinished(r, name[:-3], why, "Ran 1 test in ")
                self.assertEqual(self.outcomes()["test_fx_ok.Ok.test_ok"], "passed")

    def test_lost_tests_are_an_error(self):
        self.write_standard()
        self.write("test_fx_stops.py", FX333_STOPS)
        self.write("test_fx_shrinks.py", FX333_SHRINKS)
        self.assert_unfinished(self.by_class(["test_fx_os_exit.py"]), "test_fx_os_exit.Dies", "exit code 0")
        self.assert_unfinished(self.by_class(["test_fx_stops.py"]), "test_fx_stops.Stops", "test_b, test_c",
                               "Ran 1 test in ")
        self.assert_unfinished(self.by_class(["test_fx_shrinks.py"]), "test_fx_shrinks.Shrinks", "test_gone")

    def test_hanging_class_is_killed(self):
        self.write("test_fx_hang.py", FX_HANG)
        r = self.by_class(["test_fx_hang.py"], "--timeout", "5", timeout=120)
        self.assert_unfinished(r, "test_fx_hang.Hang", "timed out after 5 s")

    def test_skips_and_expected_failures_pass(self):
        self.write("test_fx_green.py", FX333_GREEN)
        self.write("test_fx_skip_only.py", FX_SKIP_ONLY)
        r = self.by_class(["test_fx_green.py", "test_fx_skip_only.py"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.outcomes(), {})
        self.assertTrue(r.stdout.rstrip().endswith("\n\nOK (skipped=4)"), r.stdout)
        self.assertRegex(r.stdout, r"(?m)^Ran 5 tests in ")

    def test_imported_class_runs_once(self):
        self.write_standard()
        self.write("test_fx_imported.py", FX333_IMPORTED)
        r = self.by_class(["test_fx_ok.py", "test_fx_imported.py", "test_fx_ok.py"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"(?m)^Ran 2 tests in ")

    def test_output_names_every_failure(self):
        from orkloop import flow
        self.write_standard()
        self.write("test_fx_stops.py", FX333_STOPS)
        r = self.by_class(["test_fx_basic.py", "test_fx_fixture.py", "test_fx_import_exit.py", "test_fx_stops.py"])
        ids, _ = flow.failure_excerpt(r.stdout)
        basic = [n.rsplit(".", 1)[1] for n, o in BASIC_EXPECTED.items() if o != "passed" and ".Basic." in n]
        self.assertEqual(sorted(ids), sorted(
            [f"{m} (test_fx_basic.Basic.{m})" for m in basic]
            + ["test_canary_fail (test_fx_basic.TestCanaryShape.test_canary_fail)",
               "setUpClass (test_fx_fixture.Broken)", "test_fx_import_exit (test_fx_import_exit)",
               "Stops (test_fx_stops.Stops)"]))
        self.assertIsNone(flow.RAN_ZERO.search(r.stdout))

    def test_shards_are_a_partition(self):
        runner = self.load_runner()
        rows = [(f"test_{i % 5}.py", f"C{i}", ["t"] * (i * 7 % 11 + 1)) for i in range(40)]
        def names(rows, k, n):
            return [u.name for u in runner.shard_units([runner.Unit(*r) for r in rows], (k, n))]
        for n in (1, 2, 3, 7, 50):
            parts = [names(rows, k, n) for k in range(1, n + 1)]
            self.assertEqual(sorted(sum(parts, [])), sorted(f"test_{i % 5}.C{i}" for i in range(40)))
            self.assertEqual(parts, [names(rows[::-1], k, n) for k in range(1, n + 1)])
        sizes = [sum(len(r[2]) for r in rows if f"{r[0][:-3]}.{r[1]}" in names(rows, k, 3)) for k in (1, 2, 3)]
        self.assertLessEqual(max(sizes) - min(sizes), 11)

    def test_shard_option(self):
        self.write_standard()
        files = ["test_fx_ok.py", "test_fx_helper.py"]
        seen = []
        for k in ("1/2", "2/2"):
            r = self.by_class(files, "--shard", k)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            seen += self.outcomes()
        self.assertEqual(sorted(seen), ["test_fx_helper.Helper.test_helper_value", "test_fx_ok.Ok.test_ok"])
        r = self.by_class(files, "--shard", "3/3")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.splitlines()[-1], "FAILED (nothing ran)")

    def test_usage_errors(self):
        self.write_standard()
        for opts, report in ((["--by", "class", "--shard", "0/3"], None), (["--by", "class", "--shard", "4/3"], None),
                             (["--by", "class", "--shard", "x"], None), (["--by", "other"], None),
                             (["--shard", "1/2"], None), ([], "-")):
            with self.subTest(opts=opts, report=report):
                r = self.run_script(["test_fx_ok.py"], opts=opts, report=report)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertFalse(os.path.exists(self.report))

    def test_no_report_and_silent_file_mode(self):
        self.write_standard()
        before = sorted(os.listdir(self.fx))
        r = self.by_class(["test_fx_ok.py"], report="-")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(os.listdir(self.fx)), before)
        self.assertEqual(self.run_script(["test_fx_basic.py"]).stdout, "")

    def test_summary(self):
        runner = self.load_runner()
        units = []
        for i in range(12):
            unit = runner.Unit("test_x.py", f"C{i}", ["a", "b"])
            unit.seconds, unit.ran = (i * 5 % 12) + 0.25, 2
            units.append(unit)
        out = runner.summary_lines(units, 9.5)
        order = sorted(range(12), key=lambda i: -(i * 5 % 12))[:10]
        self.assertEqual(out[:10], [f"slowest: {i * 5 % 12 + 0.25:.1f}s test_x.C{i} (2 tests)" for i in order])
        self.assertEqual(out[10:], ["units: 12, sum of unit times 69 s, wall 9.5 s", "Ran 24 tests in 9.5s", "", "OK"])

    def test_nothing_goes_missing_silently(self):
        self.write_standard()
        for name, text, case in (("test_fx_skipstop.py", FX333_SKIP_THEN_STOP, "test_fx_skipstop.SkipStop" + DNF),
                                 ("test_fx_down.py", FX333_TEARDOWN, "test_fx_down.Down.tearDownClass"),
                                 ("test_fx_killed.py", FX333_KILLED, "test_fx_killed" + DNF),
                                 ("test_fx_unreached.py", FX333_UNREACHED, "test_fx_unreached" + DNF)):
            with self.subTest(name=name):
                self.write(name, text)
                r = self.by_class([name, "test_fx_ok.py"])
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual(self.outcomes().get(case), "error", r.stdout)

    def test_every_shard_reports_a_broken_file(self):
        self.write_standard()
        for k in ("1/2", "2/2"):
            r = self.by_class(["test_fx_ok.py", "test_fx_helper.py", "test_fx_import_exit.py"], "--shard", k)
            self.assert_unfinished(r, "test_fx_import_exit", "Ran 1 test in ")

    def test_failure_without_a_report(self):
        self.write_standard()
        r = self.by_class(["test_fx_basic.py"], report="-")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"FAILED \(failures=5, errors=3, skipped=3\)\s*$")

    def test_shard_order(self):
        runner = self.load_runner()
        rows = [("b.py", "Z", ["t"]), ("a.py", "Y", ["t"] * 3), ("b.py", "X", ["t"] * 2), ("a.py", "Z", ["t"]),
                ("a.py", "X", ["t"] * 3)]
        parts = [[u.name for u in runner.shard_units([runner.Unit(*r) for r in rows], (k, 2))] for k in (1, 2)]
        self.assertEqual(parts, [["a.X", "b.X"], ["a.Y", "a.Z", "b.Z"]])


class Issue344Skipped(unittest.TestCase):
    """#344: the last line says how many tests were skipped, in the form proof.py reads."""
    setUp, tearDown = Issue124JunitRunner.setUp, Issue124JunitRunner.tearDown
    write, run_script = Issue124JunitRunner.write, Issue124JunitRunner.run_script

    def test_last_line_counts_skips(self):
        for name, text, code, last, verdict in (
                ("test_fx_pass.py", FX344_PASS, 0, "OK", "passed"),
                ("test_fx_some.py", FX344_SOME_SKIPPED, 0, "OK (skipped=2)", "passed"),
                ("test_fx_class.py", FX344_CLASS_SKIPPED, 0, "OK (skipped=2)", "skipped"),
                ("test_fx_fail.py", FX344_FAIL_AND_SKIP, 1, "FAILED (failures=1, errors=0, skipped=1)", "failed")):
            with self.subTest(name=name):
                self.write(name, text)
                r = self.run_script([name], opts=("--by", "class"))
                self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                self.assertEqual(r.stdout.splitlines()[-1], last)
                self.assertEqual(proof.result(r.returncode, r.stdout), verdict)


if __name__ == "__main__":
    unittest.main()
