#!/usr/bin/env python3
"""Tests for scripts/ratchet.py and ruff.toml (#251): the stdlib ruff ratchet, run by path as a subprocess on
fixture reports in a temp dir; ruff itself is never run. Run: python3 -I tests/test_loop_ratchet.py Issue251Ratchet -v"""
import json, os, shutil, subprocess, sys, tempfile, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
PROG = os.path.join(REPO, "scripts", "ratchet.py")
FLOW = "scripts/orkloop/flow.py"
KEY = FLOW + "::C901::step_verify"
BLE = "Do not catch blind exception: `Exception`"
MOD_SRC = "def outer():\n    x = 1\n    def inner():\n        y = 2\n        return y\n    return x\n"


def c901(n):
    return "`step_verify` is too complex (%d > 10)" % n


class Issue251Ratchet(unittest.TestCase):
    """#251: init/check/shrink over keys path::code::symbol; counts and measured values may only fall."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="rt-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = os.path.join(self.d, "repo")
        os.makedirs(os.path.join(self.root, "scripts", "orkloop"))
        with open(os.path.join(self.root, "scripts", "mod.py"), "w") as f:
            f.write(MOD_SRC)
        self.base = os.path.join(self.d, "base.json")

    def finding(self, rel, code, message, row=1):
        return {"filename": os.path.join(self.root, rel), "code": code, "message": message, "location": {"row": row, "column": 1}}

    def run_mode(self, mode, report, base=None, root=True):
        args = [mode, base or self.base] + ([self.root] if root else [])
        stdin = report if isinstance(report, str) else json.dumps(report)
        return subprocess.run([sys.executable, "-I", PROG, *args], input=stdin, capture_output=True, text=True, timeout=60)

    def raw(self, *args, stdin="[]"):
        return subprocess.run([sys.executable, "-I", PROG, *args], input=stdin, capture_output=True, text=True, timeout=60)

    def data(self, path=None):
        with open(path or self.base) as f:
            return json.load(f)

    def blob(self, path=None):
        with open(path or self.base, "rb") as f:
            return f.read()

    def write(self, text):
        with open(self.base, "w") as f:
            f.write(text)

    def seed(self, report):
        r = self.run_mode("init", report)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_init_then_check(self):
        report = [self.finding(FLOW, "C901", c901(23)), self.finding(FLOW, "BLE001", BLE),
                  self.finding("scripts/mod.py", "PLR0912", "Too many branches (13 > 12)", 4)]
        r = self.run_mode("init", report)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "baseline: 3 finding(s) in 3 key(s)")
        data = self.data()
        self.assertEqual(data["counts"][KEY], 1)
        self.assertEqual(data["values"][KEY], 23)
        self.assertIn(FLOW + "::BLE001::Exception", data["counts"])
        self.assertIn("scripts/mod.py::PLR0912::inner", data["counts"])
        self.assertEqual(self.blob().decode(), json.dumps(data, indent=1, sort_keys=True) + "\n")
        self.assertNotIn(self.d, self.blob().decode())
        r = self.run_mode("check", report)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("RATCHET", r.stdout)

    def test_value_rise_fails_and_check_never_writes(self):
        self.seed([self.finding(FLOW, "C901", c901(23))])
        before = self.blob()
        r = self.run_mode("check", [self.finding(FLOW, "C901", c901(25))])
        self.assertEqual(r.returncode, 1)
        line = [x for x in r.stdout.splitlines() if x.startswith("RATCHET ")][0]
        self.assertIn(KEY, line)
        self.assertIn("25", line)
        self.assertIn("23", line)
        self.assertEqual(self.blob(), before)

    def test_equal_lower_and_empty_pass(self):
        self.seed([self.finding(FLOW, "C901", c901(23))])
        for report in ([self.finding(FLOW, "C901", c901(23))], [self.finding(FLOW, "C901", c901(21))], []):
            r = self.run_mode("check", report)
            self.assertEqual(r.returncode, 0, r.stdout)

    def test_new_key_counts_as_rise(self):
        self.seed([self.finding(FLOW, "C901", c901(23))])
        r = self.run_mode("check", [self.finding(FLOW, "C901", c901(23)), self.finding("scripts/new.py", "BLE001", BLE)])
        self.assertEqual(r.returncode, 1)
        self.assertIn("RATCHET scripts/new.py::BLE001::Exception", r.stdout)
        self.assertNotIn(KEY, r.stdout)

    def test_count_rise_fails(self):
        self.seed([self.finding(FLOW, "BLE001", BLE)])
        r = self.run_mode("check", [self.finding(FLOW, "BLE001", BLE, 3), self.finding(FLOW, "BLE001", BLE, 9)])
        self.assertEqual(r.returncode, 1)
        self.assertIn("RATCHET " + FLOW + "::BLE001::Exception: 2 finding(s), baseline 1", r.stdout)

    def test_symbol_is_innermost_scope(self):
        msg = "Too many branches (13 > 12)"
        self.seed([self.finding("scripts/mod.py", "PLR0912", msg, 4)])
        r = self.run_mode("check", [self.finding("scripts/mod.py", "PLR0912", msg, 5)])
        self.assertEqual(r.returncode, 0, r.stdout)
        r = self.run_mode("check", [self.finding("scripts/mod.py", "PLR0912", msg, 2)])
        self.assertEqual(r.returncode, 1)
        self.assertIn("RATCHET scripts/mod.py::PLR0912::outer", r.stdout)

    def test_symbol_empty_without_scope_or_file(self):
        msg = "Too many branches (13 > 12)"
        with open(os.path.join(self.root, "scripts", "bad.py"), "w") as f:
            f.write("def (:\n")
        report = [self.finding("scripts/mod.py", "PLR0912", msg, 7), self.finding("scripts/gone.py", "PLR0912", msg, 1),
                  self.finding("scripts/bad.py", "PLR0912", msg, 1)]
        self.run_mode("init", report)
        keys = sorted(self.data()["counts"])
        self.assertEqual(keys, ["scripts/bad.py::PLR0912::", "scripts/gone.py::PLR0912::", "scripts/mod.py::PLR0912::"])

    def test_missing_baseline_is_empty_and_not_created(self):
        r = self.run_mode("check", [self.finding(FLOW, "C901", c901(11))])
        self.assertEqual(r.returncode, 1)
        self.assertIn(KEY, r.stdout)
        r = self.run_mode("check", [])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.base))

    def test_shrink(self):
        self.seed([self.finding(FLOW, "C901", c901(23)), self.finding(FLOW, "BLE001", BLE)])
        before = self.blob()
        new = self.finding("scripts/x.py", "F841", "Local variable `v` is assigned to but never used")
        r = self.run_mode("shrink", [self.finding(FLOW, "C901", c901(21)), new])
        self.assertEqual(r.returncode, 1)
        self.assertIn("refusing to shrink while the ratchet fails", r.stderr)
        self.assertEqual(self.blob(), before)
        self.assertEqual(self.data()["values"][KEY], 23)
        r = self.run_mode("shrink", [self.finding(FLOW, "C901", c901(21))])
        self.assertEqual(r.returncode, 0, r.stderr)
        data = self.data()
        self.assertEqual(data["values"][KEY], 21)
        self.assertEqual(list(data["counts"]), [KEY])
        r = self.run_mode("check", [self.finding(FLOW, "C901", c901(22))])
        self.assertEqual(r.returncode, 1)

    def test_shrink_lowers_counts_and_never_adds(self):
        self.seed([self.finding(FLOW, "BLE001", BLE, 1), self.finding(FLOW, "BLE001", BLE, 2)])
        r = self.run_mode("shrink", [self.finding(FLOW, "BLE001", BLE)])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.data()["counts"], {FLOW + "::BLE001::Exception": 1})

    def test_usage_errors_exit_2(self):
        self.seed([self.finding(FLOW, "C901", c901(23))])
        before = self.blob()
        cases = [("frobnicate", "[]"), ("init", "not json"), ("check", "{}"), ("check", '[{"code": "F841"}]')]
        for mode, stdin in cases:
            r = self.run_mode(mode, stdin)
            self.assertEqual(r.returncode, 2, (mode, stdin, r.stdout))
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
            self.assertEqual(self.blob(), before)
        self.assertEqual(self.raw("check").returncode, 2)
        self.assertEqual(self.raw("check", self.base, self.root, "extra").returncode, 2)

    def test_bad_baseline_exits_2(self):
        for text in ('{"counts": {}}', '{"values": {}}', "not json", "[]"):
            self.write(text)
            r = self.run_mode("check", [])
            self.assertEqual(r.returncode, 2, text)
            self.assertEqual(self.blob().decode(), text)

    def test_output_is_capped_at_40_lines(self):
        report = [self.finding("scripts/f%d.py" % i, "BLE001", BLE) for i in range(45)]
        r = self.run_mode("check", report)
        self.assertEqual(r.returncode, 1)
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 41)
        self.assertEqual(lines[-1], "RATCHET ... 5 more")

    def test_root_prefix_is_exact(self):
        outside = {"filename": os.path.join(self.d, "repo2", "a.py"), "code": "BLE001", "message": BLE, "location": {"row": 1}}
        self.run_mode("init", [outside])
        self.assertEqual(list(self.data()["counts"]), [os.path.join(self.d, "repo2", "a.py") + "::BLE001::Exception"])

    def test_without_root_filename_is_kept(self):
        f = self.finding(FLOW, "BLE001", BLE)
        r = self.run_mode("init", [f], root=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(list(self.data()["counts"]), [f["filename"] + "::BLE001::Exception"])

    def test_ruff_toml(self):
        try:
            import tomllib
        except ImportError:
            tomllib = None
        if tomllib is None:
            self.skipTest("tomllib needs Python 3.11")
        with open(os.path.join(REPO, "ruff.toml"), "rb") as f:
            cfg = tomllib.load(f)
        self.assertEqual(cfg["target-version"], "py310")
        self.assertEqual(cfg["line-length"], 150)
        want = ["F", "B", "BLE", "E722", "S110", "PGH", "RUF100", "C90", "PLR0912", "PLR0915"]
        self.assertEqual(sorted(cfg["lint"]["select"]), sorted(want))
        self.assertEqual(cfg["lint"]["mccabe"]["max-complexity"], 10)
        self.assertEqual(cfg["lint"]["per-file-ignores"], {"scripts/ork.py": ["F401"]})

    def test_committed_baseline(self):
        path = os.path.join(REPO, ".ruff-baseline.json")
        data = self.data(path)
        self.assertEqual(sorted(data), ["counts", "values"])
        for name in ("counts", "values"):
            for k, v in data[name].items():
                self.assertIsInstance(k, str)
                self.assertIsInstance(v, int)
        r = self.raw("check", path, REPO)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
