#!/usr/bin/env python3
"""Tests for references/loop-schemas/*.json as the claude CLI takes them (`--json-schema` rejects an empty `enum`)
and for a `cmd` criterion whose `how` has no backticked command (D10: it is not run, and the proofs step says so).
Run: python3 -I tests/test_loop_schemas.py -v"""
import glob, json, os, sys, unittest
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_loop import result  # noqa: E402
from test_loop_flow import CONTRACT, K1, MET, Flow, green, review  # noqa: E402

SCHEMAS = sorted(glob.glob(os.path.join(os.path.dirname(HERE), "references", "loop-schemas", "*.json")))


def empty_enums(node, path="$"):
    """JSONPaths of every `enum` with no values in a schema, at any depth."""
    if isinstance(node, dict):
        if node.get("enum") == []:
            yield path
        for k, v in node.items():
            yield from empty_enums(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from empty_enums(v, f"{path}[{i}]")


class NoEmptyEnum(unittest.TestCase):
    def test_schemas_found(self):
        self.assertIn("acceptance.json", [os.path.basename(p) for p in SCHEMAS])

    def test_no_schema_has_an_empty_enum(self):  # the CLI: "enum must NOT have fewer than 1 items"
        for path in SCHEMAS:
            with self.subTest(schema=os.path.basename(path)):
                with open(path) as f:
                    self.assertEqual(list(empty_enums(json.load(f))), [])

    def test_guard_sees_a_nested_empty_enum(self):
        schema = {"properties": {"notes": {"items": {"properties": {"section": {"enum": []}}}}}}
        self.assertEqual(list(empty_enums(schema)), ["$.properties.notes.items.properties.section"])


class BareCmdCriterion(Flow):
    def test_cmd_without_backticks_is_reported(self):  # D10: counts as manual, never silently
        bare = dict(K1, id="K3", how="run cat src/x.py and see x")
        self.scenario("contract", [{"out": result(dict(CONTRACT, criteria=CONTRACT["criteria"] + [bare]))}])
        self.started()
        self.scenario("green", [green(1)])
        self.scenario("review", [review("pass", coverage=[{"criterion": k, "manual": "m"}
                                                          for k in ("K1", "K2", "K3")])])
        self.scenario("acceptance", [{"out": result(dict(MET, per_criterion=MET["per_criterion"] + [
            {"id": "K3", "result": "met", "evidence": "e"}]))}])
        self.scenario("distill", [{"hang": True}])
        self.drive(13)
        self.assertIn("acceptance", self.roles())
        self.assertEqual(self.sql("SELECT ref, detail FROM events WHERE kind='cmd-not-run'"),
                         [("L1", "u9 K3: proof cmd but `how` has no backticked command; not run, counts as "
                                 "manual (D10)")])
        self.assertEqual([b["command"][-1] for b in self.calls("bwrap") if "src/x.py" in b["command"][-1]],
                         ["cat src/x.py"])


if __name__ == "__main__":
    unittest.main()
