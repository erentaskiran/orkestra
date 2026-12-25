#!/usr/bin/env python3
"""Tests for the shape of the tree: the map, the sizes, the import direction, the places of the tests.
Run: python3 -I cli/tests/repo/test_map.py -v"""
import ast, glob, os, re, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.guards import guards
from orkloop.state import config

CODE = os.path.join(harness.ROOT, "cli", "orkloop")
FOLDERS = ("guards", "state", "forge", "attempt", "round", "loop", "sandbox", "plan", "brief", "step", "claims", "cli")
VAGUE = re.compile(r"(\d+|utils?|helpers?|common|misc|shared|base|part_?\d+|.*_\d+)$")
BASE = ("guards", "state", "forge")
ENTRY, MODULE, TESTS = 30, 500, 800
OVER = {
    "cli/orkloop/claims/claimflow.py": 900,
    "cli/orkloop/guards/guards.py": 700,
    "cli/orkloop/loop/post.py": 600,
    "cli/orkloop/plan/spec.py": 700,
    "cli/orkloop/round/prompt.py": 600,
    "cli/orkloop/sandbox/probe.py": 700,
    "cli/tests/attempt/test_mergeproof.py": 1100,
    "cli/tests/claims/test_claimflow.py": 1300,
    "cli/tests/doubles/test_orkfork.py": 1300,
    "cli/tests/loop/test_queue.py": 900,
    "cli/tests/plan/test_spec.py": 1100,
    "cli/tests/state/test_integrity.py": 1000,
    "cli/tests/step/test_pullrequest.py": 1300,
    "cli/tests/step/test_redphase.py": 900,
}
UPWARD = {
    "forge/gitea_pr -> attempt/landing",
    "forge/gitea_pr -> attempt/states",
    "forge/pull -> attempt/settle",
    "guards/gaming -> step/steps",
    "guards/proof -> plan/spec",
    "guards/t12 -> round/collect",
    "guards/t12 -> step/steps",
    "guards/t12 -> step/verify",
    "state/core -> sandbox/isolation",
    "state/integrity -> sandbox/probe",
}
MAP = "cli/orkloop/__init__.py"
CANARY = re.compile(r"test_[0-9a-f]{12}\.py")
BLOCKED = "If the file you need is not in EDIT or CREATE, return `blocked` and name it."


def path(m):
    return os.path.join(CODE, m + ".py")


def modules():
    found = (os.path.relpath(p, CODE)[:-3] for p in glob.glob(os.path.join(CODE, "**", "*.py"), recursive=True))
    return sorted(m for m in found if not m.endswith("__init__"))


def test_files():
    """The test files; not the canary that verify writes beside the red test of a TDD loop."""
    return sorted(p for p in glob.glob(os.path.join(harness.HERE, "*", "test_*.py")) if not CANARY.fullmatch(os.path.basename(p)))


def has_module(d, name):
    """cli/tests/<d>/<name> is test_<module>.py or test_<module>_<topic>.py of a module that exists."""
    words = name[len("test_"):-len(".py")].split("_")
    return any(os.path.exists(path(f"{d}/{'_'.join(words[:k])}")) for k in range(1, len(words) + 1))


def topic(d, name):
    """What the name of a test file says beside its longest module name, "" when it says nothing more."""
    words = name[len("test_"):-len(".py")].split("_")
    k = next(k for k in range(len(words), 0, -1) if os.path.exists(path(f"{d}/{'_'.join(words[:k])}")))
    return "_".join(words[k:])


def parse(p):
    with open(p, encoding="utf-8") as f:
        return ast.parse(f.read())


def lines(p):
    with open(p, encoding="utf-8") as f:
        return sum(1 for _ in f)


def mapped():
    """(folder lines, module lines) of the map as lists of names."""
    names = re.findall(r"^([a-z_0-9]+/|cli|[a-z_0-9]+/[a-z_0-9]+): ", ast.get_docstring(parse(os.path.join(CODE, "__init__.py"))), re.M)
    return [n[:-1] for n in names if n.endswith("/")], [n for n in names if not n.endswith("/")]


def map_problems(folders, rows, found):
    out = [f"{m} has no line in {MAP}: add '{m}: <what it owns>' there. If an existing line already names this job, move "
           "the code into that module instead." for m in found if m not in rows]
    out += [f"{MAP} has a line for {m}, which does not exist: remove the line." for m in rows if m not in found]
    out += [f"{m}: the name does not say what the module owns. Name it after its job." for m in found if VAGUE.match(m.split("/")[-1])]
    out += [f"{p}: loop.protected_globs has this name, so no loop could change the module. Name it after its job."
            for p in guards.changed_protected([f"cli/orkloop/{m}.py" for m in found], config.PROTECTED_GLOBS.split(", "))]
    new = sorted({m.split("/")[0] for m in found} - set(FOLDERS))
    out += [f"cli/orkloop/{d}/ is a new folder. That is the owner's decision, not part of a task: put the module into the "
            f"folder whose line in {MAP} fits best." for d in new]
    if [*folders, "cli"] != list(FOLDERS):
        out.append(f"the folder lines of {MAP} and FOLDERS in this test differ in names or order.")
    return out


def size_problems(sizes, over):
    """sizes: {file: (lines, limit)}. A file over its limit may not pass its number in over, a multiple of 100."""
    out = []
    for f, (n, limit) in sorted(sizes.items()):
        cap = over.get(f, limit)
        if n > cap and f.startswith("cli/tests/"):
            out.append(f"{f} has {n} lines, the limit is {cap}. Move the test classes of one behaviour to the test file of the module "
                       f"that owns it (see {MAP}), or to test_<module>_<topic>.py beside this file.")
        elif n > cap:
            out.append(f"{f} has {n} lines, the limit is {cap}. Take out one responsibility: the functions that change for the same reason, "
                       f"with their args_ and cmd_ functions. Put them into the module that owns that job in {MAP}, or into a new one "
                       "in the same folder, named after the job, with its line in the map. Not part1 and part2.")
        if f in over and over[f] - n >= 200:
            want = -(-n // 100) * 100
            out.append(f"{f} got smaller: " + (f"set its number in OVER of cli/tests/repo/test_map.py to {want}." if want > limit
                                               else "remove it from OVER of cli/tests/repo/test_map.py."))
    out += [f"OVER names {f}, which does not exist: remove it." for f in sorted(set(over) - set(sizes))]
    return out


def imports(m):
    """The orkloop modules that module m imports, relative or by full name, at any depth of the file."""
    here = m.split("/")[:-1]
    for n in ast.walk(parse(path(m))):
        if isinstance(n, ast.Import):
            yield from ("/".join(a.name.split(".")[1:]) for a in n.names if a.name.startswith("orkloop."))
        elif isinstance(n, ast.ImportFrom) and (n.level or n.module.split(".")[0] == "orkloop"):
            words = n.module.split(".") if n.module else []
            base = here[:len(here) - n.level + 1] + words if n.level else words[1:]
            for a in n.names:
                full = "/".join([*base, a.name])
                yield full if os.path.exists(path(full)) else "/".join(base)


def upward():
    base = lambda m: m.split("/")[0] in BASE
    return {f"{m} -> {x}" for m in modules() if base(m) for x in imports(m) if not base(x)}


def sizes():
    out = {f"cli/orkloop/{m}.py": (lines(path(m)), MODULE) for m in modules()}
    for p in test_files():
        out[os.path.relpath(p, harness.ROOT)] = (lines(p), TESTS)
    return out


class Shape(unittest.TestCase):
    def none(self, problems):
        if problems:
            self.fail("\n" + "\n".join([*problems, BLOCKED]))


class Issue169Map(Shape):
    def test_map(self):
        self.none(map_problems(*mapped(), modules()))

    def test_problems_are_named(self):
        found = modules()
        rows = mapped()
        for changed, word in ((found + ["loop/late"], "has no line"), (found[1:], "does not exist"), (found + ["loop/utils"], "after its job"),
                              (found + ["extra/late"], "owner's decision"), (found + ["attempt/setup"], "no loop could change")):
            with self.subTest(word=word):
                self.assertIn(word, "\n".join(map_problems(*rows, changed)))


class Issue169Size(Shape):
    def test_sizes(self):
        self.none(size_problems(sizes(), OVER))

    def test_entry_stays_thin(self):
        entry = os.path.join(harness.ROOT, "cli", "ork.py")
        kinds = [n for n in parse(entry).body if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
        self.assertTrue(lines(entry) <= ENTRY and not kinds, f"the entry script has at most {ENTRY} lines and no function: a command "
                        f"goes beside its cmd_ function in the module that owns it, see {MAP}. {BLOCKED}")

    def test_problems_are_named(self):
        cases = (({"a": (501, 500)}, {}, "Take out one responsibility"), ({"cli/tests/a": (801, 800)}, {}, "Move the test classes"),
                 ({"a": (601, 500)}, {"a": 600}, "limit is 600"), ({"a": (590, 500)}, {"a": 800}, "to 600"),
                 ({"a": (400, 500)}, {"a": 600}, "remove it from OVER of"), ({}, {"a": 600}, "does not exist"))
        for found, over, word in cases:
            with self.subTest(word=word):
                self.assertIn(word, "\n".join(size_problems(found, over)))
        self.assertEqual(size_problems({"a": (500, 500), "b": (599, 500)}, {"b": 600}), [])


class Issue169Direction(Shape):
    def test_upward_imports_only_shrink(self):
        now = upward()
        self.none([f"{x}: {', '.join(BASE)} import only each other. Pass the value in as an argument, or move the function that needs "
                   "it up into the folder that owns its job. Do not add it to UPWARD." for x in sorted(now - UPWARD)]
                  + [f"{x} is gone: remove it from UPWARD of cli/tests/repo/test_map.py." for x in sorted(UPWARD - now)])


class Issue169Places(Shape):
    def test_no_test_file_imports_another(self):
        for p in test_files():
            nodes = list(ast.walk(parse(p)))
            names = [a.name for n in nodes if isinstance(n, ast.Import) for a in n.names]
            names += [n.module or "" for n in nodes if isinstance(n, ast.ImportFrom)]
            self.none([f"{os.path.relpath(p, harness.ROOT)} imports {x}: what two test files need goes to cli/tests/harness.py, as a class "
                       "without tests." for x in names if x.startswith("test_")])

    def test_harness_has_no_tests(self):
        found = [n.name for n in ast.walk(parse(harness.__file__)) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
        self.none([f"cli/tests/harness.py has the test {x}: put it into cli/tests/<folder>/test_<module>.py" for x in found])

    def test_every_test_file_has_its_module(self):
        for p in test_files():
            d, name = os.path.relpath(p, harness.HERE).split(os.sep)
            if d in FOLDERS:
                self.none([] if has_module(d, name) else [f"cli/tests/{d}/{name} has no module cli/orkloop/{d}/{name[5:]}: a test goes to "
                          "test_<module>.py or test_<module>_<topic>.py, named after the module it tests."])
                if has_module(d, name):
                    self.none([f"cli/tests/{d}/{name}: the topic {x!r} does not say what the tests are about. Name it after the behaviour."
                               for x in [topic(d, name)] if VAGUE.match(x)])

    def test_topic_files_belong_to_a_module(self):
        for name, want in (("test_core.py", True), ("test_core_locks.py", True), ("test_cor.py", False), ("test_locks_core.py", False)):
            with self.subTest(name=name):
                self.assertEqual(has_module("state", name), want)
        for name, want in (("test_core_2.py", True), ("test_core_utils.py", True), ("test_core_locks_2.py", True), ("test_core_locks.py", False),
                           ("test_core.py", False)):
            with self.subTest(topic=name):
                self.assertEqual(bool(VAGUE.match(topic("state", name))), want)
        self.assertTrue(CANARY.fullmatch("test_0123456789ab.py"))


if __name__ == "__main__":
    unittest.main()
