#!/usr/bin/env python3
"""Tests for scripts/junit_unittest.py (#124 part 1): the stdlib JUnit runner reads back through
guards.parse_junit. Run: python3 -I tests/test_loop_junit.py -v"""
import os, shutil, subprocess, sys, tempfile, time, unittest
import xml.etree.ElementTree as ET
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "scripts"))
from orkloop import guards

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


if __name__ == "__main__":
    unittest.main()
