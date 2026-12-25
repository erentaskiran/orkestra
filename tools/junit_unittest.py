#!/usr/bin/env python3
"""Run unittest test files, each in its own child process, and write one JUnit XML report.

Usage: python3 -I scripts/junit_unittest.py [--by file|class] [--shard K/N] [--timeout SECONDS] [--jobs N]
       <junit.xml|-> <test file> [<test file> ...]

Every file runs in a `python3 -I -B` child (at most --jobs at once). The child loads the file as a module named
after its stem, runs the collected suite and writes a result file carrying a random per-file token that the parent
passed in an environment variable the child removes before it imports the file. A file whose child never wrote that
result file (import-time exit, os._exit, crash, timeout) is reported as one `<stem>.__file_did_not_finish__` error.
Skipped tests are left out of the report. Exit code: 0 when every reported case passed, 1 otherwise, 2 on bad usage.

With `--by class` a child first counts the test classes of every file, then every class runs in a child of its own.
--shard K/N takes part K of N of the classes, balanced by the number of tests. The report is one testsuite per
class (`-` writes none) and a unittest-like result goes to stdout. A class whose process leaves no valid result or
reports fewer tests than the count gave, and a file that cannot be counted, is one `__file_did_not_finish__` error.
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
import time
import traceback
import unittest
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed

TOKEN_ENV = "JUNIT_UNITTEST_TOKEN"
CHILD_FLAG = "--child"
DID_NOT_FINISH = "__file_did_not_finish__"
FIXTURE_NAMES = ("setUpClass", "tearDownClass", "setUpModule", "tearDownModule")
RANK = {"skipped": -1, "expected failure": -1, "passed": 0, "failed": 1, "error": 2}
REPORTED = ("passed", "failed", "error")
COUNT = "?"
TAIL_CHARS = 4000
MESSAGE_CHARS = 1000
RULE_WIDTH = 70
SLOWEST = 10
INVALID_XML = re.compile("[^\x09\x0a\x0d\x20-퟿-�\U00010000-\U0010ffff]")
HOLDER = re.compile(r"^(\w+) \((.*)\)$", re.S)


def clean(text):
    return INVALID_XML.sub("?", text)


class Collector(unittest.TestResult):
    def __init__(self, every=False):
        super().__init__()
        self.every = every
        self.fixture_skip = False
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

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        if not self.every:
            return
        target = getattr(test, "test_case", test)
        if hasattr(target, "_testMethodName"):
            self._record(target, "skipped")
        else:
            self.fixture_skip = True

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        if self.every:
            self._record(test, "expected failure")


def count_classes(module, stem):
    loader = unittest.defaultTestLoader
    classes, counted, pending = [], set(), []
    for key, value in list(vars(module).items()):
        if not (isinstance(value, type) and issubclass(value, unittest.TestCase)):
            continue
        tests = [t._testMethodName for t in loader.loadTestsFromTestCase(value)]
        if not tests:
            continue
        if value.__module__ == stem and value.__name__ == key:
            classes.append([key, tests])
            counted.add(id(value))
        else:
            pending.append(value)
    others = []
    for value in pending:
        entry = [value.__module__, value.__name__]
        if id(value) not in counted and entry not in others:
            others.append(entry)
    return {"classes": classes, "others": others, "load_tests": hasattr(module, "load_tests")}


def child_main(result_path, test_path, what=""):
    token = os.environ.pop(TOKEN_ENV, "")
    sys.dont_write_bytecode = True
    path = os.path.abspath(test_path)
    stem = os.path.splitext(os.path.basename(path))[0]
    sys.argv = [path]
    spec = importlib.util.spec_from_file_location(stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[stem] = module
    spec.loader.exec_module(module)
    payload = {"token": token, "cases": []}
    if what == COUNT:
        payload.update(count_classes(module, stem))
    else:
        loader = unittest.defaultTestLoader
        if what:
            suite = unittest.TestSuite([loader.loadTestsFromTestCase(getattr(module, what))])
        else:
            suite = loader.loadTestsFromModule(module)
        result = Collector(every=bool(what))
        result.startTestRun()
        suite.run(result)
        result.stopTestRun()
        payload["cases"] = [[c, n, v[0], v[1]] for (c, n), v in result.cases.items()]
        payload["fixture_skip"] = result.fixture_skip
    part = result_path + ".part"
    with open(part, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=True)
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
        data, reason, tail = self.run_child(path, "")
        if data is None:
            return self.unfinished(stem, reason, tail)
        return [[c[0], c[1], c[2], c[3], first_line(c[3])] for c in data["cases"]]

    def count_file(self, path):
        return self.run_child(path, COUNT)

    def run_class(self, unit):
        start = time.monotonic()
        try:
            data, reason, tail = self.run_child(unit.path, unit.cls)
            if data is None:
                unit.cases = self.unfinished(unit.name, reason, tail)
            else:
                judge_class(self, unit, data, tail)
        except Exception as exc:
            unit.cases = self.unfinished(unit.name, f"runner error: {type(exc).__name__}: {exc}", "")
        unit.seconds = time.monotonic() - start
        return unit

    def run_child(self, path, what):
        workdir = tempfile.mkdtemp(prefix="junit-unittest-")
        try:
            return self._run(path, what, workdir)
        except Exception as exc:
            return None, f"runner error: {type(exc).__name__}: {exc}", ""
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _run(self, path, what, workdir):
        result_path = os.path.join(workdir, "result.json")
        log_path = os.path.join(workdir, "output.log")
        token = secrets.token_hex(16)
        env = dict(os.environ)
        env[TOKEN_ENV] = token
        argv = [sys.executable, "-I", "-B", os.path.abspath(__file__), CHILD_FLAG, result_path, os.path.abspath(path),
                what]
        word = "class" if what not in ("", COUNT) else "file"
        timed_out = False
        with open(log_path, "wb") as log:
            with self.lock:
                if self.stopping:
                    return None, "interrupted before start", ""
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
            data = self.read_result(result_path, token)
            if data is not None:
                return data, "", tail
        if timed_out:
            reason = f"{word} did not finish: timed out after {self.timeout:g} s"
        elif proc.returncode < 0:
            reason = f"{word} did not finish: killed by signal {-proc.returncode}"
        else:
            reason = f"{word} did not finish: exit code {proc.returncode}, no result file with the expected token"
        return None, reason, tail

    @staticmethod
    def read_result(result_path, token):
        try:
            with open(result_path, encoding="utf-8") as fh:
                data = json.load(fh)
            if data["token"] != token:
                return None
            return {
                "cases": [[str(c[0]), str(c[1]), c[2], str(c[3])] for c in data["cases"] if c[2] in RANK],
                "classes": [[str(n), [str(t) for t in ts]] for n, ts in data.get("classes", [])],
                "others": [[str(m), str(n)] for m, n in data.get("others", [])],
                "load_tests": bool(data.get("load_tests")),
                "fixture_skip": bool(data.get("fixture_skip")),
            }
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


def shard_arg(value):
    match = re.fullmatch(r"([0-9]+)/([0-9]+)", value)
    if not match:
        raise ValueError(value)
    k, n = int(match.group(1)), int(match.group(2))
    if not 1 <= k <= n:
        raise ValueError(value)
    return k, n


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="junit_unittest.py")
    parser.add_argument("--by", choices=("file", "class"), default="file")
    parser.add_argument("--shard", type=shard_arg, default=None, metavar="K/N")
    parser.add_argument("--timeout", type=positive_float, default=1800.0, metavar="SECONDS")
    parser.add_argument("--jobs", type=positive_int, default=os.cpu_count() or 1, metavar="N")
    parser.add_argument("junit_xml")
    parser.add_argument("test_file", nargs="+")
    args = parser.parse_args(argv)
    if args.by != "class":
        if args.shard is not None:
            parser.error("--shard needs --by class")
        if args.junit_xml == "-":
            parser.error("report - needs --by class")
    return args


class Unit:
    def __init__(self, path, cls, tests):
        self.path = path
        self.cls = cls
        self.tests = list(tests)
        self.stem = os.path.splitext(os.path.basename(path))[0]
        self.cases = []
        self.ran = 0
        self.skipped = 0
        self.seconds = 0.0
        self.tail = ""

    @property
    def name(self):
        return self.stem if self.cls is None else f"{self.stem}.{self.cls}"

    @property
    def suite(self):
        return self.path if self.cls is None else f"{self.path}::{self.cls}"


def shard_units(units, shard):
    k, n = shard
    loads = [0] * n
    parts = [[] for _ in range(n)]
    for unit in sorted(units, key=lambda u: (-len(u.tests), u.path, u.cls)):
        index = min(range(n), key=lambda j: (loads[j], j))
        loads[index] += len(unit.tests)
        parts[index].append(unit)
    return parts[k - 1]


def judge_class(runner, unit, data, tail):
    cases = data["cases"]
    seen = {c[1] for c in cases if c[0] == unit.name and c[1] not in FIXTURE_NAMES}
    fixture_error = any(c[1] in ("setUpClass", "setUpModule") and c[2] == "error" for c in cases)
    unit.cases = [[c[0], c[1], c[2], c[3], first_line(c[3])] for c in cases if c[2] in REPORTED]
    unit.tail = tail
    if data["fixture_skip"]:
        unit.ran = unit.skipped = len(unit.tests)
        return
    unit.skipped = sum(c[2] == "skipped" for c in cases)
    unit.ran = sum(test in seen for test in unit.tests)
    missing = [test for test in unit.tests if test not in seen]
    if missing and not fixture_error:
        reason = (f"class did not finish: {len(missing)} of {len(unit.tests)} counted tests have no outcome: "
                  + ", ".join(missing))
        unit.cases += runner.unfinished(unit.name, reason, "")


def broken_files(runner, files, counts):
    broken = {}
    counted = set()
    for index, (path, (data, reason, tail)) in enumerate(zip(files, counts)):
        stem = os.path.splitext(os.path.basename(path))[0]
        if data is None:
            broken[index] = runner.unfinished(stem, reason, tail)
        elif data["load_tests"]:
            reason = "file did not finish: the file defines load_tests, which class mode cannot split into classes"
            broken[index] = runner.unfinished(stem, reason, "")
        elif not data["classes"]:
            broken[index] = runner.unfinished(stem, "file did not finish: the file has no tests", "")
        else:
            counted.update((stem, name) for name, _ in data["classes"])
    for index, (path, (data, reason, tail)) in enumerate(zip(files, counts)):
        if index in broken:
            continue
        stem = os.path.splitext(os.path.basename(path))[0]
        lost = [f"{m}.{n}" for m, n in data["others"] if (m, n) not in counted]
        if lost:
            reason = ("file did not finish: test class " + ", ".join(lost)
                      + " is not counted as a class of any given file, so class mode would leave it out")
            broken[index] = runner.unfinished(stem, reason, "")
    return broken


def case_head(classname, name):
    if name == DID_NOT_FINISH:
        return f"{classname.rsplit('.', 1)[-1]} ({classname})"
    if name in FIXTURE_NAMES:
        return f"{name} ({classname})"
    if not classname:
        return f"{name} ({name})"
    return f"{name} ({classname}.{name})"


def unit_text(unit):
    out = []
    bad = False
    for classname, name, outcome, text, _ in unit.cases:
        if outcome == "passed":
            continue
        bad = True
        label = "FAIL" if outcome == "failed" else "ERROR"
        out.append("=" * RULE_WIDTH + f"\n{label}: {case_head(classname, name)}\n" + "-" * RULE_WIDTH
                   + f"\n{text.rstrip()}\n\n")
    if bad and unit.tail:
        out.append("-" * RULE_WIDTH + f"\noutput of {unit.name}:\n{unit.tail[-TAIL_CHARS:].rstrip()}\n\n")
    return "".join(out)


def tally(units):
    ran = sum(u.ran for u in units)
    failures = sum(c[2] == "failed" for u in units for c in u.cases)
    errors = sum(c[2] == "error" for u in units for c in u.cases)
    return ran, failures, errors


def summary_lines(units, wall):
    real = [u for u in units if u.cls is not None]
    lines = [f"slowest: {u.seconds:.1f}s {u.name} ({len(u.tests)} tests)"
             for u in sorted(real, key=lambda u: -u.seconds)[:SLOWEST]]
    total = sum(u.seconds for u in real)
    lines.append(f"units: {len(real)}, sum of unit times {total:.0f} s, wall {wall:.1f} s")
    ran, failures, errors = tally(units)
    lines.append(f"Ran {ran} test{'' if ran == 1 else 's'} in {wall:.1f}s")
    lines.append("")
    skipped = sum(u.skipped for u in units)
    if failures or errors:
        counts = f"failures={failures}, errors={errors}"
        if skipped:
            counts += f", skipped={skipped}"
        lines.append(f"FAILED ({counts})")
    elif ran == 0:
        lines.append("FAILED (nothing ran)")
    else:
        lines.append(f"OK (skipped={skipped})" if skipped else "OK")
    return lines


def emit(text):
    if text:
        sys.stdout.write(text)
        sys.stdout.flush()


def run_classes(args, runner, executor):
    start = time.monotonic()
    files, seen = [], set()
    for path in args.test_file:
        key = os.path.abspath(path)
        if key not in seen:
            seen.add(key)
            files.append(path)
    counts = [future.result() for future in [executor.submit(runner.count_file, path) for path in files]]
    broken = broken_files(runner, files, counts)
    bad_units, units = [], []
    for index, path in enumerate(files):
        if index in broken:
            unit = Unit(path, None, [])
            unit.cases = broken[index]
            bad_units.append(unit)
            continue
        units.extend(Unit(path, name, tests) for name, tests in counts[index][0]["classes"])
    if args.shard is not None:
        units = shard_units(units, args.shard)
    else:
        units = shard_units(units, (1, 1))
    for unit in bad_units:
        emit(unit_text(unit))
    futures = [executor.submit(runner.run_class, unit) for unit in units]
    for future in as_completed(futures):
        emit(unit_text(future.result()))
    everything = bad_units + units
    for line in summary_lines(everything, time.monotonic() - start):
        print(line)
    sys.stdout.flush()
    ran, failures, errors = tally(everything)
    code = 0 if ran > 0 and not failures and not errors else 1
    return [u.suite for u in everything], [u.cases for u in everything], code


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
        if args.by == "class":
            names, results, code = run_classes(args, runner, executor)
        else:
            names, code = args.test_file, None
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
    if args.junit_xml != "-":
        tree = build_report(names, results)
        try:
            directory = os.path.dirname(os.path.abspath(args.junit_xml))
            os.makedirs(directory, exist_ok=True)
            tree.write(args.junit_xml, encoding="utf-8", xml_declaration=True)
        except OSError as exc:
            print(f"junit_unittest.py: cannot write {args.junit_xml}: {exc}", file=sys.stderr)
            return 2
    if code is None:
        ok = all(case[2] == "passed" for cases in results for case in cases)
        code = 0 if ok else 1
    return code


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == CHILD_FLAG:
        child_main(sys.argv[2], sys.argv[3], sys.argv[4])
    sys.exit(main(sys.argv[1:]))
