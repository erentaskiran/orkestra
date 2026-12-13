#!/usr/bin/env python3
"""Run unittest test files, each in its own child process, and write one JUnit XML report.

Usage: python3 -I scripts/junit_unittest.py [--timeout SECONDS] [--jobs N] <junit.xml> <test file> [<test file> ...]

Every file runs in a `python3 -I -B` child (at most --jobs at once). The child loads the file as a module named
after its stem, runs the collected suite and writes a result file carrying a random per-file token that the parent
passed in an environment variable the child removes before it imports the file. A file whose child never wrote that
result file (import-time exit, os._exit, crash, timeout) is reported as one `<stem>.__file_did_not_finish__` error.
Skipped tests are left out of the report. Exit code: 0 when every reported case passed, 1 otherwise, 2 on bad usage.
Standard library only."""
import argparse
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import traceback
import unittest
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

TOKEN_ENV = "JUNIT_UNITTEST_TOKEN"
CHILD_FLAG = "--child"
DID_NOT_FINISH = "__file_did_not_finish__"
FIXTURE_NAMES = ("setUpClass", "tearDownClass", "setUpModule", "tearDownModule")
RANK = {"passed": 0, "failed": 1, "error": 2}
TAIL_CHARS = 4000
MESSAGE_CHARS = 1000
INVALID_XML = re.compile("[^\x09\x0a\x0d\x20-퟿-�\U00010000-\U0010ffff]")
HOLDER = re.compile(r"^(\w+) \((.*)\)$", re.S)


def clean(text):
    return INVALID_XML.sub("?", text)


class Collector(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.cases = {}

    def _put(self, classname, name, outcome, text):
        key = (classname, name)
        old = self.cases.get(key)
        if old is None:
            self.cases[key] = [outcome, text]
        elif RANK[outcome] > RANK[old[0]]:
            old[0] = outcome
            old[1] = text
        elif RANK[outcome] == RANK[old[0]] and outcome != "passed" and text and text not in old[1]:
            old[1] = old[1] + "\n" + text

    def _record(self, test, outcome, text=""):
        cls = type(test)
        self._put(f"{cls.__module__}.{cls.__qualname__}", test._testMethodName, outcome, text)

    @staticmethod
    def _format(err):
        return "".join(traceback.format_exception(*err))

    def addSuccess(self, test):
        super().addSuccess(test)
        self._record(test, "passed")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._record(test, "failed", self._format(err))

    def addError(self, test, err):
        super().addError(test, err)
        text = self._format(err)
        if hasattr(test, "_testMethodName"):
            self._record(test, "error", text)
            return
        match = HOLDER.match(test.id())
        if match and match.group(1) in FIXTURE_NAMES:
            self._put(match.group(2), match.group(1), "error", text)
        else:
            self._put("", test.id(), "error", text)

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is None:
            return
        outcome = "failed" if issubclass(err[0], test.failureException) else "error"
        self._record(test, outcome, self._format(err))

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self._record(test, "failed", "unexpected success")


def child_main(result_path, test_path):
    token = os.environ.pop(TOKEN_ENV, "")
    sys.dont_write_bytecode = True
    path = os.path.abspath(test_path)
    stem = os.path.splitext(os.path.basename(path))[0]
    sys.argv = [path]
    spec = importlib.util.spec_from_file_location(stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[stem] = module
    spec.loader.exec_module(module)
    suite = unittest.defaultTestLoader.loadTestsFromModule(module)
    result = Collector()
    result.startTestRun()
    suite.run(result)
    result.stopTestRun()
    cases = [[c, n, v[0], v[1]] for (c, n), v in result.cases.items()]
    part = result_path + ".part"
    with open(part, "w", encoding="utf-8") as fh:
        json.dump({"token": token, "cases": cases}, fh, ensure_ascii=True)
    os.replace(part, result_path)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


class Runner:
    def __init__(self, timeout):
        self.timeout = timeout
        self.lock = threading.Lock()
        self.live = {}
        self.stopping = False

    def kill_group(self, pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def kill_all(self):
        with self.lock:
            self.stopping = True
            pids = list(self.live)
        for pid in pids:
            self.kill_group(pid)

    def unfinished(self, stem, reason, tail):
        short = reason + (" | " + tail[-MESSAGE_CHARS:] if tail else "")
        return [[stem, DID_NOT_FINISH, "error", reason + ("\n" + tail if tail else ""), short]]

    def run_file(self, path):
        stem = os.path.splitext(os.path.basename(path))[0]
        workdir = tempfile.mkdtemp(prefix="junit-unittest-")
        try:
            return self._run(path, stem, workdir)
        except Exception as exc:
            return self.unfinished(stem, f"runner error: {type(exc).__name__}: {exc}", "")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _run(self, path, stem, workdir):
        result_path = os.path.join(workdir, "result.json")
        log_path = os.path.join(workdir, "output.log")
        token = secrets.token_hex(16)
        env = dict(os.environ)
        env[TOKEN_ENV] = token
        argv = [sys.executable, "-I", "-B", os.path.abspath(__file__), CHILD_FLAG, result_path, os.path.abspath(path)]
        timed_out = False
        with open(log_path, "wb") as log:
            with self.lock:
                if self.stopping:
                    return self.unfinished(stem, "interrupted before start", "")
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                        env=env, start_new_session=True)
                self.live[proc.pid] = proc
            try:
                proc.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                self.kill_group(proc.pid)
                proc.wait()
            finally:
                self.kill_group(proc.pid)
                with self.lock:
                    self.live.pop(proc.pid, None)
        with open(log_path, "rb") as fh:
            tail = clean(fh.read().decode("utf-8", errors="replace"))[-TAIL_CHARS:]
        if not timed_out:
            cases = self.read_result(result_path, token)
            if cases is not None:
                return [[c[0], c[1], c[2], c[3], first_line(c[3])] for c in cases]
        if timed_out:
            reason = f"file did not finish: timed out after {self.timeout:g} s"
        elif proc.returncode < 0:
            reason = f"file did not finish: killed by signal {-proc.returncode}"
        else:
            reason = f"file did not finish: exit code {proc.returncode}, no result file with the expected token"
        return self.unfinished(stem, reason, tail)

    @staticmethod
    def read_result(result_path, token):
        try:
            with open(result_path, encoding="utf-8") as fh:
                data = json.load(fh)
            if data["token"] != token:
                return None
            cases = data["cases"]
            return [[str(c[0]), str(c[1]), c[2], str(c[3])] for c in cases if c[2] in RANK]
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return None


def first_line(text):
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1][:MESSAGE_CHARS] if lines else ""


def build_report(files, results):
    root = ET.Element("testsuites")
    for path, cases in zip(files, results):
        suite = ET.SubElement(root, "testsuite", name=clean(path))
        failures = errors = 0
        for classname, name, outcome, text, message in cases:
            case = ET.SubElement(suite, "testcase", classname=clean(classname), name=clean(name))
            if outcome == "failed":
                failures += 1
                ET.SubElement(case, "failure", message=clean(message)).text = clean(text)
            elif outcome == "error":
                errors += 1
                ET.SubElement(case, "error", message=clean(message)).text = clean(text)
        suite.set("tests", str(len(cases)))
        suite.set("failures", str(failures))
        suite.set("errors", str(errors))
    return ET.ElementTree(root)


def positive_int(value):
    number = int(value)
    if number < 1:
        raise ValueError(value)
    return number


def positive_float(value):
    number = float(value)
    if not number > 0 or number == float("inf"):
        raise ValueError(value)
    return number


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="junit_unittest.py")
    parser.add_argument("--timeout", type=positive_float, default=1800.0, metavar="SECONDS")
    parser.add_argument("--jobs", type=positive_int, default=os.cpu_count() or 1, metavar="N")
    parser.add_argument("junit_xml")
    parser.add_argument("test_file", nargs="+")
    return parser.parse_args(argv)


class Stop(BaseException):
    pass


def main(argv):
    args = parse_args(argv)
    runner = Runner(args.timeout)
    received = []

    def on_signal(signum, frame):
        received.append(signum)
        raise Stop()

    signal.signal(signal.SIGTERM, on_signal)
    executor = ThreadPoolExecutor(max_workers=args.jobs)
    try:
        futures = [executor.submit(runner.run_file, path) for path in args.test_file]
        results = [future.result() for future in futures]
    except (Stop, KeyboardInterrupt):
        runner.kill_all()
        executor.shutdown(wait=True, cancel_futures=True)
        return 128 + (received[0] if received else signal.SIGINT)
    except BaseException:
        runner.kill_all()
        executor.shutdown(wait=True, cancel_futures=True)
        raise
    executor.shutdown(wait=True)
    tree = build_report(args.test_file, results)
    try:
        directory = os.path.dirname(os.path.abspath(args.junit_xml))
        os.makedirs(directory, exist_ok=True)
        tree.write(args.junit_xml, encoding="utf-8", xml_declaration=True)
    except OSError as exc:
        print(f"junit_unittest.py: cannot write {args.junit_xml}: {exc}", file=sys.stderr)
        return 2
    ok = all(case[2] == "passed" for cases in results for case in cases)
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == CHILD_FLAG:
        child_main(sys.argv[2], sys.argv[3])
    sys.exit(main(sys.argv[1:]))
